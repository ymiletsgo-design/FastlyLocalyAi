"""Loopback-only CDP Accessibility & DOM bridge for isolated Chromium/Edge browser windows.

Transparently labelled `source="cdp_ax"` — never passed off as pixel vision or native OS UIA.
Strictly binds to `127.0.0.1` and only serves windows explicitly registered with a port.
"""
from __future__ import annotations

import asyncio
import json
import socket
import urllib.request
from typing import Any


def allocate_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run_cdp_batch(ws_url: str, commands: list[tuple[str, dict[str, Any]]], timeout_s: float = 5.0) -> list[dict[str, Any]]:
    import websockets

    async def _go() -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        async with websockets.connect(ws_url, open_timeout=timeout_s, close_timeout=2.0, max_size=4 * 1024 * 1024) as ws:
            for idx, (method, params) in enumerate(commands, 1):
                await ws.send(json.dumps({"id": idx, "method": method, "params": params}))
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=timeout_s)
                    msg = json.loads(raw)
                    if msg.get("id") == idx:
                        out.append(msg)
                        break
        return out

    return asyncio.run(_go())


_INSPECT_JS = r"""((maxItems) => {
  const isVis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const st = window.getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity || '1') > 0;
  };
  const labelOf = (el) => {
    const al = el.getAttribute('aria-label');
    if (al && al.trim()) return al.trim();
    if (el.id) {
      const lb = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lb && lb.innerText.trim()) return lb.innerText.trim();
    }
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
      return (el.placeholder || el.name || el.id || '').trim();
    }
    if (el.tagName === 'SELECT') {
      return (el.name || el.id || '').trim();
    }
    return (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 80);
  };
  const vw = Math.max(1, window.innerWidth), vh = Math.max(1, window.innerHeight);
  const els = [];
  const seen = new Set();
  const sel = 'button, a, input, select, textarea, [role="button"], [role="tab"], [role="checkbox"], [role="status"], h1, h2, h3, h4, pre';
  for (const el of document.querySelectorAll(sel)) {
    if (seen.has(el) || !isVis(el)) continue;
    seen.add(el);
    const r = el.getBoundingClientRect();
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    let ct = 'Text';
    const pats = [];
    let val = null;
    let tstate = null;
    if (tag === 'button' || tag === 'a' || el.getAttribute('role') === 'button' || type === 'button' || type === 'submit') {
      ct = 'Button'; pats.push('Invoke');
    } else if (tag === 'input' && (type === 'checkbox' || type === 'radio')) {
      ct = type === 'checkbox' ? 'CheckBox' : 'RadioButton';
      pats.push('Toggle');
      tstate = el.checked ? 'On' : 'Off';
    } else if (tag === 'input' || tag === 'textarea') {
      ct = 'Edit'; pats.push('Value');
      val = type === 'password' ? '[REDACTED]' : String(el.value || '').slice(0, 160);
    } else if (tag === 'select') {
      ct = 'ComboBox'; pats.push('Value', 'ExpandCollapse');
      const opts = Array.from(el.options).map(o => o.value || o.text).slice(0, 12);
      val = `${el.value} [opts:${opts.join(',')}]`;
    } else if (el.getAttribute('role') === 'tab') {
      ct = 'TabItem'; pats.push('SelectionItem');
    }
    const nm = labelOf(el).slice(0, 80);
    const aid = (el.id || el.getAttribute('name') || '').slice(0, 64);
    if (!nm && !aid && !pats.length) continue;
    els.push({
      name: nm,
      control_type: ct,
      automation_id: aid,
      rect: [Math.round(r.left), Math.round(r.top), Math.round(r.right), Math.round(r.bottom)],
      center: [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)],
      rel_pos: [Math.round(((r.left + r.width / 2) / vw) * 1000) / 1000, Math.round(((r.top + r.height / 2) / vh) * 1000) / 1000],
      enabled: !el.disabled,
      patterns: pats,
      value: val,
      toggle_state: tstate,
      selected: null
    });
    if (els.length >= maxItems) break;
  }
  const bodyTxt = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').trim().slice(0, 1800);
  return {
    ok: true,
    source: 'cdp_ax',
    window_title: document.title || '',
    url: location.href,
    window_bounds: [0, 0, Math.round(vw), Math.round(vh)],
    elements: els,
    page_text_preview: bodyTxt
  };
})(%d)"""

