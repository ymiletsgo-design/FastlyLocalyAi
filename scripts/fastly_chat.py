"""Fastly Local Chat UI — zero-dependency streaming web interface with live tok/s HUD.

Run with --with-server to automatically launch rustingstrata.exe using the champion
RTX 4060 Ti 8 GB flags and serve the Russian chat UI on http://127.0.0.1:7860.
"""
from __future__ import annotations

import argparse
import http.client
import http.server
import json
import os
import signal
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parents[1]
EXE = WORKSPACE / "engine" / "target" / "release" / "rustingstrata.exe"
DLL = WORKSPACE / "engine" / "mflashkv-wincuda" / "build" / "win_cuda" / "mflashkv_wincuda.dll"
NVRTC = Path(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v13.4\bin\x64\nvrtc64_130_0.dll")
WEIGHTS = Path(
    os.environ.get("FASTLY_WEIGHTS", str(WORKSPACE / "models" / "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"))
)
CACHE_DIR = WORKSPACE / "scratch" / "cache_pc"
if not CACHE_DIR.exists():
    CACHE_DIR = WORKSPACE / "scratch" / "cache"
KV_FILE = WORKSPACE / "scratch" / "chat_kv.bin"
LOG_FILE = WORKSPACE / "scratch" / "chat_server.log"
LOOKUP_STATIC = WORKSPACE / "state" / "pc_command_lookup.txt"
LOOKUP_DYNAMIC = WORKSPACE / "state" / "pc_command_dynamic.cache"
MMPROJ_BF16 = WORKSPACE / "models" / "mmproj-BF16.gguf"

HTML_PAGE = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Fastly — Локальный чат</title>
<style>
  :root {
    --bg: #070b12;
    --panel: rgba(16, 23, 36, 0.86);
    --panel-solid: #101724;
    --border: rgba(130, 165, 220, 0.16);
    --text: #e9f1ff;
    --muted: #8ea3c2;
    --accent: #00e5a0;
    --accent-2: #39a0ff;
    --warn: #ffb84d;
    --err: #ff5c7a;
    --user-bg: linear-gradient(135deg, #163a5c, #102a46);
    --bot-bg: rgba(20, 29, 46, 0.92);
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    --sans: "Segoe UI", system-ui, -apple-system, sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; height: 100vh; display: flex; flex-direction: column;
    font-family: var(--sans); color: var(--text);
    background:
      radial-gradient(900px 500px at 15% -10%, rgba(0,229,160,0.12), transparent 60%),
      radial-gradient(800px 450px at 90% 0%, rgba(57,160,255,0.12), transparent 60%),
      var(--bg);
  }
  header {
    display: flex; align-items: center; justify-content: space-between; gap: 14px;
    padding: 12px 20px; background: var(--panel); backdrop-filter: blur(14px);
    border-bottom: 1px solid var(--border); flex-wrap: wrap;
  }
  .brand { display: flex; align-items: center; gap: 10px; }
  .dot {
    width: 11px; height: 11px; border-radius: 50%; background: var(--muted);
    box-shadow: 0 0 12px rgba(142,163,194,0.4); transition: 0.25s;
  }
  .dot.ok { background: var(--accent); box-shadow: 0 0 14px rgba(0,229,160,0.85); }
  .dot.busy { background: var(--accent-2); box-shadow: 0 0 14px rgba(57,160,255,0.9); animation: pulse 1s infinite; }
  .dot.err { background: var(--err); box-shadow: 0 0 12px rgba(255,92,122,0.8); }
  @keyframes pulse { 50% { transform: scale(1.28); opacity: 0.7; } }
  .brand h1 { margin: 0; font-size: 17px; letter-spacing: 0.2px; }
  .brand small { color: var(--muted); font-size: 12px; display: block; }
  .hud { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .stat {
    background: rgba(8, 13, 22, 0.78); border: 1px solid var(--border);
    border-radius: 10px; padding: 6px 12px; min-width: 88px; text-align: center;
  }
  .stat .lbl { font-size: 10px; text-transform: uppercase; letter-spacing: 0.6px; color: var(--muted); }
  .stat .val { font-family: var(--mono); font-size: 16px; font-weight: 700; color: var(--text); }
  .stat.hero { border-color: rgba(0,229,160,0.42); background: rgba(0,229,160,0.08); min-width: 112px; }
  .stat.hero .val { font-size: 21px; color: var(--accent); }
  .toolbar { display: flex; gap: 8px; }
  button.btn {
    border: 1px solid var(--border); background: rgba(24, 35, 56, 0.9); color: var(--text);
    padding: 7px 12px; border-radius: 9px; font-size: 13px; cursor: pointer; transition: 0.15s;
  }
  button.btn:hover { border-color: rgba(0,229,160,0.5); background: rgba(30,45,70,0.95); }
  button.btn.primary {
    background: linear-gradient(135deg, #00c98d, #00a8c5); color: #041016;
    border: none; font-weight: 700;
  }
  button.btn.primary:hover { filter: brightness(1.08); }
  button.btn.danger { border-color: rgba(255,92,122,0.5); color: #ff9db0; }
  #settings {
    display: none; background: var(--panel-solid); border-bottom: 1px solid var(--border);
    padding: 12px 20px; gap: 16px; flex-wrap: wrap; align-items: flex-end; font-size: 12px; color: var(--muted);
  }
  #settings.open { display: flex; }
  #settings label { display: flex; flex-direction: column; gap: 4px; }
  #settings input, #settings select, #settings textarea {
    background: #090e18; border: 1px solid var(--border); color: var(--text);
    border-radius: 7px; padding: 6px 8px; font-family: var(--mono); font-size: 12px;
  }
  #chat {
    flex: 1; overflow-y: auto; padding: 20px; display: flex; flex-direction: column; gap: 14px;
    max-width: 980px; width: 100%; margin: 0 auto;
  }
  .empty {
    margin: auto; text-align: center; max-width: 560px; padding: 28px;
    background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
  }
  .empty h2 { margin: 0 0 8px; font-size: 20px; }
  .empty p { margin: 0 0 16px; color: var(--muted); font-size: 14px; line-height: 1.5; }
  .chips { display: flex; gap: 8px; justify-content: center; flex-wrap: wrap; }
  .chip {
    background: rgba(57,160,255,0.1); border: 1px solid rgba(57,160,255,0.3); color: #cce6ff;
    padding: 7px 12px; border-radius: 999px; font-size: 12px; cursor: pointer;
  }
  .chip:hover { background: rgba(0,229,160,0.15); border-color: var(--accent); color: var(--text); }
  .msg {
    max-width: 86%; padding: 12px 16px; border-radius: 14px; border: 1px solid var(--border);
    line-height: 1.55; font-size: 14.5px; word-wrap: break-word; position: relative;
  }
  .msg.user { align-self: flex-end; background: var(--user-bg); border-color: rgba(57,160,255,0.35); }
  .msg.assistant { align-self: flex-start; background: var(--bot-bg); }
  .msg .body { white-space: pre-wrap; }
  .msg pre {
    background: #060a11; border: 1px solid rgba(130,165,220,0.2); border-radius: 10px;
    padding: 10px 12px; overflow-x: auto; font-family: var(--mono); font-size: 13px; margin: 8px 0;
    white-space: pre;
  }
  .msg code { font-family: var(--mono); background: rgba(255,255,255,0.08); padding: 1px 5px; border-radius: 4px; font-size: 13px; }
  .msg pre code { background: none; padding: 0; }
  .meta {
    margin-top: 8px; padding-top: 6px; border-top: 1px solid rgba(130,165,220,0.12);
    font-family: var(--mono); font-size: 11px; color: var(--muted); display: flex; gap: 12px; align-items: center; flex-wrap: wrap;
  }
  .meta .hi { color: var(--accent); font-weight: 700; }
  .copy-btn {
    margin-left: auto; background: transparent; border: 1px solid var(--border);
    color: var(--muted); border-radius: 6px; padding: 2px 7px; font-size: 11px; cursor: pointer;
  }
  .copy-btn:hover { color: var(--text); border-color: var(--accent); }
  footer {
    padding: 12px 20px 16px; background: var(--panel); border-top: 1px solid var(--border);
  }
  .composer {
    max-width: 980px; margin: 0 auto; display: flex; gap: 10px; align-items: flex-end;
  }
  textarea#input {
    flex: 1; resize: none; min-height: 46px; max-height: 180px; padding: 12px 14px;
    background: #0a101b; border: 1px solid var(--border); color: var(--text);
    border-radius: 12px; font-family: var(--sans); font-size: 14.5px; line-height: 1.45;
  }
  textarea#input:focus { outline: none; border-color: var(--accent); }
  .seg {
    display: inline-flex; background: rgba(8, 13, 22, 0.9); border: 1px solid var(--border);
    border-radius: 10px; padding: 3px; gap: 2px;
  }
  .seg button {
    border: none; background: transparent; color: var(--muted); font-size: 12.5px;
    padding: 5px 11px; border-radius: 7px; cursor: pointer; transition: transform 90ms ease, background 150ms ease, color 150ms ease;
  }
  .seg button:hover { color: var(--text); }
  .seg button.active { background: rgba(0,229,160,0.16); color: var(--accent); font-weight: 600; }
  .seg button:active { transform: scale(0.96); }
  .hint { max-width: 980px; margin: 7px auto 0; font-size: 11.5px; color: var(--muted); display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <div id="statusDot" class="dot"></div>
    <div>
      <h1>Fastly Локальный чат</h1>
      <small id="statusText">Подключение к движку...</small>
    </div>
  </div>
  <div class="hud">
    <div class="stat hero"><div class="lbl">Скорость</div><div class="val" id="hudTps">0.0 tok/s</div></div>
    <div class="stat"><div class="lbl">Пик</div><div class="val" id="hudPeak">0.0</div></div>
    <div class="stat"><div class="lbl">Первый токен</div><div class="val" id="hudTtft">—</div></div>
    <div class="stat"><div class="lbl">Кэш</div><div class="val" id="hudCache">0</div></div>
    <div class="stat"><div class="lbl">Черновики / Эксп.</div><div class="val" id="hudEng" style="font-size:13px">—</div></div>
  </div>
  <div class="toolbar">
    <a class="btn" href="http://127.0.0.1:18241" target="_blank" style="text-decoration:none;display:inline-flex;align-items:center">Родной UI</a>
    <button class="btn" id="btnBench" title="Прогнать короткий разогрев из 3 ходов">Тест скорости</button>
    <button class="btn" id="btnSettings">Параметры</button>
    <button class="btn" id="btnClear">Очистить</button>
  </div>
</header>

<div id="settings">
  <label>Лимит токенов (0 = без лимита)
    <input id="optMaxTok" type="number" value="0" min="0" step="512" style="width:130px" placeholder="0 = без лимита"/>
  </label>
  <label>Температура
    <input id="optTemp" type="number" value="0" min="0" max="1.5" step="0.05" style="width:80px"/>
  </label>
  <label>Проходов петли
    <select id="optLoop" style="width:76px"><option value="1" selected>1</option><option value="2">2</option><option value="3">3</option></select>
  </label>
  <label style="flex:1;min-width:240px">Системная подсказка
    <input id="optSys" type="text" value="Ты быстрый и точный локальный ИИ-помощник на русском языке. Отвечай ясно, по делу и без воды."/>
  </label>
</div>

<div id="chat"></div>

<footer>
  <div class="composer">
    <textarea id="input" rows="1" placeholder="Напиши сообщение... (Enter — отправить, Shift+Enter — новая строка)"></textarea>
    <button class="btn danger" id="btnStop" style="display:none;height:46px">Стоп</button>
    <button class="btn primary" id="btnSend" style="height:46px;padding:0 18px">Отправить</button>
  </div>
  <div class="hint">
    <div class="seg" id="modeSeg" role="radiogroup" aria-label="Режим рассуждений">
      <button type="button" data-mode="fast" class="active">Быстро</button>
      <button type="button" data-mode="normal">Обычно</button>
      <button type="button" data-mode="deep">Глубоко</button>
    </div>
    <span id="modelName">Qwen4-35B-A3B · 1M контекст · без лимита вывода</span>
    <span>Локально на твоём ПК</span>
  </div>
</footer>

<script>
const $ = id => document.getElementById(id);
let history = [];
try { history = JSON.parse(localStorage.getItem('fastly_chat_v1') || '[]'); } catch { history = []; }
let peakTps = 0;
let aborter = null;
let modelId = 'Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-IQ4_XS';

function save() {
  try { localStorage.setItem('fastly_chat_v1', JSON.stringify(history.slice(-40))); } catch {}
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function renderMd(raw) {
  const parts = String(raw).split(/```/);
  return parts.map((p, i) => {
    if (i % 2 === 1) {
      const nl = p.indexOf('\n');
      const code = nl >= 0 ? p.slice(nl + 1) : p;
      return `<pre><code>${esc(code)}</code></pre>`;
    }
    return esc(p).replace(/`([^`\n]+)`/g, '<code>$1</code>').replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  }).join('');
}

function renderAll() {
  const chat = $('chat');
  chat.innerHTML = '';
  if (!history.length) {
    chat.innerHTML = `
      <div class="empty">
        <h2>Fastly готов к диалогу</h2>
        <p>Прямой поток от локального движка с живым счётчиком скорости. Максимальная скорость обычно достигается со 2–3 сообщения, когда прогреты эксперты на видеокарте и кэш префикса.</p>
        <div class="chips">
          <button class="chip" data-q="Объясни в 4 коротких пунктах, как работает спекулятивное декодирование MTP.">Как работает MTP</button>
          <button class="chip" data-q="Напиши быстрый скрипт на Python, который ищет дубликаты файлов по SHA-256 и сортирует уникальные по папкам.">Скрипт SHA-256</button>
          <button class="chip" data-q="Придумай 5 дерзких идей фич для локального ИИ-агента на Windows 11.">Идеи для агента</button>
        </div>
      </div>`;
    chat.querySelectorAll('.chip').forEach(b => b.onclick = () => { $('input').value = b.dataset.q; sendMsg(); });
    return;
  }
  for (const m of history) addMsgEl(m.role, m.content, m.meta || null);
  chat.scrollTop = chat.scrollHeight;
}

function addMsgEl(role, content, metaObj) {
  const wrap = document.createElement('div');
  wrap.className = 'msg ' + role;
  const body = document.createElement('div');
  body.className = 'body';
  body.innerHTML = renderMd(content);
  wrap.appendChild(body);
  if (role === 'assistant') {
    const meta = document.createElement('div');
    meta.className = 'meta';
    meta.innerHTML = metaObj ? formatMeta(metaObj) : '';
    const cb = document.createElement('button');
    cb.className = 'copy-btn';
    cb.textContent = 'Копировать';
    cb.onclick = () => { navigator.clipboard.writeText(body.innerText); cb.textContent = 'Скопировано'; setTimeout(() => cb.textContent = 'Копировать', 1200); };
    meta.appendChild(cb);
    wrap.appendChild(meta);
  }
  $('chat').appendChild(wrap);
  return { wrap, body, meta: wrap.querySelector('.meta') };
}

function formatMeta(m) {
  const items = [];
  if (m.tps != null) items.push(`<span class="hi">${m.tps.toFixed(1)} tok/s</span>`);
  if (m.tokens != null) items.push(`<span>${m.tokens} ток.</span>`);
  if (m.ttft_ms != null) items.push(`<span>TTFT ${m.ttft_ms.toFixed(0)} мс</span>`);
  if (m.cached != null) items.push(`<span>кэш ${m.cached}</span>`);
  if (m.wall_s != null) items.push(`<span>${m.wall_s.toFixed(2)} с</span>`);
  return items.join('');
}

async function pollStatus() {
  try {
    const r = await fetch('/api/status');
    const j = await r.json();
    if (j.ok) {
      modelId = j.model_id || modelId;
      $('modelName').textContent = `${modelId} · 1M контекст · без лимита вывода`;
      if (!aborter) {
        $('statusDot').className = 'dot ok';
        $('statusText').textContent = 'Движок готов (127.0.0.1:18241)';
      }
      if (j.engine_stats && j.engine_stats.decode_tps > 0) {
        const es = j.engine_stats;
        $('hudEng').textContent = `${es.mtp_pct.toFixed(0)}% / ${es.expert_hit_pct.toFixed(0)}%`;
      }
    } else {
      $('statusDot').className = 'dot err';
      $('statusText').textContent = 'Движок офлайн: ' + (j.error || '');
    }
  } catch {
    $('statusDot').className = 'dot err';
    $('statusText').textContent = 'Нет связи с прокси';
  }
}

let thinkMode = localStorage.getItem('fastly_mode_v1') || 'fast';
const MODE_MAP = {
  fast: { effort: 'off', think: false, temp: 0.0 },
  normal: { effort: 'low', think: true, temp: 0.2 },
  deep: { effort: 'xhigh', think: true, temp: 0.4 },
};
function syncModeSeg() {
  document.querySelectorAll('#modeSeg button').forEach(b => b.classList.toggle('active', b.dataset.mode === thinkMode));
}
document.querySelectorAll('#modeSeg button').forEach(b => b.onclick = () => {
  thinkMode = b.dataset.mode;
  localStorage.setItem('fastly_mode_v1', thinkMode);
  $('optTemp').value = String(MODE_MAP[thinkMode].temp);
  syncModeSeg();
});
syncModeSeg();
$('input').addEventListener('input', () => {
  $('input').style.height = 'auto';
  $('input').style.height = Math.min(180, $('input').scrollHeight) + 'px';
});

async function sendMsg(overrideText) {
  const text = (overrideText != null ? overrideText : $('input').value).trim();
  if (!text || aborter) return;
  if (overrideText == null) $('input').value = '';
  const empty = $('chat').querySelector('.empty');
  if (empty) empty.remove();

  history.push({ role: 'user', content: text });
  addMsgEl('user', text);
  const bot = addMsgEl('assistant', '', null);
  $('chat').scrollTop = $('chat').scrollHeight;

  const sys = $('optSys').value.trim();
  const messages = [];
  if (sys) messages.push({ role: 'system', content: sys });
  for (const m of history) messages.push({ role: m.role, content: m.content });

  const mc = MODE_MAP[thinkMode] || MODE_MAP.fast;
  const maxTokVal = parseInt($('optMaxTok').value || '0', 10);
  const payload = {
    model: modelId,
    messages,
    stream: true,
    stream_options: { include_usage: true },
    temperature: parseFloat($('optTemp').value || String(mc.temp)),
    loop_passes: parseInt($('optLoop').value || '1', 10),
    reasoning_effort: mc.effort,
    chat_template_kwargs: { enable_thinking: mc.think },
  };
  if (maxTokVal > 0) payload.max_tokens = maxTokVal;

  aborter = new AbortController();
  $('btnSend').style.display = 'none';
  $('btnStop').style.display = 'inline-block';
  $('statusDot').className = 'dot busy';
  $('statusText').textContent = 'Генерация...';

  const t0 = performance.now();
  let tFirst = null;
  let full = '';
  let estToks = 0;
  let usage = null;
  let lastTps = 0;

  try {
    const resp = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: aborter.signal,
    });
    if (!resp.ok) throw new Error('HTTP ' + resp.status + ' ' + await resp.text());
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split('\n');
      buf = lines.pop() || '';
      for (const ln of lines) {
        const s = ln.trim();
        if (!s.startsWith('data:')) continue;
        const raw = s.slice(5).trim();
        if (!raw || raw === '[DONE]') continue;
        let obj;
        try { obj = JSON.parse(raw); } catch { continue; }
        if (obj.usage) usage = obj.usage;
        const delta = obj.choices && obj.choices[0] && obj.choices[0].delta && obj.choices[0].delta.content;
        if (delta) {
          if (tFirst === null) {
            tFirst = performance.now();
            $('hudTtft').textContent = `${(tFirst - t0).toFixed(0)} мс`;
          }
          full += delta;
          estToks += 1;
          const dt = Math.max(0.05, (performance.now() - tFirst) / 1000);
          lastTps = estToks / dt;
          $('hudTps').textContent = `${lastTps.toFixed(1)} tok/s`;
          if (lastTps > peakTps && estToks >= 12) { peakTps = lastTps; $('hudPeak').textContent = peakTps.toFixed(1); }
          bot.body.innerHTML = renderMd(full);
          $('chat').scrollTop = $('chat').scrollHeight;
        }
      }
    }
  } catch (err) {
    if (err.name !== 'AbortError') {
      full += `\n[Ошибка: ${err.message}]`;
      bot.body.innerHTML = renderMd(full);
    }
  } finally {
    const tEnd = performance.now();
    const wallS = (tEnd - t0) / 1000;
    const decS = tFirst ? Math.max(0.01, (tEnd - tFirst) / 1000) : wallS;
    const realToks = (usage && usage.completion_tokens) ? usage.completion_tokens : estToks;
    const realTps = (realToks > 1) ? (realToks / decS) : 0;
    const cached = usage && usage.prompt_tokens_details ? (usage.prompt_tokens_details.cached_tokens || 0) : 0;
    const metaObj = {
      tps: realTps,
      tokens: realToks,
      ttft_ms: tFirst ? (tFirst - t0) : null,
      cached,
      wall_s: wallS,
    };
    if (realTps > 0) {
      $('hudTps').textContent = `${realTps.toFixed(1)} tok/s`;
      if (realTps > peakTps) { peakTps = realTps; $('hudPeak').textContent = peakTps.toFixed(1); }
    }
    $('hudCache').textContent = String(cached);
    const cb = bot.meta.querySelector('.copy-btn');
    bot.meta.innerHTML = formatMeta(metaObj);
    if (cb) bot.meta.appendChild(cb);
    // Fetch exact server-side decode/MTP/expert-hit telemetry from rustingstrata log
    try {
      const sr = await fetch('/api/engine_stats');
      const es = await sr.json();
      if (es && es.decode_tps > 0) {
        metaObj.engine_tps = es.decode_tps;
        metaObj.mtp_pct = es.mtp_pct;
        metaObj.expert_hit_pct = es.expert_hit_pct;
        $('hudTps').textContent = `${es.decode_tps.toFixed(1)} tok/s`;
        if (es.decode_tps > peakTps) { peakTps = es.decode_tps; $('hudPeak').textContent = peakTps.toFixed(1); }
        $('hudEng').textContent = `${es.mtp_pct.toFixed(0)}% / ${es.expert_hit_pct.toFixed(0)}%`;
        const dk = es.draft_kind || 'черновики';
        bot.meta.innerHTML = formatMeta({ ...metaObj, tps: es.decode_tps }) +
          `<span>${esc(dk)} ${es.mtp_pct.toFixed(0)}%</span><span>эксп. ${es.expert_hit_pct.toFixed(0)}%</span>`;
        if (cb) bot.meta.appendChild(cb);
      }
    } catch {}
    history.push({ role: 'assistant', content: full, meta: metaObj });
    save();
    aborter = null;
    $('btnSend').style.display = 'inline-block';
    $('btnStop').style.display = 'none';
    pollStatus();
  }
}

