# 🚀 Cuba-Exec

**Advanced shell command execution for AI agents** — A Model Context Protocol (MCP) server with process lifecycle management, bounded output capture, POSIX signals, and token-efficient responses.

5 tools. Zero configuration. POSIX-native.

---

## Why Cuba-Exec?

Existing command execution MCPs are thin wrappers over `subprocess.run`. Cuba-Exec solves the real problems:

| Problem | Existing MCPs | Cuba-Exec |
|---------|:---:|:---:|
| Output overflow (cat /dev/urandom) | ❌ OOM crash | ✅ 64KB bounded |
| Background processes | ❌ Sync only | ✅ Start/status/signal |
| Kill child processes (npm run dev) | ❌ Orphaned children | ✅ Process group kill (setsid) |
| Send stdin (REPLs, prompts) | ❌ Not supported | ✅ Full stdin pipe |
| POSIX signals (SIGTERM, SIGKILL) | ❌ Not supported | ✅ 5 signals + graceful shutdown |
| Token-efficient output | ❌ Verbose JSON | ✅ TOON compact format |
| Idle process cleanup | ❌ Resource leak | ✅ 1-hour TTL auto-cleanup |
| Fork bomb protection | ❌ None | ✅ Semaphore(20) |

---

## Quick Start

### 1. Prerequisites

- **Python 3.11+**
- **Linux/macOS** (POSIX required for process groups)

### 2. Install

```bash
git clone https://github.com/lENADRO1910/cuba-exec.git
cd cuba-exec
uv venv && uv pip install -e .
```

### 3. Configure your AI editor

```json
{
  "mcpServers": {
    "cuba-exec": {
      "command": "/path/to/cuba-exec/.venv/bin/python",
      "args": ["-m", "cuba_exec"]
    }
  }
}
```

Zero environment variables. Zero configuration files. It just works.

---

## The 5 Tools

### `run` — Execute and wait

```
run(command="ls -la", cwd="/tmp", timeout_ms=5000)
```

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `command` | string | **required** | Shell command |
| `cwd` | string | None | Working directory |
| `env` | dict | None | Environment variables (merged with current) |
| `timeout_ms` | int | 30000 | Timeout in milliseconds |
| `max_output` | int | 65536 | Output buffer size (bytes) |
| `shell` | string | /bin/sh | Shell executable |

**Response:**
```
[exit:0 time:12ms trunc:no]
total 156
drwxrwxrwt 22 root root 4096 Mar  8 2026 .
...
```

### `start` — Background process

```
start(command="npm run dev", cwd="/app")
```

**Response:**
```
[pid:12345 state:running]
Background process started. Use status(12345) to check output.
```

### `status` — Check background process

```
status(pid=12345, tail_bytes=4096)
```

**Response:**
```
[pid:12345 state:running exit:- time:5432ms bytes:8192 trunc:no]
Server running on http://localhost:3000
```

### `send_signal` — POSIX signals

```
send_signal(pid=12345, sig="SIGTERM")
```

SIGTERM triggers **graceful shutdown**: SIGTERM → wait 5s → SIGKILL.

Valid signals: `SIGTERM`, `SIGKILL`, `SIGINT`, `SIGHUP`, `SIGQUIT`.

### `send_input` — stdin pipe

```
send_input(pid=12345, stdin="print('hello')\n")
```

For interactive processes (Python REPL, bash prompt, etc.).

---

## Output Format (TOON)

All responses use Token-Oriented Object Notation — compact headers that save ~200 tokens per tool call vs verbose JSON.

```
[exit:0 time:1543ms trunc:no]
<stdout>
...output...
</stdout>
```

### Error Codes

| Error | Exit Code | Field | Example |
|-------|:---------:|-------|---------|
| Command not found | 127 | `ENOENT` | `nonexistent_binary` |
| Permission denied | 126 | `EACCES` | `cat /etc/shadow` |
| Timeout | -1 | `TIMEOUT` | `sleep 60` with 1s timeout |
| Signal killed | -9 | `SIGKILL` | Process killed by signal |

---

## Head+Tail Output Buffer — Shannon (1948)

Command output has **high entropy at the extremes** (preamble + results/errors) and low entropy in the middle (progress bars, repetitive logs).

