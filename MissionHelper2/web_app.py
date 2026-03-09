#!/usr/bin/env python3
"""
Values Coach — Красивый веб-интерфейс.

Запуск:
    source venv/bin/activate
    python web_app.py

Откройте браузер: http://localhost:8008
"""

import datetime
import io
import json
import os
import random
import re
import sys
import uuid
from typing import Iterator, Optional

import anthropic
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from prompts import METHODOLOGY_PROMPTS, METHODOLOGY_NAMES
from values_db import VALUES_CATEGORIES, TOTAL_VALUES

app = FastAPI(title="Values Coach")

sessions: dict = {}

MODEL = "claude-opus-4-6"
MAX_TOKENS = 4096


# ─── HELPERS ──────────────────────────────────────────────────────────────────

def values_for_session_context() -> str:
    lines = [
        f"\n\n{'='*60}",
        f"БАЗА ЦЕННОСТЕЙ ({TOTAL_VALUES} ценностей)",
        "Используй эти ценности как подсказки и зеркало для пользователя.",
        "Когда он называет что-то важное — найди близкую ценность из базы",
        "и помоги уточнить через формулу: Действую / Не действую.",
        "="*60,
    ]
    for category, values in VALUES_CATEGORIES.items():
        lines.append(f"\n{category}")
        for name, desc, act, dont_act in values:
            lines.append(f"  • {name}: {desc}")
            lines.append(f"    ✓ {act}")
            lines.append(f"    ✗ {dont_act}")
    return "\n".join(lines)


def get_summary_prompt() -> str:
    return """Пожалуйста, подведи итог нашей сессии.

Составь структурированное резюме в формате:

## 🎯 Выявленные ценности
(перечисли 5-7 ключевых ценностей человека, которые прозвучали в разговоре,
используй глагольные существительные — как в базе ценностей)

## 🌟 Миссия
(сформулируй миссию одним ёмким предложением на основе всего сказанного)

## 🔭 Видение
(опиши образ желаемого будущего — 3-5 предложений)

## 🗺️ Стратегические направления
(3-5 ключевых направлений для движения вперёд)

## ✅ Первые шаги
(3-5 конкретных действий на ближайшие 30 дней)

## 🚦 Фильтр решений
(сформулируй 3-5 персональных правила вида "Я действую, когда... / Я не действую, когда..."
на основе выявленных ценностей — чтобы пользователь мог применять их в жизни)

Будь конкретным — используй слова и формулировки самого человека из нашего разговора."""


def generate_markdown(profile: dict, methodology: str) -> str:
    method_name = METHODOLOGY_NAMES.get(methodology, methodology)
    date_str = datetime.date.today().strftime("%d.%m.%Y")

    lines = [
        "# Профиль ценностей",
        "",
        f"**Методика:** {method_name}  ",
        f"**Дата:** {date_str}",
        "",
        "---",
        "",
    ]

    def section(icon, title, key, kind):
        data = profile.get(key)
        if not data:
            return
        lines.append(f"## {icon} {title}")
        lines.append("")
        if kind == "text":
            lines.append(str(data))
        elif kind == "list":
            for item in data:
                lines.append(f"- {item}")
        elif kind == "checklist":
            for item in data:
                lines.append(f"- [ ] {item}")
        lines.append("")

    section("🎯", "Ценности", "values", "list")
    section("🌟", "Миссия", "mission", "text")
    section("🔭", "Видение", "vision", "text")
    section("🗺️", "Стратегические направления", "strategy", "list")
    section("✅", "Первые шаги", "first_steps", "checklist")
    section("🚦", "Фильтр решений", "decision_filter", "list")

    return "\n".join(lines)


def generate_docx(profile: dict, methodology: str) -> bytes:
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()

    # Styles
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)

    # Title
    h = doc.add_heading("Профиль ценностей", level=0)
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER

    # Metadata
    method_name = METHODOLOGY_NAMES.get(methodology, methodology)
    date_str = datetime.date.today().strftime("%d.%m.%Y")
    p = doc.add_paragraph()
    p.add_run("Методика: ").bold = True
    p.add_run(method_name)
    p = doc.add_paragraph()
    p.add_run("Дата: ").bold = True
    p.add_run(date_str)
    doc.add_paragraph()

    sections_cfg = [
        ("🎯 Ценности",                  "values",         "list"),
        ("🌟 Миссия",                     "mission",        "text"),
        ("🔭 Видение",                    "vision",         "text"),
        ("🗺️ Стратегические направления", "strategy",       "list"),
        ("✅ Первые шаги",               "first_steps",    "checklist"),
        ("🚦 Фильтр решений",            "decision_filter", "list"),
    ]

    for title, key, kind in sections_cfg:
        data = profile.get(key)
        if not data:
            continue
        doc.add_heading(title, level=1)
        if kind == "text":
            doc.add_paragraph(str(data))
        elif kind == "list":
            for item in data:
                doc.add_paragraph(str(item), style="List Bullet")
        elif kind == "checklist":
            for item in data:
                p = doc.add_paragraph(style="List Bullet")
                p.add_run("☐  ").bold = True
                p.add_run(str(item))
        doc.add_paragraph()

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.read()


