"""Cases admins said should have gone to staff (admin review 2026-12), handled by general rules."""
import json

from backend.app.engine_v2 import GeminiAnswerer, ProductChatEngine
from backend.tests.test_grounded_bot import FakeStore

WATCH = {"name": "Black Shark GS3", "description": "แบตเตอรี่ Daily Use นานสุด 21 วัน", "source": {}}


def engine(generate, products=(WATCH,)):
    store = FakeStore(list(products))
    return ProductChatEngine(store=store, answerer=GeminiAnswerer(store, generate))


def planner(plan, answer=None, prompts=None):
    def generate(key, prompt):
        if prompts is not None:
            prompts.append(prompt)
        if "Return ONLY JSON with keys in this order: open_request" in prompt:
            return json.dumps({"product_names": [], "unresolved": False, "needs": [], "topic": "t", **plan})
        return json.dumps(answer or {"answer": "", "handoff_reason": "none"}, ensure_ascii=False)
    return generate


def test_missing_fact_keeps_the_related_documented_fact_and_goes_to_staff():
    reply = engine(planner(
        {"intent": "product_info", "product_names": ["Black Shark GS3"], "needs": ["AOD battery life"]},
        {"answer": "ใช้งานทั่วไปได้นานสุด 21 วันครับ ส่วนตอนเปิด Always On Display ขอให้เจ้าหน้าที่ตรวจสอบให้ครับ",
         "handoff_reason": "insufficient_shop_evidence"})).answer("GS3 เปิด always on อยู่ได้กี่วัน")
    assert reply["handoff_required"] is True
    assert reply["handoff_reason"] == "insufficient_shop_evidence"
    assert "21 วัน" in reply["answer"]
    assert reply["answered_part"] == reply["answer"]


def test_missing_fact_with_nothing_supported_uses_the_staff_handoff_reply():
    reply = engine(planner(
        {"intent": "product_info", "product_names": ["Black Shark GS3"], "needs": ["warranty years"]},
        {"answer": "", "handoff_reason": "insufficient_shop_evidence"})).answer("GS3 ประกัน 2 ปีใช่ไหม")
    assert reply["status"] == "handoff_mock"
    assert reply["handoff_reason"] == "insufficient_shop_evidence"
    assert "answered_part" not in reply


def test_every_intent_gets_the_same_missing_fact_rule():
    prompts = []
    engine(planner({"intent": "product_info", "product_names": ["Black Shark GS3"]}, prompts=prompts)).answer(
        "GS3 เปิด always on อยู่ได้กี่วัน")
    draft = next(prompt for prompt in prompts if "Return ONLY JSON with keys answer and handoff_reason" in prompt)
    assert "even when related facts are documented" in draft


def test_failed_fix_from_the_shop_goes_to_staff_without_asking_the_model_again():
    history = [{"role": "assistant", "content": "ลองทำตามคลิปนี้ดูนะครับ"}]
    reply = engine(planner({"intent": "troubleshooting", "unresolved": True})).answer(
        "ลองทำตามคลิปแล้วก็ยังไม่ได้ครับ", history=history)
    assert reply["handoff_reason"] == "unresolved_issue"


def test_intent_rules_read_short_replies_and_service_follow_ups_against_history():
    prompts = []
    engine(planner({"intent": "acknowledgement"}, prompts=prompts)).answer(
        "งงครับ", history=[{"role": "assistant", "content": "รุ่นนี้ไม่พบข้อมูลระยะประกันครับ"}])
    intent_prompt = next(prompt for prompt in prompts if "Return ONLY JSON with keys in this order: open_request" in prompt)
    assert "does not understand or disagrees with the previous answer" in intent_prompt
    assert "accepts an action the shop offered" in intent_prompt
    assert "open_request is the request in HISTORY that staff are still handling" in intent_prompt
    assert "asking or complaining about its time, cost, delivery, documents, or progress" in intent_prompt


def test_answerable_part_is_answered_and_each_staff_request_gets_its_own_bubble():
    from backend.app.engine_v2 import BUBBLE_SEPARATOR, DIRECT_HANDOFF
    prompts = []
    reply = engine(planner(
        {"intent": "warranty_info", "product_names": ["Black Shark GS3"], "needs": ["warranty period"],
         "staff_requests": ["tax_invoice_request"]},
        {"answer": "Black Shark GS3 รับประกัน 1 ปีครับ", "handoff_reason": "none"}, prompts=prompts),
        products=[{**WATCH, "description": "รับประกันสินค้า 1 ปี"}]).answer(
        "GS3 ประกันกี่ปี ออกใบกำกับภาษีได้ไหม")
    parts = reply["answer"].split(BUBBLE_SEPARATOR)
    assert "รับประกัน 1 ปี" in parts[0]
    assert parts[-1] == DIRECT_HANDOFF["tax_invoice_request"][1]
    assert reply["handoff_required"] is True
    assert reply["handoff_reason"] == "tax_invoice_requested"
    assert reply["answered_part"] == parts[0]
    draft = next(prompt for prompt in prompts if "Return ONLY JSON with keys answer and handoff_reason" in prompt)
    assert 'STAFF_HANDLED: ["tax_invoice_request"]' in draft


