"""Workspace-scoped safe filesystem tools (read, write, replace, list, search)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any


class FileTools:
    def __init__(self, root: Path, max_read_chars: int = 16000) -> None:
        self.root = Path(root).resolve()
        self.max_read_chars = max_read_chars

    def _resolve(self, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs)
        if not p.is_absolute():
            p = self.root / p
        resolved = p.resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise PermissionError(f"Path outside agent root: {resolved}") from exc
        return resolved

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> dict[str, Any]:
        target = self._resolve(path)
        if not target.exists():
            return {"ok": False, "error": f"File not found: {path}"}
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        s = max(1, start_line) - 1
        e = min(len(lines), end_line) if end_line else len(lines)
        content = "\n".join(f"{i + 1}: {lines[i]}" for i in range(s, e))
        if len(content) > self.max_read_chars:
            content = content[: self.max_read_chars] + "\n...[truncated]"
        return {"ok": True, "path": str(target), "total_lines": len(lines), "content": content}

    def write_file(self, path: str, content: str) -> dict[str, Any]:
        target = self._resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"ok": True, "path": str(target), "bytes": len(content.encode("utf-8"))}

    def replace_text(self, path: str, old: str, new: str) -> dict[str, Any]:
        target = self._resolve(path)
        if not target.exists():
            return {"ok": False, "error": f"File not found: {path}"}
        text = target.read_text(encoding="utf-8")
        count = text.count(old)
        if count == 0:
            return {"ok": False, "error": "Target text not found"}
        target.write_text(text.replace(old, new, 1), encoding="utf-8")
        return {"ok": True, "path": str(target), "occurrences_before": count}

    def list_dir(self, path: str = ".") -> dict[str, Any]:
        target = self._resolve(path)
        if not target.is_dir():
            return {"ok": False, "error": f"Not a directory: {path}"}
        entries = []
        for item in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:200]:
            entries.append({"name": item.name, "is_dir": item.is_dir(), "size": item.stat().st_size if item.is_file() else 0})
        return {"ok": True, "path": str(target), "entries": entries}

    def search_text(self, query: str, path: str = ".", max_hits: int = 50) -> dict[str, Any]:
        base = self._resolve(path)
        q = query.lower()
        hits: list[dict[str, Any]] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in (".git", "target", "__pycache__", "node_modules")]
            for fn in filenames:
                fp = Path(dirpath) / fn
                if fp.stat().st_size > 2 * 1024 * 1024:
                    continue
                try:
                    for lineno, line in enumerate(fp.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                        if q in line.lower():
                            hits.append({"file": str(fp.relative_to(self.root)), "line": lineno, "text": line[:200]})
                            if len(hits) >= max_hits:
                                return {"ok": True, "hits": hits, "truncated": True}
                except OSError:
                    continue
        return {"ok": True, "hits": hits, "truncated": False}
