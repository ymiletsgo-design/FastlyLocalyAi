"""Streaming OpenAI-compatible client for the local Fastly 1M engine.

Features:
- Prefix-cache-first prompt assembly: keeps `system + MEMORY_DIGEST + retrieved skills`
  byte-stable at the head of every request so Fastly reuses its 1M KV / DeltaNet prefix cache.
- Adaptive `loop_passes` router: defaults to fast T=1 and escalates to T=3 on planning turns
  or after repeated tool errors.
- Strict tool-call parsing supporting both structured OpenAI `tool_calls` and
  `<tool_call>{...}</tool_call>` blocks.
"""
from __future__ import annotations

import base64
import http.client
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL)
XML_FUNC_RE = re.compile(r"<function=([A-Za-z0-9_.-]+)>\s*(.*?)\s*</function>", re.DOTALL)
XML_PARAM_RE = re.compile(r"<parameter=([A-Za-z0-9_.-]+)>(.*?)</parameter>", re.DOTALL)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LlmResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    prefill_ms: float = 0.0
    decode_ms: float = 0.0
    decode_tps: float = 0.0
    loop_passes: int = 1
    finish_reason: str = ""


def _coerce_xml_param(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if val[0] in "{[":
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            return val
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return val


def parse_tool_calls_from_text(text: str) -> tuple[str, list[ToolCall]]:
    """Extract `<tool_call>...</tool_call>` blocks supporting both JSON and Qwen native XML."""
    calls: list[ToolCall] = []
    for match in TOOL_CALL_RE.finditer(text):
        raw = match.group(1).strip()
        if not raw:
            continue
        if raw.startswith("{"):
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                obj = None
            if isinstance(obj, dict):
                name = obj.get("name")
                args = obj.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {"raw": args}
                if isinstance(name, str) and name and isinstance(args, dict):
                    calls.append(ToolCall(id=f"tc_{len(calls)}", name=name, arguments=args))
                    continue
        for fmatch in XML_FUNC_RE.finditer(raw):
            fname = fmatch.group(1).strip()
            fbody = fmatch.group(2)
            args_d: dict[str, Any] = {}
            for pmatch in XML_PARAM_RE.finditer(fbody):
                pkey = pmatch.group(1).strip()
                pval = _coerce_xml_param(pmatch.group(2))
                args_d[pkey] = pval
            if fname:
                calls.append(ToolCall(id=f"tc_{len(calls)}", name=fname, arguments=args_d))
    cleaned = TOOL_CALL_RE.sub("", text).strip()
    return cleaned, calls


def format_tool_calls_xml(calls: list[ToolCall]) -> str:
    """Format tool calls using Qwen4's native XML `<tool_call><function=...>` syntax."""
    blocks: list[str] = []
    for c in calls:
        lines = [f"<tool_call>", f"<function={c.name}>"]
        for k, v in (c.arguments or {}).items():
            v_str = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
            lines.append(f"<parameter={k}>\n{v_str}\n</parameter>")
        lines.append("</function>")
        lines.append("</tool_call>")
        blocks.append("\n".join(lines))
    return "\n".join(blocks)


def choose_loop_passes(
    base_passes: int = 1,
    consecutive_errors: int = 0,
    is_planning_step: bool = False,
    complex_hint: bool = False,
    max_passes: int = 3,
) -> int:
    """Adaptive Looped-Qwen4 depth router: T=1 for speed, T=3 for hard planning / recovery."""
    if max_passes < 3 or base_passes >= 3:
        return max(1, min(base_passes, max_passes))
    if consecutive_errors >= 2 or (is_planning_step and complex_hint):
        return min(3, max_passes)
    return 1


def build_stable_system_prompt(
    base_system: str,
    memory_digest: str = "",
    retrieved_skills: list[dict[str, Any]] | None = None,
    anti_patterns: list[dict[str, Any]] | None = None,
) -> str:
    """Assemble system prompt in deterministic prefix-cache-friendly order."""
    parts = [base_system.strip()]
    if memory_digest.strip():
        parts.append("## Persistent Memory Digest\n" + memory_digest.strip())
    if retrieved_skills:
        lines = ["## Relevant Verified Skills"]
        for sk in retrieved_skills:
            status = sk.get("status", "candidate")
            title = sk.get("title", "").strip()
            steps = sk.get("procedure", "").strip()
            lines.append(f"- [{status}] {title}: {steps}")
        parts.append("\n".join(lines))
    if anti_patterns:
        lines = ["## Known Pitfalls to Avoid"]
        for ap in anti_patterns:
            lines.append(f"- {ap.get('pattern', '').strip()} -> {ap.get('avoidance', '').strip()}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def build_image_user_message(text: str, png_bytes: bytes | None = None, supports_vision: bool = False) -> dict[str, Any]:
    """Build OpenAI chat message using `image_url` only when the backend empirically supports vision."""
    if png_bytes and supports_vision:
        b64 = base64.b64encode(png_bytes).decode("ascii")
        return {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }
    return {"role": "user", "content": text}


class FastlyClient:
    """Minimal loopback-safe streaming OpenAI-compatible client."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:18241/v1",
        model: str | None = None,
        timeout: float = 300.0,
        max_loop_passes: int = 1,
        supports_vision: bool = False,
    ) -> None:
        parsed = urlparse(base_url)
        self.scheme = parsed.scheme or "http"
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self.base_path = parsed.path.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.max_loop_passes = max_loop_passes
        self.supports_vision = supports_vision
        self._keep_conn: http.client.HTTPConnection | None = None

    def close(self) -> None:
        if self._keep_conn is not None:
            try:
                self._keep_conn.close()
            except Exception:
                pass
            self._keep_conn = None

    def _get_keep_conn(self) -> http.client.HTTPConnection:
        if self._keep_conn is None:
            self._keep_conn = self._conn()
        return self._keep_conn

    def probe_vision_support(self) -> bool:
        """Empirically check whether the local server accepts OpenAI `image_url` inputs."""
        tiny_png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        )
        msg = build_image_user_message("ok?", tiny_png, supports_vision=True)
        try:
            self.chat([msg], max_tokens=4, temperature=0.0)
            self.supports_vision = True
        except Exception:
            self.supports_vision = False
        return self.supports_vision

    def _conn(self) -> http.client.HTTPConnection:
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout)
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    def detect_model(self) -> str:
        if self.model:
            return self.model
        conn = self._conn()
        try:
            conn.request("GET", f"{self.base_path}/models", headers={"Connection": "close"})
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status != 200:
                raise RuntimeError(f"/models HTTP {resp.status}: {raw[:200]!r}")
            data = json.loads(raw)
            self.model = str(data["data"][0]["id"])
            return self.model
        finally:
            conn.close()

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 131072,
        temperature: float = 0.0,
        loop_passes: int = 1,
        seed: int = 42,
    ) -> LlmResponse:
        model_id = self.detect_model()
        eff_passes = max(1, min(loop_passes, self.max_loop_passes))
        payload: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "top_p": 1.0,
            "top_k": 0,
            "min_p": 0.0,
            "seed": seed,
            "stream": True,
            "stream_options": {"include_usage": True},
            "loop_passes": eff_passes,
            "reasoning_effort": "off",
            "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "off"},
        }
        if tools:
            payload["tools"] = tools

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        t0 = time.perf_counter()
        text_parts: list[str] = []
        tc_acc: dict[int, dict[str, str]] = {}
        usage: dict[str, Any] = {}
        timings: dict[str, Any] = {}
        finish_reason = ""
        for attempt in range(2):
            conn = self._get_keep_conn()
            try:
                conn.request(
                    "POST",
                    f"{self.base_path}/chat/completions",
                    body=body,
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "text/event-stream",
                        "Connection": "keep-alive",
                    },
                )
                resp = conn.getresponse()
                if resp.status != 200:
                    err_body = resp.read().decode("utf-8", errors="replace")
                    raise RuntimeError(f"/chat/completions HTTP {resp.status}: {err_body[:400]}")
                while True:
                    line = resp.readline()
                    if not line:
                        break
                    s = line.decode("utf-8", errors="replace").strip()
                    if not s.startswith("data:"):
                        continue
                    data_str = s[5:].strip()
                    if data_str == "[DONE]":
                        break
                    evt = json.loads(data_str)
                    if "usage" in evt and evt["usage"]:
                        usage = evt["usage"]
                    if "timings" in evt and evt["timings"]:
                        timings = evt["timings"]
                    choices = evt.get("choices") or []
                    if not choices:
                        continue
                    c0 = choices[0]
                    if c0.get("finish_reason"):
                        finish_reason = str(c0["finish_reason"])
                    delta = c0.get("delta") or {}
                    if delta.get("content"):
                        text_parts.append(str(delta["content"]))
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index", 0))
                        slot = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            slot["arguments"] += str(fn["arguments"])
                # Drain any trailing bytes cleanly so connection stays reusable
                resp.read()
                if resp.will_close:
                    self.close()
                break
            except (http.client.HTTPException, ConnectionError, BrokenPipeError, OSError):
                self.close()
                text_parts.clear()
                tc_acc.clear()
                if attempt == 1:
                    raise

        wall_ms = (time.perf_counter() - t0) * 1000.0
        raw_text = "".join(text_parts)
        parsed_calls: list[ToolCall] = []
        for idx in sorted(tc_acc):
            slot = tc_acc[idx]
            try:
                args = json.loads(slot["arguments"]) if slot["arguments"] else {}
            except json.JSONDecodeError:
                args = {"raw": slot["arguments"]}
            if slot["name"] and isinstance(args, dict):
                parsed_calls.append(ToolCall(id=slot["id"] or f"tc_{idx}", name=slot["name"], arguments=args))

        cleaned_text = raw_text
        if not parsed_calls:
            cleaned_text, parsed_calls = parse_tool_calls_from_text(raw_text)

        prompt_toks = int(usage.get("prompt_tokens", 0))
        details = usage.get("prompt_tokens_details") or {}
        cached_toks = int(details.get("cached_tokens", timings.get("cache_n", 0)))
        comp_toks = int(usage.get("completion_tokens", 0))
        prefill_ms = float(timings.get("prompt_ms", 0.0))
        decode_ms = float(timings.get("predicted_ms", wall_ms))
        decode_tps = float(timings.get("predicted_per_second", 0.0))
        if decode_tps <= 0.0 and comp_toks > 0 and decode_ms > 0:
            decode_tps = comp_toks / (decode_ms / 1000.0)

        return LlmResponse(
            text=cleaned_text,
            tool_calls=parsed_calls,
            prompt_tokens=prompt_toks,
            cached_tokens=cached_toks,
            completion_tokens=comp_toks,
            prefill_ms=prefill_ms,
            decode_ms=decode_ms,
            decode_tps=decode_tps,
            loop_passes=eff_passes,
            finish_reason=finish_reason,
        )
