"""Post-episode reflection, automatic skill promotion/demotion, and prefix-digest builder."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from ..memory.store import MemoryStore

SLUG_RE = re.compile(r"[^a-z0-9\u0400-\u04FF]+", re.IGNORECASE)


def _slugify(text: str) -> str:
    s = SLUG_RE.sub("-", text.lower()).strip("-")[:48]
    if not s:
        s = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
    return s


class LearningEngine:
    def __init__(
        self,
        store: MemoryStore,
        digest_path: Path,
        max_digest_chars: int = 7200,
        swm: Any | None = None,
    ) -> None:
        self.store = store
        self.digest_path = Path(digest_path)
        self.max_digest_chars = max_digest_chars
        self.swm = swm

    def reflect_episode(
        self,
        task_id: str,
        goal: str,
        success: bool,
        tool_runs: list[dict[str, Any]],
        applied_skill_slugs: list[str] | None = None,
        note: str = "",
        failed_checks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Distill deterministic verified skills and anti-patterns from a completed episode."""
        promoted: list[str] = []
        pits: list[str] = []

        # Update outcome counters for skills that were injected into this episode.
        for slug in applied_skill_slugs or []:
            row = self.store.conn.execute("SELECT * FROM skills WHERE slug=?", (slug,)).fetchone()
            if row:
                updated = self.store.upsert_skill(
                    slug=slug,
                    title=str(row["title"]),
                    tags=str(row["tags"]),
                    procedure=str(row["procedure"]),
                    succeeded=success,
                )
                promoted.append(f"{slug}:{updated['status']}")

        # Extract concrete anti-patterns from failed tool runs.
        for tr in tool_runs:
            if not tr.get("ok"):
                tool = str(tr.get("tool_name", "tool"))
                err = str(tr.get("result_preview", "")).splitlines()[0][:120] if tr.get("result_preview") else "error"
                ap_slug = _slugify(f"{tool}-{err[:32]}")
                avoid = "Verify paths, quoting, and PowerShell 5.1 syntax (`;` instead of `&&`) before calling."
                if "Outside" in err or "outside" in err:
                    avoid = "Keep file paths strictly inside the configured agent workspace root."
                elif "not found" in err.lower():
                    avoid = "List directory or check existence before reading/editing."
                elif "Blocked unsafe" in err:
                    avoid = "Use non-destructive scoped commands."
                self.store.upsert_anti_pattern(ap_slug, f"{tool}: {err}", avoid)
                pits.append(ap_slug)

        # Record independent-verifier failure anti-patterns (never save failed episodes as skills!).
        if not success and failed_checks:
            for fc in failed_checks[:3]:
                if not isinstance(fc, dict):
                    continue
                cname = str(fc.get("check", "check"))
                detail = str(fc.get("detail", ""))[:100]
                ap_slug = _slugify(f"verify-{cname}")
                avoid = f"Verify '{cname}' live on disk/UI before replying FINAL."
                self.store.upsert_anti_pattern(ap_slug, f"verifier:{cname} ({detail})", avoid)
                pits.append(ap_slug)

        # Extract a reusable procedural skill when an episode succeeds cleanly.
        if success and tool_runs:
            ok_seq = [f"{tr['tool_name']}" for tr in tool_runs if tr.get("ok")]
            compact_seq = " -> ".join(ok_seq[:8])
            title = goal.strip().splitlines()[0][:90]
            slug = _slugify(f"task-{task_id or title[:32]}")
            tags = f"{task_id} {title} {' '.join(set(ok_seq))}"
            proc = note.strip() or f"Verified tool sequence: {compact_seq}."
            if any(not tr.get("ok") for tr in tool_runs):
                proc += " Recovered after checking tool error output."
            sk = self.store.upsert_skill(slug=slug, title=title, tags=tags, procedure=proc, succeeded=True)
            promoted.append(f"{sk['slug']}:{sk['status']}")

        swm_out: dict[str, Any] = {}
        if self.swm is not None:
            swm_out = self.swm.consolidate_episode(
                task_id=task_id,
                goal=goal,
                success=success,
                tool_runs=tool_runs,
                failed_checks=failed_checks,
            )

        digest = self.rebuild_digest()
        out: dict[str, Any] = {"promoted": promoted, "anti_patterns": pits, "digest_bytes": len(digest.encode("utf-8"))}
        if swm_out:
            out["swm"] = swm_out
        return out

    def rebuild_digest(self) -> str:
        """Write compact deterministic MEMORY_DIGEST.md for Fastly prefix-cache reuse."""
        skills = [s for s in self.store.list_skills() if s["status"] in ("core", "verified", "candidate")]
        skills.sort(key=lambda s: ({"core": 0, "verified": 1, "candidate": 2}[s["status"]], -s["success_count"], s["slug"]))
        aps = self.store.list_anti_patterns(limit=8)
        lines: list[str] = []
        if self.swm is not None:
            swm_md = self.swm.compile_markdown(max_chars=5600)
            if swm_md:
                lines.append(swm_md)
                lines.append("")
        lines.extend(["# Fastly Agent Memory Digest", ""])
        if skills:
            lines.append("## Verified Skills")
            for sk in skills[:20]:
                lines.append(f"- [{sk['status']}] {sk['title']}: {sk['procedure']}")
        if aps:
            lines.append("")
            lines.append("## Anti-Patterns")
            for ap in aps:
                lines.append(f"- {ap['pattern']} -> {ap['avoidance']}")
        text = "\n".join(lines).strip()
        if len(text) > self.max_digest_chars:
            text = text[: self.max_digest_chars - 16].rsplit("\n", 1)[0] + "\n...[truncated]"
        self.digest_path.parent.mkdir(parents=True, exist_ok=True)
        self.digest_path.write_text(text + "\n", encoding="utf-8")
        return text

    def read_digest(self) -> str:
        if not self.digest_path.exists():
            return ""
        return self.digest_path.read_text(encoding="utf-8")
