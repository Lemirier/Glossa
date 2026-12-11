from __future__ import annotations

import secrets
import time
from html import escape
from pathlib import Path
from typing import Literal

from fastapi.responses import FileResponse, JSONResponse

from chat_modes import MODE_LABELS
from identity import API_HOST, API_PORT


ASSET_DIR = Path(__file__).resolve().parent / "console"
TAKEOVER_SPRITES = {
    f"/console/assets/img/glossa_takeover_{pose}.png": ASSET_DIR.parent / "assets" / "glossa" / f"glossa_takeover_{pose}.png"
    for pose in ("idle", "thinking")
}
COOKIE_NAME = "glossa_console"
SESSION_SECRET = secrets.token_urlsafe(32)
BROWSER_ROUTES = {"/chat/stream", "/chat/cancel", "/runtime/strata", "/memory", "/core-memory", "/health"}
PUBLIC_ASSETS = {
    "/console/assets/katex.min.js": ("vendor/katex.min.js", "application/javascript"),
    "/console/assets/katex.min.css": ("vendor/katex.min.css", "text/css"),
    **{f"/console/assets/fonts/{font.name}": (f"vendor/fonts/{font.name}", "font/woff2")
       for font in (ASSET_DIR / "vendor" / "fonts").glob("KaTeX_*.woff2")},
    "/console/assets/app.js": ("app.js", "application/javascript"),
    "/console/assets/style.css": ("style.css", "text/css"),
    "/console/assets/tokens.css": ("tokens.css", "text/css"),
    "/console/assets/img/glossa_idle.webp": ("img/glossa_idle.webp", "image/webp"),
    "/console/assets/img/glossa_thinking.webp": ("img/glossa_thinking.webp", "image/webp"),
    "/console/assets/img/fire_spirit.webp": ("img/fire_spirit.webp", "image/webp"),
}


def is_local(request):
    return request.url.hostname in {API_HOST, "localhost"} and request.url.port == API_PORT and request.client is not None and request.client.host in {"127.0.0.1", "::1", "testclient"}


def public_path(path):
    return path in {"/console", "/console/"} or path in PUBLIC_ASSETS or path in TAKEOVER_SPRITES


def browser_authenticated(request):
    candidate = request.cookies.get(COOKIE_NAME, "")
    path = request.url.path
    return is_local(request) and (path.startswith("/console/api/") or path in BROWSER_ROUTES) and bool(candidate) and secrets.compare_digest(candidate, SESSION_SECRET)


def browser_origin_allowed(request):
    origin = request.headers.get("origin")
    expected = f"{request.url.scheme}://{request.url.netloc}"
    return (not origin or origin == expected) and request.headers.get("sec-fetch-site", "none") in {"none", "same-origin"}


def security_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    return response


_ARCHIVE_STYLE = """
* { box-sizing: border-box; }
:root { color-scheme: light; color: #171b24; background: #e5ebf3;
  font: 17px/1.85 "Palatino Linotype", "Noto Serif SC", "Noto Sans SC", Georgia, serif; }
body { margin: 0; }
main { max-width: 52rem; margin: clamp(0px, 4vw, 3rem) auto; padding: clamp(1.3rem, 6vw, 4rem);
  background: #f8fafd; border: 1px solid #c3cedc; border-top: 3px solid #b52230; }
.masthead { padding-bottom: 1.8rem; border-bottom: 2px solid #242a36; }
.imprint, .meta, time, .model { font: .82rem/1.6 system-ui, sans-serif; color: #525d70; }
.imprint { color: #91232d; letter-spacing: .12em; }
h1 { margin: .4rem 0; font-size: clamp(1.7rem, 5vw, 3rem); line-height: 1.3; }
p { margin: 0; }
article { padding: 1.6rem 0; border-bottom: 1px solid #c3cedc; }
article header { display: flex; flex-wrap: wrap; align-items: baseline; gap: .25rem .85rem; }
h2 { margin: 0; font-size: 1.05rem; }
.user h2 { color: #91232d; }
.content { margin-top: .65rem; white-space: pre-wrap; tab-size: 4; }
h1, .content, .model, time { overflow-wrap: anywhere; }
.empty { margin-top: 2rem; color: #525d70; }
@media print { :root, main { background: white; } main { margin: 0; border: 0; padding: 0; }
  article header { break-after: avoid; } p { orphans: 3; widows: 3; } }
"""


