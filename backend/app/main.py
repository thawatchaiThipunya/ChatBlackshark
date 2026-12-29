from __future__ import annotations

import os
import hmac
import secrets
import uuid
import base64
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Cookie, Depends, Header, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from .engine_v2 import UNKNOWN_PRODUCT_CARD_GREETING, ProductChatEngine, describe_handoff_reason, get_catalog
from .store import SupabaseStore
from .chat_inputs import card_references, normalize_chat_input
from .product_identity import find_card_models, match_catalog_product, match_catalog_products
from .admin_auth import ADMIN_SESSION_COOKIE, require_admin as require_admin_session
from .vision import describe_batch_with_key_rotation, describe_media_batch, describe_openrouter_batch
from .ai_usage import set_usage_reference, reset_usage_reference
from .step_log import add_step, record_steps, totals as step_totals
from .history_context import pending_evidence_question, recent_context
from .engine_tokens import (
    ACCESS_TOKEN_TTL_SECONDS,
    MIN_SECRET_LENGTH,
    issue_engine_access_token,
    verify_engine_access_token,
)
from . import legacy_data


app = FastAPI(
    title="Black Shark Product Chat API",
    version="1.0.0",
    description="Answers from the Supabase knowledge base selected by platform and shop.",
)


def _finalize_handoff_reply(reply: dict[str, Any]) -> dict[str, Any]:
    """Keep the handoff flag and its reason consistent on every API response path."""
    status = str(reply.get("bot_status") or reply.get("status") or "")
    reason = reply.get("handoff_reason") or reply.get("reason")
    required = (reply.get("handoff_required") is True
                or status in {"handoff_required", "handoff_mock", "escalated", "temporarily_unavailable", "key_required"}
                or (status == "need_model" and reason == "vision_unavailable")
                or reply.get("handoff_sent") is True)
    if required:
        if not reason and reply.get("intent") == "store_support":
            reason = "customer_requested_agent"
        reason = str(reason or "answer_unavailable")
        reply.update({"handoff_required": True, "handoff_reason": reason,
                      "handoff_explanation": str(reply.get("handoff_explanation") or
                                                   describe_handoff_reason(reason))})
    else:
        reply.update({"handoff_required": False, "handoff_reason": None,
                      "handoff_explanation": None})
    return reply


def _unresolved_card_greeting(unresolved_item_ids: list[str]) -> dict[str, Any]:
    return _finalize_handoff_reply({
        "status": "answered", "bot_status": "answered", "intent": "product_info",
        "reason": "product_card_followup",
        "answer": UNKNOWN_PRODUCT_CARD_GREETING,
        "handoff_required": False, "product_cards": [], "sources": [],
        "unresolved_item_ids": unresolved_item_ids,
    })

logger = logging.getLogger("blackshark.api")


class RedactSsoAccessLog(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and "/api/auth/sso/callback" in str(args[2]):
            safe_args = list(args)
            safe_args[2] = "/api/auth/sso/callback?[redacted]"
            record.args = tuple(safe_args)
        return True


logging.getLogger("uvicorn.access").addFilter(RedactSsoAccessLog())


@app.middleware("http")
async def log_requests(request: Request, call_next):
    started = time.perf_counter()
    request_id = request.headers.get("x-request-id") or secrets.token_hex(8)
    # Keep Hub references opaque even when a caller supplies a custom request ID.
    usage_reference = set_usage_reference(secrets.token_hex(8))
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("request_failed %s %s request_id=%s", request.method, request.url.path, request_id)
        raise
    finally:
        reset_usage_reference(usage_reference)
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    if request.url.path != "/api/health":
        logger.info(json.dumps({
            "event": "http_request",
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status": response.status_code,
            "duration_ms": elapsed_ms,
        }, separators=(",", ":")))
    response.headers["X-Request-ID"] = request_id
    return response

allowed_origins = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    ).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-Request-ID"],
)


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)
    product_name: str | None = Field(default=None, max_length=200)
    product_names: list[str] = Field(default_factory=list, max_length=50)
    card_title: str | None = Field(default=None, max_length=300)
    card_product_names: list[str] = Field(default_factory=list, max_length=10)


class ChatRequest(BaseModel):
    question: str = Field(default="", max_length=1000)
    event: dict | None = None
    attachment_ids: list[str] = Field(default_factory=list, max_length=10)
    product_name: str | None = None
    model_name: str | None = None
    session_id: str | None = Field(default=None, min_length=1, max_length=100)
    request_id: str | None = Field(default=None, min_length=1, max_length=200)
    history: list[ChatTurn] = Field(default_factory=list, max_length=24)


class EnginePersonaPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    bot_name: str = Field(default="ผู้ช่วยร้าน", min_length=1, max_length=80)
    persona_text: str = Field(default="", max_length=2000)
    friendliness: int = Field(default=50, ge=0, le=100)
    length: Literal["short", "medium", "long"] = "medium"
    detail_level: int = Field(default=50, ge=0, le=100)
    voice: Literal["male", "female"] = "male"


class TicketAnswerRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=200)
    message_id: str = Field(min_length=1, max_length=200)
    shop_id: str = Field(min_length=1, max_length=100)
    platform: str = Field(min_length=1, max_length=50)
    persona: EnginePersonaPayload | None = None
    # Shadow pages keep their own conversation; without it the stored one is read.
    history: list[dict[str, Any]] | None = Field(default=None, max_length=24)


class LegacyEngineAnswerRequest(TicketAnswerRequest):
    request_id: str | None = Field(default=None, max_length=200)


class LegacyEngineTestAnswerRequest(BaseModel):
    question: str = Field(default="", max_length=2000)
    platform: str = Field(min_length=1, max_length=50)
    shop_id: str = Field(min_length=1, max_length=100)
    shop_name: str | None = Field(default=None, max_length=200)
    history: list[dict[str, Any]] = Field(default_factory=list, max_length=24)
    images: list[str] = Field(default_factory=list, max_length=10)
    item_ids: list[str] = Field(default_factory=list, max_length=10)
    item_names: list[str] = Field(default_factory=list, max_length=10)
    order_sn: str | None = Field(default=None, max_length=100)
    persona: EnginePersonaPayload | None = None


engine = ProductChatEngine()
store = engine.store


def guest_or_401(guest: str | None) -> str:
    if not guest or len(guest) < 32:
        raise HTTPException(status_code=401, detail="chat_guest_required")
    return guest


def valid_session(session_id: str) -> str:
    try:
        return str(uuid.UUID(session_id))
    except (ValueError, AttributeError):
        raise HTTPException(status_code=422, detail="invalid_session_id")


def current_admin(request: Request) -> dict:
    return require_admin_session(request, store)


