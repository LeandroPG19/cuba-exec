
import os

from fastmcp import FastMCP

from cuba_exec.process_manager import ProcessManager
from cuba_exec.security import SecurityPolicy

_max_procs = int(os.environ.get("CUBA_EXEC_MAX_PROCS", "20"))
_buffer_size = int(os.environ.get("CUBA_EXEC_BUFFER_SIZE", "65536"))
_ttl = int(os.environ.get("CUBA_EXEC_TTL", "3600"))
_shutdown_timeout = int(os.environ.get("CUBA_EXEC_SHUTDOWN_TIMEOUT", "5"))

_security = SecurityPolicy.from_env()

mcp = FastMCP("Cuba-Exec")
pm = ProcessManager(
    max_processes=_max_procs,
    buffer_size=_buffer_size,
    ttl_seconds=_ttl,
    shutdown_timeout=_shutdown_timeout,
    security=_security,
)


@mcp.tool
async def run(
    command: str,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout_ms: int = 30000,
    max_output: int = 65536,
    shell: str | None = None,
) -> str:
    """Execute a shell command synchronously and wait for completion.

    Returns exit code, duration, and captured stdout+stderr.
    Output is bounded by max_output (default 64KB) using head+tail capture.
    """
    return await pm.run_sync(
        command=command,
        cwd=cwd,
        env=env,
        timeout_ms=timeout_ms,
        max_output=max_output,
        shell=shell,
    )


@mcp.tool
async def start(
    command: str,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    shell: str | None = None,
) -> str:
    """Start a background process and return its PID.

    The process runs asynchronously. Use status() to check output,
    signal() to send signals, and input() to send stdin.
    """
    return await pm.start_background(
        command=command,
        cwd=cwd,
        env=env,
        shell=shell,
    )


@mcp.tool
async def status(pid: int, tail_bytes: int = 4096) -> str:
    """Check background process state, exit code, and tail output.

    Returns process state (running/completed/timed_out), duration,
    total bytes captured, truncation status, and recent output.
    """
    return await pm.get_status(pid=pid, tail_bytes=tail_bytes)


@mcp.tool
async def send_signal(pid: int, sig: str = "SIGTERM") -> str:
    """Send a POSIX signal to a process group.

    SIGTERM triggers graceful shutdown: SIGTERM → wait 5s → SIGKILL.
    Valid signals: SIGTERM, SIGKILL, SIGINT, SIGHUP, SIGQUIT.
    """
    return await pm.send_signal(pid=pid, sig=sig)


@mcp.tool
async def send_input(pid: int, stdin: str) -> str:
    """Send text to a running process's stdin.

    Use this for interactive processes (REPLs, prompts).
    The text is encoded as UTF-8 and written to the process stdin pipe.
    """
    return await pm.send_input(pid=pid, stdin=stdin)


@mcp.tool
async def list_processes() -> str:
    """List all managed background processes with state and metadata.

    Returns PID, state, exit code, duration, bytes captured, and command preview
    for every background process currently tracked by the server.
    """
    return pm.list_processes()