_ACT_JS = r"""((query, action, value) => {
  const q = String(query || '').trim().toLowerCase();
  const act = String(action || 'invoke').toLowerCase();
  const valStr = String(value == null ? '' : value);
  if ((q === 'reload' || q === 'reload page' || q === 'btnreload') && act === 'invoke') {
    const rb = document.getElementById('btnReload');
    if (rb) { rb.click(); return { ok: true, source: 'cdp_ax', action: act, control: { name: 'Reload Page', automation_id: 'btnReload', control_type: 'Button' } }; }
    location.reload();
    return { ok: true, source: 'cdp_ax', action: act, control: { name: 'location.reload', automation_id: '', control_type: 'Button' } };
  }
  const isVis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const st = window.getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden';
  };
  const labelOf = (el) => {
    const al = el.getAttribute('aria-label');
    if (al && al.trim()) return al.trim();
    if (el.id) {
      const lb = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lb && lb.innerText.trim()) return lb.innerText.trim();
    }
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') return (el.placeholder || el.name || '').trim();
    return (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  };
  let best = null, bestScore = -1;
  const cands = document.querySelectorAll('button, a, input, select, textarea, [role="button"], [role="tab"], [role="checkbox"], option, tr, div, span');
  for (const el of cands) {
    if (el.disabled) continue;
    const tag = el.tagName.toLowerCase();
    if (tag !== 'option' && !isVis(el)) continue;
    const id = (el.id || '').trim().toLowerCase();
    const nameAttr = (el.getAttribute('name') || '').trim().toLowerCase();
    const al = (el.getAttribute('aria-label') || '').trim().toLowerCase();
    const lbl = labelOf(el).toLowerCase();
    const ph = (el.getAttribute('placeholder') || '').trim().toLowerCase();
    let score = 0;
    if (id && id === q) score = 100;
    else if ((al && al === q) || (nameAttr && nameAttr === q) || (lbl && lbl === q)) score = 85;
    else if ((id && id.includes(q)) || (al && al.includes(q)) || (ph && ph.includes(q)) || (lbl && lbl.includes(q) && lbl.length < 120)) score = 40;
    else continue;
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (act === 'invoke') {
      if (tag === 'button' || tag === 'a' || el.getAttribute('role') === 'button' || el.getAttribute('role') === 'tab' || type === 'submit' || type === 'button') score += 60;
      else if (type === 'checkbox' || type === 'radio') score += 50;
      else if (tag === 'div' || tag === 'span' || tag === 'tr') score -= 30;
    } else if (act === 'set_value') {
      if (tag === 'input' || tag === 'textarea' || tag === 'select') score += 60;
      else score -= 30;
    } else if (act === 'toggle') {
      if (type === 'checkbox' || type === 'radio') score += 60;
      else score -= 30;
    } else if (act === 'select') {
      if (tag === 'option' || el.getAttribute('role') === 'tab' || tag === 'select' || type === 'radio' || tag === 'button') score += 55;
      else score -= 20;
    }
    if (score > bestScore) { bestScore = score; best = el; }
  }
  if (!best || bestScore < 10) {
    return { ok: false, source: 'cdp_ax', error: 'DOM control not found matching: ' + query };
  }
  const tag = best.tagName.toLowerCase();
  const type = (best.getAttribute('type') || '').toLowerCase();
  if (act === 'invoke') {
    best.scrollIntoView({ block: 'center', behavior: 'instant' });
    best.click();
  } else if (act === 'set_value') {
    if (tag === 'select') {
      const want = valStr.trim().toLowerCase();
      let matched = false;
      for (const opt of best.options) {
        if (opt.value.toLowerCase() === want || opt.text.trim().toLowerCase() === want || opt.text.trim().toLowerCase().includes(want)) {
          best.value = opt.value;
          matched = true;
          break;
        }
      }
      if (!matched) best.value = valStr;
      best.dispatchEvent(new Event('input', { bubbles: true }));
      best.dispatchEvent(new Event('change', { bubbles: true }));
    } else {
      best.focus();
      best.value = valStr;
      best.dispatchEvent(new Event('input', { bubbles: true }));
      best.dispatchEvent(new Event('change', { bubbles: true }));
    }
  } else if (act === 'toggle') {
    const want = valStr.trim().toLowerCase();
    if (want === 'on' || want === 'true' || want === '1') { if (!best.checked) best.click(); }
    else if (want === 'off' || want === 'false' || want === '0') { if (best.checked) best.click(); }
    else best.click();
  } else if (act === 'select') {
    if (tag === 'select' && valStr) {
      const want = valStr.trim().toLowerCase();
      for (const opt of best.options) {
        if (opt.value.toLowerCase() === want || opt.text.trim().toLowerCase() === want || opt.text.trim().toLowerCase().includes(want)) {
          best.value = opt.value;
          break;
        }
      }
      best.dispatchEvent(new Event('input', { bubbles: true }));
      best.dispatchEvent(new Event('change', { bubbles: true }));
    } else if (tag === 'option' && best.parentElement && best.parentElement.tagName.toLowerCase() === 'select') {
      best.parentElement.value = best.value;
      best.parentElement.dispatchEvent(new Event('change', { bubbles: true }));
    } else {
      best.click();
    }
  }
  const ct = (tag === 'button' || tag === 'a') ? 'Button' : (tag === 'select' ? 'ComboBox' : (tag === 'input' && type === 'checkbox' ? 'CheckBox' : 'Edit'));
  return {
    ok: true,
    source: 'cdp_ax',
    action: act,
    control: {
      name: labelOf(best).slice(0, 80),
      automation_id: best.id || best.getAttribute('name') || '',
      control_type: ct,
      value: type === 'password' ? '[REDACTED]' : (best.value !== undefined ? String(best.value).slice(0, 160) : null),
      toggle_state: (type === 'checkbox' || type === 'radio') ? (best.checked ? 'On' : 'Off') : null,
      selected: null
    }
  };
})(%s, %s, %s)"""