def stream_anthropic(system: str, messages: list) -> Iterator[str]:
    """Sync generator: стримит SSE-события из Anthropic API."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    client = anthropic.Anthropic(api_key=api_key)
    full_response = ""

    try:
        yield f"data: {json.dumps({'type': 'start'})}\n\n"

        with client.messages.stream(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=messages,
            thinking={"type": "adaptive"},
        ) as stream:
            in_thinking = False
            for event in stream:
                if event.type == "content_block_start":
                    in_thinking = (event.content_block.type == "thinking")
                elif event.type == "content_block_delta":
                    if event.delta.type == "text_delta" and not in_thinking:
                        text = event.delta.text
                        full_response += text
                        yield f"data: {json.dumps({'type': 'text', 'content': text})}\n\n"
                elif event.type == "content_block_stop":
                    in_thinking = False

        yield f"data: {json.dumps({'type': 'done', 'full': full_response})}\n\n"

    except anthropic.AuthenticationError:
        yield f"data: {json.dumps({'type': 'error', 'message': 'Ошибка аутентификации. Проверьте ANTHROPIC_API_KEY.'})}\n\n"
    except anthropic.RateLimitError:
        yield f"data: {json.dumps({'type': 'error', 'message': 'Превышен лимит запросов. Подождите немного.'})}\n\n"
    except anthropic.APIConnectionError:
        yield f"data: {json.dumps({'type': 'error', 'message': 'Ошибка соединения. Проверьте интернет.'})}\n\n"
    except Exception as e:
        yield f"data: {json.dumps({'type': 'error', 'message': str(e)})}\n\n"


# ─── PYDANTIC MODELS ───────────────────────────────────────────────────────────

class StartRequest(BaseModel):
    methodology: str
    session_id: Optional[str] = None


class ChatRequest(BaseModel):
    session_id: str
    message: str


class ExtractRequest(BaseModel):
    session_id: str


# ─── API ROUTES ───────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
def index():
    return HTML_CONTENT


@app.get("/api/values")
def get_values(search: str = ""):
    if search:
        q = search.lower()
        results = []
        for category, values in VALUES_CATEGORIES.items():
            for name, desc, act, dont_act in values:
                if q in f"{name} {desc} {act} {dont_act}".lower():
                    results.append({
                        "category": category,
                        "name": name,
                        "desc": desc,
                        "act": act,
                        "dont_act": dont_act,
                    })
        return {"results": results, "total": len(results)}

    data = {}
    for category, values in VALUES_CATEGORIES.items():
        data[category] = [
            {"name": n, "desc": d, "act": a, "dont_act": da}
            for n, d, a, da in values
        ]
    return {"categories": data, "total": TOTAL_VALUES}


@app.get("/api/values/random")
def get_random_values(n: int = 5):
    all_values = [
        {"category": cat, "name": v[0], "desc": v[1], "act": v[2], "dont_act": v[3]}
        for cat, vals in VALUES_CATEGORIES.items()
        for v in vals
    ]
    return {"values": random.sample(all_values, min(n, len(all_values)))}


@app.post("/api/start")
def start_session(req: StartRequest):
    if req.methodology not in METHODOLOGY_PROMPTS:
        return JSONResponse({"error": "Invalid methodology"}, status_code=400)

    session_id = req.session_id or str(uuid.uuid4())
    system_prompt = METHODOLOGY_PROMPTS[req.methodology] + values_for_session_context()

    sessions[session_id] = {
        "methodology": req.methodology,
        "messages": [{"role": "user", "content": "Начни сессию."}],
        "system_prompt": system_prompt,
        "profile": {},
    }

    def generate():
        full = ""
        for chunk in stream_anthropic(system_prompt, sessions[session_id]["messages"]):
            if chunk.startswith("data: "):
                try:
                    evt = json.loads(chunk[6:].strip())
                    if evt["type"] == "text":
                        full += evt["content"]
                    elif evt["type"] == "done":
                        sessions[session_id]["messages"].append(
                            {"role": "assistant", "content": full}
                        )
                except Exception:
                    pass
            yield chunk

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/chat")
def chat(req: ChatRequest):
    if req.session_id not in sessions:
        def err():
            yield f"data: {json.dumps({'type': 'error', 'message': 'Сессия не найдена. Обновите страницу.'})}\n\n"
        return StreamingResponse(err(), media_type="text/event-stream")

    session = sessions[req.session_id]
    msg = req.message.strip()

    if msg.lower() in ("/итог", "/summary", "/резюме"):
        msg = get_summary_prompt()

    session["messages"].append({"role": "user", "content": msg})

    def generate():
        full = ""
        error_occurred = False
        for chunk in stream_anthropic(session["system_prompt"], session["messages"]):
            if chunk.startswith("data: "):
                try:
                    evt = json.loads(chunk[6:].strip())
                    if evt["type"] == "text":
                        full += evt["content"]
                    elif evt["type"] == "done":
                        session["messages"].append(
                            {"role": "assistant", "content": full}
                        )
                    elif evt["type"] == "error":
                        error_occurred = True
                except Exception:
                    pass
            yield chunk
        if error_occurred and session["messages"] and session["messages"][-1]["role"] == "user":
            session["messages"].pop()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/extract")
def extract_profile(req: ExtractRequest):
    """Извлекает профиль ценностей из разговора через Claude."""
    session = sessions.get(req.session_id)
    if not session:
        return JSONResponse({"error": "Session not found"}, status_code=404)
    if len(session["messages"]) < 3:
        return JSONResponse({"error": "Not enough conversation yet"}, status_code=400)

    extract_prompt = """Проанализируй наш разговор и извлеки профиль ценностей.

Верни ТОЛЬКО валидный JSON без markdown-обёртки и без пояснений:
{
  "values": ["ценность1", "ценность2"],
  "mission": "одно предложение о миссии",
  "vision": "образ желаемого будущего",
  "strategy": ["направление1", "направление2"],
  "first_steps": ["конкретный шаг1", "конкретный шаг2"],
  "decision_filter": ["Я действую, когда...", "Я не действую, когда..."]
}

