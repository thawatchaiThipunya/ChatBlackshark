import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from backend.app.ai_usage import (
    call_gemini,
    report_ai_usage,
    reset_usage_attempt,
    set_usage_attempt,
    set_usage_reference,
    reset_usage_reference,
)
from backend.app.openrouter import complete


class FakeResponse(io.BytesIO):
    headers = {}

    status = 200

    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode())


PAID_ANSWER = {
    "id": "gen-paid", "model": "vendor/model", "choices": [{"message": {"content": "ตอบแล้ว"}}],
    "usage": {"prompt_tokens": 2, "completion_tokens": 2, "cost": 0.0025},
}


class AiUsageReportingTests(unittest.TestCase):
    def setUp(self):
        self.outbox, self.claimed = {}, set()
        self.env = patch.dict(os.environ, {
            "AI_USAGE_HUB_URL": "https://digital.in.th/",
            "AI_USAGE_HUB_TOKEN": "svc_test_token",
            "VERCEL_ENV": "production",
            "SUPABASE_URL": "https://kb.example", "SUPABASE_PUBLISHABLE_KEY": "publishable",
            "LLM_KEY_STORE_TOKEN": "store-token",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        new_process = patch("backend.app.ai_usage._unsent_reports", True)
        new_process.start()
        self.addCleanup(new_process.stop)
        self.posts = []
        self.provider_requests = []

    def test_usage_report_is_sent_before_provider_result_returns(self):
        event = {"provider": "openrouter", "model": "vendor/model", "status": "success"}
        with patch("backend.app.ai_usage._send_report") as send:
            report_ai_usage(event)

        send.assert_called_once_with(
            "https://digital.in.th", "svc_test_token", {**event, "environment": "production"}
        )

    def _inline_reporter(self, provider_payload):
        def urlopen(request, timeout):
            if request.full_url == "https://openrouter.ai/api/v1/chat/completions":
                self.provider_requests.append(request)
                return FakeResponse(provider_payload)
            if request.full_url == "https://digital.in.th/internal/ai-usage/logs":
                self.posts.append((request, json.loads(request.data)))
                return FakeResponse({"success": True})
            if request.full_url == "https://kb.example/rest/v1/rpc/bot_ai_usage_outbox":
                return FakeResponse(None)
            self.fail(f"unexpected URL: {request.full_url}")

        def submit_inline(executor, function, *args, **kwargs):
            function(*args, **kwargs)

        return patch("urllib.request.urlopen", side_effect=urlopen), patch(
            "concurrent.futures.ThreadPoolExecutor.submit", autospec=True, side_effect=submit_inline
        )

    def test_openrouter_success_requests_and_reports_provider_usage(self):
        payload = {
            "id": "gen-123",
            "model": "vendor/model-v2",
            "choices": [{"message": {"content": "ตอบแล้ว"}}],
            "usage": {"prompt_tokens": 19, "completion_tokens": 4, "cost": 0.00042},
        }
        urlopen, submit = self._inline_reporter(payload)
        with urlopen, submit:
            answer = complete("provider-secret", "vendor/model", "คำถามลูกค้า")

        self.assertEqual(answer, "ตอบแล้ว")
        request_payload = json.loads(self.provider_requests[0].data)
        self.assertEqual(request_payload.get("usage"), {"include": True})
        self.assertEqual(len(self.posts), 1)
        event = self.posts[0][1]
        self.assertEqual(event["provider"], "openrouter")
        self.assertEqual(event["model"], "vendor/model-v2")
        self.assertEqual(event["request_id"], "gen-123")
        self.assertEqual(event["prompt_tokens"], 19)
        self.assertEqual(event["completion_tokens"], 4)
        self.assertEqual(event["cost_usd"], 0.00042)
        self.assertEqual(event["status"], "success")
        self.assertNotIn("คำถามลูกค้า", self.posts[0][0].data.decode())
        self.assertNotIn("provider-secret", self.posts[0][0].data.decode())
        self.assertEqual(self.posts[0][0].get_header("X-service-token"), "svc_test_token")

    def test_openrouter_provider_failure_is_reported_and_rethrown(self):
        limited = HTTPError("https://openrouter.ai", 429, "rate limited", {}, io.BytesIO(b"private body"))
        with self._network(lambda event: None, provider=limited), self.assertRaises(HTTPError):
            complete("provider-secret", "vendor/model", "private prompt")

        [event] = self.posts
        self.assertEqual((event["status"], event["http_status"]), ("error", 429))
        self.assertNotIn("private", json.dumps(event))
        self.assertNotIn("provider-secret", json.dumps(event))

    def _network(self, hub, provider=None):
        """Provider, usage hub and outbox behind urlopen. hub(event) raises when the hub does not accept."""
        def urlopen(request, timeout):
            body = json.loads(request.data)
            if request.full_url == "https://openrouter.ai/api/v1/chat/completions":
                if isinstance(provider, Exception):
                    raise provider
                return FakeResponse(provider or PAID_ANSWER)
            if request.full_url == "https://digital.in.th/internal/ai-usage/logs":
                hub(body)
                self.posts.append(body)
                return FakeResponse({"success": True})
            self.assertEqual(request.full_url, "https://kb.example/rest/v1/rpc/bot_ai_usage_outbox")
            self.assertEqual(body["p_app_token"], "store-token")
            payload = body["p_payload"]
            if body["p_action"] == "save":
                self.outbox[len(self.outbox) + 1] = payload["event"]
                return FakeResponse({"ok": True})
            if body["p_action"] == "done":
                del self.outbox[payload["id"]]
                return FakeResponse({"ok": True})
            self.assertEqual(body["p_action"], "claim")
            waiting = [row_id for row_id in self.outbox if row_id not in self.claimed]
            self.claimed.update(waiting[:1])
            return FakeResponse({"id": waiting[0], "event": self.outbox[waiting[0]]} if waiting else None)
        return patch("urllib.request.urlopen", side_effect=urlopen)

    def test_hub_failure_still_answers_the_customer_and_keeps_the_report(self):
        def timeout(event):
            raise TimeoutError("usage hub timeout")

        def rejected(event):
            raise HTTPError("https://digital.in.th", 429, "rate limit", {}, io.BytesIO(b"private body"))

        for hub in (timeout, rejected):
            with self.subTest(hub=hub.__name__), self._network(hub):
                self.outbox.clear()
                self.assertEqual(complete("provider-secret", "vendor/model", "private prompt"), "ตอบแล้ว")

                [event] = self.outbox.values()
                self.assertEqual((event["request_id"], event["cost_usd"]), ("gen-paid", 0.0025))
                self.assertEqual(event["environment"], "production")
                self.assertTrue(event["metadata"]["occurred_at"])
                self.assertNotIn("private prompt", json.dumps(event))
                self.assertNotIn("provider-secret", json.dumps(event))

    def test_kept_reports_are_sent_after_the_hub_accepts_again(self):
        for row_id in (1, 2):
            self.outbox[row_id] = {"provider": "openrouter", "request_id": f"gen-earlier-{row_id}"}
        with self._network(lambda event: None):
            for _ in range(2):
                complete("provider-secret", "vendor/model", "คำถาม")

        self.assertEqual([event["request_id"] for event in self.posts],
                         ["gen-paid", "gen-earlier-1", "gen-paid", "gen-earlier-2"])
        self.assertEqual(self.outbox, {})

    def test_a_report_the_hub_always_refuses_does_not_block_the_others(self):
        for row_id, request_id in ((1, "gen-bad"), (2, "gen-good")):
            self.outbox[row_id] = {"provider": "openrouter", "request_id": request_id}

        def hub(event):
            if event["request_id"] == "gen-bad":
                raise HTTPError("https://digital.in.th", 400, "invalid event", {}, io.BytesIO(b""))

        with self._network(hub):
            for _ in range(2):
                self.assertEqual(complete("provider-secret", "vendor/model", "คำถาม"), "ตอบแล้ว")

        self.assertEqual([event["request_id"] for event in self.outbox.values()], ["gen-bad"])

    def test_the_outbox_is_not_read_again_once_it_is_empty(self):
        with self._network(lambda event: None) as urlopen:
            for _ in range(3):
                complete("provider-secret", "vendor/model", "คำถาม")

        self.assertEqual(sum("outbox" in call.args[0].full_url for call in urlopen.call_args_list), 1)

    def test_an_unreachable_outbox_is_not_asked_again_on_every_call(self):
        calls = []

        def urlopen(request, timeout):
            calls.append(request.full_url)
            if request.full_url == "https://openrouter.ai/api/v1/chat/completions":
                return FakeResponse(PAID_ANSWER)
            if request.full_url == "https://digital.in.th/internal/ai-usage/logs":
                return FakeResponse({"success": True})
            raise HTTPError(request.full_url, 404, "function not found", {}, io.BytesIO(b""))

        with patch("urllib.request.urlopen", side_effect=urlopen):
            for _ in range(3):
                self.assertEqual(complete("provider-secret", "vendor/model", "คำถาม"), "ตอบแล้ว")

        self.assertEqual(sum("outbox" in url for url in calls), 1)

    def test_customer_is_answered_even_when_the_report_cannot_be_kept(self):
        def urlopen(request, timeout):
            if request.full_url == "https://openrouter.ai/api/v1/chat/completions":
                return FakeResponse(PAID_ANSWER)
            raise TimeoutError("hub and database are both down")

        with patch("urllib.request.urlopen", side_effect=urlopen), self.assertLogs("blackshark.ai_usage", "ERROR") as logs:
            self.assertEqual(complete("provider-secret", "vendor/model", "private prompt"), "ตอบแล้ว")

        self.assertIn("gen-paid", logs.output[0])
        self.assertNotIn("private prompt", "".join(logs.output))

    def test_provider_error_is_not_hidden_by_a_hub_failure(self):
        def hub(event):
            raise TimeoutError("usage hub timeout")

        limited = HTTPError("https://openrouter.ai", 429, "rate limited", {}, io.BytesIO(b""))
        with self._network(hub, provider=limited), self.assertRaises(HTTPError):
            complete("provider-secret", "vendor/model", "คำถาม")

        [event] = self.outbox.values()
        self.assertEqual((event["status"], event["http_status"]), ("error", 429))

    def test_missing_hub_env_refuses_openrouter_call(self):
        provider_payload = {
            "id": "gen-no-hub",
            "model": "vendor/model",
            "choices": [{"message": {"content": "ตอบได้"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.00001},
        }
        calls = []

        def urlopen(request, timeout):
            calls.append(request.full_url)
            return FakeResponse(provider_payload)

        with patch.dict(os.environ, {"AI_USAGE_HUB_URL": "", "AI_USAGE_HUB_TOKEN": ""}), patch(
            "urllib.request.urlopen", side_effect=urlopen
        ):
            with self.assertRaises(RuntimeError):
                complete("provider-secret", "vendor/model", "คำถาม")

        self.assertEqual(calls, [])

    def test_gemini_success_reports_token_usage_without_guessing_cost(self):
        response = SimpleNamespace(
            text="ตอบแล้ว",
            response_id="gemini-response-1",
            usage_metadata=SimpleNamespace(
                prompt_token_count=21,
                candidates_token_count=6,
                total_token_count=27,
                thoughts_token_count=None,
                cached_content_token_count=None,
            ),
        )
        client = SimpleNamespace(models=SimpleNamespace(generate_content=MagicMock(return_value=response)))
        reference = set_usage_reference("request-123")
        attempt = set_usage_attempt(2)
        urlopen, submit = self._inline_reporter({})
        try:
            with urlopen, submit:
                result = call_gemini(
                    client,
                    model="gemini-3.6-flash",
                    contents="private prompt",
                    config={},
                    source="chat.answer",
                    units={"media_processed": 1},
                )
        finally:
            reset_usage_attempt(attempt)
            reset_usage_reference(reference)

        self.assertIs(result, response)
        event = self.posts[0][1]
        self.assertEqual(event["provider"], "gemini")
        self.assertEqual(event["request_id"], "gemini-response-1")
        self.assertEqual(event["reference"], "chat_request:request-123")
        self.assertEqual(event["attempt"], 2)
        self.assertEqual((event["prompt_tokens"], event["completion_tokens"]), (21, 6))
        self.assertNotIn("cost_usd", event)
        self.assertNotIn("private prompt", self.posts[0][0].data.decode())

    def test_gemini_provider_error_is_reported_and_rethrown(self):
        client = SimpleNamespace(models=SimpleNamespace(
            generate_content=MagicMock(side_effect=TimeoutError("private provider error"))))
        urlopen, submit = self._inline_reporter({})
        with urlopen, submit:
            with self.assertRaises(TimeoutError):
                call_gemini(client, model="gemini-test", contents="private prompt", config={}, source="chat.intent")

        event = self.posts[0][1]
        self.assertEqual((event["status"], event["error_message"]), ("timeout", "TimeoutError"))
        self.assertNotIn("private prompt", self.posts[0][0].data.decode())

    def test_gemini_answer_survives_a_hub_failure(self):
        response = SimpleNamespace(text="paid response", usage_metadata=SimpleNamespace(
            prompt_token_count=2, candidates_token_count=2))
        client = SimpleNamespace(models=SimpleNamespace(generate_content=MagicMock(return_value=response)))

        def hub(event):
            raise TimeoutError("usage hub timeout")

        with self._network(hub):
            result = call_gemini(client, model="gemini-test", contents="private prompt", config={}, source="chat.intent")

        self.assertIs(result, response)
        [event] = self.outbox.values()
        self.assertEqual((event["provider"], event["prompt_tokens"]), ("gemini", 2))


if __name__ == "__main__":
    unittest.main()