def test_staff_request_equal_to_the_intent_is_not_repeated():
    reply = engine(planner({"intent": "tax_invoice_request", "staff_requests": ["tax_invoice_request"]})).answer(
        "ขอใบกำกับภาษีครับ")
    assert reply["handoff_reason"] == "tax_invoice_requested"
    assert "|||" not in reply["answer"]
    assert "answered_part" not in reply


def test_changing_a_placed_order_goes_to_staff():
    reply = engine(planner({"intent": "order_change"})).answer("อยากชำระเงินเลย ไม่อยากเก็บปลายทาง")
    assert reply["handoff_reason"] == "order_change_requested"
    assert "เจ้าหน้าที่" in reply["answer"]
    assert "answered_part" not in reply


def test_intent_rule_classifies_requests_by_the_action_needed():
    prompts = []
    engine(planner({"intent": "order_change"}, prompts=prompts)).answer("อยากชำระเงินเลย ไม่อยากเก็บปลายทาง")
    intent_prompt = next(prompt for prompt in prompts if "Return ONLY JSON with keys in this order: open_request" in prompt)
    assert "Classify a request by what must happen, not by its topic" in intent_prompt
    assert "even when the order itself is not shown in the chat" in intent_prompt


def test_a_reported_fault_without_a_claim_request_is_troubleshooting_first():
    prompts = []
    engine(planner({"intent": "troubleshooting"}, prompts=prompts)).answer("หูฟังใช้ได้ข้างเดียว")
    intent_prompt = next(prompt for prompt in prompts if "Return ONLY JSON with keys in this order: open_request" in prompt)
    assert "A malfunction reported without such a request is troubleshooting" in intent_prompt


def test_an_incomplete_or_wrong_delivery_is_an_order_request_for_staff():
    prompts = []
    reply = engine(planner({"intent": "order_change"}, prompts=prompts)).answer("ไม่ได้รับเคสกับพวงกุญแจครับ")
    intent_prompt = next(prompt for prompt in prompts if "Return ONLY JSON with keys in this order: open_request" in prompt)
    assert "reports that what arrived is incomplete or not what they ordered" in intent_prompt
    assert "A parcel that has not arrived at all keeps its delivery intent" in intent_prompt
    assert reply["handoff_reason"] == "order_change_requested"
    assert "การเปลี่ยนแปลงคำสั่งซื้อ" not in reply["answer"]
    assert "ไม่ครบ" in reply["handoff_explanation"]


CHARGER = {"name": "CUKTECH AD653U", "description": "อุปกรณ์ที่ได้รับในแพ็กเกจ: หัวชาร์จ คู่มือการใช้งาน", "source": {}}


def gift_prompts(description):
    prompts = []
    subject = engine(planner({"intent": "product_info", "product_names": ["CUKTECH AD653U"], "needs": ["free cable"]},
                             {"answer": "ตอนนี้ยังยืนยันของแถมไม่ได้ครับ ดูโปรที่หน้าสินค้าได้เลยครับ",
                              "handoff_reason": "none"}, prompts=prompts),
                     products=[{**CHARGER, "description": description}])
    subject.answerer.store.runtime_config = lambda *args, **kwargs: {}
    reply = subject.answer("AD653U แถมสายไหม")
    draft = next(prompt for prompt in prompts if "Return ONLY JSON with keys answer and handoff_reason" in prompt)
    review = next(prompt for prompt in prompts if prompt.startswith("ANSWER REVIEW"))
    return reply, prompts, draft, review


def test_a_gift_is_never_ruled_out_from_the_box_contents_alone():
    reply, _, draft, review = gift_prompts(CHARGER["description"])
    for prompt in (draft, review):
        assert "package contents that omit an item do not show that no gift is given" in prompt
    assert "An unconfirmed gift or promotion alone keeps handoff_reason none" in draft
    assert not reply.get("handoff_required")


def test_a_documented_promotion_reaches_the_answer_with_the_date_to_check_it():
    promotion = "โปรโมชัน: แถมสายชาร์จ 1 เส้น ถึง 31/01/2027"
    _, _, draft, review = gift_prompts(f"{CHARGER['description']}\n{promotion}")
    for prompt in (draft, review):
        assert promotion in prompt
        assert "\nTODAY: " in prompt


def test_asking_what_a_promotion_includes_is_not_a_price_question():
    _, prompts, _, _ = gift_prompts(CHARGER["description"])
    intent_prompt = next(prompt for prompt in prompts if "Return ONLY JSON with keys in this order: open_request" in prompt)
    assert "whether there is a promotion or free gift, or what it includes, is a product fact, not a price" in intent_prompt
