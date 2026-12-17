"""Resolve a Lazada IM video ID to a playable URL so vision can watch the clip.

Lazada IM video messages carry only a cover image and a video ID. The playback URL comes from
/media/video/get, which sits outside /im/. The Sellcenter token handoff reserves the token for /im/*,
so this lookup runs only when LAZADA_VIDEO_LOOKUP_ENABLED=true (default off), the same rule as the
console's lazada_media_upload_enabled switch. Rules from the handoff: never refresh or create tokens
here, reuse a token until 24 h before it expires, refetch it once on an access-token error.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger("blackshark.lazada_video")

TOKEN_URL = "https://digital.in.th/api/lazada/token"
API_HOST = "https://api.lazada.co.th/rest"
VIDEO_PATH = "/media/video/get"
ONE_DAY = 86_400
_token_cache: dict[str, dict[str, Any]] = {}


def enabled() -> bool:
    return os.getenv("LAZADA_VIDEO_LOOKUP_ENABLED", "").strip().casefold() == "true"


def sign(path: str, params: dict[str, str], secret: str) -> str:
    """HMAC-SHA256(secret, path + sorted key+value pairs without sign), upper-case hex."""
    base = path + "".join(key + params[key] for key in sorted(params) if key != "sign")
    return hmac.new(secret.encode(), base.encode(), hashlib.sha256).hexdigest().upper()


def video_url(value: Any) -> str | None:
    """Accept only Lazada's video/image CDNs over HTTPS, and drop AliCDN links that already expired."""
    if not isinstance(value, str) or len(value) > 8192:
        return None
    try:
        parsed = urllib.parse.urlparse(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return None
    lazada_cdn = host == "cloud.video.lazada.com" or host.endswith((".slatic.net", ".lazcdn.com", ".alicdn.com"))
    if not lazada_cdn or parsed.username or parsed.password or port not in (None, 80, 443):
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    auth_key = urllib.parse.parse_qs(parsed.query).get("auth_key", [""])[0]
    expires = auth_key.split("-")[0]
    if expires.isdigit() and int(expires) > 0 and int(expires) <= time.time():
        return None
    # Older Lazada responses use HTTP for the HTTPS-capable CDN.
    return parsed._replace(scheme="https", netloc=host).geturl()


def _get_json(url: str, headers: dict[str, str], timeout: float) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "BlackSharkSupport/1.0", **headers})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(1_000_000))


def _credentials(seller_id: str, force: bool) -> dict[str, Any] | None:
    cached = _token_cache.get(seller_id)
    if not force and cached and cached["expire_at"] - ONE_DAY > time.time():
        return cached
    service_token = os.getenv("SELLCENTER_SERVICE_TOKEN", "").strip()
    url = os.getenv("LAZADA_TOKEN_API_URL", TOKEN_URL).strip() + "?" + urllib.parse.urlencode({"seller_id": seller_id})
    data = _get_json(url, {"x-service-token": service_token}, 12)
    app_key = data.get("app_key") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or data.get("success") is not True or str(data.get("seller_id")) != seller_id
            or not isinstance(app_key, str) or not app_key.replace("_", "").isalnum()
            or not isinstance(data.get("access_token"), str) or not data["access_token"]
            or data.get("api_host") != API_HOST
            or not isinstance(data.get("expire_at"), (int, float)) or data["expire_at"] <= time.time()):
        _token_cache.pop(seller_id, None)
        return None
    credentials = {"app_key": app_key, "access_token": data["access_token"], "expire_at": float(data["expire_at"])}
    _token_cache[seller_id] = credentials
    return credentials


def _lookup(video_id: str, seller_id: str, secret: str) -> str | None:
    refreshed = False
    credentials = _credentials(seller_id, False)
    while credentials:
        params = {"videoId": video_id, "app_key": credentials["app_key"],
                  "access_token": credentials["access_token"], "sign_method": "sha256",
                  "timestamp": str(int(time.time() * 1000))}
        params["sign"] = sign(VIDEO_PATH, params, secret)
        payload = _get_json(API_HOST + VIDEO_PATH + "?" + urllib.parse.urlencode(params), {}, 8)
        payload = payload if isinstance(payload, dict) else {}
        code = str(payload.get("code") or "")
        if "AccessToken" in code and not refreshed:
            refreshed = True
            credentials = _credentials(seller_id, True)
            continue
        if code != "0":
            logger.warning("lazada_video_lookup_failed code=%s", code[:40] or "missing")
            return None
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return video_url(data.get("video_url") or payload.get("video_url"))
    return None


def resolve_video_url(video_id: str, seller_id: str) -> str | None:
    """Return a playable HTTPS URL, or None when the lookup is off, unconfigured or fails."""
    video_id, seller_id = str(video_id or "").strip(), str(seller_id or "").strip()
    secret = os.getenv("LAZADA_CHAT_APP_SECRET", "")
    if (not enabled() or not secret or not os.getenv("SELLCENTER_SERVICE_TOKEN", "").strip()
            or not video_id.isdigit() or not seller_id.isdigit()):
        return None
    try:
        return _lookup(video_id, seller_id, secret)
    except (OSError, ValueError) as exc:
        logger.warning("lazada_video_lookup_error type=%s", type(exc).__name__)
        return None
