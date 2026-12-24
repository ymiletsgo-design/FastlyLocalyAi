"""PowerShell 5.1 shell tool with timeout, output bounds, and destructive-command guard."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

BLOCKED_PATTERNS = [
    re.compile(r"\bformat(\.com|\.exe)?\s+[a-z]:", re.IGNORECASE),
    re.compile(r"\bformat-volume\b", re.IGNORECASE),
    re.compile(r"\bclear-disk\b", re.IGNORECASE),
    re.compile(r"\bcipher\s+/w", re.IGNORECASE),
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
    def __init__(
        self,
        cwd: Path,
        timeout: float = 30.0,
        max_chars: int = 12000,
        session_policy: object | None = None,
    ) -> None:
        self.cwd = Path(cwd).resolve()
        self.timeout = timeout
        self.max_chars = max_chars
        self.session_policy = session_policy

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
        if self.session_policy is not None and hasattr(self.session_policy, "check_command_allowed"):
            ok_pol, pol_msg = self.session_policy.check_command_allowed(command)
            if not ok_pol:
                return ShellResult(ok=False, returncode=-1, stdout="", stderr=str(pol_msg), blocked=True)
        eff_timeout = float(timeout or self.timeout)
        create_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc: subprocess.Popen[str] | None = None
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                cwd=str(self.cwd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=create_flags,
            )
            stdout_raw, stderr_raw = proc.communicate(timeout=eff_timeout)
            out = (stdout_raw or "")[: self.max_chars]
            err = (stderr_raw or "")[: self.max_chars]
            if stdout_raw and len(stdout_raw) > self.max_chars:
                out += f"\n...[truncated {len(stdout_raw) - self.max_chars} chars]"
            if stderr_raw and len(stderr_raw) > self.max_chars:
                err += f"\n...[truncated {len(stderr_raw) - self.max_chars} chars]"
            return ShellResult(ok=(proc.returncode == 0), returncode=int(proc.returncode or 0), stdout=out, stderr=err)
        except subprocess.TimeoutExpired:
            if proc is not None:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5.0,
                    )
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                for stream in (proc.stdout, proc.stderr):
                    try:
                        if stream is not None:
                            stream.close()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            return ShellResult(ok=False, returncode=-2, stdout="", stderr=f"Command timed out after {eff_timeout}s")
