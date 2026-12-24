"""Live check that a question about an accessory reaches the accessory, not the device it fits.

Calls the configured model. Run with RUN_LIVE_PRODUCT_REGRESSION=1; normal pytest runs skip it.
"""

import pytest

from backend.tests.test_product_chat_regression_100 import live_shop_inputs  # noqa: F401 (fixture)


def customer(text):
    return {"role": "user", "content": text}


def shop(text):
    return {"role": "assistant", "content": text}


FILTER = "iSUPER Air Purifier Filter"
WATCH = "Black Shark GS3"
EARBUDS = "iSuper Evo Buds Air 2"
EARBUD_CASE = "iSUPER Evo Buds Air 2 Case"
FILM = ("Kospet Glass Protector Film Smart Watch ฟิล์มกระจกใส สำหรับ รุ่น M3 / M3 Ultra"
        "KOSPET AIR LOOP ALPHA Nylon Watch Strap")
CAMERA = "IMILAB EC4 (GB V.)"
SOLAR_PANEL = "IMILAB Solar Panel สำหรับ IMILAB EC4"

FILTER_QUESTION = "ไส้กรอง iSUPER Air Purifier ต้องเปลี่ยนทุกกี่เดือนครับ"
AIR_4 = [
    customer("อยากได้ไส้กรองเครื่องฟอกอากาศ Air 4 มีไหมครับ"),
    shop("มีไส้กรองสำหรับรุ่น Air 4 ครับ โดยไส้กรองของรุ่น Air 4 สามารถใช้ร่วมกับเครื่องรุ่น Air 6 ได้ครับ\n\n"
         "ทางร้านมีตัวเลือกสำหรับรุ่น Air 4 ดังนี้ครับ\n\nตัวเลือกเทา Medical-Grade (Air 4)\n"
         "ตัวเลือกน้ำเงิน H14 (Air 4)\nตัวเลือกสีส้ม H13 (Air 4)"),
]
FILTER_ASKED = [
    customer(FILTER_QUESTION),
    shop("ใช่ครับ คำแนะนำสินค้าในแชทนี้อ้างอิงจากรายการสินค้าของร้าน Youpin Online Store ครับ"),
]
WATCH_ASKED = [customer("Black Shark GS3 กันน้ำไหมครับ"), shop("Black Shark GS3 กันน้ำระดับ 5ATM ครับ")]
EARBUDS_ASKED = [customer("หูฟัง iSuper Evo Buds Air 2 กันน้ำไหมครับ"), shop("iSuper Evo Buds Air 2 กันน้ำระดับ IPX4 ครับ")]
CASE_OFFERED = [
    customer("มีเคสใส่หูฟัง iSuper Evo Buds Air 2 ไหมครับ"),
    shop("มีครับ แนะนำ iSUPER Evo Buds Air 2 Case ใช้กับ iSuper Evo Buds Air 2 ได้ครับ"),
]

# id, history, question, products that must be named, products that must not be, shop listing question
CASES = [
    ("named_filter", [], FILTER_QUESTION, {FILTER}, set(), False),
    ("filter_life_follow_up", FILTER_ASKED, "อายุการใช้งานของไส้กรองนานแค่ไหนครับ", {FILTER}, set(), False),
    ("filter_after_device", AIR_4, "ต้องเปลี่ยนไส้กรองทุกกี่เดือนครับ", {FILTER}, set(), False),
    ("named_watch", [], "Black Shark GS3 กันน้ำไหมครับ", {WATCH}, set(), False),
    ("watch_follow_up", WATCH_ASKED, "แล้วแบตใช้ได้กี่วันครับ", {WATCH}, set(), False),
    ("only_asks_listing", AIR_4, "ไส้กรองที่แนะนำมา เป็นสินค้าของร้านนี้ใช่ไหมครับ", set(), set(), True),
    ("case_after_earbuds", EARBUDS_ASKED, "แล้วเคสของรุ่นนี้ทำจากวัสดุอะไรครับ", {EARBUD_CASE}, set(), False),
    ("film_with_device_name", [], "ฟิล์มกระจกของ KOSPET TANK M3 หนากี่มิลครับ", {FILM}, set(), False),
    ("accessory_fits_device", [], "แผงโซลาร์ IMILAB ใช้กับกล้อง IMILAB EC4 ได้ไหมครับ", {CAMERA, SOLAR_PANEL}, set(), False),
    ("device_after_accessory", CASE_OFFERED, "แล้วตัวหูฟังใช้งานต่อเนื่องได้กี่ชั่วโมงครับ", {EARBUDS}, {EARBUD_CASE}, False),
    ("built_in_part", [], "Lydsto Robot R5 ถังเก็บฝุ่นจุกี่ลิตรครับ", {"Lydsto Robot R5"}, set(), False),
    ("listing_and_a_fact", CASE_OFFERED, "เคสตัวนี้เป็นของร้านใช่ไหมครับ แล้วมีกี่สี", {EARBUD_CASE}, set(), False),
]


@pytest.mark.parametrize("history,question,named,not_named,listing", [case[1:] for case in CASES],
                         ids=[case[0] for case in CASES])
def test_live_product_reference(history, question, named, not_named, listing, live_shop_inputs):  # noqa: F811
    inputs = live_shop_inputs["youpin"]
    plan, reason = inputs["answerer"].extract_intent(
        question, history, inputs["names"], product_categories=inputs["categories"],
        product_brands=inputs["brands"], active_shop=inputs["scope"])
    assert reason == "intent_resolved"
    assert named <= set(plan["product_names"]), f"{question}: {plan['product_names']}"
    assert not not_named & set(plan["product_names"]), f"{question}: {plan['product_names']}"
    assert plan["shop_listing_confirmation"] is listing