def _html_archive(archive):
    title = escape(archive["title"])
    articles = []
    for message in archive["messages"]:
        user = message["role"] == "user"
        role = "你" if user else "Glossa"
        timestamp = escape(message["created_at"] or "")
        model = escape(message["model"] or "") if not user else ""
        details = (f"<time>{timestamp}</time>" if timestamp else "")
        if model:
            details += f'<span class="model">{model}</span>'
        articles.append(
            f'<article class="{"user" if user else "assistant"}"><header><h2>{role}</h2>{details}</header>'
            f'<p class="content">{escape(message["content"])}</p></article>'
        )
    content = "\n".join(articles) or '<p class="empty">这册手账还没有消息。</p>'
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title} · Glossa 手账档案馆</title><style>{_ARCHIVE_STYLE}</style></head>
<body><main><header class="masthead"><p class="imprint">Glossa · 手账档案馆</p>
<h1>{title}</h1><p class="meta">对话归档 · {len(articles)} 条消息</p></header>
{content}</main></body></html>"""


def attach(app, backend):
    from fastapi import Query
    from pydantic import BaseModel, Field
    from fastapi.responses import Response
    from console_store import ConversationError

    class NewConversation(BaseModel):
        title: str = Field(default="新对话", max_length=100)

    class EditConversation(BaseModel):
        title: str | None = Field(default=None, max_length=100)
        archived: bool | None = None
        pinned: bool | None = None
        memory_enabled: bool | None = None

    class EditCoreMemory(BaseModel):
        content: str = Field(max_length=backend.MAX_CORE_MEMORY_CHARS)

    # Local classes need concrete annotations, not postponed forward references.
    def private_guard():
        if backend.temporary_sessions.session_id:
            raise ConversationError("Glossa 正在临时会话中，请退出临时会话后使用管理控制台。")

    @app.exception_handler(ConversationError)
    async def conversation_error(request, exc):
        return JSONResponse({"ok": False, "message": str(exc)}, status_code=exc.status)

    @app.get("/console")
    @app.get("/console/")
    def console_page():
        response = FileResponse(ASSET_DIR / "index.html", media_type="text/html")
        response.set_cookie(COOKIE_NAME, SESSION_SECRET, httponly=True, samesite="strict", max_age=43200)
        return response

    @app.get("/console/assets/{name:path}")
    def console_asset(name: str):
        route_key = "/console/assets/" + name.lstrip("/")
        sprite = TAKEOVER_SPRITES.get(route_key)
        if sprite and sprite.is_file():
            return FileResponse(sprite, media_type="image/png")
        entry = PUBLIC_ASSETS.get(route_key)
        if not entry:
            return JSONResponse({"ok": False, "message": "Asset not found"}, status_code=404)
        rel_path, media_type = entry
        resolved = (ASSET_DIR / rel_path).resolve()
        if not resolved.is_relative_to(ASSET_DIR.resolve()) or not resolved.is_file():
            return JSONResponse({"ok": False, "message": "Asset not found"}, status_code=404)
        return FileResponse(resolved, media_type=media_type)

    @app.get("/console/api/bootstrap")
    def bootstrap():
        private_guard()
        store = backend.console_runtime.store()
        router = backend.model_router
        return {
            "active_conversation_id": store.active_id(),
            "conversations": store.list(),
            "limits": {"memory": backend.MAX_SUMMARY_CHARS, "core": backend.MAX_CORE_MEMORY_CHARS},
            "model": router.configs[router.default_mode].model_name,
            "mode_labels": {mode: MODE_LABELS[mode] for mode in router.mode_summary()},
        }

    @app.get("/console/api/conversations")
    def conversations(q: str = Query(default="", max_length=200), archived: bool = False, offset: int = Query(default=0, ge=0)):
        private_guard()
        store = backend.console_runtime.store()
        return {"items": store.list(q, archived, offset), "active_conversation_id": store.active_id()}

    def new_conversation(req):
        private_guard()
        return backend.console_runtime.store().create(req.title)
    new_conversation.__annotations__["req"] = NewConversation
    app.post("/console/api/conversations")(new_conversation)

    @app.get("/console/api/conversations/{cid}")
    def conversation(cid: str):
        private_guard()
        result = backend.console_runtime.store().get(cid)
        result.pop("context", None)
        result["busy"] = backend.console_runtime.busy(cid)
        return result

    def edit_conversation(cid: str, req):
        private_guard()
        result = backend.console_runtime.edit(cid, req.model_dump(exclude_none=True))
        result.pop("context", None)
        return result
    edit_conversation.__annotations__["req"] = EditConversation
    app.patch("/console/api/conversations/{cid}")(edit_conversation)

    @app.post("/console/api/conversations/{cid}/activate")
    def activate(cid: str):
        private_guard()
        result = backend.console_runtime.activate(cid)
        result.pop("context", None)
        return result

    @app.get("/console/api/conversations/{cid}/messages")
    def messages(cid: str, before: int | None = Query(default=None, ge=1)):
        private_guard()
        return backend.console_runtime.store().messages(cid, before)

    @app.get("/console/api/conversations/{cid}/export")
    def export(cid: str, format: Literal["markdown", "md", "json", "html"] = "markdown"):
        private_guard()
        store = backend.console_runtime.store()
        if format in {"html", "json"}:
            archive = store.export_data(cid)
            headers = {"Content-Disposition": f'attachment; filename="glossa-conversation.{format}"'}
            if format == "json":
                return JSONResponse(archive, headers=headers)
            return Response(_html_archive(archive), media_type="text/html", headers=headers)
        text = store.export(cid)
        return Response(text, media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="glossa-conversation.md"'})

    def core_snapshot(scope):
        store = backend.memory_store
        status = store.core_memory_status(scope)
        content = store.get_core_memory(scope)
        return {"ok": True, "scope": scope, "content": content, "chars": len(content),
                "max_chars": status["max_chars"], "updated_at": status["updated_at"]}

    @app.get("/console/api/core-memory")
    def core_memory(scope: Literal["local", "takeover"] = "local"):
        private_guard()
        return core_snapshot(scope)

    def edit_core_memory(req, scope: Literal["local", "takeover"] = "local"):
        private_guard()
        backend.memory_store.set_core_memory(req.content, scope)
        return core_snapshot(scope)
    edit_core_memory.__annotations__["req"] = EditCoreMemory
    app.put("/console/api/core-memory")(edit_core_memory)

    @app.get("/console/api/search")
    def search(q: str = Query(min_length=1, max_length=200), offset: int = Query(default=0, ge=0)):
        private_guard()
        return backend.console_runtime.store().search(q, offset)

    @app.get("/console/api/usage")
    def usage(conversation_id: str | None = None, period: str = Query(default="all", pattern="^(all|today|month)$")):
        private_guard()
        return backend.console_runtime.store().usage(conversation_id, period)

    @app.get("/console/api/status")
    def status():
        if backend.temporary_sessions.session_id:
            return {"temporary": True, "backend": True}
        t0 = time.perf_counter()
        report = backend.health()
        probe_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
        selection = report["mode"]
        mode = selection["mode"]
        modes = backend.model_router.mode_summary()
        return {
            "backend": True,
            "temporary": False,
            "ollama": report["ollama"],
            "ollama_latency_ms": probe_ms,
            "active_requests": backend.REQUEST_CANCELLATIONS.active_count,
            "active_conversation_id": backend.console_runtime.store().active_id(),
            "mode": mode,
            "model": selection["current_model"],
            "model_variant": selection.get("model_variant"),
            "reasoning_effort": selection.get("reasoning_effort"),
            "normal_model": modes["normal"]["model_name"],
            "serious_model": modes["serious"]["model_name"],
            "available_modes": modes,
        }
