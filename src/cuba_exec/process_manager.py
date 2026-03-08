
import asyncio
import os
import signal
import time
from dataclasses import dataclass, field
from enum import StrEnum

from cuba_exec.output_buffer import OutputBuffer
from cuba_exec.security import SecurityPolicy


class ProcessState(StrEnum):
    """Process lifecycle states (irreversible transitions)."""

    RUNNING = "running"
    COMPLETED = "completed"
    TIMED_OUT = "timed_out"


@dataclass(slots=True)
class ManagedProcess:
    """A managed subprocess with buffered output.

    Args:
        process: The asyncio subprocess.
        buffer: Output buffer for stdout+stderr capture.
        state: Current lifecycle state.
        start_time: Monotonic timestamp of process creation.
        last_access: Monotonic timestamp of last access.
        exit_code: Process exit code (None if still running).
    """

    process: asyncio.subprocess.Process
    buffer: OutputBuffer
    command: str = ""
    state: ProcessState = ProcessState.RUNNING
    start_time: float = field(default_factory=time.monotonic)
    last_access: float = field(default_factory=time.monotonic)
    exit_code: int | None = None

    @property
    def pid(self) -> int:
        """Process ID."""
        return self.process.pid  # type: ignore[return-value]

    @property
    def duration_ms(self) -> int:
        """Elapsed time since process start in milliseconds."""
        return int((time.monotonic() - self.start_time) * 1000)

    def touch(self) -> None:
        """Update last access time for TTL tracking."""
        self.last_access = time.monotonic()


