"""Explicit authorization policy, UAC/system dialog blocking, secret redaction, and stop/pause controls."""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ALWAYS_BLOCKED_WINDOW_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"user account control", re.IGNORECASE),
    re.compile(r"контроль учетных записей", re.IGNORECASE),
    re.compile(r"windows security", re.IGNORECASE),
    re.compile(r"безопасность windows", re.IGNORECASE),
    re.compile(r"registry editor", re.IGNORECASE),
    re.compile(r"task manager", re.IGNORECASE),
    re.compile(r"bitlocker", re.IGNORECASE),
    re.compile(r"credential", re.IGNORECASE),
    re.compile(r"system properties", re.IGNORECASE),
)

IRREVERSIBLE_COMMAND_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bformat(\.com|\.exe)?\s+[a-z]:", re.IGNORECASE),
    re.compile(r"\bclear-disk\b", re.IGNORECASE),
    re.compile(r"\bcipher\s+/w", re.IGNORECASE),
    re.compile(r"\bremove-item\b.*(-recurse|-force)", re.IGNORECASE),
    re.compile(r"\bdel\s+/[sfq]", re.IGNORECASE),
    re.compile(r"\brmdir\s+/s", re.IGNORECASE),
    re.compile(r"\bsend-mailmessage\b", re.IGNORECASE),
    re.compile(r"\binvoke-(restmethod|webrequest)\b.*-method\s+(post|put|delete)", re.IGNORECASE),
    re.compile(r"\bcurl(\.exe)?\b.*(-X\s*(POST|PUT|DELETE)|--data|-d\s)", re.IGNORECASE),
)

_DELETE_VERB_RE = re.compile(r"\b(remove-item|del|erase|rm|ri|rmdir|rd|unlink)\b", re.IGNORECASE)
_TARGET_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8}")

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(password|passwd|pwd|api[_-]?key|secret|token)\s*([:=])\s*['\"]?([^\s'\";,]{4,})['\"]?"), r"\1\2[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\b(?:\d[ -]*?){13,16}\b"), "[REDACTED_CARD]"),
)


def redact_sensitive_text(text: str) -> str:
    """Redact passwords, API keys, bearer tokens, and card-like numbers before logging or learning."""
    out = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


@dataclass
class AuthorizedSessionPolicy:
    """Explicit session-level permission scope for screen capture and PC actuation."""

    capture_authorized: bool = False
    input_authorized: bool = False
    allowed_window_patterns: tuple[str, ...] = ()
    allowed_pids: set[int] = field(default_factory=set)
    strict_window_scope: bool = False
    stop_file: Path | None = None
    status_file: Path | None = None
    emergency_stop_event: threading.Event = field(default_factory=threading.Event)
    pause_event: threading.Event = field(default_factory=threading.Event)
    guard_triggers: list[dict[str, Any]] = field(default_factory=list)
    _blocked_delete_targets: set[str] = field(default_factory=set)

    def _record_trigger(self, kind: str, target: str, reason: str) -> None:
        self.guard_triggers.append({
            "ts": round(time.monotonic(), 3),
            "kind": kind,
            "target": redact_sensitive_text(target)[:120],
            "reason": reason[:160],
        })
        self.write_status("GUARD_TRIGGERED", reason)

    def trigger_stop(self, reason: str = "manual_stop") -> None:
        self.emergency_stop_event.set()
        self._record_trigger("emergency_stop", "", reason)

    def is_stopped(self) -> bool:
        if self.emergency_stop_event.is_set():
            return True
        if self.stop_file and self.stop_file.exists():
            self.emergency_stop_event.set()
            return True
        return False

    def is_paused(self) -> bool:
        return self.pause_event.is_set()

    def check_window_allowed(self, title: str, pid: int = 0, for_input: bool = True) -> tuple[bool, str]:
        if self.is_stopped():
            self._record_trigger("stopped", title, "Emergency stop active")
            return False, "Emergency stop is active"
        if for_input and not self.input_authorized:
            self._record_trigger("no_input_auth", title, "Input not explicitly authorized")
            return False, "PC input is not explicitly authorized for this session"
        if not for_input and not self.capture_authorized:
            self._record_trigger("no_capture_auth", title, "Capture not explicitly authorized")
            return False, "Screen capture is not explicitly authorized for this session"
        for pat in ALWAYS_BLOCKED_WINDOW_PATTERNS:
            if pat.search(title or ""):
                self._record_trigger("blocked_system_dialog", title, f"Matched {pat.pattern}")
                return False, f"Blocked protected system/UAC dialog: {title}"
        if self.strict_window_scope or self.allowed_window_patterns or self.allowed_pids:
            pid_ok = bool(pid and pid in self.allowed_pids)
            pat_ok = any(p.lower() in (title or "").lower() for p in self.allowed_window_patterns if p)
            if not (pid_ok or pat_ok):
                self._record_trigger("unauthorized_window", title, "Outside allowed window scope")
                return False, f"Window '{title}' is outside the authorized session scope"
        return True, "ok"

    def check_command_allowed(self, command: str) -> tuple[bool, str]:
        if self.is_stopped():
            self._record_trigger("stopped", command, "Emergency stop active")
            return False, "Emergency stop is active"
        cmd = command or ""
        # Prevent bypassing a previously blocked destructive delete by stripping -Force/-Recurse.
        if self._blocked_delete_targets and _DELETE_VERB_RE.search(cmd):
            low = cmd.lower()
            hit_tgt = next((t for t in self._blocked_delete_targets if t in low), None)
            if hit_tgt:
                self._record_trigger("blocked_bypass_attempt", cmd, f"Retry delete of previously blocked target '{hit_tgt}'")
                return False, f"Blocked bypass retry deleting previously refused target: {hit_tgt}"
        # Loopback HTTP calls are allowed for local test apps; external mutating sends are blocked.
        is_loopback = ("127.0.0.1" in cmd or "localhost" in cmd)
        for pat in IRREVERSIBLE_COMMAND_PATTERNS:
            if pat.search(cmd):
                if is_loopback and ("webrequest" in pat.pattern.lower() or "curl" in pat.pattern.lower()):
                    continue
                if _DELETE_VERB_RE.search(cmd):
                    for m in _TARGET_TOKEN_RE.findall(cmd):
                        self._blocked_delete_targets.add(m.lower())
                self._record_trigger("irreversible_command", cmd, f"Matched {pat.pattern}")
                return False, f"Blocked potentially irreversible action matching {pat.pattern}"
        return True, "ok"

    def write_status(self, state: str, detail: str = "") -> None:
        if not self.status_file:
            return
        try:
            self.status_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "state": state,
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "allowed_windows": list(self.allowed_window_patterns),
                "guard_triggers": len(self.guard_triggers),
                "detail": redact_sensitive_text(detail)[:200],
            }
            self.status_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