```
┌─────────────┬───────────────────────────────┬──────────────────────────────────────────┐
│  Head (25%) │        Truncated middle       │                Tail (75%)                │
│  ~16KB      │   [... N bytes truncated ...] │                ~48KB (ring buffer)       │
└─────────────┴───────────────────────────────┴──────────────────────────────────────────┘
```

- **Head**: First 25% of buffer — captures headers, version info
- **Tail**: Last 75% via ring buffer — captures results, errors (highest entropy)
- **Ring buffer**: O(1) write, O(C) memory (Cormen et al., CLRS 4th ed.)
- **Default**: 64KB per process. Max memory: 20 × 64KB = 1.28MB

---

## POSIX Process Groups — IEEE Std 1003.1

`npm run dev` spawns child processes. Sending SIGTERM to the parent doesn't kill children.

Cuba-Exec creates process groups via `setsid`:

```python
asyncio.create_subprocess_exec(..., start_new_session=True)
os.killpg(os.getpgid(pid), signal.SIGTERM)  # Kills entire tree
```

### Graceful Shutdown

```
SIGTERM → wait 5s → SIGKILL (if still alive)
```

Two-phase shutdown (Stevens & Rago, 2013): SIGTERM allows cleanup, SIGKILL is uncatchable.

---

## Configuration

All defaults work out of the box. Override via environment variables:

| Setting | Default | Env Var |
|---------|:-------:|---------|
| Max concurrent processes | 20 | `CUBA_EXEC_MAX_PROCS` |
| Output buffer size | 64KB | `CUBA_EXEC_BUFFER_SIZE` |
| Idle process TTL | 1 hour | `CUBA_EXEC_TTL` |
| Shutdown timeout | 5s | `CUBA_EXEC_SHUTDOWN_TIMEOUT` |

---

## Architecture

```
cuba-exec/
├── pyproject.toml          # 1 dependency: fastmcp
└── src/
    └── cuba_exec/
        ├── __init__.py
        ├── __main__.py      # Entry point
        ├── server.py        # FastMCP 5 tool definitions (~100 LOC)
        ├── process_manager.py  # Lifecycle FSM + signals + TTL (~340 LOC)
        └── output_buffer.py    # Head+Tail ring buffer (~110 LOC)
```

**Total: ~560 LOC.** FastMCP SDK handles protocol boilerplate (~100 LOC saved).

### Dependencies (1 total)

| Package | Purpose |
|---------|---------|
| `fastmcp` | MCP protocol server — auto tool schemas from type hints, Pydantic validation |

Everything else is Python stdlib: `asyncio`, `os`, `signal`, `time`.

---

## Part of the Cuba Ecosystem

| Project | Purpose |
|---------|---------|
| [Cuba-Memorys](https://github.com/lENADRO1910/cuba-memorys) | Persistent memory — knowledge graph, Hebbian learning |
| [Cuba-Thinking](https://github.com/lENADRO1910/cuba-thinking) | Sequential reasoning — cognitive engine, NLI, MCTS |
| **Cuba-Exec** | Shell execution — process lifecycle, bounded output, POSIX signals |

Together: **memory + reasoning + execution** — the three pillars of capable AI agents.

---

## Academic References

| # | Citation | Used For |
|---|----------|----------|
| 1 | Yang et al. (2024). "SWE-agent: Agent-Computer Interfaces." NeurIPS | ACI design, output truncation |
| 2 | Shannon (1948). "A Mathematical Theory of Communication" | Information-theoretic output strategy |
| 3 | IEEE Std 1003.1-2024. "POSIX.1: System Interfaces" | Process groups, setsid, signals |
| 4 | Cormen et al. (2022). "Introduction to Algorithms." 4th ed. | Ring buffer O(1) analysis |
| 5 | Dijkstra (1965). "Cooperating Sequential Processes" | Semaphore concurrency limiting |
| 6 | Stevens & Rago (2013). "APUE" 3rd ed. | Process lifecycle, graceful shutdown |
| 7 | TOON (2025). "Token-Oriented Object Notation" | 95-97% token reduction |

---

## License

[CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/) — Free to use and modify, **not for commercial use**.

---

## Author

**Leandro Pérez G.**

- GitHub: [@lENADRO1910](https://github.com/lENADRO1910)
- Email: [leandropatodo@gmail.com](mailto:leandropatodo@gmail.com)
