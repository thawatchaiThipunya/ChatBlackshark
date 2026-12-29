"""The answer step sees the customer's photo, and repeats are judged once, by the engine."""
import json

import pytest

from backend.app.engine_v2 import GeminiAnswerer, ProductChatEngine
from backend.tests.test_customer_service_routes import PlannedAnswerer, Store
from backend.tests.test_global_answer_policy import RuntimeStore

FILTER = {"name": "Acme Filter", "category": "ไส้กรอง",
          "description": "สีม่วง (4 Lite) ใช้สำหรับรุ่น 4 Lite\nสีเขียว ใช้สำหรับรุ่น 2S, 3H"}
PHOTO = "หน้าคำสั่งซื้อ เครื่องฟอกอากาศ Xiaomi 4 Lite CN"
EVERY_FILTER = "สีม่วง (4 Lite) ใช้กับรุ่น 4 Lite และสีเขียว ใช้กับรุ่น 2S, 3H ครับ"


class SpyAnswerer(PlannedAnswerer):
    def __init__(self, intent, text="ใช้สีม่วง (4 Lite) ครับ", **plan):
        super().__init__(intent, **plan)
        self.text, self.seen = text, {}

    def answer(self, question, evidence, **kwargs):
        self.seen = kwargs
        return self.text, "llm_grounded"


def model(reply, prompts):
    answerer = GeminiAnswerer(RuntimeStore([]))

    def call(prompt, *args, **kwargs):
        prompts.append(prompt)
        return json.dumps({"answer": reply, "handoff_reason": "none"}, ensure_ascii=False), "llm_grounded"

    answerer._call = call
    return answerer


@pytest.mark.parametrize("intent", ["compatibility", "product_info", "troubleshooting"])
def test_the_photo_sent_with_a_product_question_reaches_the_answer_step(intent):
    answerer = SpyAnswerer(intent, product_names=["Acme Filter"])
    ProductChatEngine(store=Store([FILTER]), answerer=answerer).answer(
        "รุ่นในภาพนี้ใช้ตัวไหน", product_name="Acme Filter", vision_evidence=[PHOTO, ""])
    assert answerer.seen["vision_evidence"] == [PHOTO]


def test_both_the_draft_and_its_review_read_the_photo():
    prompts = []
    model("ใช้สีม่วง (4 Lite) ครับ", prompts).answer(
        "รุ่นในภาพนี้ใช้ตัวไหน", FILTER["description"], intent="compatibility", vision_evidence=[PHOTO])
    assert len(prompts) == 2
    assert all(PHOTO in prompt for prompt in prompts)


def test_the_photo_reaches_the_step_that_picks_products():
    cable = {"name": "Acme Cable", "category": "สายชาร์จ", "description": "USB/A To USB/C"}
    photo, prompts = "สายสีขาว หัว USB-A และ USB-C", []
    answerer = SpyAnswerer("product_search", category="สายชาร์จ")
    picker = GeminiAnswerer(RuntimeStore([]))
    picker._call = lambda prompt, *args, **kwargs: (prompts.append(prompt) or '{"product_names":["Acme Cable"]}', "ok")
    answerer.select_products = picker.select_products
    reply = ProductChatEngine(store=Store([cable]), answerer=answerer).answer(
        "มีสายแบบนี้ขายไหม", vision_evidence=[photo])
    assert len(prompts) == 1 and photo in prompts[0]
    assert reply["status"] == "answered"
    picker.select_products("มีสายไหม", [], [cable])
    assert "CUSTOMER_PHOTO" not in prompts[1]


def test_an_item_like_the_one_in_the_photo_may_match_without_its_use_being_documented():
    cable = {"name": "Acme Cable", "category": "สายชาร์จ", "description": "USB/A To USB/C"}
    prompts = []
    picker = GeminiAnswerer(RuntimeStore([]))
    picker._call = lambda prompt, *args, **kwargs: (prompts.append(prompt) or '{"product_names":[]}', "ok")
    for photo in (["สายสีขาว หัว USB-A และ USB-C"], None):
        picker.select_products("มีสายแบบนี้ไหม ใช้ต่อแป้นพิมพ์", ["ต่อแป้นพิมพ์"], [cable], vision_evidence=photo)
    with_photo, without_photo = prompts
    assert "does not disqualify" in with_photo
    start, end = with_photo.index("CUSTOMER_PHOTO is what"), with_photo.index("CATALOG_FACTS: [")
    assert with_photo[:start] + with_photo[end:] == without_photo