$('btnSend').onclick = () => sendMsg();
$('btnStop').onclick = () => { if (aborter) aborter.abort(); };
$('btnSettings').onclick = () => $('settings').classList.toggle('open');
$('btnClear').onclick = () => { history = []; peakTps = 0; $('hudPeak').textContent = '0.0'; $('hudTps').textContent = '0.0 tok/s'; save(); renderAll(); };
$('btnBench').onclick = async () => {
  if (aborter) return;
  const prompts = [
    'Коротко объясни разницу между VRAM и DDR5 в 4 пунктах.',
    'Теперь добавь 1 короткий вывод про узкое место шины PCIe.',
    'Сформулируй это одной строкой с цифрами.'
  ];
  for (const p of prompts) { await sendMsg(p); }
};
$('input').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMsg(); }
});
renderAll();
pollStatus();
setInterval(pollStatus, 6000);
</script>
</body>
</html>
"""


def wait_engine_ready(engine_url: str, timeout_s: float = 180.0, proc: subprocess.Popen | None = None) -> None:
    deadline = time.monotonic() + timeout_s
    models_url = engine_url.rstrip("/") + "/models"
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"rustingstrata.exe завершился с кодом {proc.returncode}")
        try:
            with urllib.request.urlopen(models_url, timeout=4.0) as r:
                data = json.loads(r.read().decode("utf-8"))
                if r.status == 200 and data.get("data"):
                    print(f"[FASTLY] Движок готов: {engine_url}", flush=True)
                    return
        except Exception:
            pass
        time.sleep(0.5)
    raise TimeoutError("Движок не ответил за 180 с")


def _detect_vram_margin_mb() -> int:
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3,
        )
        used = int(r.stdout.strip().splitlines()[0].strip())
        # Keep safe headroom above live desktop GPU usage so WDDM never spills experts to RAM
        if used >= 850:
            return 640
        if used >= 600:
            return 512
        return 448
    except Exception:
        return 640


def start_engine(port: int, enable_vision: bool = True) -> tuple[subprocess.Popen, Any]:
    KV_FILE.parent.mkdir(parents=True, exist_ok=True)
    if KV_FILE.exists():
        try:
            KV_FILE.unlink()
        except OSError:
            pass
    use_vision = bool(enable_vision and MMPROJ_BF16.exists())
    margin = max(1150, _detect_vram_margin_mb()) if use_vision else _detect_vram_margin_mb()
    env = os.environ.copy()
    env.pop("STRATA_NO_GRAPH", None)
    env.pop("STRATA_MFLASHKV_BUFFERED", None)
    env["LOCALAPPDATA"] = str(CACHE_DIR)
    env["STRATA_NVRTC"] = str(NVRTC)
    env["STRATA_MFLASHKV_DLL"] = str(DLL)
    env["STRATA_MFLASHKV_PATH"] = str(KV_FILE)
    env["STRATA_MFLASHKV_SLOTS"] = "4096"
    env["STRATA_MFLASHKV_RAM_MB"] = "3072"
    env["STRATA_MTP_ADAPT"] = "0"
    env["STRATA_ADAPT_EVERY"] = "16"
    env["STRATA_ADAPT_SWAPS"] = "16"
    env["STRATA_SAVE_PROFILE_EVERY"] = "10"
    env["STRATA_NO_UPDATE_CHECK"] = "1"
    env["STRATA_NO_OUTPUT_LIMIT"] = "1"
    env["HF_HUB_OFFLINE"] = "1"

    cmd = [
        str(EXE), "serve",
        "--model", str(WEIGHTS),
        "--gpu", "--backend", "cuda",
        "--ctx", "1048576",
        "--kv", "q4",
        "--threads", "6",
        "--chunk", "512",
        "--mtp", "2",
        "--vram-margin", str(margin),
        "--cache-ram", "0",
        "--parallel", "1",
        "--temp", "0",
        "--top-p", "1",
        "--top-k", "0",
        "--min-p", "0",
        "--addr", f"127.0.0.1:{port}",
        "--mflashkv",
        "--prefill-cpu",
        "--spec-type", "ngram-mod,ngram-cache,suffix",
        "--spec-draft-n-max", "16",
        "--spec-ngram-size-n", "24",
        "--lookup-cache-dynamic", str(LOOKUP_DYNAMIC),
    ]
    if use_vision:
        cmd.extend(["--mmproj", str(MMPROJ_BF16)])
    if LOOKUP_STATIC.exists():
        cmd.extend(["--lookup-cache-static", str(LOOKUP_STATIC)])
    print(
        f"[FASTLY] Запускаю движок (slots=4096, vram-margin={margin}, vision={'BF16 CUDA' if use_vision else 'off'}, PC-профиль, MTP=2+ngram-mod(n=24)+cache+suffix, WebUI http://127.0.0.1:{port})...",
        flush=True,
    )
    log_f = LOG_FILE.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log_f, env=env)
    return proc, log_f


def _read_last_engine_stats() -> dict[str, Any]:
    if not LOG_FILE.exists():
        return {}
    try:
        lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
    except Exception:
        return {}
    import re
    for ln in reversed(lines):
        if "done:" in ln and "decode" in ln:
            m_dec = re.search(r"decode\s+([\d.]+)\s+tok/s", ln)
            m_pf = re.search(r"prefill\s+([\d.]+)\s+tok/s", ln)
            m_hit = re.search(r"expert hit rate\s+([\d.]+)%", ln)
            m_mtp = re.search(r"(?:(MTP)|speculative\s+(\S+))\s+drafts accepted\s+(\d+/\d+)\s*\(([\d.]+)%\)", ln)
            m_cch = re.search(r"\((\d+)\s+cached\)", ln)
            m_tok = re.search(r"->\s*(\d+)\s+tok", ln)
            draft_kind = "MTP" if (m_mtp and m_mtp.group(1)) else (f"гибрид ({m_mtp.group(2)})" if (m_mtp and m_mtp.group(2)) else "MTP")
            return {
                "decode_tps": float(m_dec.group(1)) if m_dec else 0.0,
                "prefill_tps": float(m_pf.group(1)) if m_pf else 0.0,
                "expert_hit_pct": float(m_hit.group(1)) if m_hit else 0.0,
                "draft_kind": draft_kind,
                "mtp_accepted": m_mtp.group(3) if m_mtp else "",
                "mtp_pct": float(m_mtp.group(4)) if m_mtp else 0.0,
                "cached_tokens": int(m_cch.group(1)) if m_cch else 0,
                "completion_tokens": int(m_tok.group(1)) if m_tok else 0,
                "raw": ln.strip(),
            }
    return {}


def make_handler(engine_url: str):
    base = engine_url.rstrip("/")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/" or self.path.startswith("/?"):
                body = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/api/status":
                try:
                    with urllib.request.urlopen(base + "/models", timeout=3.0) as r:
                        data = json.loads(r.read().decode("utf-8"))
                        mid = (data.get("data") or [{}])[0].get("id", "")
                        out = json.dumps({"ok": True, "model_id": mid, "engine_stats": _read_last_engine_stats()}).encode("utf-8")
                except Exception as exc:
                    out = json.dumps({"ok": False, "error": str(exc)[:120]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
                return
            if self.path == "/api/engine_stats":
                out = json.dumps(_read_last_engine_stats()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/api/chat":
                self.send_response(404)
                self.end_headers()
                return
            n = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(n)
            req = urllib.request.Request(
                base + "/chat/completions",
                data=raw,
                headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=300.0) as up:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    while True:
                        chunk = up.readline()
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except urllib.error.HTTPError as exc:
                body = exc.read()
                self.send_response(exc.code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                body = str(exc).encode("utf-8")
                self.send_response(502)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ui-port", type=int, default=7860)
    ap.add_argument("--engine-port", type=int, default=18241)
    ap.add_argument("--with-server", action="store_true")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-vision", action="store_true")
    args = ap.parse_args()

    engine_url = f"http://127.0.0.1:{args.engine_port}/v1"
    proc = None
    log_f = None
    try:
        if args.with_server:
            proc, log_f = start_engine(args.engine_port, enable_vision=(not args.no_vision))
            wait_engine_ready(engine_url, 180.0, proc)

        class _Srv(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

        srv = _Srv(("127.0.0.1", args.ui_port), make_handler(engine_url))
        ui_url = f"http://127.0.0.1:{args.ui_port}"
        print(f"[FASTLY] Чат-интерфейс запущен: {ui_url}", flush=True)
        if not args.no_browser:
            threading.Timer(0.6, lambda: webbrowser.open(ui_url)).start()
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.server_close()
    finally:
        if proc is not None:
            print("[FASTLY] Останавливаю движок...", flush=True)
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if log_f is not None:
            log_f.close()
        if KV_FILE.exists():
            try:
                KV_FILE.unlink()
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
