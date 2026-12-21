"""Order replies keep the status block and add the admins' follow-up as its own bubble (admin review 2026-12)."""
import pytest

from backend.app.engine_v2 import (BUBBLE_SEPARATOR, DELIVERY_TIME_STAFF_BUBBLE, SHOPEE_TRACKING_BUBBLE,
                                   ProductChatEngine)
from backend.app.legacy_data import _status_label
from backend.tests.test_customer_service_routes import PlannedAnswerer
from backend.tests.test_engine_policy_flow import Store

PREPARING = {"order_sn": "261209EN7V35QA", "order_status": "กำลังเตรียมสินค้า",
             "logistics_status": "นัดขนส่งเข้ารับพัสดุแล้ว รอขนส่งเข้ารับ",
             "order_status_raw": "PROCESSED", "logistics_status_raw": "LOGISTICS_REQUEST_CREATED",
             "shipping_carrier": "Carrier Two", "tracking_numbers": ["TH269841803349H"]}


class NoMethodAnswerer(PlannedAnswerer):
    def _call(self, prompt, **kwargs):
        return '{"method_code": null}', "llm_grounded"


@pytest.mark.parametrize("status", ["LOGISTICS_REQUEST_CREATED", "LOGISTICS_READY", "LOGISTICS_PENDING_ARRANGE"])
def test_shopee_logistics_codes_are_never_shown_raw(status):
    assert _status_label(status) != status


def test_open_shopee_order_gets_the_app_tracking_path_as_a_second_bubble():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("order_status"))
    reply = engine.answer("ส่งของหรือยังครับ", commerce_lookup=lambda *_args: {"orders": [PREPARING]})
    status_bubble, extra = reply["answer"].split(BUBBLE_SEPARATOR)
    assert status_bubble.startswith("เลขคำสั่งซื้อ: 261209EN7V35QA")
    assert "LOGISTICS_" not in status_bubble
    assert extra == SHOPEE_TRACKING_BUBBLE
    assert reply["status"] == "answered"


def test_delivered_order_does_not_get_the_tracking_bubble():
    delivered = {**PREPARING, "order_status_raw": "COMPLETED", "delivered_at": "2026-12-10T10:00:00+00:00"}
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("order_status"))
    reply = engine.answer("ส่งของหรือยังครับ", commerce_lookup=lambda *_args: {"orders": [delivered]})
    assert BUBBLE_SEPARATOR not in reply["answer"]


def test_unknown_delivery_time_keeps_the_status_and_hands_off_in_a_second_bubble():
    engine = ProductChatEngine(store=Store([]), answerer=NoMethodAnswerer("order_status"))
    reply = engine.answer("มาวันนี้ทันไหมครับ ได้ของวันไหน", commerce_lookup=lambda *_args: {"orders": [PREPARING]})
    status_bubble, extra = reply["answer"].split(BUBBLE_SEPARATOR)
    assert "ยังยืนยันระยะเวลาจัดส่งไม่ได้" in status_bubble
    assert extra == DELIVERY_TIME_STAFF_BUBBLE
    assert reply["handoff_mock"] is True
    assert reply["handoff_reason"] == "delivery_time_unverified"
    assert reply["answered_part"] == status_bubble