Правила:
- Используй только то, что реально прозвучало в разговоре
- Если информации по разделу недостаточно — используй пустой массив [] или пустую строку ""
- values: глагольные существительные (Создание, Служение, Рост…)
- mission и vision — строки, остальное — массивы строк
- Не придумывай — только извлекай из диалога"""

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    client = anthropic.Anthropic(api_key=api_key)

    try:
        resp = client.messages.create(
            model=MODEL,
            max_tokens=1024,
            system=session["system_prompt"],
            messages=session["messages"] + [{"role": "user", "content": extract_prompt}],
        )
        text = resp.content[0].text.strip()

        # Remove possible markdown code fences
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)

        data = json.loads(text)
        session["profile"] = data
        return data

    except json.JSONDecodeError:
        # Try to find JSON block in the response
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if m:
            try:
                data = json.loads(m.group())
                session["profile"] = data
                return data
            except Exception:
                pass
        return JSONResponse({"error": "Failed to parse JSON", "raw": text}, status_code=500)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@app.get("/api/export/markdown")
def export_markdown(session_id: str):
    session = sessions.get(session_id)
    if not session:
        return JSONResponse({"error": "Session not found"}, status_code=404)

    profile = session.get("profile", {})
    md = generate_markdown(profile, session.get("methodology", ""))

    return StreamingResponse(
        io.BytesIO(md.encode("utf-8")),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="values-profile.md"'},
    )


@app.get("/api/export/docx")
def export_docx(session_id: str):
    session = sessions.get(session_id)
    if not session:
        return JSONResponse({"error": "Session not found"}, status_code=404)

    try:
        data = generate_docx(session.get("profile", {}), session.get("methodology", ""))
    except ImportError:
        return JSONResponse(
            {"error": "python-docx не установлен. Выполните: pip install python-docx"},
            status_code=500,
        )

    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": 'attachment; filename="values-profile.docx"'},
    )


# ─── HTML ─────────────────────────────────────────────────────────────────────

HTML_CONTENT = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Коуч по ценностям</title>
<script src="https://cdn.jsdelivr.net/npm/marked@9/marked.min.js"></script>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }

:root {
  --bg: #0d1117;
  --surface: #161b22;
  --surface2: #21262d;
  --border: #30363d;
  --text: #e6edf3;
  --text-dim: #7d8590;
  --accent: #4493f8;
  --accent-dim: #1f4068;
  --green: #3fb950;
  --red: #f85149;
  --purple: #bc8cff;
  --gold: #d29922;
  --radius: 12px;
}

body {
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  background: var(--bg);
  color: var(--text);
  height: 100vh;
  overflow: hidden;
}

/* ═══════════════════════════════ LANDING ═══════════════════════════════ */

#landing {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  padding: 2rem;
  background:
    radial-gradient(ellipse 80% 50% at 50% -10%, rgba(68,147,248,0.12) 0%, transparent 70%),
    var(--bg);
}

.landing-header { text-align: center; margin-bottom: 3rem; }

.landing-icon {
  font-size: 3.5rem;
  margin-bottom: 1.25rem;
  filter: drop-shadow(0 0 24px rgba(68,147,248,0.4));
}

.landing-title {
  font-size: 2.4rem;
  font-weight: 800;
  letter-spacing: -0.5px;
  background: linear-gradient(135deg, #4493f8 0%, #bc8cff 100%);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
  margin-bottom: 0.75rem;
}

.landing-subtitle {
  color: var(--text-dim);
  font-size: 1.05rem;
  max-width: 520px;
  line-height: 1.6;
}

.cards-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 1.25rem;
  max-width: 980px;
  width: 100%;
}

.method-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 2rem 1.5rem 1.5rem;
  cursor: pointer;
  transition: transform 0.2s, box-shadow 0.2s, border-color 0.2s;
  position: relative;
  overflow: hidden;
}

.method-card::after {
  content: '';
  position: absolute;
  top: 0; left: 0; right: 0;
  height: 2px;
  background: linear-gradient(90deg, var(--accent), var(--purple));
  opacity: 0;
  transition: opacity 0.2s;
}

.method-card:hover {
  transform: translateY(-5px);
  box-shadow: 0 12px 40px rgba(68,147,248,0.15);
  border-color: rgba(68,147,248,0.4);
}

.method-card:hover::after { opacity: 1; }

.card-num {
  font-size: 0.68rem;
  font-weight: 700;
  letter-spacing: 2px;
  text-transform: uppercase;
  color: var(--accent);
  margin-bottom: 0.75rem;
}

.card-icon { font-size: 2.2rem; margin-bottom: 0.9rem; }
.card-title { font-size: 1.1rem; font-weight: 700; margin-bottom: 0.6rem; }

.card-desc {
  color: var(--text-dim);
  font-size: 0.85rem;
  line-height: 1.6;
  margin-bottom: 1.5rem;
}

.card-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.55rem 1.25rem;
  background: var(--accent-dim);
  border: 1px solid var(--accent);
  border-radius: 8px;
  color: var(--accent);
  font-size: 0.875rem;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.card-btn:hover { background: var(--accent); color: white; }

/* ═══════════════════════════════ CHAT APP ═══════════════════════════════ */

#chat-app {
  display: none;
  height: 100vh;
  grid-template-rows: 58px 1fr;
  grid-template-columns: 230px 1fr 290px;
  grid-template-areas:
    "header header header"
    "sidebar main profile";
}

#chat-app.active { display: grid; }
#chat-app.profile-hidden {
  grid-template-columns: 230px 1fr 0px;
}
#chat-app.profile-hidden .app-profile { display: none; }

/* Header */
.app-header {
  grid-area: header;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  padding: 0 1.25rem;
  gap: 0.875rem;
}

.app-logo {
  font-size: 1.1rem;
  font-weight: 700;
  background: linear-gradient(135deg, #4493f8, #bc8cff);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  background-clip: text;
  white-space: nowrap;
}

.method-badge {
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: 20px;
  padding: 0.2rem 0.7rem;
  font-size: 0.78rem;
  color: var(--text-dim);
  white-space: nowrap;
}

.header-spacer { flex: 1; }
.header-actions { display: flex; gap: 0.5rem; }

.hbtn {
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.38rem 0.875rem;
  color: var(--text-dim);
  font-size: 0.82rem;
  cursor: pointer;
  transition: color 0.15s, border-color 0.15s, background 0.15s;
  white-space: nowrap;
}

.hbtn:hover { color: var(--accent); border-color: var(--accent); }
.hbtn.active { color: var(--accent); border-color: var(--accent); background: var(--accent-dim); }

/* Sidebar */
.app-sidebar {
  grid-area: sidebar;
  background: var(--surface);
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  padding: 1rem;
  gap: 0.25rem;
  overflow-y: auto;
}

.sb-section-title {
  font-size: 0.65rem;
  font-weight: 700;
  letter-spacing: 1.5px;
  text-transform: uppercase;
  color: var(--text-dim);
  padding: 0.5rem 0.5rem 0.35rem;
  margin-top: 0.5rem;
}

.sb-btn {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  width: 100%;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 8px;
  padding: 0.55rem 0.75rem;
  color: var(--text-dim);
  font-size: 0.85rem;
  cursor: pointer;
  transition: background 0.12s, color 0.12s, border-color 0.12s;
  text-align: left;
}

.sb-btn:hover { background: var(--surface2); border-color: var(--border); color: var(--text); }
.sb-btn .sb-icon { font-size: 1rem; flex-shrink: 0; }

.sb-divider { height: 1px; background: var(--border); margin: 0.5rem 0; }

.sb-stat {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 0.3rem 0.5rem;
  font-size: 0.8rem;
}

.sb-stat-label { color: var(--text-dim); }
.sb-stat-value { color: var(--text); font-weight: 600; font-variant-numeric: tabular-nums; }

/* Main chat area */
.app-main {
  grid-area: main;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--bg);
}

.messages-area {
  flex: 1;
  overflow-y: auto;
  padding: 1.5rem 2rem;
  display: flex;
  flex-direction: column;
  gap: 1.25rem;
}

/* Messages */
.message {
  display: flex;
  gap: 0.875rem;
  max-width: 820px;
  animation: msg-in 0.2s ease;
}

@keyframes msg-in {
  from { opacity: 0; transform: translateY(6px); }
  to   { opacity: 1; transform: translateY(0); }
}

.message.user {
  flex-direction: row-reverse;
  align-self: flex-end;
  max-width: 68%;
}

.message.coach { align-self: flex-start; width: 100%; }

.msg-avatar {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 0.95rem;
  flex-shrink: 0;
  margin-top: 2px;
}

.coach .msg-avatar { background: linear-gradient(135deg, #4493f8, #bc8cff); }
.user .msg-avatar { background: var(--surface2); border: 1px solid var(--border); }

.msg-content { flex: 1; min-width: 0; }

.msg-label {
  font-size: 0.72rem;
  font-weight: 600;
  margin-bottom: 0.3rem;
  padding: 0 0.25rem;
}

.coach .msg-label { color: var(--accent); }
.user .msg-label { color: var(--text-dim); text-align: right; }

.msg-bubble {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 0.875rem 1.125rem;
  line-height: 1.75;
  font-size: 0.92rem;
}

.user .msg-bubble { background: var(--surface2); border-radius: 12px 2px 12px 12px; }
.coach .msg-bubble { border-radius: 2px 12px 12px 12px; }

.msg-bubble h1, .msg-bubble h2, .msg-bubble h3 {
  color: var(--accent);
  margin: 0.875rem 0 0.4rem;
  font-size: 0.975rem;
  font-weight: 700;
}

.msg-bubble h1:first-child,
.msg-bubble h2:first-child,
.msg-bubble h3:first-child { margin-top: 0; }

.msg-bubble p { margin-bottom: 0.6rem; }
.msg-bubble p:last-child { margin-bottom: 0; }
.msg-bubble ul, .msg-bubble ol { margin: 0.4rem 0 0.6rem; padding-left: 1.4rem; }
.msg-bubble li { margin-bottom: 0.25rem; }
.msg-bubble strong { color: var(--text); font-weight: 600; }
.msg-bubble em { color: var(--text-dim); }
.msg-bubble hr { border: none; border-top: 1px solid var(--border); margin: 0.75rem 0; }

/* Streaming cursor */
.streaming::after {
  content: '▋';
  color: var(--accent);
  animation: blink 0.8s infinite;
  margin-left: 1px;
}

@keyframes blink { 0%,49%{opacity:1}50%,100%{opacity:0} }

/* Typing dots */
.typing-dots { display: flex; gap: 5px; padding: 0.25rem 0; align-items: center; }

.typing-dot {
  width: 7px; height: 7px;
  border-radius: 50%;
  background: var(--accent);
  animation: tdot 1.2s ease-in-out infinite;
}

.typing-dot:nth-child(2) { animation-delay: 0.15s; }
.typing-dot:nth-child(3) { animation-delay: 0.3s; }

@keyframes tdot { 0%,80%,100%{transform:scale(0.7);opacity:0.5}40%{transform:scale(1.1);opacity:1} }

/* Input area */
.input-area {
  border-top: 1px solid var(--border);
  padding: 0.875rem 1.5rem;
  display: flex;
  gap: 0.75rem;
  align-items: flex-end;
  background: var(--surface);
}

#user-input {
  flex: 1;
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 0.7rem 1rem;
  color: var(--text);
  font-family: inherit;
  font-size: 0.92rem;
  resize: none;
  min-height: 44px;
  max-height: 180px;
  line-height: 1.5;
  transition: border-color 0.15s;
}

#user-input:focus { outline: none; border-color: var(--accent); }
#user-input::placeholder { color: var(--text-dim); }
#user-input:disabled { opacity: 0.5; cursor: not-allowed; }

.send-btn {
  width: 44px; height: 44px;
  background: var(--accent);
  border: none;
  border-radius: 10px;
  color: white;
  font-size: 1.1rem;
  cursor: pointer;
  transition: background 0.15s, transform 0.1s;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
}

.send-btn:hover:not(:disabled) { background: #2f81f7; transform: scale(1.05); }
.send-btn:disabled { background: var(--surface2); cursor: not-allowed; transform: none; }

/* ═══════════════════════════════ PROFILE PANEL ═══════════════════════════════ */

.app-profile {
  grid-area: profile;
  background: var(--surface);
  border-left: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.profile-header {
  padding: 0.875rem 1rem;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.profile-title {
  font-size: 0.82rem;
  font-weight: 700;
  color: var(--text);
  flex: 1;
}

.profile-title span { color: var(--gold); margin-right: 0.3rem; }

.extract-btn {
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: 7px;
  padding: 0.3rem 0.65rem;
  color: var(--text-dim);
  font-size: 0.78rem;
  cursor: pointer;
  transition: all 0.15s;
  white-space: nowrap;
  display: flex;
  align-items: center;
  gap: 0.3rem;
}

.extract-btn:hover { border-color: var(--accent); color: var(--accent); }
.extract-btn:disabled { opacity: 0.5; cursor: not-allowed; }

.extract-btn .spin {
  display: none;
  animation: spin 1s linear infinite;
}

.extract-btn.loading .spin { display: inline; }
.extract-btn.loading .extract-icon { display: none; }

@keyframes spin { to { transform: rotate(360deg); } }

.profile-body {
  flex: 1;
  overflow-y: auto;
  padding: 0.875rem 1rem;
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
}

/* Empty state */
.profile-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  height: 100%;
  padding: 1.5rem;
  text-align: center;
  gap: 0.75rem;
}

.profile-empty-icon { font-size: 2.5rem; opacity: 0.4; }

.profile-empty-text {
  color: var(--text-dim);
  font-size: 0.82rem;
  line-height: 1.6;
}

.profile-empty-hint {
  font-size: 0.78rem;
  color: var(--text-dim);
  opacity: 0.7;
  line-height: 1.5;
}

/* Profile sections */
.ps {
  border: 1px solid var(--border);
  border-radius: 9px;
  overflow: hidden;
  margin-bottom: 0.5rem;
}

.ps-header {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.5rem 0.75rem;
  background: var(--surface2);
  cursor: pointer;
  user-select: none;
  transition: background 0.1s;
}

.ps-header:hover { background: #2d333b; }

.ps-icon { font-size: 0.9rem; }

.ps-title {
  font-size: 0.78rem;
  font-weight: 700;
  color: var(--text);
  flex: 1;
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.ps-count {
  font-size: 0.7rem;
  color: var(--text-dim);
  background: var(--bg);
  padding: 1px 5px;
  border-radius: 8px;
}

.ps-chevron {
  font-size: 0.7rem;
  color: var(--text-dim);
  transition: transform 0.2s;
}

.ps.collapsed .ps-chevron { transform: rotate(-90deg); }
.ps.collapsed .ps-body { display: none; }

.ps-body { padding: 0.6rem 0.75rem; }

.ps-text {
  font-size: 0.82rem;
  color: var(--text);
  line-height: 1.6;
}

.ps-list {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
}

.ps-list li {
  font-size: 0.81rem;
  color: var(--text);
  line-height: 1.4;
  padding-left: 0.85rem;
  position: relative;
}

.ps-list li::before {
  content: '•';
  position: absolute;
  left: 0;
  color: var(--accent);
}

.ps-list.checklist li::before { content: '☐'; color: var(--green); }

/* Profile footer: export buttons */
.profile-footer {
  border-top: 1px solid var(--border);
  padding: 0.75rem 1rem;
  display: flex;
  gap: 0.5rem;
}

.export-btn {
  flex: 1;
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.45rem 0.5rem;
  color: var(--text-dim);
  font-size: 0.8rem;
  cursor: pointer;
  transition: all 0.15s;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 0.35rem;
  font-family: inherit;
}

.export-btn:hover { border-color: var(--accent); color: var(--accent); background: var(--accent-dim); }
.export-btn:disabled { opacity: 0.4; cursor: not-allowed; }

/* ═══════════════════════════════ VALUES MODAL ═══════════════════════════════ */

.overlay {
  position: fixed;
  inset: 0;
  background: rgba(0,0,0,0.72);
  backdrop-filter: blur(4px);
  z-index: 200;
  display: none;
  align-items: center;
  justify-content: center;
  padding: 1rem;
}

.overlay.active { display: flex; }

.modal {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  width: 100%;
  max-width: 860px;
  max-height: 88vh;
  display: flex;
  flex-direction: column;
  box-shadow: 0 24px 80px rgba(0,0,0,0.6);
}

.modal-header {
  padding: 1.125rem 1.5rem;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  gap: 0.75rem;
}

.modal-title { font-size: 1rem; font-weight: 700; flex: 1; }
.modal-badge { font-size: 0.8rem; color: var(--text-dim); }

.modal-close {
  background: transparent;
  border: none;
  color: var(--text-dim);
  font-size: 1.1rem;
  cursor: pointer;
  width: 28px; height: 28px;
  border-radius: 6px;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background 0.1s, color 0.1s;
}

.modal-close:hover { background: var(--surface2); color: var(--text); }

.modal-search {
  padding: 0.75rem 1.5rem;
  border-bottom: 1px solid var(--border);
}

.modal-search input {
  width: 100%;
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.55rem 1rem;
  color: var(--text);
  font-family: inherit;
  font-size: 0.9rem;
  transition: border-color 0.15s;
}

.modal-search input:focus { outline: none; border-color: var(--accent); }

.modal-body { display: flex; flex: 1; overflow: hidden; }

.cats-panel {
  width: 210px;
  flex-shrink: 0;
  border-right: 1px solid var(--border);
  overflow-y: auto;
  padding: 0.5rem;
}

.cat-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 0.45rem 0.7rem;
  border-radius: 7px;
  cursor: pointer;
  font-size: 0.82rem;
  transition: background 0.1s;
  margin-bottom: 1px;
  gap: 0.4rem;
}

.cat-item:hover { background: var(--surface2); }
.cat-item.active { background: var(--accent-dim); color: var(--accent); }
.cat-name { flex: 1; line-height: 1.3; }

.cat-count {
  font-size: 0.72rem;
  color: var(--text-dim);
  background: var(--bg);
  padding: 1px 5px;
  border-radius: 8px;
  flex-shrink: 0;
}

.cat-item.active .cat-count { background: var(--surface); }

.vals-panel { flex: 1; overflow-y: auto; padding: 0.875rem 1.125rem; }

.val-card {
  background: var(--surface2);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 0.875rem 1rem;
  margin-bottom: 0.625rem;
}

.val-name {
  font-size: 0.82rem;
  font-weight: 700;
  color: var(--accent);
  text-transform: uppercase;
  letter-spacing: 0.5px;
  margin-bottom: 0.35rem;
}

.val-cat-tag {
  font-size: 0.68rem;
  color: var(--text-dim);
  text-transform: uppercase;
  letter-spacing: 1px;
  margin-bottom: 0.35rem;
}

.val-desc { font-size: 0.82rem; color: var(--text-dim); line-height: 1.5; margin-bottom: 0.5rem; }
.val-rules { display: flex; flex-direction: column; gap: 0.2rem; }
.val-rule { font-size: 0.81rem; line-height: 1.4; }
.rule-yes { color: var(--green); }
.rule-no  { color: var(--red); }

/* ═══ SCROLLBARS ═══ */
::-webkit-scrollbar { width: 5px; height: 5px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: var(--border); border-radius: 3px; }
::-webkit-scrollbar-thumb:hover { background: #484f58; }

/* ═══ RESPONSIVE ═══ */
@media (max-width: 900px) {
  .cards-grid { grid-template-columns: 1fr; max-height: 85vh; overflow-y: auto; }
  #chat-app {
    grid-template-columns: 1fr;
    grid-template-areas: "header" "main";
  }
  .app-sidebar, .app-profile { display: none; }
}
</style>
</head>
<body>

<!-- ═══════════════════════ LANDING ═══════════════════════ -->
<div id="landing">
  <div class="landing-header">
    <div class="landing-icon">🌟</div>
    <h1 class="landing-title">Коуч по ценностям</h1>
    <p class="landing-subtitle">Найдите свои истинные ценности, миссию и видение жизни с помощью трёх авторских методик</p>
  </div>

  <div class="cards-grid">
    <div class="method-card" onclick="selectMethod('adizes')">
      <div class="card-num">Методика 1</div>
      <div class="card-icon">⚙️</div>
      <h3 class="card-title">Ицхак Адизес</h3>
      <p class="card-desc">PAEI-код, жизненный цикл и взаимное доверие. Узнайте свой стиль управления собой и постройте дополняющее окружение.</p>
      <button class="card-btn">Начать →</button>
    </div>

    <div class="method-card" onclick="selectMethod('kaizen')">
      <div class="card-num">Методика 2</div>
      <div class="card-icon">🌸</div>
      <h3 class="card-title">Кайдзен + Икигай</h3>
      <p class="card-desc">Японский путь к смыслу через 4 круга Икигай, метод 5 «почему» и философию непрерывного совершенствования.</p>
      <button class="card-btn">Начать →</button>
    </div>

    <div class="method-card" onclick="selectMethod('seisembayev')">
      <div class="card-num">Методика 3</div>
      <div class="card-icon">💡</div>
      <h3 class="card-title">Маргулан Сейсембаев</h3>
      <p class="card-desc">Технология счастливой жизни. Миссия через служение, аудит энергии и 4 условия достижения любой цели.</p>
      <button class="card-btn">Начать →</button>
    </div>
  </div>
</div>

<!-- ═══════════════════════ CHAT APP ═══════════════════════ -->
<div id="chat-app">

  <header class="app-header">
    <span class="app-logo">🌟 Values Coach</span>
    <span class="method-badge" id="method-badge">—</span>
    <span class="header-spacer"></span>
    <div class="header-actions">
      <button class="hbtn" onclick="openValues()">📚 База ценностей</button>
      <button class="hbtn active" id="profile-toggle-btn" onclick="toggleProfile()" title="Показать/скрыть профиль">🗂️ Профиль</button>
      <button class="hbtn" onclick="goHome()">← Методики</button>
    </div>
  </header>

  <aside class="app-sidebar">
    <div class="sb-section-title">Сессия</div>
    <div class="sb-stat">
      <span class="sb-stat-label">Обменов</span>
      <span class="sb-stat-value" id="msg-count">0</span>
    </div>

    <div class="sb-divider"></div>
    <div class="sb-section-title">Действия</div>

    <button class="sb-btn" onclick="sendSummary()">
      <span class="sb-icon">📋</span> Итог сессии
    </button>
    <button class="sb-btn" onclick="sendRandom()">
      <span class="sb-icon">🎲</span> Случайные ценности
    </button>
    <button class="sb-btn" onclick="openValues()">
      <span class="sb-icon">📚</span> База ценностей
    </button>

    <div class="sb-divider"></div>

    <button class="sb-btn" onclick="newSession()">
      <span class="sb-icon">🔄</span> Новая сессия
    </button>
  </aside>

  <main class="app-main">
    <div class="messages-area" id="messages"></div>
    <div class="input-area">
      <textarea
        id="user-input"
        placeholder="Напишите ваш ответ… (Enter — отправить, Shift+Enter — новая строка)"
        rows="1"
      ></textarea>
      <button class="send-btn" id="send-btn" onclick="sendMessage()" title="Отправить (Enter)">↑</button>
    </div>
  </main>

  <!-- ═══ PROFILE PANEL ═══ -->
  <aside class="app-profile" id="profile-panel">
    <div class="profile-header">
      <div class="profile-title"><span>🗂️</span> Профиль ценностей</div>
      <button class="extract-btn" id="extract-btn" onclick="extractProfile(false)" title="Извлечь из разговора">
        <span class="extract-icon">✨</span>
        <span class="spin">⟳</span>
        Обновить
      </button>
    </div>

    <div class="profile-body" id="profile-body">
      <div class="profile-empty" id="profile-empty">
        <div class="profile-empty-icon">🗺️</div>
        <div class="profile-empty-text">Здесь появятся ваши ценности, миссия и стратегия</div>
        <div class="profile-empty-hint">Пообщайтесь с коучем, затем нажмите «Обновить» — или сгенерируйте «Итог сессии»</div>
      </div>
      <div id="profile-sections" style="display:none"></div>
    </div>

    <div class="profile-footer">
      <button class="export-btn" id="export-md-btn" onclick="exportFile('markdown')" disabled title="Скачать как Markdown">
        📄 Markdown
      </button>
      <button class="export-btn" id="export-docx-btn" onclick="exportFile('docx')" disabled title="Скачать как Word-документ">
        📝 DOCX
      </button>
    </div>
  </aside>

</div>

<!-- ═══════════════════════ VALUES MODAL ═══════════════════════ -->
<div class="overlay" id="values-overlay" onclick="overlayClick(event)">
  <div class="modal">
    <div class="modal-header">
      <span class="modal-title">📚 База ценностей</span>
      <span class="modal-badge" id="vals-total"></span>
      <button class="modal-close" onclick="closeValues()">✕</button>
    </div>
    <div class="modal-search">
      <input
        type="text"
        id="search-input"
        placeholder="Поиск: свобода, рост, помощь, создание…"
        oninput="searchValues(this.value)"
      >
    </div>
    <div class="modal-body">
      <div class="cats-panel" id="cats-panel"></div>
      <div class="vals-panel" id="vals-panel"></div>
    </div>
  </div>
</div>

<script>
// ─── CONFIG ───────────────────────────────────────────────────────────────────

marked.setOptions({ breaks: true, gfm: true });

// ─── STATE ────────────────────────────────────────────────────────────────────

let sessionId     = null;
let currentMethod = null;
let msgCount      = 0;
let isStreaming   = false;
let valuesData    = null;
let currentCat    = null;
let profileData   = {};
let profileVisible = true;

const METHOD_LABELS = {
  adizes:      'Адизес — PAEI',
  kaizen:      'Кайдзен + Икигай',
  seisembayev: 'Сейсембаев',
};

const PROFILE_SECTIONS = [
  { key: 'values',          icon: '🎯', title: 'Ценности',                  type: 'list'      },
  { key: 'mission',         icon: '🌟', title: 'Миссия',                    type: 'text'      },
  { key: 'vision',          icon: '🔭', title: 'Видение',                   type: 'text'      },
  { key: 'strategy',        icon: '🗺️', title: 'Стратегические направления', type: 'list'      },
  { key: 'first_steps',     icon: '✅', title: 'Первые шаги',               type: 'checklist' },
  { key: 'decision_filter', icon: '🚦', title: 'Фильтр решений',            type: 'list'      },
];

// ─── NAVIGATION ───────────────────────────────────────────────────────────────

function selectMethod(method) {
  currentMethod = method;
  sessionId     = crypto.randomUUID();
  msgCount      = 0;
  profileData   = {};
  updateMsgCount();
  renderProfile({});

  document.getElementById('method-badge').textContent = METHOD_LABELS[method] || method;
  document.getElementById('landing').style.display   = 'none';
  document.getElementById('chat-app').classList.add('active');
  document.getElementById('messages').innerHTML = '';

  startSession(method);
}

function goHome() {
  if (isStreaming) return;
  document.getElementById('landing').style.display = 'flex';
  document.getElementById('chat-app').classList.remove('active');
  currentMethod = null;
}

function newSession() {
  if (isStreaming) return;
  if (!confirm('Начать новую сессию? История разговора будет сброшена.')) return;
  selectMethod(currentMethod);
}

function toggleProfile() {
  profileVisible = !profileVisible;
  const app = document.getElementById('chat-app');
  const btn = document.getElementById('profile-toggle-btn');
  app.classList.toggle('profile-hidden', !profileVisible);
  btn.classList.toggle('active', profileVisible);
}

// ─── SESSION & CHAT ───────────────────────────────────────────────────────────

async function startSession(method) {
  setLoading(true);
  addTypingIndicator();
  try {
    const resp = await fetch('/api/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ methodology: method, session_id: sessionId }),
    });
    await readSSE(resp, false);
  } catch (e) {
    removeTypingIndicator();
    addSystemMsg('Ошибка подключения: ' + e.message);
  }
  setLoading(false);
}

async function sendMessage() {
  const input = document.getElementById('user-input');
  const text  = input.value.trim();
  if (!text || isStreaming) return;

  input.value = '';
  resizeTA(input);
  addUserMessage(text);
  setLoading(true);
  addTypingIndicator();

  try {
    const resp = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, message: text }),
    });
    await readSSE(resp, true);
  } catch (e) {
    removeTypingIndicator();
    addSystemMsg('Ошибка: ' + e.message);
  }
  setLoading(false);
}

async function sendSummary() {
  if (isStreaming) return;
  addUserMessage('📋 Прошу подвести итог нашей сессии');
  setLoading(true);
  addTypingIndicator();
  try {
    const resp = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, message: '/итог' }),
    });
    await readSSE(resp, true);
    // Auto-extract profile after summary
    await extractProfile(true);
  } catch (e) {
    removeTypingIndicator();
    addSystemMsg('Ошибка: ' + e.message);
  }
  setLoading(false);
}

async function sendRandom() {
  if (isStreaming) return;
  try {
    const resp = await fetch('/api/values/random?n=5');
    const data = await resp.json();
    let html = '<div style="display:flex;flex-direction:column;gap:0.5rem">';
    for (const v of data.values) {
      html += `
        <div style="padding:0.6rem 0;border-top:1px solid var(--border)">
          <div style="font-weight:700;color:var(--accent);font-size:0.85rem;text-transform:uppercase;letter-spacing:.5px;margin-bottom:.25rem">${v.name}</div>
          <div style="font-size:0.8rem;color:var(--text-dim);margin-bottom:.3rem">${v.desc}</div>
          <div style="font-size:0.8rem;color:var(--green)">✓ ${v.act}</div>
          <div style="font-size:0.8rem;color:var(--red)">✗ ${v.dont_act}</div>
        </div>`;
    }
    html += '</div>';
    addCoachHTML('<strong>🎲 Случайные ценности для размышления</strong>' + html);
  } catch (e) {
    addSystemMsg('Не удалось загрузить ценности');
  }
}

// ─── PROFILE EXTRACTION ───────────────────────────────────────────────────────

async function extractProfile(silent = false) {
  const btn = document.getElementById('extract-btn');
  btn.disabled = true;
  btn.classList.add('loading');

  try {
    const resp = await fetch('/api/extract', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId }),
    });

    if (!resp.ok) {
      const err = await resp.json();
      if (!silent) addSystemMsg('Профиль: ' + (err.error || 'Ошибка'));
      return;
    }

    profileData = await resp.json();
    renderProfile(profileData);

    if (!silent) {
      // Flash the profile panel to draw attention
      const panel = document.getElementById('profile-panel');
      panel.style.transition = 'background 0.3s';
      panel.style.background = 'rgba(68,147,248,0.08)';
      setTimeout(() => { panel.style.background = ''; }, 800);
    }
  } catch (e) {
    if (!silent) addSystemMsg('Ошибка извлечения профиля: ' + e.message);
  } finally {
    btn.disabled = false;
    btn.classList.remove('loading');
  }
}

function renderProfile(profile) {
  const empty    = document.getElementById('profile-empty');
  const sections = document.getElementById('profile-sections');
  const mdBtn    = document.getElementById('export-md-btn');
  const docxBtn  = document.getElementById('export-docx-btn');

  const hasData = PROFILE_SECTIONS.some(s => {
    const d = profile[s.key];
    return d && (Array.isArray(d) ? d.length > 0 : String(d).trim());
  });

  if (!hasData) {
    empty.style.display    = '';
    sections.style.display = 'none';
    mdBtn.disabled         = true;
    docxBtn.disabled       = true;
    return;
  }

  empty.style.display    = 'none';
  sections.style.display = '';
  mdBtn.disabled         = false;
  docxBtn.disabled       = false;

  sections.innerHTML = '';

  for (const sec of PROFILE_SECTIONS) {
    const data = profile[sec.key];
    if (!data || (Array.isArray(data) && !data.length) || !String(data).trim()) continue;

    const div = document.createElement('div');
    div.className = 'ps';

    const count = Array.isArray(data) ? data.length : '';

    div.innerHTML = `
      <div class="ps-header" onclick="toggleSection(this)">
        <span class="ps-icon">${sec.icon}</span>
        <span class="ps-title">${sec.title}</span>
        ${count ? `<span class="ps-count">${count}</span>` : ''}
        <span class="ps-chevron">▾</span>
      </div>
      <div class="ps-body">${renderSectionBody(sec.type, data)}</div>`;

    sections.appendChild(div);
  }
}

function renderSectionBody(type, data) {
  if (type === 'text') {
    return `<div class="ps-text">${escHtml(String(data))}</div>`;
  }
  const cls = type === 'checklist' ? 'ps-list checklist' : 'ps-list';
  const items = Array.isArray(data) ? data : [data];
  return `<ul class="${cls}">${items.map(i => `<li>${escHtml(String(i))}</li>`).join('')}</ul>`;
}

function toggleSection(header) {
  header.closest('.ps').classList.toggle('collapsed');
}

// ─── EXPORT ───────────────────────────────────────────────────────────────────

async function exportFile(format) {
  const url = `/api/export/${format}?session_id=${encodeURIComponent(sessionId)}`;
  try {
    const resp = await fetch(url);
    if (!resp.ok) {
      const err = await resp.json();
      addSystemMsg('Ошибка экспорта: ' + (err.error || resp.statusText));
      return;
    }
    const blob = await resp.blob();
    const ext  = format === 'markdown' ? 'md' : 'docx';
    const name = `values-profile.${ext}`;
    const a    = document.createElement('a');
    a.href     = URL.createObjectURL(blob);
    a.download = name;
    a.click();
    URL.revokeObjectURL(a.href);
  } catch (e) {
    addSystemMsg('Ошибка скачивания: ' + e.message);
  }
}

// ─── SSE READER ───────────────────────────────────────────────────────────────

async function readSSE(resp, countExchange) {
  removeTypingIndicator();

  const reader  = resp.body.getReader();
  const decoder = new TextDecoder();
  let   buffer  = '';
  let   bubble  = null;
  let   full    = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\\n');
    buffer = lines.pop();

    for (const line of lines) {
      if (!line.startsWith('data: ')) continue;
      let evt;
      try { evt = JSON.parse(line.slice(6)); } catch { continue; }

      if (evt.type === 'start') {
        const el = createCoachMsgEl();
        bubble = el.querySelector('.msg-bubble');
        bubble.classList.add('streaming');
        scrollBottom();
      }
      else if (evt.type === 'text') {
        full += evt.content;
        if (bubble) {
          bubble.innerHTML = marked.parse(full);
          bubble.classList.add('streaming');
          scrollBottom();
        }
      }
      else if (evt.type === 'done') {
        if (bubble) {
          bubble.innerHTML = marked.parse(full);
          bubble.classList.remove('streaming');
        }
        if (countExchange) { msgCount++; updateMsgCount(); }
      }
      else if (evt.type === 'error') {
        if (bubble) bubble.classList.remove('streaming');
        addSystemMsg('⚠️ ' + evt.message);
      }
    }
  }
}

// ─── DOM HELPERS ──────────────────────────────────────────────────────────────

function createCoachMsgEl() {
  const area = document.getElementById('messages');
  const el   = document.createElement('div');
  el.className = 'message coach';
  el.innerHTML = `
    <div class="msg-avatar">🧠</div>
    <div class="msg-content">
      <div class="msg-label">Коуч</div>
      <div class="msg-bubble"></div>
    </div>`;
  area.appendChild(el);
  scrollBottom();
  return el;
}

function addUserMessage(text) {
  const area = document.getElementById('messages');
  const el   = document.createElement('div');
  el.className = 'message user';
  el.innerHTML = `
    <div class="msg-content">
      <div class="msg-label">Вы</div>
      <div class="msg-bubble">${escHtml(text)}</div>
    </div>
    <div class="msg-avatar">👤</div>`;
  area.appendChild(el);
  scrollBottom();
}

function addCoachHTML(html) {
  const area = document.getElementById('messages');
  const el   = document.createElement('div');
  el.className = 'message coach';
  el.innerHTML = `
    <div class="msg-avatar">🧠</div>
    <div class="msg-content">
      <div class="msg-label">Коуч</div>
      <div class="msg-bubble">${html}</div>
    </div>`;
  area.appendChild(el);
  scrollBottom();
}

function addTypingIndicator() {
  removeTypingIndicator();
  const area = document.getElementById('messages');
  const el   = document.createElement('div');
  el.id        = 'typing';
  el.className = 'message coach';
  el.innerHTML = `
    <div class="msg-avatar">🧠</div>
    <div class="msg-content">
      <div class="msg-bubble" style="padding:.75rem 1rem">
        <div class="typing-dots">
          <div class="typing-dot"></div>
          <div class="typing-dot"></div>
          <div class="typing-dot"></div>
        </div>
      </div>
    </div>`;
  area.appendChild(el);
  scrollBottom();
}

function removeTypingIndicator() {
  const el = document.getElementById('typing');
  if (el) el.remove();
}

function addSystemMsg(text) {
  const area = document.getElementById('messages');
  const el   = document.createElement('div');
  el.style.cssText = 'text-align:center;color:var(--red);font-size:.82rem;padding:.5rem 1rem';
  el.textContent = text;
  area.appendChild(el);
  scrollBottom();
}

function setLoading(on) {
  isStreaming = on;
  document.getElementById('send-btn').disabled   = on;
  document.getElementById('user-input').disabled = on;
}

function updateMsgCount() {
  document.getElementById('msg-count').textContent = msgCount;
}

function scrollBottom() {
  const el = document.getElementById('messages');
  el.scrollTop = el.scrollHeight;
}

function escHtml(s) {
  return String(s)
    .replace(/&/g,'&amp;')
    .replace(/</g,'&lt;')
    .replace(/>/g,'&gt;')
    .replace(/\\n/g,'<br>');
}

// ─── TEXTAREA AUTO-RESIZE ─────────────────────────────────────────────────────

function resizeTA(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 180) + 'px';
}

document.addEventListener('DOMContentLoaded', () => {
  const ta = document.getElementById('user-input');
  ta.addEventListener('input', () => resizeTA(ta));
  ta.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });
});

// ─── VALUES MODAL ─────────────────────────────────────────────────────────────

async function loadValuesData() {
  if (valuesData) return;
  try {
    const resp = await fetch('/api/values');
    valuesData = await resp.json();
    document.getElementById('vals-total').textContent = valuesData.total + ' ценностей';

    const panel = document.getElementById('cats-panel');
    panel.innerHTML = '';
    for (const [cat, vals] of Object.entries(valuesData.categories)) {
      const el = document.createElement('div');
      el.className = 'cat-item';
      el.innerHTML = `<span class="cat-name">${cat}</span><span class="cat-count">${vals.length}</span>`;
      el.onclick = () => showCat(cat, el);
      panel.appendChild(el);
    }

    const first = Object.keys(valuesData.categories)[0];
    if (first) showCat(first, panel.querySelector('.cat-item'));
  } catch (e) {
    console.error('loadValuesData:', e);
  }
}

function showCat(cat, el) {
  currentCat = cat;
  document.querySelectorAll('.cat-item').forEach(i => i.classList.remove('active'));
  if (el) el.classList.add('active');
  renderVals(valuesData.categories[cat], null);
}

function renderVals(vals, catLabel) {
  const panel = document.getElementById('vals-panel');
  if (!vals || !vals.length) {
    panel.innerHTML = '<div style="color:var(--text-dim);padding:2rem;text-align:center">Ничего не найдено</div>';
    return;
  }
  panel.innerHTML = vals.map(v => `
    <div class="val-card">
      ${catLabel ? `<div class="val-cat-tag">${catLabel}</div>` : ''}
      <div class="val-name">${v.name}</div>
      <div class="val-desc">${v.desc}</div>
      <div class="val-rules">
        <div class="val-rule rule-yes">✓ Действую: ${v.act}</div>
        <div class="val-rule rule-no">✗ Не действую: ${v.dont_act}</div>
      </div>
    </div>`).join('');
}

async function searchValues(q) {
  if (!q.trim()) {
    if (currentCat && valuesData) showCat(currentCat, document.querySelector('.cat-item.active'));
    return;
  }
  try {
    const resp = await fetch('/api/values?search=' + encodeURIComponent(q));
    const data = await resp.json();
    const panel = document.getElementById('vals-panel');
    if (!data.results.length) {
      panel.innerHTML = `<div style="color:var(--text-dim);padding:2rem;text-align:center">По запросу «${q}» ничего не найдено</div>`;
      return;
    }
    panel.innerHTML = data.results.map(v => `
      <div class="val-card">
        <div class="val-cat-tag">${v.category}</div>
        <div class="val-name">${v.name}</div>
        <div class="val-desc">${v.desc}</div>
        <div class="val-rules">
          <div class="val-rule rule-yes">✓ Действую: ${v.act}</div>
          <div class="val-rule rule-no">✗ Не действую: ${v.dont_act}</div>
        </div>
      </div>`).join('');
  } catch (e) {
    console.error('searchValues:', e);
  }
}

function openValues() {
  document.getElementById('values-overlay').classList.add('active');
  document.getElementById('search-input').value = '';
  loadValuesData();
}

function closeValues() {
  document.getElementById('values-overlay').classList.remove('active');
}

function overlayClick(e) {
  if (e.target === document.getElementById('values-overlay')) closeValues();
}

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeValues();
});
</script>
</body>
</html>"""


# ─── MAIN ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("Ошибка: переменная ANTHROPIC_API_KEY не установлена.")
        print("Установите её: export ANTHROPIC_API_KEY='ваш-ключ'")
        sys.exit(1)

    print("\n🌟  Values Coach — Веб-интерфейс")
    print("     Открывайте в браузере: http://localhost:8008\n")
    uvicorn.run(app, host="0.0.0.0", port=8008, log_level="warning")