def test_an_item_picked_from_the_photo_is_offered_with_its_unconfirmed_use():
    cable = {"name": "Acme Cable", "category": "สายชาร์จ", "description": "USB/A To USB/C"}
    text = "มี Acme Cable หัว USB-A to USB-C ครับ ส่วนการใช้กับแป้นพิมพ์ยังไม่มีข้อมูลยืนยัน"
    answerer = SpyAnswerer("product_search", text, category="สายชาร์จ", needs=["ต่อแป้นพิมพ์กับโน้ตบุ๊ก"])
    answerer.select_products = lambda *args, **kwargs: (["Acme Cable"], "products_selected")
    reply = ProductChatEngine(store=Store([cable]), answerer=answerer).answer(
        "มีสายแบบนี้ขายไหม เป็นสายแป้นพิมพ์ต่อเข้ากับโน้ตบุ๊ก", vision_evidence=["สายสีขาว หัว USB-A และ USB-C"])
    assert (reply["status"], reply["answer"]) == ("answered", text)
    assert answerer.seen["needs"] == ["ต่อแป้นพิมพ์กับโน้ตบุ๊ก"]


def test_the_draft_and_its_review_may_not_claim_a_use_the_shop_never_documented():
    question, evidence = "มีสายแบบนี้ไหม ใช้ต่อแป้นพิมพ์", "KB_PRODUCT: Acme Cable\nUSB/A To USB/C"
    rule = "never say or imply that the product works for that use"

    def prompts_for(intent, photo):
        prompts = []
        model("มี Acme Cable ครับ", prompts).answer(question, evidence, intent=intent, vision_evidence=photo)
        assert len(prompts) == 2
        return prompts

    photo = ["สายสีขาว หัว USB-A และ USB-C"]
    assert all(rule in prompt for prompt in prompts_for("product_search", photo))
    assert not any(rule in prompt for prompt in prompts_for("product_info", photo) + prompts_for("product_search", None))


def test_a_device_named_only_in_the_photo_can_be_named_in_the_answer():
    text, reason = model("ใช้กับ iPhone 17 ในภาพได้ครับ", []).answer(
        "ใช้กับเครื่องในรูปได้ไหม", "มีพอร์ต USB-C ใช้กับ iPhone ที่มีพอร์ต USB-C", intent="compatibility",
        charging_pairing=False, vision_evidence=["กล่อง iPhone 17 สีดำ"])
    assert (text, reason) == ("ใช้กับ iPhone 17 ในภาพได้ครับ", "llm_grounded")


@pytest.mark.parametrize("intent", ["compatibility", "product_info", "troubleshooting", "store_support"])
def test_the_answer_step_never_swaps_a_repeat_for_unrelated_advice(intent):
    history = [{"role": "user", "content": "ใช้กับรุ่นไหนได้บ้าง"}, {"role": "assistant", "content": EVERY_FILTER}]
    text, _ = model(EVERY_FILTER, []).answer(
        "ก็เครื่องผมคือตัวในภาพ", FILTER["description"], intent=intent, history=history)
    assert text == EVERY_FILTER


def test_a_short_reply_is_read_by_the_model():
    prompts = []
    history = [{"role": "user", "content": "เชื่อมกับ ios ยังไง"},
               {"role": "assistant", "content": "ios เปิดแอปแล้วกดเชื่อมต่อได้ครับ"}]
    text, _ = model("บน iOS ให้เปิดบลูทูธก่อนครับ", prompts).answer("ios ครับ", "เปิดบลูทูธก่อน", history=history)
    assert prompts and text == "บน iOS ให้เปิดบลูทูธก่อนครับ"


@pytest.mark.parametrize("intent", ["compatibility", "troubleshooting"])
def test_repeating_a_product_answer_goes_to_staff(intent):
    engine = ProductChatEngine(store=Store([FILTER]), answerer=SpyAnswerer(
        intent, EVERY_FILTER, product_names=["Acme Filter"]))
    reply = engine.answer("ลองแล้วเหมือนเดิมครับ", product_name="Acme Filter", history=[
        {"role": "user", "content": "ใช้กับรุ่นไหนได้บ้าง"}, {"role": "assistant", "content": EVERY_FILTER}])
    assert reply["handoff_reason"] == "repeated_bot_answer"
    assert EVERY_FILTER not in reply["answer"]


@pytest.mark.parametrize("question,intent,prior,hint", [
    ("สวัสดีครับ", "smalltalk", "สวัสดีครับ มีเรื่องไหนให้ช่วยดูแล สอบถามได้เลยนะครับ", None),
    ("ขอบคุณครับ", "acknowledgement",
     "รับทราบครับ หากมีเรื่องไหนอยากให้ช่วยดูข้อมูลเพิ่มเติม บอกได้เลยครับ", None),
    ("[สติกเกอร์]", "acknowledgement", "ยินดีให้บริการเสมอเลยนะครับ ขอบคุณมากครับ", "sticker"),
])
def test_greetings_and_thanks_may_be_answered_the_same_way_twice(question, intent, prior, hint):
    engine = ProductChatEngine(store=Store([]), answerer=SpyAnswerer(intent, prior))
    engine.answerer.smalltalk = lambda *args, **kwargs: (prior, "llm_grounded")
    reply = engine.answer(question, intent_hint=hint, history=[
        {"role": "user", "content": question}, {"role": "assistant", "content": prior}])
    assert reply["status"] == "answered"
    assert reply["answer"] == prior
