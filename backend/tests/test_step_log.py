"""The test chat page shows how an answer was made. Answers to real customers carry no such log."""
import json
import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.app import main
from backend.app.openrouter import complete
from backend.app.step_log import record_steps
from backend.tests.test_customer_service_routes import PlannedAnswerer

HUB = {"AI_USAGE_HUB_URL": "https://hub.example", "AI_USAGE_HUB_TOKEN": "service-token"}
TOKEN = "t" * 40
SCOPE = {"platform": "shopee", "shop_id": "111", "shop_name": "Acme Thailand"}
KNOWLEDGE = {"products": [{"name": "Acme Air Filter", "category": "ไส้กรอง", "description": "ใช้ได้ 6 เดือน"}],
             "faqs": [{"model_name": "Acme Air Filter", "question": "ใช้ได้กี่เดือน", "answer": "6 เดือน"}]}


class Response:
    status = 200

    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def read(self, *args):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def ask_ai(prompt, reply='{"product_names": ["Acme Air Filter"]}', error=None):
    def urlopen(request, timeout):
        if error and "openrouter" in request.full_url:
            raise error
        return Response({"model": "vendor/model-v2", "choices": [{"message": {"content": reply}}],
                         "usage": {"prompt_tokens": 1900, "completion_tokens": 40, "cost": 0.002}})

    with patch.dict(os.environ, HUB), patch("urllib.request.urlopen", side_effect=urlopen):
        return complete("provider-secret", "vendor/model", prompt, source="chat.product_selection")


PROMPT = ("Name the one item.\nNote: rules are not data.\n"
          f"NEEDS: {json.dumps(['อายุไส้กรอง'], ensure_ascii=False)}\n"
          f"CUSTOMER: {json.dumps('ต้องเปลี่ยนเมื่อไหร่', ensure_ascii=False)}\n"
          f"CATALOG_FACTS: {json.dumps([{'name': f'Acme {n}', 'facts': 'ก' * 5000} for n in range(100)], ensure_ascii=False)}")


def test_an_ai_step_shows_what_it_was_given_what_it_replied_and_what_it_cost():
    with record_steps() as steps:
        ask_ai(PROMPT)

    [step] = steps
    assert step["name"] == "chat.product_selection" and step["model"] == "vendor/model-v2"
    assert (step["tokens_in"], step["tokens_out"], step["cost_usd"], step["cost_thb"]) == (1900, 40, 0.002, 0.072)
    assert step["time_s"] >= 0
    assert step["input"]["NEEDS"] == ["อายุไส้กรอง"]
    assert step["input"]["CUSTOMER"] == "ต้องเปลี่ยนเมื่อไหร่"
    assert step["output"] == {"product_names": ["Acme Air Filter"]}


def test_a_long_input_is_shortened_because_the_page_saves_the_log_with_the_chat():
    with record_steps() as steps:
        ask_ai(PROMPT)

    listed = steps[0]["input"]["CATALOG_FACTS"]
    assert listed[0]["name"] == "Acme 0"
    assert listed[-1] == "… +60"
    assert len(json.dumps(steps, ensure_ascii=False)) < 10000


def test_the_shop_facts_given_to_the_answer_step_are_shown():
    with record_steps() as steps:
        ask_ai('Answer.\nCUSTOMER: "นานไหม"\nSOURCE:\nKB_PRODUCT: Acme Air Filter\nใช้ได้ 6 เดือน', reply="ใช้ได้ 6 เดือนครับ")

    assert steps[0]["input"] == {"CUSTOMER": "นานไหม", "SOURCE": "KB_PRODUCT: Acme Air Filter\nใช้ได้ 6 เดือน"}
    assert steps[0]["output"] == {"text": "ใช้ได้ 6 เดือนครับ"}


def test_a_failed_ai_step_is_shown_as_failed():
    with record_steps() as steps, pytest.raises(TimeoutError):
        ask_ai(PROMPT, error=TimeoutError())

    assert steps[0]["output"] == {"error": "TimeoutError"}


def test_nothing_is_recorded_when_nobody_asked_for_a_log():
    with record_steps() as steps:
        pass
    ask_ai(PROMPT)

    assert steps == []


def test_the_test_chat_answer_lists_its_steps_in_order_with_totals():
    class Answerer(PlannedAnswerer):
        def extract_intent(self, *args, **kwargs):
            ask_ai(PROMPT)
            return super().extract_intent(*args, **kwargs)

        def select_faqs(self, *args, **kwargs):
            return [0], "faq_selected"

    answerer = Answerer("product_info", product_names=["Acme Air Filter"], category="ไส้กรอง")
    with patch.dict(os.environ, {"LEGACY_ENGINE_TOKEN": TOKEN}), \
         patch.object(main, "_shop_context", return_value=(SCOPE, KNOWLEDGE)), \
         patch("backend.app.engine_v2.GeminiAnswerer", return_value=answerer):
        reply = TestClient(main.app).post("/api/engine/test-answer", json={
            "question": "ต้องเปลี่ยนเมื่อไหร่", "platform": "shopee", "shop_id": "111",
        }, headers={"Authorization": f"Bearer {TOKEN}"}).json()

    steps = {step["name"]: step for step in reply["steps"]}
    assert list(steps) == ["shop_data", "chat.product_selection", "result"]
    assert steps["shop_data"]["output"] == {"shop_name": "Acme Thailand", "products": 1, "faqs": 1}
    assert steps["result"]["output"]["category"] == "ไส้กรอง"
    assert steps["result"]["output"]["product_names"] == ["Acme Air Filter"]
    assert steps["result"]["output"]["status"] == reply["status"]
    assert reply["usage"] == {"prompt": 1900, "output": 40, "total": 1940}
    assert reply["cost"] == 0.002 and reply["model"] == "vendor/model-v2"
    assert reply["elapsed"] >= 0


def test_a_product_card_step_shows_which_product_the_card_became():
    with patch.dict(os.environ, {"LEGACY_ENGINE_TOKEN": TOKEN}), \
         patch.object(main, "_shop_context", return_value=(SCOPE, KNOWLEDGE)), \
         patch.object(main, "_resolve_shop_cards", return_value=([], ["999"])):
        reply = TestClient(main.app).post("/api/engine/test-answer", json={
            "question": "[สินค้า: 999]", "item_ids": ["999"], "platform": "shopee", "shop_id": "111",
        }, headers={"Authorization": f"Bearer {TOKEN}"}).json()

    [card] = [step for step in reply["steps"] if step["name"] == "product_card"]
    assert card["input"] == {"item_ids": ["999"], "item_names": []}
    assert card["output"] == {"matched": [], "not_matched": ["999"]}