def app_base_url(request: Request) -> str:
    configured = os.getenv("APP_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    if os.getenv("VERCEL") == "1":
        raise HTTPException(status_code=503, detail="app_base_url_not_configured")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost:3000"
    proto = request.headers.get("x-forwarded-proto") or ("http" if host.startswith(("localhost", "127.0.0.1")) else "https")
    return f"{proto.split(',')[0].strip()}://{host.split(',')[0].strip()}".rstrip("/")


def set_auth_cookie(response: Response, token: str, max_age: int, secure: bool) -> None:
    response.set_cookie(
        ADMIN_SESSION_COOKIE, token, httponly=True, secure=secure,
        samesite="lax", max_age=max_age, path="/",
    )


def login_redirect(request: Request, code: str, clear_cookie: bool = True) -> RedirectResponse:
    base = app_base_url(request)
    response = RedirectResponse(f"{base}/login?error={urllib.parse.quote(code)}", status_code=302)
    if clear_cookie:
        response.delete_cookie(ADMIN_SESSION_COOKIE, path="/")
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    return response


def clean_return_to(value: str | None) -> str:
    if (not value or not value.startswith("/") or value.startswith("//") or "\\" in value
            or any(ord(char) < 32 for char in value)):
        return "/dashboard"
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme or parsed.netloc or not parsed.path.startswith("/") or parsed.path.startswith("//"):
        return "/dashboard"
    return value[:500]


def encode_sso_flow(state: str, return_to: str) -> str:
    if not store.token:
        raise HTTPException(status_code=503, detail="sso_session_signing_unavailable")
    payload = json.dumps({"state": state, "return_to": return_to}, separators=(",", ":")).encode()
    signature = hmac.new(store.token.encode(), payload, "sha256").digest()
    encoded_payload = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    encoded_signature = base64.urlsafe_b64encode(signature).decode().rstrip("=")
    return f"flow.{encoded_payload}.{encoded_signature}"


def decode_sso_flow(value: str) -> dict:
    if not store.token or not value.startswith("flow."):
        raise ValueError("invalid SSO flow cookie")
    try:
        encoded_payload, encoded_signature = value[5:].split(".", 1)
        payload = base64.urlsafe_b64decode(encoded_payload + "=" * (-len(encoded_payload) % 4))
        signature = base64.urlsafe_b64decode(encoded_signature + "=" * (-len(encoded_signature) % 4))
        expected = hmac.new(store.token.encode(), payload, "sha256").digest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("invalid SSO flow signature")
        flow = json.loads(payload)
        if not isinstance(flow, dict):
            raise ValueError("invalid SSO flow payload")
        return flow
    except (ValueError, json.JSONDecodeError, TypeError) as exc:
        raise ValueError("invalid SSO flow cookie") from exc


@app.get("/api/auth/sso/login")
def start_sso(request: Request, return_to: str | None = Query(default=None)) -> RedirectResponse:
    base = app_base_url(request)
    callback = f"{base}/api/auth/sso/callback"
    return_path = clean_return_to(return_to)
    flow_state = secrets.token_urlsafe(32)
    flow_cookie = encode_sso_flow(flow_state, return_path)
    provider = os.getenv("SELLCENTER_OAUTH_BASE_URL", "https://data.digital.in.th").rstrip("/")
    params = urllib.parse.urlencode({
        "redirect_uri": callback,
        "app_name": os.getenv("SSO_APP_NAME", "Black Shark Chat"),
        "state": flow_state,
    })
    secure = base.startswith("https://")
    response = RedirectResponse(f"{provider}/system81/login?{params}", status_code=302)
    set_auth_cookie(response, flow_cookie, 600, secure)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/api/auth/sso/callback")
def finish_sso(request: Request) -> RedirectResponse:
    base = app_base_url(request)
    flow_cookie = request.cookies.get(ADMIN_SESSION_COOKIE, "")
    try:
        flow = decode_sso_flow(flow_cookie)
    except ValueError:
        return login_redirect(request, "sso_expired")

    query = request.query_params
    provider_error = query.get("error")
    token = query.get("token")
    callback_state = query.get("state")
    if provider_error:
        return login_redirect(request, "sso_failed")
    if callback_state and not secrets.compare_digest(callback_state, str(flow.get("state", ""))):
        return login_redirect(request, "sso_state_invalid")
    if not token:
        return login_redirect(request, "no_token")

    provider = os.getenv("SELLCENTER_OAUTH_BASE_URL", "https://data.digital.in.th").rstrip("/")
    try:
        profile_request = urllib.request.Request(
            f"{provider}/system81/userinfo",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        with urllib.request.urlopen(profile_request, timeout=10) as profile_response:
            profile_data = json.load(profile_response)
        if not isinstance(profile_data, dict):
            raise ValueError("invalid SSO profile")
        profile = profile_data.get("user", profile_data) if profile_data.get("success") else profile_data
        if not isinstance(profile, dict):
            raise ValueError("invalid SSO profile")
    except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
        logger.warning("sso_userinfo_failed")
        return login_redirect(request, "userinfo_failed")

    username = str(profile.get("username") or "").strip()
    email = str(profile.get("email") or username).strip().lower()
    if not username or "@" not in email:
        return login_redirect(request, "invalid_token")
    allowed_domain = os.getenv("SSO_AUTO_PROVISION_DOMAIN", "@itsr.co.th").strip().lower()
    if allowed_domain and not allowed_domain.startswith("@"):
        allowed_domain = "@" + allowed_domain
    if allowed_domain and not email.endswith(allowed_domain):
        return login_redirect(request, "not_allowed")

    display_name = " ".join(str(profile.get("name") or username).split())[:200]
    session_token = secrets.token_urlsafe(48)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=8)
    try:
        store.admin_action(session_token, "create_session", {
            "email": email,
            "username": username[:120],
            "name": display_name,
            "expires_at": expires_at.isoformat(),
        })
    except Exception:
        logger.exception("sso_session_create_failed")
        return login_redirect(request, "login_unavailable")

    target = clean_return_to(flow.get("return_to"))
    response = RedirectResponse(f"{base}{target}", status_code=302)
    set_auth_cookie(response, session_token, 8 * 60 * 60, base.startswith("https://"))
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    return response


@app.get("/api/auth/me")
def auth_me(admin: dict = Depends(current_admin)) -> dict:
    return {"email": admin["email"], "username": admin["username"], "name": admin.get("name", ""),
            "expires_at": admin.get("expires_at")}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response) -> dict[str, bool]:
    token = request.cookies.get(ADMIN_SESSION_COOKIE, "")
    if len(token) >= 32 and not token.startswith("flow."):
        try:
            store.admin_action(token, "revoke_session")
        except Exception:
            logger.exception("admin_logout_revoke_failed")
    response.delete_cookie(ADMIN_SESSION_COOKIE, path="/", samesite="lax")
    return {"ok": True}


@app.post("/api/chat/sessions")
def create_chat_session(response: Response, chat_guest: str | None = Cookie(default=None)) -> dict:
    guest = chat_guest or secrets.token_urlsafe(48)
    try:
        if not chat_guest:
            store.chat_action(guest, "create_guest")
        session = store.chat_action(guest, "create_session")
    except Exception:
        raise HTTPException(status_code=503, detail="chat_store_unavailable")
    if not chat_guest:
        response.set_cookie("chat_guest", guest, httponly=True, secure=os.getenv("VERCEL") == "1",
                            samesite="lax", max_age=60 * 60 * 24 * 365)
    return session


@app.get("/api/chat/sessions")
def list_chat_sessions(chat_guest: str | None = Cookie(default=None)) -> dict:
    try:
        guest = guest_or_401(chat_guest)
        return {"sessions": store.chat_action(guest, "list_sessions")}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=503, detail="chat_store_unavailable")


@app.get("/api/chat/sessions/{session_id}/messages")
def list_chat_messages(session_id: str, before_at: str | None = None,
                       before_id: str | None = None,
                       chat_guest: str | None = Cookie(default=None)) -> dict:
    try:
        guest = guest_or_401(chat_guest)
        if bool(before_at) != bool(before_id):
            raise HTTPException(status_code=422, detail="invalid_cursor")
        if before_at:
            try:
                datetime.fromisoformat(before_at.replace("Z", "+00:00"))
            except ValueError:
                raise HTTPException(status_code=422, detail="invalid_cursor")
            valid_session(before_id or "")
        return store.chat_messages_page(guest, valid_session(session_id), before_at, before_id)
    except HTTPException:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == 400:
            raise HTTPException(status_code=404, detail="chat_session_not_found")
        raise HTTPException(status_code=503, detail="chat_store_unavailable")
    except Exception:
        raise HTTPException(status_code=503, detail="chat_store_unavailable")


@app.get("/api/chat/sessions/{session_id}/media/{attachment_id}")
def get_chat_media(session_id: str, attachment_id: str,
                   chat_guest: str | None = Cookie(default=None)) -> dict:
    guest = guest_or_401(chat_guest)
    sid = valid_session(session_id)
    aid = valid_session(attachment_id)
    try:
        attachment = store.chat_action(guest, "get_attachment", sid, {"id": aid})
        if not attachment:
            raise HTTPException(status_code=404, detail="attachment_not_found")
        signed = store.signed_download(attachment["object_path"])
        return {"url": store.url + "/storage/v1" + signed["signedURL"],
                "mime_type": attachment["mime_type"]}
    except HTTPException:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == 400:
            raise HTTPException(status_code=404, detail="attachment_not_found")
        raise HTTPException(status_code=503, detail="media_unavailable")
    except Exception:
        raise HTTPException(status_code=503, detail="media_unavailable")


class UploadRequest(BaseModel):
    session_id: str
    filename: str = Field(max_length=200)
    mime_type: str
    byte_size: int = Field(gt=0, le=104857600)


@app.post("/api/chat/media/upload-url")
def create_upload_url(request: UploadRequest, chat_guest: str | None = Cookie(default=None)) -> dict:
    allowed = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
               "image/gif": ".gif", "video/mp4": ".mp4", "video/webm": ".webm",
               "video/quicktime": ".mov"}
    suffix = allowed.get(request.mime_type)
    if not suffix or not request.filename.lower().endswith(suffix):
        raise HTTPException(status_code=422, detail="unsupported_media_type")
    session_id = valid_session(request.session_id)
    try:
        guest = guest_or_401(chat_guest)
        store.chat_action(guest, "load_session", session_id)
        path = f"{session_id}/{uuid.uuid4()}{suffix}"
        signed = store.signed_upload(path)
        record = store.chat_action(guest, "save_attachment", session_id,
            {"object_path": path, "mime_type": request.mime_type, "byte_size": request.byte_size})
        return {"attachment_id": record["id"], "object_path": path,
                "upload_url": store.url + "/storage/v1" + signed["url"]}
    except Exception:
        raise HTTPException(status_code=503, detail="media_upload_unavailable")


