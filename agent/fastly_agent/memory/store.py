"""SQLite persistent memory store with FTS5/BM25 and trigram/token fallback."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

TOKEN_RE = re.compile(r"[\w\u0400-\u04FF]+", re.UNICODE)


def _tokenize(text: str) -> set[str]:
    return {t.lower() for t in TOKEN_RE.findall(text) if len(t) >= 2}


class MemoryStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self._fts_ok = False
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS episodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                task_id TEXT NOT NULL,
                goal TEXT NOT NULL,
                success INTEGER NOT NULL,
                steps INTEGER NOT NULL,
                duration_s REAL NOT NULL,
                cached_tokens INTEGER NOT NULL DEFAULT 0,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                summary TEXT NOT NULL DEFAULT '',
                transcript_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS skills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                tags TEXT NOT NULL,
                procedure TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'candidate',
                success_count INTEGER NOT NULL DEFAULT 0,
                fail_count INTEGER NOT NULL DEFAULT 0,
                updated_ts REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS anti_patterns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT UNIQUE NOT NULL,
                pattern TEXT NOT NULL,
                avoidance TEXT NOT NULL,
                hits INTEGER NOT NULL DEFAULT 1,
                updated_ts REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tool_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
                step_idx INTEGER NOT NULL,
                tool_name TEXT NOT NULL,
                args_json TEXT NOT NULL,
                ok INTEGER NOT NULL,
                result_preview TEXT NOT NULL
            );
            """
        )
        try:
            self.conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS skills_fts USING fts5(
                    slug, title, tags, procedure
                );
                """
            )
            self._fts_ok = True
        except sqlite3.OperationalError:
            self._fts_ok = False
        self.conn.commit()

    def _sync_fts(self, skill_id: int) -> None:
        if not self._fts_ok:
            return
        row = self.conn.execute("SELECT id, slug, title, tags, procedure FROM skills WHERE id=?", (skill_id,)).fetchone()
        if not row:
            return
        self.conn.execute("DELETE FROM skills_fts WHERE rowid=?", (skill_id,))
        self.conn.execute(
            "INSERT INTO skills_fts(rowid, slug, title, tags, procedure) VALUES (?, ?, ?, ?, ?)",
            (row["id"], row["slug"], row["title"], row["tags"], row["procedure"]),
        )

    def record_episode(
        self,
        task_id: str,
        goal: str,
        success: bool,
        steps: int,
        duration_s: float,
        cached_tokens: int,
        prompt_tokens: int,
        summary: str,
        transcript: list[dict[str, Any]],
        tool_runs: list[dict[str, Any]] | None = None,
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO episodes(ts, task_id, goal, success, steps, duration_s, cached_tokens, prompt_tokens, summary, transcript_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                time.time(),
                task_id,
                goal,
                1 if success else 0,
                steps,
                duration_s,
                cached_tokens,
                prompt_tokens,
                summary,
                json.dumps(transcript, ensure_ascii=False),
            ),
        )
        ep_id = int(cur.lastrowid)
        for tr in tool_runs or []:
            self.conn.execute(
                """
                INSERT INTO tool_runs(episode_id, step_idx, tool_name, args_json, ok, result_preview)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    ep_id,
                    int(tr.get("step_idx", 0)),
                    str(tr.get("tool_name", "")),
                    json.dumps(tr.get("args", {}), ensure_ascii=False),
                    1 if tr.get("ok") else 0,
                    str(tr.get("result_preview", ""))[:500],
                ),
            )
        self.conn.commit()
        return ep_id

    def upsert_skill(
        self,
        slug: str,
        title: str,
        tags: str,
        procedure: str,
        succeeded: bool | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        existing = self.conn.execute("SELECT * FROM skills WHERE slug=?", (slug,)).fetchone()
        if existing:
            sc = int(existing["success_count"]) + (1 if succeeded is True else 0)
            fc = int(existing["fail_count"]) + (1 if succeeded is False else 0)
            status = str(existing["status"])
            if sc >= 3 and sc > fc * 2:
                status = "core"
            elif sc >= 1 and sc >= fc:
                status = "verified" if status != "core" else "core"
            elif fc >= 2 and fc >= sc:
                status = "demoted"
            self.conn.execute(
                """
                UPDATE skills SET title=?, tags=?, procedure=?, status=?, success_count=?, fail_count=?, updated_ts=?
                WHERE id=?
                """,
                (title, tags, procedure, status, sc, fc, now, existing["id"]),
            )
            sid = int(existing["id"])
        else:
            sc = 1 if succeeded is True else 0
            fc = 1 if succeeded is False else 0
            status = "verified" if sc >= 1 and fc == 0 else "candidate"
            cur = self.conn.execute(
                """
                INSERT INTO skills(slug, title, tags, procedure, status, success_count, fail_count, updated_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (slug, title, tags, procedure, status, sc, fc, now),
            )
            sid = int(cur.lastrowid)
        self._sync_fts(sid)
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM skills WHERE id=?", (sid,)).fetchone()
        return dict(row)

    def upsert_anti_pattern(self, slug: str, pattern: str, avoidance: str) -> dict[str, Any]:
        now = time.time()
        existing = self.conn.execute("SELECT * FROM anti_patterns WHERE slug=?", (slug,)).fetchone()
        if existing:
            self.conn.execute(
                "UPDATE anti_patterns SET pattern=?, avoidance=?, hits=hits+1, updated_ts=? WHERE id=?",
                (pattern, avoidance, now, existing["id"]),
            )
            aid = int(existing["id"])
        else:
            cur = self.conn.execute(
                "INSERT INTO anti_patterns(slug, pattern, avoidance, hits, updated_ts) VALUES (?, ?, ?, 1, ?)",
                (slug, pattern, avoidance, now),
            )
            aid = int(cur.lastrowid)
        self.conn.commit()
        return dict(self.conn.execute("SELECT * FROM anti_patterns WHERE id=?", (aid,)).fetchone())

    def search_skills(
        self,
        query: str,
        limit: int = 5,
        include_demoted: bool = False,
        task_id: str = "",
    ) -> list[dict[str, Any]]:
        status_clause = "" if include_demoted else "AND s.status != 'demoted'"
        expanded_q = f"{task_id} {query}".strip()
        if self._fts_ok:
            q_toks = [t for t in TOKEN_RE.findall(expanded_q) if len(t) >= 2]
            if q_toks:
                # Deduplicate preserving order so FTS query stays tight and relevant
                uniq_toks = list(dict.fromkeys(t.lower() for t in q_toks))[:16]
                fts_q = " OR ".join(f'"{t}"' for t in uniq_toks)
                try:
                    rows = self.conn.execute(
                        f"""
                        SELECT s.*, bm25(skills_fts) AS rank
                        FROM skills_fts
                        JOIN skills s ON s.id = skills_fts.rowid
                        WHERE skills_fts MATCH ? {status_clause}
                        ORDER BY (CASE s.status WHEN 'core' THEN 0 WHEN 'verified' THEN 1 ELSE 2 END), rank
                        LIMIT ?
                        """,
                        (fts_q, limit),
                    ).fetchall()
                    if rows:
                        return [dict(r) for r in rows]
                except sqlite3.OperationalError:
                    pass

        q_set = _tokenize(expanded_q)
        fam = task_id.split("_")[0].lower() if task_id else ""
        rows = self.conn.execute(
            f"SELECT * FROM skills s WHERE 1=1 {status_clause} ORDER BY success_count DESC, updated_ts DESC"
        ).fetchall()
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            d = dict(r)
            doc_set = _tokenize(f"{d['slug']} {d['title']} {d['tags']} {d['procedure']}")
            overlap = len(q_set & doc_set)
            fam_boost = 2.0 if (fam and str(d["slug"]).lower().startswith(f"task-{fam}")) else 0.0
            if overlap == 0 and fam_boost == 0.0 and q_set:
                continue
            status_boost = {"core": 2.0, "verified": 1.0, "candidate": 0.2, "demoted": -2.0}.get(d["status"], 0.0)
            scored.append((overlap + fam_boost + status_boost + 0.1 * d["success_count"], d))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [d for _, d in scored[:limit]]

    def list_skills(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM skills ORDER BY status, success_count DESC, id").fetchall()]

    def list_anti_patterns(self, limit: int = 8) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM anti_patterns ORDER BY hits DESC, updated_ts DESC LIMIT ?", (limit,)).fetchall()]

    def list_successful_episodes(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM episodes WHERE success=1 ORDER BY id").fetchall()]

    def stats(self) -> dict[str, Any]:
        ep_tot = self.conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        ep_ok = self.conn.execute("SELECT COUNT(*) FROM episodes WHERE success=1").fetchone()[0]
        sk_tot = self.conn.execute("SELECT COUNT(*) FROM skills").fetchone()[0]
        sk_ver = self.conn.execute("SELECT COUNT(*) FROM skills WHERE status IN ('verified','core')").fetchone()[0]
        ap_tot = self.conn.execute("SELECT COUNT(*) FROM anti_patterns").fetchone()[0]
        return {
            "episodes": int(ep_tot),
            "episodes_ok": int(ep_ok),
            "skills": int(sk_tot),
            "skills_verified": int(sk_ver),
            "anti_patterns": int(ap_tot),
            "fts5": self._fts_ok,
        }

    def close(self) -> None:
        self.conn.close()