class CdpBrowserBridge:
    """Thread-safe loopback CDP Accessibility/DOM adapter scoped to registered isolated browser windows."""

    def __init__(self) -> None:
        self._ports: list[tuple[str, int]] = []

    def register(self, title_substr: str, port: int) -> None:
        key = (title_substr or "").strip().lower()
        if not key or int(port) <= 0:
            return
        self._ports = [(k, p) for k, p in self._ports if k != key]
        self._ports.append((key, int(port)))

    def match_port(self, window_title: str) -> int | None:
        tl = (window_title or "").lower()
        for key, port in self._ports:
            if key in tl:
                return port
        return None

    def _find_ws_url(self, port: int, window_title: str) -> str | None:
        url = f"http://127.0.0.1:{int(port)}/json"
        try:
            with urllib.request.urlopen(url, timeout=2.5) as resp:
                targets = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            return None
        pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
        if not pages:
            return None
        tl = (window_title or "").lower()
        exact = next((p for p in pages if tl and tl in str(p.get("title", "")).lower()), None)
        return str((exact or pages[0])["webSocketDebuggerUrl"])

    def inspect_page(self, window_title: str, max_items: int = 80) -> dict[str, Any]:
        port = self.match_port(window_title)
        if not port:
            return {"ok": False, "source": "cdp_ax", "error": "No CDP port registered for window"}
        ws_url = self._find_ws_url(port, window_title)
        if not ws_url:
            return {"ok": False, "source": "cdp_ax", "error": f"No CDP page target on 127.0.0.1:{port}"}
        cap = max(1, min(int(max_items), 120))
        expr = _INSPECT_JS % cap
        try:
            msgs = _run_cdp_batch(ws_url, [("Runtime.evaluate", {"expression": expr, "returnByValue": True})])
        except Exception as exc:
            return {"ok": False, "source": "cdp_ax", "error": str(exc)[:200]}
        val = ((msgs[0].get("result") or {}).get("result") or {}).get("value")
        if not isinstance(val, dict):
            return {"ok": False, "source": "cdp_ax", "error": "CDP inspect returned non-dict"}
        val["window_title"] = window_title or val.get("window_title", "")
        return val

    def act_on_page(self, window_title: str, query: str, action: str = "invoke", value: str = "") -> dict[str, Any]:
        port = self.match_port(window_title)
        if not port:
            return {"ok": False, "source": "cdp_ax", "error": "No CDP port registered for window"}
        ws_url = self._find_ws_url(port, window_title)
        if not ws_url:
            return {"ok": False, "source": "cdp_ax", "error": f"No CDP page target on 127.0.0.1:{port}"}
        expr = _ACT_JS % (json.dumps(query), json.dumps(action), json.dumps(value))
        try:
            msgs = _run_cdp_batch(ws_url, [("Runtime.evaluate", {"expression": expr, "returnByValue": True})])
        except Exception as exc:
            return {"ok": False, "source": "cdp_ax", "error": str(exc)[:200]}
        val = ((msgs[0].get("result") or {}).get("result") or {}).get("value")
        if not isinstance(val, dict):
            return {"ok": False, "source": "cdp_ax", "error": "CDP action returned non-dict"}
        val["window_title"] = window_title
        return val