class KeyRequest(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    key: str = Field(min_length=10, max_length=300)


class LlmConfigRequest(BaseModel):
    provider: Literal["gemini", "openrouter"]
    gemini_intent_model: str = Field(min_length=2, max_length=120)
    gemini_vision_model: str = Field(min_length=2, max_length=120)
    gemini_answer_model: str = Field(min_length=2, max_length=120)
    openrouter_intent_model: str = Field(min_length=2, max_length=120)
    openrouter_vision_model: str = Field(min_length=2, max_length=120)
    openrouter_answer_model: str = Field(min_length=2, max_length=120)


class OpenRouterKeyRequest(BaseModel):
    key: str = Field(min_length=10, max_length=500)


class PersonaRequest(BaseModel):
    bot_name: str = Field(min_length=1, max_length=80)
    persona_text: str = Field(max_length=2000)
    friendliness: int = Field(ge=0, le=100)
    length: Literal["short", "medium", "long"]
    detail_level: int = Field(ge=0, le=100)
    voice: Literal["male", "female"]


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/catalog")
def catalog(admin: dict = Depends(current_admin)) -> dict:
    try:
        return get_catalog(store)
    except Exception:
        raise HTTPException(status_code=503, detail="knowledge_unavailable")


class _ShopKnowledgeStore:
    """Per-request knowledge view; provider settings and keys remain shared."""
    def __init__(self, base: SupabaseStore, knowledge: dict[str, Any], scope: dict[str, Any],
                 persona_override: dict[str, Any] | None = None):
        self.base, self.data, self.scope = base, knowledge, scope
        self.persona_override = persona_override

    def knowledge(self) -> dict[str, Any]:
        return self.data

    def persona(self) -> dict[str, Any]:
        if self.persona_override is not None:
            return self.persona_override
        global_persona_shop = os.getenv("GLOBAL_PERSONA_SHOP_ID", "1191420560")
        global_persona_platform = os.getenv("GLOBAL_PERSONA_PLATFORM", "shopee")
        if self.scope["shop_id"] == global_persona_shop and self.scope["platform"] == global_persona_platform:
            return self.base.persona()
        return {"bot_name": "ผู้ช่วยร้าน", "persona_text": f"ตอบในนามร้าน {self.scope['shop_name']} เท่านั้น",
                "friendliness": 50, "length": "medium", "detail_level": 50, "voice": "male"}

    def __getattr__(self, name: str) -> Any:
        if name == "escalate":
            return None
        return getattr(self.base, name)


def _shop_context(platform: str, shop_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        scope, knowledge = store.knowledge_for_shop(platform, shop_id)
    except Exception as exc:
        logger.warning("ticket_shop_scope_unavailable type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="shop_scope_unavailable")
    if not scope:
        raise HTTPException(status_code=403, detail="shop_not_configured_for_knowledge")
    if not knowledge or not knowledge.get("products"):
        raise HTTPException(status_code=503, detail="shop_knowledge_not_ready")
    return scope, knowledge


def _global_answer_context(platform: str, shop_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        return _shop_context(platform, shop_id)
    except HTTPException as exc:
        if exc.detail not in {"shop_not_configured_for_knowledge", "shop_knowledge_not_ready"}:
            raise
        shop = store.resolve_commerce_shop(platform, shop_id)
        if not shop:
            raise
        return shop, {"products": [], "faqs": [], "support_models": []}


def _ticket_conversation(conversation_id: str, shop_id: str, platform: str,
                         scopes: list[dict[str, Any]]) -> dict[str, Any]:
    conversation = legacy_data.get_conversation(conversation_id, shop_id, platform, scopes)
    if not conversation:
        raise HTTPException(status_code=404, detail="conversation_not_found_for_shop")
    return conversation


def _trusted_media_url(value: str) -> bool:
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        trusted = host in legacy_data.TIKTOK_MEDIA_HOSTS or legacy_data.lazada_media_host(host) or host.endswith(".supabase.co") or host.endswith(".susercontent.com") or host in {
            "cf.shopee.co.th", "img.sp.mms.shopee.sg", "down-th.img.susercontent.com",
            "down-vn.img.susercontent.com", "down-sg.img.susercontent.com",
            "deo.shopeemobile.com",
        }
        return parsed.scheme == "https" and trusted and not parsed.username and not parsed.password and parsed.port in (None, 443)
    except ValueError:
        return False


class _TrustedMediaRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _trusted_media_url(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download_legacy_media(item: dict[str, str]) -> tuple[bytes, str]:
    url = str(item.get("url") or "")
    if upload := legacy_data.test_chat_upload(url):
        return upload
    if not _trusted_media_url(url):
        raise ValueError("untrusted_media_host")
    request = urllib.request.Request(url, headers={"User-Agent": "BlackSharkSupport/1.0"})
    opener = urllib.request.build_opener(_TrustedMediaRedirect())
    with opener.open(request, timeout=20) as response:
        mime = (response.headers.get_content_type() or "").lower()
        allowed = {"image/jpeg", "image/png", "image/webp", "image/gif", "video/mp4", "video/webm", "video/quicktime"}
        if mime not in allowed:
            suffix = urlparse(response.geturl()).path.lower()
            mime = next((kind for ending, kind in ((".jpg", "image/jpeg"), (".jpeg", "image/jpeg"),
                        (".png", "image/png"), (".webp", "image/webp"), (".gif", "image/gif"),
                        (".mp4", "video/mp4"), (".webm", "video/webm"), (".mov", "video/quicktime"))
                        if suffix.endswith(ending)), "")
        if mime not in allowed:
            raise ValueError("unsupported_media_type")
        max_size = 40 * 1024 * 1024 if mime.startswith("video/") else 15 * 1024 * 1024
        data = response.read(max_size + 1)
        if not data or len(data) > max_size:
            raise ValueError("media_size_invalid")
        return data, mime


def _describe_legacy_media(media_urls: list[dict[str, str]], question: str) -> list[str]:
    unique = []
    seen: set[str] = set()
    for item in media_urls:
        url = str(item.get("url") or "")
        if url and url not in seen:
            seen.add(url)
            unique.append(item)
    unique = unique[:10]
    descriptions = [""] * len(unique)

    def describe(batch: list[tuple[bytes, str]]):
        config = store.runtime_config()
        if config.get("provider") == "openrouter":
            return describe_openrouter_batch(batch, question,
                config.get("openrouter_key", ""), config.get("openrouter_vision_model", ""))
        return describe_batch_with_key_rotation(batch, question, store.next_key,
            lambda items, prompt, key: describe_media_batch(items, prompt, key,
                config.get("gemini_vision_model")), key_cycle=store.key_cycle)

    for start in range(0, len(unique), 5):
        ready = []
        for index, item in enumerate(unique[start:start + 5], start):
            fallback = item.get("fallback_url")
            cover_only = bool(item.get("cover_only"))
            try:
                attachment = _download_legacy_media(item)
            except (OSError, ValueError) as exc:
                logger.warning("ticket_media_download_failed type=%s", type(exc).__name__)
                if not fallback:
                    continue
                try:
                    attachment = _download_legacy_media({"url": fallback, "kind": "image"})
                except (OSError, ValueError):
                    continue
                cover_only = True
            ready.append((index, attachment, cover_only, fallback))
        if not ready:
            continue

        def save(index: int, result, cover_only: bool) -> None:
            observation = result.description
            if observation:
                descriptions[index] = f"เห็นเฉพาะภาพปกวิดีโอ: {observation}" if cover_only else observation

        try:
            for (index, _, cover_only, _), result in zip(ready, describe([item[1] for item in ready])):
                save(index, result, cover_only)
        except Exception as exc:
            logger.warning("ticket_vision_failed batch=%s type=%s", start // 5 + 1, type(exc).__name__)
            if not any(attachment[1].startswith("video/") for _, attachment, _, _ in ready):
                continue
            for index, attachment, cover_only, fallback in ready:
                try:
                    if fallback and not cover_only:
                        attachment = _download_legacy_media({"url": fallback, "kind": "image"})
                        cover_only = True
                    elif len(ready) == 1:
                        continue
                    save(index, describe([attachment])[0], cover_only)
                except Exception as retry_error:
                    logger.warning("ticket_vision_item_failed type=%s", type(retry_error).__name__)
    return descriptions


def _extract_order_number(text: str) -> str:
    upper = text.upper()
    labeled = re.search(r"(?:เลข(?:ที่)?(?:ออเดอร์|คำสั่งซื้อ)?|ORDER(?:\s*(?:NO\.?|NUMBER))?)\s*[:#-]?\s*([A-Z0-9-]{8,24})(?![A-Z0-9-])", upper)
    if labeled and any(char.isdigit() for char in labeled.group(1)):
        return labeled.group(1)
    match = re.search(r"(?<![A-Z0-9-])(?:\d{6}[A-Z0-9]{8}|ORDER-\d+)(?![A-Z0-9-])", upper)
    return match.group(0) if match else ""


# A photo sent alone answers what the shop asked for in this time. After that it starts a new subject.
PHOTO_CONTINUES_CHAT = timedelta(days=7)


def _asks_nothing(text: str) -> bool:
    return not text or bool(re.fullmatch(
        r"(?:แบบนี้|อันนี้|ตัวนี้|รูปนี้|คลิปนี้|นี่)[\sๆ]*(?:ครับ|ค่ะ|คะ|นะครับ|นะคะ)?[.!?]*", text))


def _attachment_question(text: str, history: list[dict[str, Any]], has_evidence: bool) -> tuple[str, dict[str, Any]]:
    if not has_evidence or not _asks_nothing(text):
        return text, {}
    question, turn = pending_evidence_question(history)
    return question or text, turn


def _is_order_followup(question: str) -> bool:
    return bool(re.search(r"ออเดอร์|คำสั่งซื้อ|พัสดุ|จัดส่ง|ส่งถึง|ส่งด่วน|ตรวจประกัน|ตรวจสอบประกัน", question, re.I))


def _commerce_shop_name(scope, legacy_shop_name=""):
    alias = scope.get("commerce_shop_name")
    if alias or scope.get("code_81") or scope["platform"] != "shopee":
        return alias or ""
    alias = legacy_shop_name or legacy_data.resolve_legacy_shop_name(scope["platform"], scope["shop_id"])
    return alias if alias and legacy_data.shop_alias_is_unique(scope["platform"], scope["shop_id"], alias) else ""


def _unresolved_card_reason(missing_item_ids: list[str], identified_ids: set[str]) -> str:
    """item_id_not_found only when the marketplace lookup itself found no listing for an ID."""
    return ("item_id_not_found" if any(item_id not in identified_ids for item_id in missing_item_ids)
            else "card_not_in_shop_kb")


def _variant_choice_reply(options: list[str], unresolved_item_ids: list[str]) -> dict[str, Any]:
    listed = "\n".join(f"- {name}" for name in options[:10])
    return _finalize_handoff_reply({
        "status": "answered", "bot_status": "answered", "intent": "product_info",
        "reason": "product_card_variant_choice",
        "answer": f"สินค้านี้มีหลายรุ่นครับ\n{listed}\nไม่ทราบว่าสนใจรุ่นไหนครับ",
        "handoff_required": False, "product_cards": [], "sources": [],
        "variant_options": options[:10], "unresolved_item_ids": unresolved_item_ids,
    })


def _listing_models(title: str, variations: dict[str, str], model_id: str, reviewed: list[str],
                    products: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """KB models one listing sells, and the ones to ask about when the KB lacks part of the listing.

    A variation label starts with the model it sells; what follows is a colour or a bundled extra.
    """
    chosen = find_card_models(variations.get(model_id, ""), title, products)
    if chosen and chosen[0][0] == 0:
        return list(dict.fromkeys(name for _, name in chosen))[:10], []
    in_title = reviewed or [name for _, name in find_card_models(title, title, products)]
    sold = [] if model_id else [[name for start, name in find_card_models(label, title, products) if start == 0]
                                for label in variations.values()]
    names = list(dict.fromkeys([*in_title, *(name for found in sold for name in found)]))[:10]
    return (names, []) if in_title or all(sold) else ([], names)


def _resolve_shop_cards(scope, legacy_shop_name, item_ids, item_names, products, *,
                        model_ids=None, customer_text="", details=None):
    """Mongo supplies scoped listing names. Only this shop's KB supplies product facts.

    model_ids (aligned with item_ids) names the variation a variation card picked;
    customer_text may name one model a combined listing sells. details, when given,
    receives the IDs Mongo found and the KB models each unresolved listing sells.
    """
    identities = {}
    lookup_ids = list(dict.fromkeys(item_id for item_id in item_ids if item_id))
    if lookup_ids:
        try:
            alias = _commerce_shop_name(scope, legacy_shop_name)
            if alias:
                if scope["platform"] == "shopee":
                    identities = legacy_data.product_identities_by_ids(lookup_ids, alias)
                else:
                    identities = legacy_data.product_identities_by_ids(lookup_ids, alias, platform=scope["platform"])
        except Exception as exc:
            logger.warning("card_identity_lookup_failed type=%s", type(exc).__name__)

    rows, unresolved = [], []
    for index in range(max(len(item_ids), len(item_names))):
        item_id = str(item_ids[index]) if index < len(item_ids) else ""
        payload_name = str(item_names[index] or "") if index < len(item_names) else ""
        identity = identities.get(item_id, {})
        mongo_name = str(identity.get("name") or "")
        title = mongo_name if item_id else payload_name
        model_id = str(model_ids[index] or "") if model_ids and index < len(model_ids) else ""
        reviewed = []
        if mongo_name and scope["platform"] == "shopee":
            for product in products:
                source = product.get("source") or {}
                verified = source.get("verified_shopee_card_titles")
                shop_titles = verified.get(scope["shop_id"]) if isinstance(verified, dict) else None
                if isinstance(shop_titles, dict) and shop_titles.get(item_id) == mongo_name and product.get("name"):
                    reviewed.append(product["name"])
        variations = identity.get("models")
        names, options = _listing_models(title, variations if isinstance(variations, dict) else {}, model_id,
                                         reviewed, products)
        if not names and item_id:
            id_matches = [product for product in products if any(
                str(value).strip() == item_id for value in
                (product.get("item_ids") if isinstance(product.get("item_ids"), (list, tuple, set))
                 else [product.get("item_ids")]))]
            names = match_catalog_products(mongo_name or payload_name, id_matches, item_id=item_id)
        if not names and len(options) > 1 and customer_text:
            # The customer named one of the models this combined listing sells.
            names = match_catalog_products(customer_text, [product for product in products
                                                           if product.get("name") in options])
            names = names if len(names) == 1 else []
        if not names:
            unresolved.append(item_id or payload_name)
            if details is not None and len(options) > 1:
                details.setdefault("variant_options", {})[item_id] = sorted(options)
        rows.extend({"item_id": item_id, "name": name, "product_name": name} for name in names)
    if details is not None:
        details["identified"] = {item_id for item_id in identities if identities[item_id].get("name")}
    return rows, unresolved


def _client_history(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Conversation turns sent by a test page, in the shape the engine reads."""
    history: list[dict[str, Any]] = []
    for turn in turns[-24:]:
        content = str(turn.get("content") or turn.get("text") or "").strip()
        if not content:
            continue
        role = "assistant" if str(turn.get("role") or "").casefold() in {"assistant", "model", "bot"} else "user"
        safe_turn: dict[str, Any] = {"role": role, "content": content[:4000]}
        for key in ("product_name", "product_names", "card_title", "card_product_names", "vision_descriptions"):
            if key in turn:
                safe_turn[key] = turn[key]
        if turn.get("image_desc") and not safe_turn.get("vision_descriptions"):
            safe_turn["vision_descriptions"] = [str(turn["image_desc"])]
        history.append(safe_turn)
    return history


def _answer_legacy_message(request: TicketAnswerRequest) -> dict[str, Any]:
    scope, knowledge = _global_answer_context(request.platform, request.shop_id)
    reply = _answer_scoped_legacy_message(request, scope, knowledge)
    return {**reply, "platform": scope["platform"], "shop_id": scope["shop_id"]}


def _answer_scoped_legacy_message(request: TicketAnswerRequest, scope: dict[str, Any],
                                  knowledge: dict[str, Any]) -> dict[str, Any]:
    shop_id = scope["shop_id"]
    try:
        message = legacy_data.get_inbound_message(request.conversation_id, request.message_id,
            shop_id, scope["platform"], [scope])
    except Exception as exc:
        logger.warning("ticket_message_read_failed type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="legacy_message_unavailable")
    if not message:
        raise HTTPException(status_code=404, detail="inbound_message_not_found")
    conversation = legacy_data.get_conversation(request.conversation_id, shop_id,
                                               scope["platform"], [scope])
    if not conversation:
        raise HTTPException(status_code=404, detail="conversation_not_found_for_shop")
    legacy_shop_name = str(conversation.get("legacy_shop_name") or "")
    event = message["event"]
    if event.message_type == "seller_broadcast":
        # The shop's own broadcast mirrored as role=user; the console skips source=no_reply.
        return {"status": "no_reply", "bot_status": "no_reply", "source": "no_reply", "intent": "platform_event",
                "reason": "seller_broadcast", "answer": "", "handoff_required": False,
                "conversation_id": request.conversation_id, "message_id": request.message_id,
                "history_pair_count": 0, "image_description": "", "product_cards": [], "sources": []}
    references = card_references(event)
    current_card_ids = [item_id for item_id, _ in references if item_id]
    is_product_card_event = bool(references) or event.message_type in {"item", "variation_card"}
    card_only = is_product_card_event and not event.text
    plain_ids = event.metadata.get("plain_item_ids") is True
    order_reference = event.order_sn or _extract_order_number(event.text) or None
    active_text = event.text
    question = ("ช่วยแนะนำสินค้าจากรหัสที่ส่งมา" if plain_ids else event.text or
                ("ช่วยดูสินค้าจากการ์ดนี้" if is_product_card_event else
                 "[ลูกค้าส่งภาพหรือวิดีโอโดยไม่ได้ระบุคำถาม]" if message.get("media") else ""))
    if event.message_type == "faq_liveagent":
        return _finalize_handoff_reply({"status": "handoff_required", "bot_status": "handoff_mock", "intent": "store_support",
                "reason": "customer_requested_agent", "answer": "ลูกค้าขอคุยกับเจ้าหน้าที่ครับ",
                "handoff_required": True, "handoff_reason": "customer_requested_agent",
                "conversation_id": request.conversation_id, "message_id": request.message_id,
                "history_pair_count": 0, "image_description": "", "product_cards": [], "sources": []})
    if event.message_type in {"notification", "rating_card"} and not question:
        return {"status": "answered", "bot_status": "answered", "intent": "platform_event",
                "reason": f"{event.message_type}_received",
                "answer": "ได้รับข้อมูลแล้วครับ มีอะไรให้ช่วยดูต่อได้เลยครับ",
                "handoff_required": False, "conversation_id": request.conversation_id,
                "message_id": request.message_id, "history_pair_count": 0,
                "image_description": "", "product_cards": [], "sources": []}
    if event.message_type == "unknown":
        return _finalize_handoff_reply({"status": "handoff_required", "bot_status": "need_model", "intent": "unknown",
                "reason": "unsupported_input_type", "answer": "รูปแบบข้อความนี้ยังอ่านไม่ครบครับ ขอให้เจ้าหน้าที่ช่วยดูต่อ",
                "handoff_required": True, "handoff_reason": "unsupported_input_type",
                "conversation_id": request.conversation_id, "message_id": request.message_id,
                "history_pair_count": 0, "image_description": "", "product_cards": [], "sources": []})

    try:
        history = _client_history(request.history) if request.history is not None else legacy_data.history_for_conversation(
            request.conversation_id, shop_id,
            scope["platform"], legacy_shop_name, before=message.get("history_before") or message.get("created_timestamp"),
            before_id=message.get("history_before_id") or request.message_id, max_pairs=5)
        if message.get("media") and event.message_type != "sticker" and _asks_nothing(event.text):
            sent_at = message.get("created_timestamp")
            history = history[next((index for index, turn in enumerate(history) if turn.get("role") == "user" and (
                not sent_at or not turn.get("sent_at") or sent_at - turn["sent_at"] <= PHOTO_CONTINUES_CHAT)),
                len(history)):]
        catalog_products = knowledge["products"]
        for turn in history:
            if turn.get("role") != "user":
                continue
            raw_cards = [card for card in (turn.get("card_context") or []) if isinstance(card, dict)]
            if raw_cards:
                raw_ids = [card.get("item_id") or "" for card in raw_cards]
                raw_names = [card.get("name") or "" for card in raw_cards]
                for item_id in turn.get("card_item_ids") or []:
                    if item_id not in raw_ids:
                        raw_ids.append(item_id)
                        raw_names.append("")
            else:
                raw_ids = turn.get("card_item_ids") or []
                raw_names = turn.get("card_product_names") or turn.get("product_names") or []
            rows, unresolved = _resolve_shop_cards(scope, legacy_shop_name, raw_ids, raw_names, catalog_products)
            kb_names = list(dict.fromkeys(row["product_name"] for row in rows))
            if unresolved:
                turn["unresolved_card"] = True
            turn["product_name"] = kb_names[0] if len(kb_names) == 1 else None
            turn["product_names"] = kb_names
            turn["card_product_names"] = kb_names
            turn["card_title"] = kb_names[0] if len(kb_names) == 1 else ""
            if isinstance(turn.get("product_scope"), dict):
                turn["product_scope"]["product_names"] = kb_names
        prior_users = [turn for turn in history if turn.get("role") == "user"]
        for turn in prior_users[-2:]:
            names = turn.get("card_product_names") or turn.get("product_names") or []
            turn["product_scope"] = {"question": turn.get("content", ""), "product_names": names[:10]}
        media = message.get("media") or []
        previous_user = prior_users[-1] if prior_users else {}
        previous_media = previous_user.get("media") or [] if previous_user.get("pending") else []
        if (plain_ids or event.message_type == "text") and re.fullmatch(r"[0-9]{8,24}", event.text):
            prior_question, prior_turn = pending_evidence_question(history)
            if _is_order_followup(prior_question) or prior_turn.get("awaiting_order"):
                order_reference, active_text = event.text, ""
                plain_ids, is_product_card_event, references, current_card_ids = False, False, [], []
        evidence_event = (is_product_card_event and not plain_ids or bool(media or previous_media) or
                          event.message_type in {"image", "image_with_text", "video", "order"} or bool(order_reference))
        active_text, pending_turn = _attachment_question(
            "" if order_reference == active_text or (order_reference and _extract_order_number(active_text) == order_reference
                and re.fullmatch(r"(?:เลข(?:ที่)?(?:ออเดอร์|คำสั่งซื้อ)|order(?:\s+no\.?)?)?\s*[:#-]?\s*[A-Za-z0-9-]+", active_text, re.I)) else active_text,
            history, evidence_event)
        if active_text:
            question = active_text
        if not order_reference:
            order_reference = pending_turn.get("order_sn")
            if not order_reference and previous_user.get("pending") and _is_order_followup(active_text):
                order_reference = previous_user.get("order_sn")
        card_only = is_product_card_event and not active_text and not (media or order_reference)
        card_model_ids = event.metadata.get("card_model_ids") or {}
        card_details: dict[str, Any] = {}
        listings, unresolved_cards = _resolve_shop_cards(
            scope, legacy_shop_name, [item_id for item_id, _ in references],
            [name for _, name in references], catalog_products,
            model_ids=[card_model_ids.get(item_id, "") for item_id, _ in references],
            customer_text=active_text, details=card_details)
        resolved_ids = {row["item_id"] for row in listings}
        missing_item_ids = [item_id for item_id in current_card_ids if item_id not in resolved_ids]
        variant_options = next((card_details["variant_options"][item_id] for item_id in missing_item_ids
                                if item_id in card_details.get("variant_options", {})), None)
        if card_only and not listings:
            reply = (_variant_choice_reply(variant_options, missing_item_ids) if variant_options
                     else _unresolved_card_greeting(missing_item_ids))
            return {**reply,
                    "conversation_id": request.conversation_id, "message_id": request.message_id,
                    "history_pair_count": min(5, (len(history) + 1) // 2),
                    "image_description": "", "image_descriptions": []}
        vision_question = active_text or (
            "ตีความว่าสติกเกอร์นี้สื่ออะไร เพื่อใช้ตอบตามบริบท" if event.message_type == "sticker" else question)
        if active_text:
            media = [*media, *previous_media]
        vision_descriptions = ([] if event.message_type == "sticker"
                               else _describe_legacy_media(media, vision_question))
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("ticket_context_read_failed type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="legacy_context_unavailable")

    unresolved_card_reason = None
    if unresolved_cards and not listings and (active_text or plain_ids):
        unresolved_card_reason = _unresolved_card_reason(missing_item_ids, card_details.get("identified", set()))
        if pending_turn and not plain_ids:
            unresolved_card_reason = "card_product_unverified"
    if unresolved_card_reason and plain_ids:
        reason = unresolved_card_reason
        return _finalize_handoff_reply({"status": "handoff_required", "bot_status": "handoff_mock",
                "intent": "product_info", "reason": reason,
                "answer": "ผมยังยืนยันสินค้าจากรายการของร้านนี้ไม่ได้ครับ ขอให้เจ้าหน้าที่ช่วยตรวจสอบก่อน",
                "handoff_required": True, "handoff_reason": reason,
                "conversation_id": request.conversation_id, "message_id": request.message_id,
                "history_pair_count": min(5, (len(history) + 1) // 2), "image_description": "",
                "unresolved_item_ids": missing_item_ids, "product_cards": [], "sources": []})

    scoped_store = _ShopKnowledgeStore(
        store, knowledge, scope,
        request.persona.model_dump() if request.persona is not None else None,
    )
    shop_engine = ProductChatEngine(store=scoped_store)
    customer_id = str(conversation.get("customer_id") or "").strip()

    def commerce_lookup(intent: str, product_names: list[str], card_context: list[dict[str, Any]],
                        product_mentions: list[str] | None = None) -> dict[str, Any]:
        if intent in {"order_status", "shipping_policy", "order_card", "external_purchase"}:
            order_sn = order_reference or _extract_order_number(question)
            if not order_sn:
                for turn in reversed(history):
                    if turn.get("role") == "user":
                        order_sn = str(turn.get("order_sn") or "")
                        if not order_sn and "การ์ดคำสั่งซื้อ" in str(turn.get("content") or ""):
                            order_sn = _extract_order_number(str(turn.get("content") or ""))
                        if order_sn:
                            break
            if intent in {"order_card", "external_purchase"} and not order_sn:
                return {"order_reference": ""}
            if intent == "shipping_policy" and not order_sn:
                return {}
            platform = scope["platform"]
            if not customer_id or platform not in {"shopee", "tiktok"}:
                return {"unavailable": True, "order_reference": order_sn}
            if platform == "shopee" and not legacy_shop_name and not scope.get("commerce_shop_name"):
                return {"unavailable": True, "order_reference": order_sn}
            alias = _commerce_shop_name(scope, legacy_shop_name)
            if not alias:
                return {"unavailable": True, "order_reference": order_sn}
            if platform == "tiktok":
                if not order_sn:
                    return {"unavailable": True, "order_reference": ""}
                order = legacy_data.find_order_by_id(platform, alias, order_sn, customer_id=customer_id)
                if not order:
                    return {"orders": [], "order_reference": order_sn}
                status = str(order.get("status") or "")
                return {"orders": [{"order_sn": order["order_id"], "order_status": legacy_data._status_label(status),
                                    "order_status_raw": status, "items": order["items"],
                                    "shipping_carrier": order.get("shipping_carrier") or ""}],
                        "order_reference": order_sn}
            if order_sn:
                order = legacy_data.find_customer_order(customer_id, alias, order_sn)
                return {"orders": [order] if order else [], "order_reference": order_sn}
            if intent == "order_status":
                orders = legacy_data.list_customer_orders(customer_id, alias, limit=10)
                return {"orders": orders, "needs_clarification": len(orders) > 1}
            return {}
        if intent in {"stock_availability", "troubleshooting"}:
            return {"unavailable": True}
        return {}

    if not question:
        question = ("สติกเกอร์จากลูกค้า" if event.message_type == "sticker"
                    else "ช่วยอ่านข้อความที่ส่งมาและตอบในขอบเขตข้อมูลร้านนี้")
    if event.message_type == "sticker":
        question = event.text or "สติกเกอร์จากลูกค้า"
    event_options = {}
    if unresolved_cards:
        event_options["partial_card"] = True
    event_options["order_reference"] = order_reference
    if unresolved_card_reason:
        event_options["unresolved_card_reason"] = unresolved_card_reason
    try:
        reply = shop_engine.answer(question, history=history,
            product_name=listings[0].get("product_name") if len(listings) == 1 else None,
            card_context=listings, vision_evidence=vision_descriptions,
            commerce_lookup=commerce_lookup, store_label=scope["shop_name"],
            intent_hint=("card_followup" if card_only
                         else "order_card" if event.message_type == "order" and not active_text
                         else "sticker" if event.message_type == "sticker"
                         else "video_received" if not active_text and (
                             event.message_type == "video" or any(item.get("kind") == "video" for item in media))
                         else "media_received" if (media or event.message_type in {"image", "image_with_text", "video"}) and not active_text
                         else None), **event_options)
    except Exception as exc:
        logger.warning("ticket_answer_failed type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="answer_engine_unavailable")
    bot_status = str(reply.get("status") or "handoff_mock")
    handoff_required = (reply.get("handoff_required") is True
                        or bot_status in {"handoff_mock", "escalated", "temporarily_unavailable", "key_required"}
                        or (bot_status == "need_model" and reply.get("reason") == "vision_unavailable")
                        or reply.get("handoff_sent") is True)
    reply.update({"bot_status": bot_status, "status": "handoff_required" if handoff_required else bot_status,
                  "handoff_required": handoff_required,
                  "handoff_reason": (reply.get("handoff_reason") or reply.get("reason")) if handoff_required else None,
                  "conversation_id": request.conversation_id, "message_id": request.message_id,
                  "history_pair_count": min(5, (len(history) + 1) // 2),
                  "image_description": "\n".join(value for value in vision_descriptions if value),
                  "image_descriptions": vision_descriptions,
                  "unresolved_item_ids": missing_item_ids})
    return _finalize_handoff_reply(reply)


@app.get("/api/tickets/shops")
def ticket_shops(admin: dict = Depends(current_admin)) -> dict[str, Any]:
    try:
        scopes = store.shop_scopes()
        return {"shops": [{key: scope[key] for key in ("platform", "platform_name", "shop_id", "shop_name", "files")}
                           for scope in scopes]}
    except Exception as exc:
        logger.warning("ticket_shops_unavailable type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="shop_scope_unavailable")


@app.get("/api/tickets/conversations")
def ticket_conversations(platform: str = Query(..., min_length=1, max_length=50),
                         shop_id: str = Query(..., min_length=1, max_length=100),
                         q: str = Query(default="", max_length=100),
                         page: int = Query(default=1, ge=1), limit: int = Query(default=60, ge=1, le=100),
                         admin: dict = Depends(current_admin)) -> dict[str, Any]:
    try:
        scopes = store.shop_scopes()
        return legacy_data.list_conversations(allowed_shops=scopes, query=q, shop_id=shop_id,
                                              platform=platform, page=page, limit=limit)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("ticket_conversations_unavailable type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="legacy_conversations_unavailable")


@app.get("/api/tickets/conversations/{conversation_id}/messages")
def ticket_messages(conversation_id: str, platform: str = Query(..., min_length=1, max_length=50),
                    shop_id: str = Query(..., min_length=1, max_length=100),
                    before_at: str | None = Query(default=None, max_length=80),
                    before_id: str | None = Query(default=None, max_length=200),
                    limit: int = Query(default=100, ge=1, le=100),
                    admin: dict = Depends(current_admin)) -> dict[str, Any]:
    _shop_context(platform, shop_id)
    try:
        return legacy_data.list_messages(conversation_id, shop_id, platform,
            [{"platform": platform.casefold(), "shop_id": shop_id,
              "shop_name": store.resolve_shop_scope(platform, shop_id)["shop_name"]}],
            before_at=before_at, before_id=before_id, limit=limit)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("ticket_messages_unavailable type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="legacy_messages_unavailable")


@app.get("/api/tickets/conversations/{conversation_id}/details")
def ticket_conversation_details(conversation_id: str, platform: str = Query(..., min_length=1, max_length=50),
                                shop_id: str = Query(..., min_length=1, max_length=100),
                                admin: dict = Depends(current_admin)) -> dict[str, Any]:
    scope, _ = _shop_context(platform, shop_id)
    try:
        conversation = _ticket_conversation(conversation_id, shop_id, scope["platform"], [scope])
        orders, orders_unavailable = [], True
        return {"conversation": conversation, "shop": {key: scope[key] for key in
                ("platform", "platform_name", "shop_id", "shop_name")},
                "orders": orders, "orders_unavailable": orders_unavailable}
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("ticket_details_unavailable type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="legacy_customer_details_unavailable")


@app.post("/api/tickets/answer")
def ticket_answer(request: TicketAnswerRequest, admin: dict = Depends(current_admin)) -> dict[str, Any]:
    return _answer_legacy_message(request)


def _engine_bearer(authorization: str | None) -> str:
    supplied = authorization or ""
    return supplied[7:].strip() if supplied[:7].lower() == "bearer " else ""


def _authorize_engine_request(authorization: str | None) -> None:
    bearer = _engine_bearer(authorization)
    expected = os.getenv("LEGACY_ENGINE_TOKEN", "")
    if expected and len(expected) >= MIN_SECRET_LENGTH and hmac.compare_digest(expected, bearer):
        return
    signing_secret = os.getenv("CHATBLACKSHARK_TOKEN_SIGNING_SECRET", "")
    if signing_secret and verify_engine_access_token(bearer, signing_secret):
        return
    raise HTTPException(status_code=401, detail="legacy_engine_unauthorized")


@app.post("/api/engine/token")
def issue_engine_token(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    issuer_secret = os.getenv("CHATBLACKSHARK_TOKEN_ISSUER_SECRET", "")
    signing_secret = os.getenv("CHATBLACKSHARK_TOKEN_SIGNING_SECRET", "")
    if len(issuer_secret) < MIN_SECRET_LENGTH:
        raise HTTPException(status_code=503, detail="engine_token_issuer_not_configured")
    if len(signing_secret) < MIN_SECRET_LENGTH:
        raise HTTPException(status_code=503, detail="engine_token_signing_not_configured")
    bearer = _engine_bearer(authorization)
    if not bearer or not hmac.compare_digest(issuer_secret, bearer):
        raise HTTPException(status_code=401, detail="engine_token_issuer_unauthorized")
    return {"access_token": issue_engine_access_token(signing_secret),
            "token_type": "Bearer", "expires_in": ACCESS_TOKEN_TTL_SECONDS}


@app.post("/api/engine/answer")
def legacy_engine_answer(request: LegacyEngineAnswerRequest,
                         authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _authorize_engine_request(authorization)
    reply = _answer_legacy_message(request)
    source = "no_reply" if reply.get("source") == "no_reply" else "chatblackshark"
    return {**reply, "source": source, "products": reply.get("product_cards") or [],
            "image_desc": reply.get("image_description") or "", "request_id": request.request_id}


@app.post("/api/engine/test-answer")
def legacy_engine_test_answer(request: LegacyEngineTestAnswerRequest,
                              authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """Run the same scoped v4 answer engine for test pages without a legacy message row, and show its steps."""
    _authorize_engine_request(authorization)
    started = time.perf_counter()
    with record_steps() as steps:
        reply = _answer_test_question(request)
        add_step("result", time.perf_counter(), output={
            **(reply.get("intent_analysis") or {}),
            **{key: reply.get(key) for key in ("status", "reason", "handoff_required", "handoff_reason")}})
    return {**reply, **step_totals(steps, started)}


def _answer_test_question(request: LegacyEngineTestAnswerRequest) -> dict[str, Any]:
    started = time.perf_counter()
    scope, knowledge = _global_answer_context(request.platform, request.shop_id)
    add_step("shop_data", started, input={"platform": request.platform, "shop_id": request.shop_id},
             output={"shop_name": scope.get("shop_name"), "products": len(knowledge.get("products", [])),
                     "faqs": len(knowledge.get("faqs", []))})
    shop_identity = {"platform": scope["platform"], "shop_id": scope["shop_id"]}
    item_ids = {str(item_id).strip() for item_id in request.item_ids}
    customer_question = re.sub(r"\[สินค้า:\s*([0-9]+)\s*\]",
                               lambda match: "" if match[1] in item_ids else match[0],
                               request.question).strip()
    history = _client_history(request.history)

    explicit_order = (request.order_sn or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9-]{8,24}", explicit_order) or not any(c.isdigit() for c in explicit_order):
        explicit_order = ""
    order_reference = explicit_order or _extract_order_number(customer_question) or None
    has_card = bool(request.item_ids or request.item_names)
    customer_question, pending_turn = _attachment_question(
        customer_question, history, has_card or bool(request.images) or bool(order_reference))
    card_only = not customer_question and has_card and not request.images
    order_only = not customer_question and bool(order_reference) and not (has_card or request.images)
    question = customer_question or ("ช่วยดูสินค้าจากการ์ดนี้" if card_only else
        "ช่วยดูภาพหรือวิดีโอที่ส่งมา" if request.images else
        "การ์ดคำสั่งซื้อจากลูกค้า" if order_only else "")
    if not question:
        raise HTTPException(status_code=422, detail="question_required")

    vision_descriptions = _describe_legacy_media(
        [{"url": url, "type": "image"} for url in request.images if url], question
    ) if request.images else []
    catalog = knowledge.get("products", [])
    card_details: dict[str, Any] = {}
    started = time.perf_counter()
    kb_card_rows, unmatched_ids = _resolve_shop_cards(
        scope, "", request.item_ids, request.item_names, catalog,
        customer_text=customer_question, details=card_details)
    if has_card:
        add_step("product_card", started, input={"item_ids": request.item_ids, "item_names": request.item_names},
                 output={"matched": [row.get("product_name") for row in kb_card_rows], "not_matched": unmatched_ids})
    unresolved_card_reason = (
        ("card_product_unverified" if pending_turn else "card_not_in_shop_kb")
        if unmatched_ids and not kb_card_rows and customer_question else None
    )
    variant_options = next((card_details["variant_options"][item_id] for item_id in unmatched_ids
                            if item_id in card_details.get("variant_options", {})), None)
    if card_only and not kb_card_rows:
        reply = (_variant_choice_reply(variant_options, unmatched_ids) if variant_options
                 else _unresolved_card_greeting(unmatched_ids))
        return {**reply, **shop_identity,
                "source": "chatblackshark", "products": [],
                "image_description": "", "image_descriptions": [], "image_desc": ""}

    def commerce_lookup(intent: str, product_names: list[str], card_context: list[dict[str, Any]],
                        product_mentions: list[str] | None = None) -> dict[str, Any]:
        if intent in {"order_status", "stock_availability", "external_purchase"}:
            return {"unavailable": True}
        return {}

    try:
        scoped_store = _ShopKnowledgeStore(
            store, knowledge, scope,
            request.persona.model_dump() if request.persona is not None else None,
        )
        scoped_engine = ProductChatEngine(store=scoped_store)
        reply = scoped_engine.answer(
            question, history=history, product_name=kb_card_rows[0]["product_name"] if len(kb_card_rows) == 1 else None,
            card_context=kb_card_rows, vision_evidence=vision_descriptions,
            commerce_lookup=commerce_lookup, store_label=str(scope.get("shop_name") or "ร้านนี้"),
            intent_hint="card_followup" if card_only else "order_card" if order_only else None,
            partial_card=bool(unmatched_ids),
            order_reference=order_reference, unresolved_card_reason=unresolved_card_reason,
        )
    except Exception as exc:
        logger.warning("engine_test_answer_failed type=%s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="answer_engine_unavailable")

    bot_status = str(reply.get("status") or "handoff_mock")
    handoff_required = (reply.get("handoff_required") is True
        or bot_status in {"handoff_mock", "escalated", "temporarily_unavailable", "key_required"}
        or (bot_status == "need_model" and reply.get("reason") == "vision_unavailable")
        or reply.get("handoff_sent") is True)
    cards = reply.get("products") if isinstance(reply.get("products"), list) else []
    return _finalize_handoff_reply({**reply, **shop_identity,
        "source": "chatblackshark", "products": cards, "product_cards": cards,
        "bot_status": bot_status, "status": "handoff_required" if handoff_required else bot_status,
        "handoff_required": handoff_required,
        "handoff_reason": (reply.get("handoff_reason") or reply.get("reason")) if handoff_required else None,
        "image_description": "\n".join(value for value in vision_descriptions if value),
        "image_descriptions": vision_descriptions,
        **({"unresolved_item_ids": unmatched_ids} if unresolved_card_reason else {}),
        "image_desc": "\n".join(value for value in vision_descriptions if value)})


class PreferencesRequest(BaseModel):
    bubble_color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    chat_text_size: Literal["small", "medium", "large"]
    theme_preference: Literal["light", "dark"]


@app.get("/api/admin/dashboard")
def admin_dashboard(admin: dict = Depends(current_admin)) -> dict:
    try:
        return store.admin_action(admin["token"], "dashboard")
    except Exception:
        raise HTTPException(status_code=503, detail="dashboard_unavailable")


@app.get("/api/admin/preferences")
def get_admin_preferences(admin: dict = Depends(current_admin)) -> dict:
    try:
        return store.admin_action(admin["token"], "get_preferences")
    except Exception:
        raise HTTPException(status_code=503, detail="preferences_unavailable")


@app.post("/api/admin/preferences")
def save_admin_preferences(request: PreferencesRequest, admin: dict = Depends(current_admin)) -> dict:
    try:
        return store.admin_action(admin["token"], "save_preferences", request.model_dump())
    except Exception:
        raise HTTPException(status_code=503, detail="preferences_save_failed")


@app.get("/api/admin/logs")
def admin_logs(limit: int = Query(default=50, ge=1, le=100),
               action: str | None = Query(default=None, max_length=100),
               admin: dict = Depends(current_admin)) -> dict:
    try:
        rows = store.admin_action(admin["token"], "list_logs", {"limit": limit, "action": action or ""})
        return {"logs": rows}
    except Exception:
        raise HTTPException(status_code=503, detail="logs_unavailable")


@app.post("/api/chat")
def chat(request: ChatRequest, chat_guest: str | None = Cookie(default=None)) -> dict:
    event = normalize_chat_input(request.event, request.question)
    plain_item_ids = event.metadata.get("plain_item_ids") is True
    references = card_references(event)
    is_product_card_event = bool(references) or event.message_type in {"item", "variation_card"}
    question = ("ช่วยแนะนำสินค้าจากรหัสที่ส่งมา" if plain_item_ids else
                event.text or ("ช่วยดูสินค้าจากการ์ดนี้" if is_product_card_event else ""))
    if not question and not request.attachment_ids and event.message_type not in (
            "faq_liveagent", "sticker", "notification", "order", "rating_card", "unknown"):
        raise HTTPException(status_code=422, detail="question must not be blank")

    if request.product_name and request.model_name:
        raise HTTPException(status_code=422, detail="Select either product_name or model_name")
    session_id = valid_session(request.session_id or "")
    turn_id = (request.request_id or "").strip() or secrets.token_hex(16)
    try:
        guest = guest_or_401(chat_guest)
        prior = store.chat_action(guest, "load_session", session_id)
    except urllib.error.HTTPError as exc:
        if exc.code == 400:
            raise HTTPException(status_code=404, detail="chat_session_not_found")
        raise HTTPException(status_code=503, detail="chat_store_unavailable")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=503, detail="chat_store_unavailable")
    if request.request_id:
        completed = next((row.get("payload") for row in reversed(prior)
                          if row.get("role") == "assistant"
                          and isinstance(row.get("payload"), dict)
                          and row["payload"].get("request_id") == turn_id
                          and isinstance(row["payload"].get("answer"), str)), None)
        if completed:
            return completed
    platform = os.getenv("GLOBAL_PERSONA_PLATFORM", "shopee").strip().casefold()
    shop_id = os.getenv("GLOBAL_PERSONA_SHOP_ID", "1191420560").strip()
    scope, scoped_knowledge = _shop_context(platform, shop_id)
    scoped_store = _ShopKnowledgeStore(store, scoped_knowledge, scope)
    shop_engine = ProductChatEngine(store=scoped_store)
    history, product_scopes = recent_context(prior)
    active_text, _ = _attachment_question(event.text, history,
        (is_product_card_event and not plain_item_ids) or bool(request.attachment_ids) or event.message_type == "order")
    if active_text and not plain_item_ids:
        question = active_text
    card_only = is_product_card_event and not active_text and not request.attachment_ids
    is_item_event = is_product_card_event
    user_turns = [turn for turn in history if turn["role"] == "user"]
    for turn, product_scope in zip(user_turns[-2:], product_scopes):
        turn["product_scope"] = product_scope
    listings = []
    stored_cards: list[dict] = []
    stored_card_index = -1
    for index, row in enumerate(prior):
        if row.get("role") != "user":
            continue
        payload = row.get("payload") or {}
        cards = payload.get("product_cards") if isinstance(payload.get("product_cards"), list) else []
        if cards or payload.get("unresolved_item_ids"):
            stored_card_index = index
            stored_cards = [card for card in cards if isinstance(card, dict)]
    catalog_products = scoped_knowledge.get("products", [])
    if is_item_event:
        listings, unresolved_card_ids = _resolve_shop_cards(scope, "", [item_id for item_id, _ in references],
                                                           [name for _, name in references], catalog_products)
    else:
        unresolved_card_ids = []
    prior_card_context = []
    for card in stored_cards:
        prior_name = str(card.get("name") or card.get("product_name") or "")
        product_name = match_catalog_product(prior_name, catalog_products, item_id=card.get("item_id"))
        if not product_name and str(card.get("product_name") or "") in {row["name"] for row in catalog_products}:
            product_name = str(card["product_name"])
        if product_name:
            prior_card_context.append({"item_id": str(card.get("item_id") or "")[:100],
                                       "name": product_name, "product_name": product_name})
    latest_card_unresolved = stored_card_index >= 0 and bool(
        (prior[stored_card_index].get("payload") or {}).get("unresolved_item_ids"))
    current_card_context = ([{"item_id": str(row["item_id"]), "name": row["product_name"],
                              "product_name": row["product_name"]}
                             for row in listings if row.get("product_name")]
                            if is_item_event else [] if latest_card_unresolved else prior_card_context)
    card_models = list(dict.fromkeys(card["product_name"] for card in current_card_context if card.get("product_name")))
    product_anchor = None
    if not is_item_event:
        try:
            product_anchor = store.chat_action(guest, "product_anchor", session_id)
        except Exception:
            product_anchor = None
    anchored_name = None
    if stored_card_index >= 0 and not is_item_event:
        later_names = [row.get("payload", {}).get("product_name") for row in prior[stored_card_index + 1:]
                       if isinstance(row.get("payload"), dict) and row.get("payload", {}).get("product_name")]
        anchored_name = later_names[-1] if later_names else (card_models[0] if len(card_models) == 1 else None)
    elif len(card_models) == 1:
        anchored_name = card_models[0]
    elif not current_card_context and product_anchor:
        anchored_name = product_anchor.get("product_name")
    if not current_card_context and not anchored_name:
        last_reply = prior[-1] if prior and prior[-1].get("role") == "assistant" else {}
        last_name = (last_reply.get("payload") or {}).get("product_name")
        if last_name in {item["name"] for item in catalog_products}:
            anchored_name = last_name
    descriptions = [""] * len(request.attachment_ids)
    pending = []
    for index, attachment_id in enumerate(request.attachment_ids):
        attachment = store.chat_action(guest, "get_attachment", session_id, {"id": valid_session(attachment_id)})
        if not attachment:
            raise HTTPException(status_code=422, detail="attachment_not_found")
        if attachment["status"] == "complete":
            descriptions[index] = attachment["vision_description"]
            continue
        pending.append((index, attachment_id, attachment))
    for start in range(0, len(pending), 5):
        batch = pending[start:start + 5]
        try:
            media = [(store.media_bytes(item[2]["object_path"]), item[2]["mime_type"]) for item in batch]
            config = store.runtime_config()
            if config.get("provider") == "openrouter":
                results = describe_openrouter_batch(media, question, config["openrouter_key"],
                                                    config["openrouter_vision_model"])
            else:
                results = describe_batch_with_key_rotation(media, question, store.next_key,
                    lambda items, prompt, key: describe_media_batch(items, prompt, key,
                        config.get("gemini_vision_model")), key_cycle=store.key_cycle)
            for (index, attachment_id, _), result in zip(batch, results):
                store.chat_action(guest, "update_vision", session_id,
                    {"id": attachment_id, "status": "complete", "model": result.model, "description": result.description})
                descriptions[index] = result.description
        except Exception as exc:
            logger.warning("vision_batch_failed error_type=%s error_code=%s", type(exc).__name__, getattr(exc, "code", None))
            for index, attachment_id, _ in batch:
                store.chat_action(guest, "update_vision", session_id,
                    {"id": attachment_id, "status": "failed", "description": ""})
                descriptions[index] = "[ไม่สามารถอ่านภาพหรือวิดีโอได้]"
    product_cards = [{"item_id": item["item_id"], "name": item["product_name"],
                      "product_name": item["product_name"]}
                     for item in listings if item.get("product_name")]

    def public_chat_commerce_lookup(intent: str, product_names: list[str],
                                    card_context: list[dict[str, Any]],
                                    product_mentions: list[str] | None = None) -> dict[str, Any]:
        return {"unavailable": True} if intent in {"order_status", "stock_availability"} else {}

    user_content = request.question if plain_item_ids and request.question.strip() else question
    try:
        store.chat_action(guest, "save_message", session_id, {"role": "user", "content": user_content,
            "payload": {"message_type": event.message_type, "item_ids": list(event.item_ids),
                        "customer_text": event.text,
                        "request_id": turn_id,
                        "order_sn": event.order_sn, "media": list(event.media),
                        "attachment_ids": request.attachment_ids, "vision_descriptions": descriptions,
                        "product_cards": product_cards, "unresolved_item_ids": unresolved_card_ids,
                        "product_name": product_cards[0].get("product_name") if len(product_cards) == 1 else None,
                        "card_title": product_cards[0]["name"] if len(product_cards) == 1 else None,
                        "image_url": product_cards[0].get("image_url") if len(product_cards) == 1 else None}})
    except Exception:
        raise HTTPException(status_code=503, detail="chat_save_failed")
    if is_item_event:
        if card_only and not listings:
            reply = _unresolved_card_greeting(unresolved_card_ids)
        elif unresolved_card_ids and not listings:
            reply = {"status": "handoff_required", "intent": "product_info",
                     "reason": "card_not_in_shop_kb", "answer": "ผมยังยืนยันข้อมูลสินค้าจากรายการที่ส่งมาใน KB ของร้านนี้ไม่ได้ครับ ขอให้เจ้าหน้าที่ช่วยตรวจสอบก่อน",
                     "handoff_required": True, "handoff_reason": "card_not_in_shop_kb",
                     "unresolved_item_ids": unresolved_card_ids, "product_cards": []}
        elif listings:
            unique_models = list(dict.fromkeys(item.get("product_name") for item in listings if item.get("product_name")))
            for listing in listings:
                store.chat_action(guest, "save_product", session_id, {"item_id": listing["item_id"],
                    "product_name": listing.get("product_name"), "source": "customer_card",
                    "is_anchor": len(listings) == 1 or len(unique_models) == 1,
                    "card_snapshot": {"name": listing["product_name"]}})
            if plain_item_ids:
                question = "ช่วยสรุปชื่อสินค้าและจุดเด่นจากรายการสินค้าที่ส่งมา"
            reply = shop_engine.answer(question, product_name=unique_models[0] if len(unique_models) == 1 else None,
                                  history=history, session_id=session_id,
                                  vision_evidence=descriptions, card_context=current_card_context,
                                  commerce_lookup=public_chat_commerce_lookup,
                                  intent_hint="card_followup" if card_only else None,
                                  **({"partial_card": True} if unresolved_card_ids else {}))
            reply.update({"product_name": unique_models[0] if len(unique_models) == 1 else reply.get("product_name"),
                          "item_id": listings[0]["item_id"] if len(listings) == 1 else None,
                          "source_type": "supabase_catalog", "product_cards": product_cards})
        else:
            reply = {"status": "handoff_required", "intent": "product_info",
                     "reason": "item_id_not_found",
                     "answer": "ผมหาสินค้าจาก item_id ที่ส่งมาในรายการร้านไม่พบครับ ขอให้เจ้าหน้าที่ช่วยตรวจสอบก่อน",
                     "handoff_required": True, "handoff_reason": "item_id_not_found",
                     "unresolved_item_ids": list(event.item_ids)}
    elif event.message_type == "faq_liveagent":
        settings = store.chat_action(guest, "live_agent_settings", session_id)
        if settings.get("action") == "bot_reply" and question:
            reply = shop_engine.answer(question, history=history, session_id=session_id)
        else:
            record = store.escalate(session_id, "", question or "ลูกค้าขอคุยกับเจ้าหน้าที่", history)
            reply = {"status": "escalated" if record else "handoff_mock",
                     "reason": "customer_requested_agent",
                     "answer": "บันทึกคำขอให้เจ้าหน้าที่ตรวจสอบแล้วครับ" if record else "ยังบันทึกคำขอไม่ได้ครับ กรุณาลองอีกครั้ง",
                     "case_id": record.get("id") if record else None, "handoff_sent": False}
    elif event.message_type == "order" and not question:
        reply = shop_engine.answer("การ์ดคำสั่งซื้อจากลูกค้า", session_id=session_id,
                                   intent_hint="order_card", order_reference=event.order_sn)
    elif event.message_type == "sticker":
        reply = shop_engine.answer(event.text or "สติกเกอร์จากลูกค้า", history=history, session_id=session_id,
                                   vision_evidence=descriptions, intent_hint="sticker")
    elif event.message_type in ("notification", "rating_card") and not question:
        reply = {"status": "answered", "answer": "ได้รับข้อมูลแล้วครับ พิมพ์สิ่งที่อยากให้ช่วยดูต่อได้เลยครับ"}
    elif event.message_type == "unknown":
        reply = {"status": "handoff_required", "bot_status": "need_model", "intent": "unknown",
                 "reason": "unsupported_input_type",
                 "answer": "ผมยังอ่านรูปแบบข้อความนี้ไม่ครบครับ ขอให้เจ้าหน้าที่ช่วยดูต่อ",
                 "handoff_required": True, "handoff_reason": "unsupported_input_type"}
    else:
        if product_scopes and product_scopes[-1].get("category"):
            anchored_name = None
        reply = shop_engine.answer(question or "[ลูกค้าส่งภาพหรือวิดีโอโดยไม่ได้ระบุคำถาม]", product_name=request.product_name or anchored_name,
                              model_name=request.model_name, history=history, session_id=session_id,
                              vision_evidence=descriptions, card_context=current_card_context,
                              commerce_lookup=public_chat_commerce_lookup,
                              **({"order_reference": event.order_sn} if event.order_sn else {}),
                              **({"intent_hint": "media_received"} if request.attachment_ids and not question else {}))
    _finalize_handoff_reply(reply)
    try:
        reply["request_id"] = turn_id
        store.chat_action(guest, "save_message", session_id, {"role": "assistant",
            "content": reply.get("answer", ""), "payload": reply})
        if reply.get("product_name"):
            explicit = reply["product_name"].casefold() in question.casefold()
            store.chat_action(guest, "save_product", session_id, {
                "product_name": reply["product_name"],
                "source": "customer_text" if explicit else "bot_suggestion",
                "is_anchor": explicit})
    except Exception:
        raise HTTPException(status_code=503, detail="chat_save_failed")
    return reply


@app.get("/api/llm/keys")
def list_llm_keys(admin: dict = Depends(current_admin)) -> dict:
    try:
        return {"keys": store.list_keys(admin["token"])}
    except Exception:
        raise HTTPException(status_code=503, detail="key_store_unavailable")


@app.get("/api/llm/config")
def get_llm_config(admin: dict = Depends(current_admin)) -> dict:
    try:
        return store.llm_config_action("get_config", admin["token"])
    except Exception:
        raise HTTPException(status_code=503, detail="llm_config_unavailable")


@app.get("/api/llm/models")
def get_llm_models(provider: Literal["gemini", "openrouter"] = Query(...),
                   admin: dict = Depends(current_admin)) -> dict:
    try:
        return {"provider": provider, "models": store.model_catalog(provider)}
    except Exception:
        raise HTTPException(status_code=503, detail="model_catalog_unavailable")


@app.get("/api/llm/persona")
def get_llm_persona(admin: dict = Depends(current_admin)) -> dict:
    try:
        return store.persona_action("get_config", admin["token"])
    except Exception:
        raise HTTPException(status_code=503, detail="persona_unavailable")


@app.post("/api/llm/persona")
def save_llm_persona(request: PersonaRequest, admin: dict = Depends(current_admin)) -> dict:
    try:
        return store.save_persona(admin["token"], request.model_dump())
    except Exception:
        raise HTTPException(status_code=503, detail="persona_save_failed")


@app.post("/api/llm/config")
def save_llm_config(request: LlmConfigRequest, admin: dict = Depends(current_admin)) -> dict:
    try:
        return store.save_llm_config(admin["token"], request.model_dump())
    except Exception:
        raise HTTPException(status_code=503, detail="llm_config_save_failed")


@app.post("/api/llm/openrouter-key")
def set_openrouter_key(request: OpenRouterKeyRequest, admin: dict = Depends(current_admin)) -> dict:
    try:
        return store.set_openrouter_key(admin["token"], request.key)
    except Exception:
        raise HTTPException(status_code=503, detail="openrouter_key_save_failed")


@app.post("/api/llm/keys")
def add_llm_key(request: KeyRequest, admin: dict = Depends(current_admin)) -> dict:
    try:
        return store.add_key(request.label, request.key, admin["token"])
    except Exception:
        raise HTTPException(status_code=503, detail="key_store_unavailable")


@app.delete("/api/llm/keys/{key_id}")
def delete_llm_key(key_id: int, admin: dict = Depends(current_admin)) -> dict:
    try:
        return store.delete_key(key_id, admin["token"])
    except Exception:
        raise HTTPException(status_code=503, detail="key_store_unavailable")
