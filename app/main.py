"""Web server: serves the Azimuth UI, the auth/conversation APIs, and streams answers over SSE."""
from __future__ import annotations

import json
import logging
import mimetypes
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import auth, conversations, labels, orchestrator, providers
from .config import Settings, load_settings
from .db import Conversation, User, get_db, make_engine, make_sessionmaker
from .policy import gate
from .security import RateLimiter

BASE = Path(__file__).parent
INDEX = BASE / "static" / "index.html"
# Windows can map .js to text/plain via the registry, which breaks ES modules.
mimetypes.add_type("text/javascript", ".js")

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                                "base-uri 'none'; form-action 'self'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # no-referrer keeps /verify?token=... and /reset?token=... out of Referer headers.
    "Referrer-Policy": "no-referrer",
}


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=8, max_length=64)
    message: str = Field(min_length=1, max_length=8000)
    workspace: Literal["personal", "official"] = "personal"


def _validation_message(exc: RequestValidationError) -> str:
    err = exc.errors()[0] if exc.errors() else {}
    field = str(err.get("loc", ["", "input"])[-1])
    if field == "password" and err.get("type") == "string_too_short":
        return "Password must be at least 8 characters."
    if field == "password" and err.get("type") == "string_too_long":
        return "Password must be at most 128 characters."
    return f"Invalid {field}: {err.get('msg', 'bad value')}."


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO)

    app = FastAPI(title="Azimuth", docs_url=None, redoc_url=None, openapi_url=None)
    engine = make_engine(settings.database_url)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.limiter = RateLimiter()
    app.state.genai_client_factory = None      # tests substitute a fake HTTP transport
    app.state.anthropic_client_factory = None  # tests substitute a fake Anthropic client
    log = logging.getLogger("azimuth")
    for provider in providers.live(settings).values():
        log.info("%s: live (%s at %s)", provider.label, provider.model, urlparse(provider.base_url).hostname)
    if not settings.genai_mil_enabled and settings.genai_mil_api_key:
        log.warning("GenAI.mil: key present but disabled on this hosted deploy "
                    "(set GENAI_MIL_ALLOW_HOSTED=true only after approval)")
    if not providers.live(settings):
        log.info("No model configured (set STARK_API_KEY and/or OLLAMA_MODEL); using mock answers")

    app.include_router(auth.router)
    app.include_router(conversations.router)
    app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

    @app.middleware("http")
    async def same_origin_and_headers(request: Request, call_next):
        # CSRF defense in depth (cookies are SameSite=Lax): reject state changes whose
        # Origin (or, if a browser omitted it, Referer) isn't this host. Requests with
        # neither come from non-browser clients, which can't ride a victim's cookies.
        source = request.headers.get("origin") or request.headers.get("referer")
        if (request.method in UNSAFE_METHODS and request.url.path.startswith("/api/") and source
                and urlparse(source).netloc != request.headers.get("host")):
            return JSONResponse({"detail": {"message": "Cross-site request blocked."}}, status_code=403)
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.url.path.startswith("/static/"):
            # Without this, browsers cache JS/CSS heuristically and keep running old
            # code after a deploy. no-cache = revalidate each time (cheap 304 via ETag).
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    @app.exception_handler(RequestValidationError)
    async def friendly_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": {"message": _validation_message(exc), "code": "invalid"}},
                            status_code=422)

    @app.get("/")
    @app.get("/chat/{conv_id}")
    @app.get("/verify")
    @app.get("/reset")
    def index(conv_id: str | None = None) -> FileResponse:
        """Single-page app: the client router picks the view from the URL."""
        return FileResponse(INDEX, headers={"Cache-Control": "no-cache"})

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.post("/api/chat")
    def chat(req: ChatRequest, user: User = Depends(auth.current_user),
             db: Session = Depends(get_db)) -> StreamingResponse:
        # Seed from the saved conversation's label so stickiness survives restarts.
        saved = db.get(Conversation, req.session_id)
        if saved and saved.user_id == user.id:
            labels.escalate(user.id, req.session_id, saved.label)
        result = gate(req.message, req.workspace, labels.get(user.id, req.session_id))
        if not result.rejected:   # rejected input is never processed or kept in context
            labels.escalate(user.id, req.session_id, result.label)

        async def stream():
            try:
                async for event in orchestrator.run(req.message, result, settings,
                                                    app.state.genai_client_factory,
                                                    app.state.anthropic_client_factory):
                    yield f"data: {json.dumps(event)}\n\n"
            except Exception:
                logging.getLogger("azimuth").exception("chat stream failed")
                yield f"data: {json.dumps({'type': 'error', 'text': 'Server error.'})}\n\n"
                yield f"data: {json.dumps({'type': 'done'})}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app


app = create_app()
