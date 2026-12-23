"""Safe HTTP/HTTPS fetch tool with size limit and HTML-to-text extraction."""
from __future__ import annotations

import html
import ipaddress
import re
import socket
import urllib.request
from typing import Any
from urllib.parse import urlparse

TAG_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", re.IGNORECASE | re.DOTALL)
WS_RE = re.compile(r"\s+")


class WebTool:
    def __init__(self, timeout: float = 15.0, max_bytes: int = 512_000, allow_private: bool = False) -> None:
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.allow_private = allow_private

    def _check_host(self, host: str) -> None:
        if self.allow_private:
            return
        for info in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local:
                raise PermissionError(f"Blocked private/loopback address: {ip}")

    def fetch(self, url: str) -> dict[str, Any]:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return {"ok": False, "error": f"Unsupported URL: {url}"}
        try:
            self._check_host(parsed.hostname)
            req = urllib.request.Request(url, headers={"User-Agent": "FastlyAgent/0.1"})
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read(self.max_bytes + 1)
                truncated = len(raw) > self.max_bytes
                raw = raw[: self.max_bytes]
                text = raw.decode("utf-8", errors="replace")
                ct = resp.headers.get("Content-Type", "")
                if "html" in ct.lower():
                    text = html.unescape(TAG_RE.sub(" ", text))
                    text = WS_RE.sub(" ", text).strip()
                return {
                    "ok": True,
                    "url": url,
                    "status": int(resp.status),
                    "truncated": truncated,
                    "content": text[:12000],
                }
        except Exception as exc:
            return {"ok": False, "url": url, "error": str(exc)}
