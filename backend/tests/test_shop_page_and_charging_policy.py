"""Owner policy 2026-12-24: stock and links go to the shop page; unverified fast charging goes to staff."""
import json
from unittest.mock import patch

import pytest

from backend.app.engine_v2 import SHOP_PAGE_REDIRECT, GeminiAnswerer, ProductChatEngine
from backend.tests.test_customer_service_routes import PlannedAnswerer, Store

CHARGER = {"name": "CUKTECH HA716T", "description": "หัวชาร์จ USB-C 20W"}


@pytest.mark.parametrize("question", [
    "สายชาร์จรุ่นนี้ยังมีของไหมคะ",
    "ขากลม เติมของตอนไหน",
    "ขอลิงก์หน่อยค่ะ",
])
def test_stock_restock_and_link_questions_point_to_the_shop_page(question):
    engine = ProductChatEngine(store=Store([CHARGER]), answerer=PlannedAnswerer("stock_availability"))
    reply = engine.answer(question)
    assert reply["status"] == "answered"
    assert reply["answer"] == SHOP_PAGE_REDIRECT
    assert not reply.get("handoff_required")


def test_stock_question_with_an_unmatched_card_still_points_to_the_shop_page():
    engine = ProductChatEngine(store=Store([CHARGER]), answerer=PlannedAnswerer("stock_availability"))
    reply = engine.answer("แบบหัวกลมหมดแล้วเหรอครับ", unresolved_card_reason="card_not_in_shop_kb")
    assert reply["answer"] == SHOP_PAGE_REDIRECT


def test_stock_question_that_asks_for_staff_goes_to_staff():
    engine = ProductChatEngine(store=Store([CHARGER]), answerer=PlannedAnswerer(
        "stock_availability", admin_handoff_reason="customer_requested_agent"))
    reply = engine.answer("ขอคุยกับแอดมินเรื่องของเข้าหน่อยครับ")
    assert reply["reason"] == "customer_requested_agent"


def test_charger_search_keeps_a_fitting_charger_when_no_brand_speed_is_documented():
    products = [{"name": "Charger A", "description": "พอร์ต USB-C จ่ายไฟสูงสุด 90W"}]
    answerer = GeminiAnswerer(Store(products))
    with patch.object(answerer, "_call", return_value=(
            '{"product_names":["Charger A"],"charging_speed_unverified":true}', "ok")):
        result = answerer.select_products("แนะนำหัวชาร์จ Example 17", [], products,
                                          charging_target={"device": "Example 17", "brand": "Example"})
    assert result == (["Charger A"], "charging_speed_unverified")


def test_charger_search_confirms_basic_charging_and_hands_off_the_speed():
    products = [{"name": "Charger A", "category": "หัวชาร์จ", "description": "พอร์ต USB-C จ่ายไฟสูงสุด 90W"}]
    answerer = GeminiAnswerer(Store(products))

    def model(prompt, *_args, source):
        if source == "chat.intent":
            return ('{"intent":"product_search","category":"หัวชาร์จ","needs":["charger for Example 17"]}', "ok")
        return '{"product_names":["Charger A"],"charging_speed_unverified":true}', "ok"

    text = "Charger A ชาร์จแบบปกติได้ครับ ส่วนชาร์จเร็วเต็มสปีดเดี๋ยวแอดมินช่วยเช็กให้ครับ"
    with patch.object(answerer, "_call", side_effect=model), patch.object(
            answerer, "answer", return_value=(text, "llm_grounded")):
        reply = ProductChatEngine(store=Store(products), answerer=answerer).answer("แนะนำหัวชาร์จ Example 17")
    assert reply["answer"] == text
    assert reply["handoff_required"] is True
    assert reply["handoff_reason"] == "charging_speed_unverified"


@pytest.mark.parametrize("planner_flag", [True, False, None])
def test_fit_question_hands_off_unverified_fast_charging_whatever_the_planner_flagged(planner_flag):
    class RuntimeStore(Store):
        def runtime_config(self):
            return {}

    answerer = GeminiAnswerer(RuntimeStore([]))
    reply = json.dumps({"answer": "ชาร์จแบบปกติได้ครับ ส่วนชาร์จเร็วเดี๋ยวแอดมินช่วยเช็กให้ครับ",
                        "handoff_reason": "charging_speed_unverified"}, ensure_ascii=False)
    with patch.object(answerer, "_call", return_value=(reply, "llm_grounded")) as call:
        _, reason = answerer.answer("ใช้กับ Example 17 ได้ไหม", "พอร์ต USB-C", intent="compatibility",
                                      charging_pairing=planner_flag)
    assert reason == "charging_speed_unverified"
    assert all("only if the customer asked about fast charging" not in " ".join(c.args[0].split())
               for c in call.call_args_list)
