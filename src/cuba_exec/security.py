import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path


_SHELL_OPERATORS = re.compile(r"\s*(?:;|&&|\|\||\||\n|&)\s*")

# Shell constructs we cannot reliably attribute to a single command name for
# policy; reject them outright rather than let them spawn an un-checked sub-shell.
_SHELL_EXPANSION_OR_REDIRECT = re.compile(r"\$\(|`|\$[A-Za-z_{]|>|<|&&|\||\bexport |\bunset ")  # noqa: E501

_DEFAULT_BLOCKLIST = frozenset({
    "rm", "dd", "mkfs", "shutdown", "reboot",
    "halt", "poweroff", "init", "systemctl",
    "passwd", "chown", "chmod", "chgrp",
    "mount", "umount", "fdisk", "parted",
    "iptables", "nft", "ip6tables",
    "crontab", "at", "useradd", "userdel",
    "groupadd", "groupdel", "visudo",
})


@dataclass(frozen=True, slots=True)
class PolicyResult:
    """Result of a security policy check."""

    allowed: bool
    reason: str = ""


@dataclass(slots=True)
class SecurityPolicy:
    """Centralized security policy for command execution.

    Args:
        allowed_commands: Set of allowed command prefixes (empty = allow all).
        blocked_commands: Set of blocked command prefixes.
        allowed_dirs: Set of allowed working directories (empty = allow all).
        audit_enabled: Whether to emit audit logs to stderr.
    """

    allowed_commands: frozenset[str] = field(default_factory=frozenset)
    blocked_commands: frozenset[str] = field(default_factory=lambda: _DEFAULT_BLOCKLIST)
    allowed_dirs: frozenset[str] = field(default_factory=frozenset)
    audit_enabled: bool = False

    @classmethod
    def from_env(cls) -> SecurityPolicy:
        """Build policy from environment variables."""
        raw_allow = os.environ.get("CUBA_EXEC_ALLOWED_COMMANDS", "")
        raw_block = os.environ.get("CUBA_EXEC_BLOCKED_COMMANDS", "")
        raw_dirs = os.environ.get("CUBA_EXEC_ALLOWED_DIRS", "")
        audit = os.environ.get("CUBA_EXEC_AUDIT", "0")

        allowed = frozenset(
            c.strip() for c in raw_allow.split(",") if c.strip()
        )
        blocked = frozenset(
            c.strip() for c in raw_block.split(",") if c.strip()
        ) if raw_block.strip() else _DEFAULT_BLOCKLIST
        dirs = frozenset(
            c.strip() for c in raw_dirs.split(",") if c.strip()
        )

        return cls(
            allowed_commands=allowed,
            blocked_commands=blocked,
            allowed_dirs=dirs,
            audit_enabled=audit in ("1", "true", "yes"),
        )

    def check_command(self, command: str) -> PolicyResult:
        """Validate a command string against allowlist/blocklist.

        Parses shell operators and validates each sub-command.
        """
        # Reject shell constructs the operator-splitter cannot attribute to a
        # single command name (command substitution, backticks, $-expansion,
        # redirections, && / | inside a token): these spawn un-checked sub-shells
        # that bypass the blocklist/allowlist (CWE-184). See issue #1.
        if _SHELL_EXPANSION_OR_REDIRECT.search(command):
            return PolicyResult(
                allowed=False,
                reason="Command contains shell substitution/redirection/chaining "
                       "that cannot be safely attributed to a single command; denied "
                       "for security (submit argv-only commands).",
            )

        sub_commands = _SHELL_OPERATORS.split(command.strip())

        for sub in sub_commands:
            if not sub.strip():
                continue
            base_cmd = sub.strip().split()[0] if sub.strip() else ""

            if not base_cmd:
                continue

            base_name = Path(base_cmd).name

            if self.allowed_commands and base_name not in self.allowed_commands:
                return PolicyResult(
                    allowed=False,
                    reason=f"Command '{base_name}' not in allowlist.",
                )

            if base_name in self.blocked_commands:
                return PolicyResult(
                    allowed=False,
                    reason=f"Command '{base_name}' is blocked (dangerous).",
                )

        return PolicyResult(allowed=True)

    def check_directory(self, cwd: str | None) -> PolicyResult:
        """Validate working directory against allowed directories."""
        if not cwd or not self.allowed_dirs:
            return PolicyResult(allowed=True)

        resolved = str(Path(cwd).resolve())
        for allowed_dir in self.allowed_dirs:
            allowed_resolved = str(Path(allowed_dir).resolve())
            if resolved == allowed_resolved or resolved.startswith(
                allowed_resolved + "/"
            ):
                return PolicyResult(allowed=True)

        return PolicyResult(
            allowed=False,
            reason=f"Directory '{cwd}' not in allowed directories.",
        )

    def validate(self, command: str, cwd: str | None = None) -> PolicyResult:
        """Run all security checks. Returns first failure or success."""
        cmd_result = self.check_command(command)
        if not cmd_result.allowed:
            return cmd_result

        dir_result = self.check_directory(cwd)
        if not dir_result.allowed:
            return dir_result

        return PolicyResult(allowed=True)

    def audit(
        self,
        *,
        command: str,
        pid: int | None = None,
        exit_code: int | None = None,
        duration_ms: int | None = None,
        allowed: bool = True,
        blocked_reason: str = "",
    ) -> None:
        """Emit a structured audit log entry to stderr."""
        if not self.audit_enabled:
            return

        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "event": "exec",
            "command": command[:200],
            "pid": pid,
            "exit": exit_code,
            "ms": duration_ms,
            "ok": allowed,
        }
        if blocked_reason:
            entry["reason"] = blocked_reason

        sys.stderr.write(json.dumps(entry, separators=(",", ":")) + "\n")
        sys.stderr.flush()
