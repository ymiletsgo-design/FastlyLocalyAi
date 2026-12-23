"""PowerShell 5.1 shell tool with timeout, output bounds, and destructive-command guard."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

BLOCKED_PATTERNS = [
    re.compile(r"\bformat-volume\b", re.IGNORECASE),
    re.compile(r"\bdiskpart\b", re.IGNORECASE),
    re.compile(r"\bbcdedit\b", re.IGNORECASE),
    re.compile(r"\bshutdown\b", re.IGNORECASE),
    re.compile(r"\brestart-computer\b", re.IGNORECASE),
    re.compile(r"remove-item\b.*(-recurse|-r)\b.*\b[a-z]:\\\s*($|[\"'])", re.IGNORECASE),
    re.compile(r"\brm\s+-rf\s+[/\\]", re.IGNORECASE),
    re.compile(r"\breg\s+delete\s+hklm", re.IGNORECASE),
    re.compile(r"Qwen4-Heretic\\weights", re.IGNORECASE),
]


@dataclass
class ShellResult:
    ok: bool
    returncode: int
    stdout: str
    stderr: str
    blocked: bool = False


class ShellTool:
    def __init__(self, cwd: Path, timeout: float = 30.0, max_chars: int = 12000) -> None:
        self.cwd = Path(cwd).resolve()
        self.timeout = timeout
        self.max_chars = max_chars

    @staticmethod
    def is_blocked(command: str) -> str | None:
        for pat in BLOCKED_PATTERNS:
            if pat.search(command):
                return f"Blocked unsafe command matching {pat.pattern}"
        return None

    def run(self, command: str, timeout: float | None = None) -> ShellResult:
        reason = self.is_blocked(command)
        if reason:
            return ShellResult(ok=False, returncode=-1, stdout="", stderr=reason, blocked=True)
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                cwd=str(self.cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout or self.timeout,
            )
            out = proc.stdout[: self.max_chars]
            err = proc.stderr[: self.max_chars]
            if len(proc.stdout) > self.max_chars:
                out += f"\n...[truncated {len(proc.stdout) - self.max_chars} chars]"
            if len(proc.stderr) > self.max_chars:
                err += f"\n...[truncated {len(proc.stderr) - self.max_chars} chars]"
            return ShellResult(ok=(proc.returncode == 0), returncode=proc.returncode, stdout=out, stderr=err)
        except subprocess.TimeoutExpired:
            return ShellResult(ok=False, returncode=-2, stdout="", stderr=f"Command timed out after {timeout or self.timeout}s")
