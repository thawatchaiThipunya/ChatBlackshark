from __future__ import annotations

import gzip
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from cryptography.fernet import Fernet


# The Gemini Models API does not report billing-tier eligibility. Keep this
# allowlist aligned with the Free Tier column in Google's pricing documentation.
GEMINI_FREE_CHAT_MODELS = {
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
}
MODEL_CATALOG_TTL_SECONDS = 900


class SupabaseStore:
    """Read public knowledge and call the token-gated key-store RPC."""

    def __init__(self, url: str | None = None, publishable_key: str | None = None,
                 token: str | None = None, encryption_key: str | None = None):
        self.url = (url or os.getenv("SUPABASE_URL", "")).rstrip("/")
        self.publishable_key = publishable_key or os.getenv("SUPABASE_PUBLISHABLE_KEY", "")
        self.token = token or os.getenv("LLM_KEY_STORE_TOKEN", "")
        self.encryption_key = encryption_key or os.getenv("LLM_KEY_ENCRYPTION_KEY", "")
        self._cache: tuple[float, dict[str, Any]] | None = None
        self._shop_directory_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._shop_scopes_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._shop_knowledge_cache: dict[tuple[str, str], tuple[float, tuple[Any, ...], dict[str, Any]]] = {}
        self._runtime_cache: tuple[float, dict[str, Any]] | None = None
        self._persona_cache: tuple[float, dict[str, Any]] | None = None
        self._model_catalog_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def _request(self, path: str, payload: dict[str, Any] | None = None) -> Any:
        if not self.url or not self.publishable_key:
            raise RuntimeError("Supabase is not configured")
        headers = {"apikey": self.publishable_key, "Accept": "application/json", "Accept-Encoding": "gzip"}
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.url + "/rest/v1/" + path, data=data, headers=headers,
                                         method="POST" if data is not None else "GET")
        with urllib.request.urlopen(request, timeout=12) as response:
            if response.headers.get("Content-Encoding") == "gzip":
                return json.loads(gzip.decompress(response.read()))
            return json.load(response)

    def knowledge(self) -> dict[str, Any]:
        if self._cache and time.monotonic() - self._cache[0] < 60:
            return self._cache[1]
        products = self._request("bot_products?select=name,description,source,category,brand,brand_source,item_ids&order=source_index.asc")
        faqs = self._request("bot_faqs?select=model_name,question,answer,source&order=source_index.asc&limit=1000")
        if not products or not faqs:
            raise RuntimeError("Supabase knowledge is empty")
        data = {"products": products, "faqs": faqs,
                "support_models": sorted({item["model_name"] for item in faqs})}
        self._cache = (time.monotonic(), data)
        return data

    def _shop_directory(self) -> list[dict[str, Any]]:
        if self._shop_directory_cache and time.monotonic() - self._shop_directory_cache[0] < 60:
            return self._shop_directory_cache[1]
        platforms = self._request("platforms?select=p_id,code,name&limit=1000")
        shops = self._request("shopnames?select=s_id,p_id,shop_id,shop_name,code_81,status&limit=1000")
        platform_by_id = {str(row.get("p_id")): row for row in platforms if isinstance(row, dict)}
        result = []
        alias_owners: dict[tuple[str, str], set[str]] = {}
        for row in shops:
            if not isinstance(row, dict):
                continue
            platform = platform_by_id.get(str(row.get("p_id"))) or {}
            code = str(platform.get("code") or "").strip().casefold()
            shop_id = str(row.get("shop_id") or "").strip()
            shop_name = str(row.get("shop_name") or "").strip()
            alias = str(row.get("code_81") or "").strip()
            if code and shop_id:
                result.append({"s_id": str(row.get("s_id")), "platform": code,
                               "platform_name": str(platform.get("name") or code),
                               "shop_id": shop_id, "shop_name": shop_name,
                               "code_81": alias, "status": row.get("status")})
                if alias:
                    alias_owners.setdefault((code, alias.casefold()), set()).add(shop_id)
        for shop in result:
            alias = shop["code_81"]
            owners = alias_owners.get((shop["platform"], alias.casefold()), set())
            shop["commerce_shop_name"] = alias if len(owners) == 1 else ""
        self._shop_directory_cache = (time.monotonic(), result)
        return result

    def resolve_commerce_shop(self, platform: str, shop_id: str) -> dict[str, Any] | None:
        """Accept a platform shop ID or an unambiguous commerce alias, independent of KB files."""
        platform_key, shop_key = platform.strip().casefold(), shop_id.strip()
        if not platform_key or not shop_key:
            return None
        shops = [shop for shop in self._shop_directory() if shop["platform"] == platform_key]
        matches = [shop for shop in shops if shop["shop_id"] == shop_key]
        if not matches:
            matches = [shop for shop in shops if shop["commerce_shop_name"]
                       and shop["commerce_shop_name"].casefold() == shop_key.casefold()]
        return matches[0] if len(matches) == 1 else None

    def shop_scopes(self) -> list[dict[str, Any]]:
        """Return shops whose KB files are explicitly attached in Supabase."""
        if self._shop_scopes_cache and time.monotonic() - self._shop_scopes_cache[0] < 60:
            return self._shop_scopes_cache[1]
        shops = self._shop_directory()
        files = self._request("shop_files?select=s_id,shop_id,file_name&limit=2000")
        files_by_shop: dict[tuple[str, str], list[str]] = {}
        for row in files:
            if not isinstance(row, dict) or not row.get("file_name"):
                continue
            key = (str(row.get("s_id")), str(row.get("shop_id")))
            files_by_shop.setdefault(key, []).append(str(row["file_name"]))
        result = []
        for shop in shops:
            attached = list(dict.fromkeys(files_by_shop.get((shop["s_id"], shop["shop_id"]), [])))
            if shop["shop_name"] and attached:
                result.append({**{key: value for key, value in shop.items() if key != "s_id"},
                               "files": attached})
        file_owners: dict[str, set[tuple[str, str]]] = {}
        for scope in result:
            for file_name in scope["files"]:
                file_owners.setdefault(file_name, set()).add((scope["platform"], scope["shop_id"]))
        for scope in result:
            scope["shared_files"] = [name for name in scope["files"] if len(file_owners[name]) > 1]
        self._shop_scopes_cache = (time.monotonic(), result)
        return result

    def resolve_shop_scope(self, platform: str, shop_id: str) -> dict[str, Any] | None:
        platform_key, shop_key = platform.strip().casefold(), shop_id.strip()
        if not platform_key or not shop_key:
            return None
        scopes = self.shop_scopes()
        exact = [scope for scope in scopes if scope["platform"] == platform_key and scope["shop_id"] == shop_key]
        if exact:
            return exact[0] if len(exact) == 1 else None
        shop = self.resolve_commerce_shop(platform_key, shop_key)
        return next((scope for scope in scopes if shop and scope["platform"] == platform_key
                     and scope["shop_id"] == shop["shop_id"]), None)

    def knowledge_for_shop(self, platform: str, shop_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Resolve a shop and return only KB rows from files assigned to that exact shop."""
        scope = self.resolve_shop_scope(platform, shop_id)
        if not scope:
            return None, None
        key = (scope["platform"], scope["shop_id"])
        cached = self._shop_knowledge_cache.get(key)
        if cached and time.monotonic() - cached[0] < 60:
            return scope, cached[2]
        # Read before the rows, so an edit made while they download is seen on the next check.
        state = (self._request("kb_version?select=version")[0]["version"], scope["files"], scope.get("shared_files"))
        if cached and cached[1] == state:
            self._shop_knowledge_cache[key] = (time.monotonic(), state, cached[2])
            return scope, cached[2]
        allowed_files = set(scope["files"])

        def belongs(row: dict[str, Any]) -> bool:
            source = row.get("source")
            file_name = source.get("file") if isinstance(source, dict) else None
            return isinstance(file_name, str) and file_name in allowed_files

        quoted_files = ('"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"' for name in scope["files"])
        file_filter = "source->>file=" + urllib.parse.quote(f"in.({','.join(quoted_files)})", safe="")

        def load(table: str, columns: str) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            offset = 0
            while page := self._request(f"{table}?select={columns}&{file_filter}&order=source_index.asc"
                                        f"&limit=1000&offset={offset}"):
                rows.extend(row for row in page if isinstance(row, dict) and belongs(row))
                offset += len(page)
            # Rows keep the order the files are attached in, then their order inside the file.
            return sorted(rows, key=lambda row: scope["files"].index(row["source"]["file"]))

        products = load("bot_products", "name,description,source,category,brand,brand_source,item_ids")
        faqs = load("bot_faqs", "model_name,question,answer,source")
        seen_records: set[tuple[str, str, str, str]] = set()
        unique_products = []
        for row in products:
            source = row.get("source") or {}
            product_url = source.get("product_url")
            shared = source.get("file") in scope.get("shared_files", [])
            verified_item_id = ""
            if scope["platform"] == "shopee" and isinstance(product_url, str) and product_url:
                try:
                    url = urllib.parse.urlsplit(product_url)
                    path = url.path.strip("/").split("/")
                    host = url.hostname
                except ValueError:
                    host, path = None, []
                # File membership authorizes the facts, while a listing URL must belong to this shop.
                same_listing_shop = (host in {"shopee.co.th", "www.shopee.co.th"}
                                     and len(path) >= 3 and path[0] in {"product", "opaanlp"}
                                     and path[1] == scope["shop_id"] and path[2].isdigit())
                if not same_listing_shop:
                    source = {key: value for key, value in source.items()
                              if key not in {"product_url", "url_source"}}
                    row = {**row, "source": source}
                else:
                    verified_item_id = path[2]
            if shared:
                if not verified_item_id:
                    source = {key: value for key, value in source.items()
                              if key not in {"product_url", "url_source"}}
                row = {**row, "source": source, "item_ids": [verified_item_id] if verified_item_id else []}
            cell = str(source.get("cell") or "") if isinstance(source, dict) else ""
            if cell:
                identity = (str(source.get("file") or ""), str(source.get("sheet") or ""), cell,
                            str(row.get("name") or ""))
                if identity in seen_records:
                    continue
                seen_records.add(identity)
            unique_products.append(row)
        products = unique_products
        if not products or not faqs:
            data = {"products": products, "faqs": faqs, "support_models": []}
        else:
            data = {"products": products, "faqs": faqs,
                    "support_models": sorted({str(item["model_name"]) for item in faqs if item.get("model_name")})}
        self._shop_knowledge_cache[key] = (time.monotonic(), state, data)
        return scope, data

    def shipping_policy(self, platform: str) -> dict[str, Any] | None:
        code = urllib.parse.quote(platform.strip().casefold(), safe="")
        platforms = self._request(f"platforms?select=p_id,code&code=eq.{code}&limit=1")
        if not platforms:
            return None
        p_id = platforms[0]["p_id"]
        policies = self._request(
            f"platform_shipping_policies?select=*&p_id=eq.{p_id}&limit=1")
        if not policies:
            return None
        methods = self._request(
            f"platform_shipping_methods?select=*&p_id=eq.{p_id}&order=display_order.asc")
        return {"platform": platforms[0]["code"], "policy": policies[0], "methods": methods}

    def key_action(self, action: str, **kwargs: Any) -> Any:
        if not self.token:
            raise RuntimeError("LLM key store is not configured")
        return self._request("rpc/bot_llm_key_action", {"p_token": self.token, "p_action": action, **kwargs})

    def chat_action(self, guest_token: str, action: str, session_id: str | None = None,
                    payload: dict[str, Any] | None = None) -> Any:
        if not self.token:
            raise RuntimeError("Chat store is not configured")
        return self._request("rpc/bot_chat_action", {
            "p_app_token": self.token, "p_guest_token": guest_token,
            "p_action": action, "p_session_id": session_id,
            "p_payload": payload or {},
        })

    def chat_messages_page(self, guest_token: str, session_id: str,
                           before_created_at: str | None = None,
                           before_id: str | None = None) -> dict[str, Any]:
        return self._request("rpc/bot_chat_messages_page", {
            "p_app_token": self.token, "p_guest_token": guest_token,
            "p_session_id": session_id, "p_before_created_at": before_created_at,
            "p_before_id": before_id, "p_limit": 100,
        })

    def admin_action(self, session_token: str | None, action: str,
                     payload: dict[str, Any] | None = None) -> Any:
        if not self.token:
            raise RuntimeError("Admin store is not configured")
        return self._request("rpc/bot_admin_action", {
            "p_app_token": self.token,
            "p_session_token": session_token,
            "p_action": action,
            "p_payload": payload or {},
        })

    def storage_request(self, path: str, payload: dict[str, Any] | None = None) -> Any:
        secret = os.getenv("SUPABASE_SECRET_KEY", "")
        if not secret:
            raise RuntimeError("Supabase Storage secret key is not configured")
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.url + "/storage/v1/" + path, data=data,
            headers={"apikey": secret, "Content-Type": "application/json"},
            method="POST" if data is not None else "GET")
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response) if payload is not None else response.read()

    def signed_upload(self, object_path: str) -> dict[str, Any]:
        return self.storage_request("object/upload/sign/chat-media/" + urllib.parse.quote(object_path), {})

    def signed_download(self, object_path: str) -> dict[str, Any]:
        return self.storage_request("object/sign/chat-media/" + urllib.parse.quote(object_path), {"expiresIn": 900})

    def media_bytes(self, object_path: str) -> bytes:
        return self.storage_request("object/chat-media/" + urllib.parse.quote(object_path))

    def list_keys(self, session_token: str) -> list[dict[str, Any]]:
        return self.admin_action(session_token, "list_keys")

    def add_key(self, label: str, key: str, session_token: str) -> dict[str, Any]:
        clean = key.strip()
        if not clean or not label.strip() or len(label) > 80:
            raise ValueError("label and key are required")
        ciphertext = Fernet(self.encryption_key.encode()).encrypt(clean.encode()).decode()
        result = self.admin_action(session_token, "add_key", {
            "label": label.strip(), "ciphertext": ciphertext, "last4": clean[-4:],
        })
        self._model_catalog_cache.pop("gemini", None)
        return result

    def delete_key(self, key_id: int, session_token: str) -> dict[str, Any]:
        result = self.admin_action(session_token, "delete_key", {"id": key_id})
        self._model_catalog_cache.pop("gemini", None)
        return result

    def next_key(self) -> tuple[str | None, int | None, int]:
        selected = self.key_action("next")
        if not selected.get("count"):
            return None, None, 0
        key = Fernet(self.encryption_key.encode()).decrypt(selected["ciphertext"].encode()).decode()
        return key, selected["id"], selected["count"]

    def key_cycle(self) -> list[tuple[str, int]]:
        if not self.token:
            raise RuntimeError("LLM key store is not configured")
        rows = self._request("rpc/bot_llm_key_cycle", {"p_token": self.token})
        cipher = Fernet(self.encryption_key.encode())
        return [(cipher.decrypt(row["ciphertext"].encode()).decode(), row["id"]) for row in rows]

    def model_catalog(self, provider: str) -> list[dict[str, Any]]:
        if provider not in {"gemini", "openrouter"}:
            raise ValueError("unsupported model provider")
        cached = self._model_catalog_cache.get(provider)
        if cached and time.monotonic() - cached[0] < MODEL_CATALOG_TTL_SECONDS:
            return [dict(model) for model in cached[1]]

        models = self._fetch_gemini_model_catalog() if provider == "gemini" else self._fetch_openrouter_model_catalog()
        self._model_catalog_cache[provider] = (time.monotonic(), models)
        return [dict(model) for model in models]

    def _fetch_gemini_model_catalog(self) -> list[dict[str, Any]]:
        keys = self.key_cycle()
        if not keys:
            return []

        # The API returns the same public catalog for each key; retry the next
        # stored key if the selected key has expired or lost access.
        for key, _key_id in keys:
            try:
                models: dict[str, dict[str, Any]] = {}
                page_token: str | None = None
                for _ in range(10):
                    params = {"pageSize": 1000}
                    if page_token:
                        params["pageToken"] = page_token
                    request = urllib.request.Request(
                        "https://generativelanguage.googleapis.com/v1beta/models?" + urllib.parse.urlencode(params),
                        headers={"x-goog-api-key": key, "Accept": "application/json"},
                    )
                    with urllib.request.urlopen(request, timeout=15) as response:
                        payload = json.load(response)
                    for model in payload.get("models", []):
                        model_id = str(model.get("name", "")).removeprefix("models/")
                        if model_id in GEMINI_FREE_CHAT_MODELS and "generateContent" in model.get("supportedGenerationMethods", []):
                            models[model_id] = {
                                "id": model_id,
                                "name": str(model.get("displayName") or model_id),
                                "supportsVision": True,
                            }
                    page_token = payload.get("nextPageToken")
                    if not page_token:
                        break
                return sorted(models.values(), key=lambda model: model["name"].casefold())
            except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
                continue
        raise RuntimeError("Gemini model catalog is unavailable")

    def _fetch_openrouter_model_catalog(self) -> list[dict[str, Any]]:
        key = self.runtime_config().get("openrouter_key")
        if not key:
            return []
        request = urllib.request.Request(
            "https://openrouter.ai/api/v1/models",
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = json.load(response)
        except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("OpenRouter model catalog is unavailable") from exc

        models: dict[str, dict[str, Any]] = {}
        for model in payload.get("data", []):
            model_id = str(model.get("id", ""))
            architecture = model.get("architecture") or {}
            inputs = architecture.get("input_modalities") or []
            outputs = architecture.get("output_modalities") or []
            endpoints = model.get("endpoints") or []
            if (not model_id or "text" not in inputs or "text" not in outputs
                    or "/api/v1/chat/completions" not in endpoints):
                continue
            models[model_id] = {
                "id": model_id,
                "name": str(model.get("name") or model_id),
                "supportsVision": "image" in inputs,
            }
        return sorted(models.values(), key=lambda model: model["name"].casefold())

    def llm_config_action(self, action: str, session_token: str | None = None,
                          payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.token:
            raise RuntimeError("LLM configuration store is not configured")
        return self._request("rpc/bot_llm_config_action", {
            "p_app_token": self.token, "p_session_token": session_token,
            "p_action": action, "p_payload": payload or {},
        })

    def runtime_config(self) -> dict[str, Any]:
        if self._runtime_cache and time.monotonic() - self._runtime_cache[0] < 15:
            return self._runtime_cache[1]
        config = self.llm_config_action("get_runtime")
        if config.get("openrouter_key_ciphertext"):
            config["openrouter_key"] = Fernet(self.encryption_key.encode()).decrypt(
                config.pop("openrouter_key_ciphertext").encode()).decode()
        self._runtime_cache = (time.monotonic(), config)
        return config

    def save_llm_config(self, session_token: str, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.llm_config_action("save_config", session_token, payload)
        self._runtime_cache = None
        return result

    def set_openrouter_key(self, session_token: str, key: str) -> dict[str, Any]:
        clean = key.strip()
        if len(clean) < 10:
            raise ValueError("OpenRouter key is too short")
        ciphertext = Fernet(self.encryption_key.encode()).encrypt(clean.encode()).decode()
        result = self.llm_config_action("set_openrouter_key", session_token,
            {"ciphertext": ciphertext, "last4": clean[-4:]})
        self._runtime_cache = None
        self._model_catalog_cache.pop("openrouter", None)
        return result

    def persona_action(self, action: str, session_token: str | None = None,
                       payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.token:
            raise RuntimeError("Persona store is not configured")
        return self._request("rpc/bot_persona_action", {
            "p_app_token": self.token, "p_session_token": session_token,
            "p_action": action, "p_payload": payload or {},
        })

    def persona(self) -> dict[str, Any]:
        if self._persona_cache and time.monotonic() - self._persona_cache[0] < 15:
            return self._persona_cache[1]
        config = self.persona_action("get_runtime")
        self._persona_cache = (time.monotonic(), config)
        return config

    def save_persona(self, session_token: str, payload: dict[str, str]) -> dict[str, Any]:
        config = self.persona_action("save", session_token, payload)
        self._persona_cache = None
        return config

    def ai_usage_outbox(self, action: str, payload: dict[str, Any] | None = None) -> Any:
        """Keep, claim or clear AI usage reports that the usage hub has not taken yet."""
        if not self.token:
            raise RuntimeError("Usage outbox is not configured")
        return self._request("rpc/bot_ai_usage_outbox", {
            "p_app_token": self.token, "p_action": action, "p_payload": payload or {},
        })

    def escalate(self, session_id: str, model_name: str, question: str,
                 transcript: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Record an unresolved-issue case for staff; returns {"id": n} or None."""
        if not self.token:
            return None
        clean_turns = [
            {"role": turn.get("role", "user"), "content": str(turn.get("content", ""))[:1000]}
            for turn in (transcript or [])[-12:]
        ]
        return self._request("rpc/bot_escalate", {
            "p_token": self.token,
            "p_session_id": str(session_id or "")[:100],
            "p_model_name": str(model_name or "")[:200],
            "p_question": str(question or "")[:1000],
            "p_transcript": clean_turns,
        })