class ProcessManager:
    """Manages subprocess lifecycle, signals, and auto-cleanup.

    Args:
        max_processes: Maximum concurrent background processes.
        buffer_size: Output buffer capacity in bytes per process.
        ttl_seconds: Time-to-live for idle background processes.
        shutdown_timeout: Seconds to wait after SIGTERM before SIGKILL.
    """

    def __init__(
        self,
        max_processes: int = 20,
        buffer_size: int = 65536,
        ttl_seconds: int = 3600,
        shutdown_timeout: int = 5,
        security: SecurityPolicy | None = None,
    ) -> None:
        self._max_processes = max_processes
        self._buffer_size = buffer_size
        self._ttl_seconds = ttl_seconds
        self._shutdown_timeout = shutdown_timeout
        self._semaphore = asyncio.Semaphore(max_processes)
        self._processes: dict[int, ManagedProcess] = {}
        self._cleanup_task: asyncio.Task[None] | None = None
        self._security = security or SecurityPolicy()

    def _ensure_cleanup_loop(self) -> None:
        """Start the TTL cleanup loop if not already running."""
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())

    async def _cleanup_loop(self) -> None:
        """Periodic cleanup of stale background processes."""
        while True:
            await asyncio.sleep(300)
            now = time.monotonic()
            stale_pids: list[int] = []
            for pid, mp in self._processes.items():
                if mp.state == ProcessState.RUNNING:
                    if now - mp.last_access > self._ttl_seconds:
                        stale_pids.append(pid)
            for pid in stale_pids:
                await self._kill_process_group(pid)

    async def run_sync(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_ms: int = 30000,
        max_output: int = 65536,
        shell: str | None = None,
    ) -> str:
        """Execute a command synchronously, wait for completion.

        Args:
            command: Shell command to execute.
            cwd: Working directory.
            env: Environment variables (merged with current env).
            timeout_ms: Timeout in milliseconds.
            max_output: Maximum output buffer size in bytes.
            shell: Shell executable (default: /bin/sh).

        Returns:
            TOON-formatted response string.
        """
        check = self._security.validate(command, cwd)
        if not check.allowed:
            self._security.audit(
                command=command, allowed=False, blocked_reason=check.reason,
            )
            return f"[error:BLOCKED]\n{check.reason}"

        process_env = self._build_env(env)
        shell_cmd = shell or "/bin/sh"
        buf = OutputBuffer(capacity=max_output)

        proc = await asyncio.create_subprocess_exec(
            shell_cmd,
            "-c",
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=process_env,
            start_new_session=True,
        )

        start = time.monotonic()
        timeout_sec = timeout_ms / 1000.0
        timed_out = False

        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=timeout_sec
            )
            if stdout:
                buf.write(stdout)
            if stderr:
                buf.write(b"\n--- stderr ---\n" + stderr)
        except asyncio.TimeoutError:
            timed_out = True
            self._kill_group_sync(proc)
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass

        duration_ms = int((time.monotonic() - start) * 1000)
        exit_code = proc.returncode if proc.returncode is not None else -1
        error_field = self._error_field(exit_code, timed_out)

        self._security.audit(
            command=command, exit_code=exit_code, duration_ms=duration_ms,
        )

        return self._format_response(
            exit_code=exit_code,
            duration_ms=duration_ms,
            truncated=buf.is_truncated,
            error=error_field,
            output=buf.get_output(),
        )

    async def start_background(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        shell: str | None = None,
    ) -> str:
        """Start a background process, return PID.

        Args:
            command: Shell command to execute.
            cwd: Working directory.
            env: Environment variables.
            shell: Shell executable.

        Returns:
            TOON-formatted response with PID.
        """
        check = self._security.validate(command, cwd)
        if not check.allowed:
            self._security.audit(
                command=command, allowed=False, blocked_reason=check.reason,
            )
            return f"[error:BLOCKED]\n{check.reason}"

        acquired = self._semaphore._value > 0
        if not acquired and len(self._processes) >= self._max_processes:
            return (
                f"[error:LIMIT]\n"
                f"Maximum concurrent processes ({self._max_processes}) reached. "
                f"Use signal() to terminate existing processes."
            )

        await self._semaphore.acquire()
        self._ensure_cleanup_loop()

        process_env = self._build_env(env)
        shell_cmd = shell or "/bin/sh"
        buf = OutputBuffer(capacity=self._buffer_size)

        try:
            proc = await asyncio.create_subprocess_exec(
                shell_cmd,
                "-c",
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=process_env,
                start_new_session=True,
            )
        except Exception as exc:
            self._semaphore.release()
            return f"[error:SPAWN]\n{type(exc).__name__}: {exc}"

        pid = proc.pid
        assert pid is not None
        mp = ManagedProcess(process=proc, buffer=buf, command=command)
        self._processes[pid] = mp


        asyncio.create_task(self._read_output(pid))

        return (
            f"[pid:{pid} state:running]\n"
            f"Background process started. Use status({pid}) to check output."
        )

    async def get_status(self, pid: int, tail_bytes: int = 4096) -> str:
        """Check background process state + tail output.

        Args:
            pid: Process ID.
            tail_bytes: Number of tail bytes to return.

        Returns:
            TOON-formatted status response.
        """
        mp = self._processes.get(pid)
        if mp is None:
            return f"[error:NOT_FOUND]\nNo process with PID {pid}."

        mp.touch()
        output = mp.buffer.get_output()


        if tail_bytes > 0 and len(output) > tail_bytes:
            output = f"[... showing last {tail_bytes} bytes ...]\n" + output[
                -tail_bytes:
            ]

        if mp.state == ProcessState.RUNNING:

            if mp.process.returncode is not None:
                mp.state = ProcessState.COMPLETED
                mp.exit_code = mp.process.returncode
                self._semaphore.release()

        return (
            f"[pid:{pid} state:{mp.state} "
            f"exit:{mp.exit_code if mp.exit_code is not None else '-'} "
            f"time:{mp.duration_ms}ms "
            f"bytes:{mp.buffer.total_bytes} "
            f"trunc:{'yes' if mp.buffer.is_truncated else 'no'}]\n"
            f"{output}"
        )

    async def send_signal(self, pid: int, sig: str = "SIGTERM") -> str:
        """Send a POSIX signal to a process group.

        Implements graceful shutdown: SIGTERM → wait → SIGKILL.

        Args:
            pid: Process ID.
            sig: Signal name (SIGTERM, SIGKILL, SIGINT, SIGHUP, SIGQUIT).

        Returns:
            TOON-formatted signal response.
        """
        mp = self._processes.get(pid)
        if mp is None:
            return f"[error:NOT_FOUND]\nNo process with PID {pid}."

        if mp.state != ProcessState.RUNNING:
            return (
                f"[pid:{pid} state:{mp.state}]\n"
                f"Process already {mp.state}. Exit code: {mp.exit_code}."
            )

        sig_map: dict[str, int] = {
            "SIGTERM": signal.SIGTERM,
            "SIGKILL": signal.SIGKILL,
            "SIGINT": signal.SIGINT,
            "SIGHUP": signal.SIGHUP,
            "SIGQUIT": signal.SIGQUIT,
        }

        sig_upper = sig.upper()
        if sig_upper not in sig_map:
            return (
                f"[error:INVALID_SIGNAL]\n"
                f"Unknown signal: {sig}. "
                f"Valid signals: {', '.join(sig_map.keys())}"
            )

        sig_num = sig_map[sig_upper]

        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, sig_num)
        except ProcessLookupError:
            mp.state = ProcessState.COMPLETED
            mp.exit_code = -1
            self._semaphore.release()
            return f"[pid:{pid} state:completed]\nProcess already exited."
        except PermissionError:
            return f"[error:EACCES]\nPermission denied sending {sig_upper} to PID {pid}."


        if sig_num == signal.SIGTERM:
            await self._graceful_shutdown(pid, mp)

        return (
            f"[pid:{pid} signal:{sig_upper}]\n"
            f"Signal sent to process group (pgid={pgid})."
        )

    async def send_input(self, pid: int, stdin: str) -> str:
        """Send stdin to a running process.

        Args:
            pid: Process ID.
            stdin: Text to send to process stdin.

        Returns:
            TOON-formatted confirmation or error.
        """
        mp = self._processes.get(pid)
        if mp is None:
            return f"[error:NOT_FOUND]\nNo process with PID {pid}."

        if mp.state != ProcessState.RUNNING:
            return (
                f"[pid:{pid} state:{mp.state}]\n"
                f"Cannot send input to {mp.state} process."
            )

        if mp.process.stdin is None:
            return f"[error:NO_STDIN]\nProcess {pid} was not started with stdin pipe."

        try:
            mp.process.stdin.write(stdin.encode("utf-8"))
            await mp.process.stdin.drain()
            mp.touch()
        except (BrokenPipeError, ConnectionResetError):
            return f"[error:BROKEN_PIPE]\nProcess {pid} stdin is closed."

        self._security.audit(command=f"stdin>{pid}", pid=pid)

        return (
            f"[pid:{pid} sent:{len(stdin)} bytes]\n"
            f"Input sent to process stdin."
        )



    async def _read_output(self, pid: int) -> None:
        """Background task to read stdout+stderr into buffer."""
        mp = self._processes.get(pid)
        if mp is None:
            return

        async def _read_stream(
            stream: asyncio.StreamReader | None, prefix: bytes = b""
        ) -> None:
            if stream is None:
                return
            while True:
                chunk = await stream.read(8192)
                if not chunk:
                    break
                if prefix:
                    mp.buffer.write(prefix + chunk)
                else:
                    mp.buffer.write(chunk)

        try:
            await asyncio.gather(
                _read_stream(mp.process.stdout),
                _read_stream(mp.process.stderr, b"[stderr] "),
            )
        except Exception:
            pass


        await mp.process.wait()
        mp.exit_code = mp.process.returncode
        if mp.state == ProcessState.RUNNING:
            mp.state = ProcessState.COMPLETED
            self._semaphore.release()

    async def _graceful_shutdown(self, pid: int, mp: ManagedProcess) -> None:
        """SIGTERM → wait → SIGKILL (two-phase shutdown)."""
        try:
            await asyncio.wait_for(
                mp.process.wait(),
                timeout=self._shutdown_timeout,
            )
        except asyncio.TimeoutError:

            try:
                pgid = os.getpgid(pid)
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(mp.process.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass

        mp.exit_code = mp.process.returncode if mp.process.returncode is not None else -9
        mp.state = ProcessState.COMPLETED
        self._semaphore.release()

    async def _kill_process_group(self, pid: int) -> None:
        """Kill entire process group and clean up."""
        mp = self._processes.get(pid)
        if mp is None:
            return

        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

        if mp.state == ProcessState.RUNNING:
            mp.state = ProcessState.TIMED_OUT
            mp.exit_code = -9
            self._semaphore.release()

        del self._processes[pid]

    def _kill_group_sync(self, proc: asyncio.subprocess.Process) -> None:
        """Synchronously kill process group (for timeout handling)."""
        pid = proc.pid
        if pid is None:
            return
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    @staticmethod
    def _build_env(env: dict[str, str] | None) -> dict[str, str] | None:
        """Merge custom environment with current environment."""
        if env is None:
            return None
        merged = os.environ.copy()
        merged.update(env)
        return merged

    @staticmethod
    def _error_field(exit_code: int, timed_out: bool) -> str:
        """Determine error field from exit code."""
        if timed_out:
            return "TIMEOUT"
        if exit_code == 127:
            return "ENOENT"
        if exit_code == 126:
            return "EACCES"
        if exit_code < 0:
            return f"SIG{abs(exit_code)}"
        return ""

    @staticmethod
    def _format_response(
        exit_code: int,
        duration_ms: int,
        truncated: bool,
        error: str,
        output: str,
    ) -> str:
        """Format TOON response.

        Args:
            exit_code: Process exit code.
            duration_ms: Execution duration in milliseconds.
            truncated: Whether output was truncated.
            error: Error field (empty if no error).
            output: Captured output text.

        Returns:
            TOON-formatted string.
        """
        trunc_str = "yes" if truncated else "no"

        if error:
            header = f"[exit:{exit_code} time:{duration_ms}ms trunc:{trunc_str} error:{error}]"
        else:
            header = f"[exit:{exit_code} time:{duration_ms}ms trunc:{trunc_str}]"

        return f"{header}\n{output}" if output.strip() else header

    def list_processes(self) -> str:
        """List all managed background processes."""
        if not self._processes:
            return "[processes:0]\nNo background processes."

        lines = [f"[processes:{len(self._processes)}]"]
        for pid, mp in self._processes.items():
            preview = mp.command[:60] if mp.command else "?"
            lines.append(
                f"  pid:{pid} state:{mp.state} "
                f"exit:{mp.exit_code if mp.exit_code is not None else '-'} "
                f"time:{mp.duration_ms}ms "
                f"bytes:{mp.buffer.total_bytes} "
                f"cmd:{preview}"
            )
        return "\n".join(lines)
