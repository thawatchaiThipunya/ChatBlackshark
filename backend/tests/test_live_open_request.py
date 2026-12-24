"""Live check that a follow-up stays with the request staff are already handling.

Calls the configured model. Run with RUN_LIVE_PRODUCT_REGRESSION=1; normal pytest runs skip it.
"""

import pytest

from backend.tests.test_product_chat_regression_100 import live_shop_inputs  # noqa: F401 (fixture)


HANDED_OFF = {"role": "assistant", "content": "เดี๋ยวส่งเรื่องให้แอดมินดูแลต่อให้นะครับ"}
TAX = [
    {"role": "user", "content": "ขอใบกำกับภาษีครับ"},
    {"role": "assistant", "content": "เจ้าหน้าที่จะตรวจสอบข้อมูล จัดทำเอกสารและจัดส่งออกภายใน 30 วันทำการ "
                                     "ทางร้านจัดทำใบกำกับภาษีในรูปแบบเอกสารเท่านั้นครับ"},
    HANDED_OFF,
]
CLAIM = [
    {"role": "user", "content": "นาฬิกาเปิดไม่ติดครับ ขอเคลม"},
    {"role": "assistant", "content": "รบกวนกรอกลิงก์เพื่อส่งสินค้ามาให้ทางร้านตรวจสอบครับ"},
    HANDED_OFF,
]
CLAIM_INTENTS = {"warranty_claim", "repair", "return_parcel", "product_damage"}

CASES = [
    ("tax_too_long", TAX, "นานจังเลยอะตั้ง 30 วัน", {"tax_invoice_request"}),
    ("tax_this_week", TAX, "จะทันภายในอาทิตย์นี้ไหมคะ", {"tax_invoice_request"}),
    ("claim_how_many_days", CLAIM, "ต้องรอสินค้ากี่วันครับ", CLAIM_INTENTS),
    ("claim_received_yet", CLAIM, "ส่งไปแล้ว ร้านได้รับของหรือยังคะ", CLAIM_INTENTS),
    ("claim_which_carrier", CLAIM, "ต้องใช้ขนส่งอะไรครับ", CLAIM_INTENTS),
    ("tax_then_new_order", TAX, "แล้วถ้าสั่งของวันนี้ กี่วันถึงครับ", {"shipping_policy", "dispatch_date"}),
    ("claim_then_how_to", CLAIM, "อีกเรือนนึงอยากรู้ว่าตั้งค่าโหมดการนอนยังไงครับ", {"troubleshooting", "product_info"}),
    ("tax_then_thanks", TAX, "ขอบคุณครับ", {"acknowledgement", "smalltalk"}),
]


@pytest.mark.parametrize("history,question,expected", [case[1:] for case in CASES], ids=[case[0] for case in CASES])
def test_live_follow_up_topic(history, question, expected, live_shop_inputs):  # noqa: F811
    shop = live_shop_inputs["blackshark"]
    for _ in range(2):  # the usage hub sometimes rejects a finished call; that is not a wrong topic
        plan, reason = shop["answerer"].extract_intent(
            question, history, shop["names"], product_categories=shop["categories"],
            product_brands=shop["brands"], active_shop=shop["scope"])
        if reason != "llm_unavailable":
            break
    assert reason == "intent_resolved"
    assert plan["intent"] in expected, f"{question}: {plan['intent']} ({plan['topic']})"
