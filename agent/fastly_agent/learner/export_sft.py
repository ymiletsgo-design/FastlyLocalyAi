"""Export verified successful agent trajectories as SFT / LoRA JSONL."""
from __future__ import annotations

import json
from pathlib import Path

from ..memory.store import MemoryStore


def export_verified_sft(store: MemoryStore, out_path: Path) -> int:
    """Write ChatML/OpenAI-style JSONL rows from verified successful episodes."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    episodes = store.list_successful_episodes()
    count = 0
    with out.open("w", encoding="utf-8") as f:
        for ep in episodes:
            try:
                transcript = json.loads(ep["transcript_json"])
            except json.JSONDecodeError:
                continue
            if not isinstance(transcript, list) or len(transcript) < 2:
                continue
            row = {
                "task_id": ep["task_id"],
                "goal": ep["goal"],
                "steps": ep["steps"],
                "messages": transcript,
            }
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            count += 1
    return count
