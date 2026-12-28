import json

import pytest
from unittest.mock import patch

from backend.app import main
from backend.app.engine_v2 import (CABLE_MATCH_RULE, CHARGING_VERDICT_RULE, OPTION_RULE, SHOP_PAGE_REDIRECT,
                                   WARRANTY_TERMS, GeminiAnswerer, ProductChatEngine, _repeats_recent_answer)
from backend.app.history_context import requested_case_details
from backend.tests.test_customer_service_routes import PlannedAnswerer, Store


class RetailQuoteAnswerer(PlannedAnswerer):
    def answer(self, question, evidence, **kwargs):
        return "รองรับ PD 30W ครับ\nราคา 1,299 บาท ลด 10% ครับ", "llm_grounded"

    def select_faqs(self, *args, **kwargs):
        return [0], "faq_selected"


@pytest.mark.parametrize("platform", ["shopee", "lazada", "tiktok"])
def test_global_answer_hides_documented_retail_quotes_and_keeps_the_spec(platform):
    products = [{"name": "Acme Charger", "description": "กำลังชาร์จ: PD 30W\nราคา: 1,299 บาท"}]
    faqs = [{"model_name": "Acme Charger", "question": "ราคาเท่าไหร่ รองรับ PD กี่วัตต์",
             "answer": "1,299 บาท รองรับ PD 30W"}]
    store = Store(products, faqs)
    store.scope = {**store.scope, "platform": platform}
    engine = ProductChatEngine(store=store, answerer=RetailQuoteAnswerer(
        "product_info", product_names=["Acme Charger"], requested_price=True))

    result = engine.answer("Acme Charger ราคาเท่าไหร่ รองรับ PD กี่วัตต์", product_name="Acme Charger")

    assert result["status"] == "answered"
    assert "PD 30W" in result["answer"]
    assert "1,299" not in result["answer"]
    assert "10%" not in result["answer"]
    assert "หน้าสินค้า" in result["answer"]


class RuntimeStore(Store):
    """A store with runtime config, so the answerer can run its numeric repair step."""

    def runtime_config(self):
        return {}


@pytest.mark.parametrize("question", [
    "ใช้กับiPhone 17 pro และ pro max ได้ไหมค่ะ",
    "ใช้กับ iPhone 17 pro ได้ไหม",
    "แบบที่ใช้กับหัวชาร์จที่แถมมาในกล่อง17pro maxเลย",
])
def test_answer_keeps_the_device_name_the_customer_wrote(question):
    answerer = GeminiAnswerer(RuntimeStore([]))
    reply = '{"answer": "ใช้กับ iPhone 17 Pro ได้ครับ", "handoff_reason": "none"}'
    with patch.object(answerer, "_call", return_value=(reply, "llm_grounded")):
        text, reason = answerer.answer(question, "ใช้ชาร์จ iPhone ผ่าน USB-C", intent="compatibility",
                                       charging_pairing=False)

    assert reason == "llm_grounded"
    assert "iPhone 17 Pro" in text


@pytest.mark.parametrize("question,claim", [
    ("รองรับ PD 65W ไหม", "รองรับ PD 65W ครับ"),
    ("ชาร์จ iPhone 17 ได้กี่วัตต์", "iPhone 17 ชาร์จได้ 45W ครับ"),
])
def test_customer_wording_does_not_verify_a_wattage(question, claim):
    answerer = GeminiAnswerer(RuntimeStore([]))
    reply = json.dumps({"answer": claim, "handoff_reason": "none"}, ensure_ascii=False)
    with patch.object(answerer, "_call", return_value=(reply, "llm_grounded")):
        text, reason = answerer.answer(question, "มีพอร์ต USB-C", intent="compatibility", charging_pairing=False)

    assert (text, reason) == (None, "llm_unsupported_number")


def test_general_fit_question_does_not_require_a_staff_handoff():
    answerer = GeminiAnswerer(Store([]))
    with patch.object(answerer, "_call", return_value=(
            '{"answer": "ใช้ได้ครับ", "handoff_reason": "none"}', "llm_grounded")) as call:
        answerer.answer("ใช้กับมือถือได้ไหม", "ใช้ชาร์จผ่าน USB-C", intent="compatibility")

    prompt = call.call_args_list[0].args[0]
    assert "even for a general question about fit" not in prompt
    assert "never say that staff or an admin will check" in prompt


def test_exact_retail_price_field_is_not_answered():
    store = Store([{"name": "Acme Charger", "description": "ราคา: 1,299 บาท"}])
    engine = ProductChatEngine(store=store, answerer=RetailQuoteAnswerer(
        "product_info", product_names=["Acme Charger"], requested_price=True, price_only=True))

    result = engine.answer("Acme Charger ราคา", product_name="Acme Charger")

    assert result["status"] == "answered"
    assert result["reason"] == "retail_price_not_provided"
    assert "1,299" not in result["answer"]


@pytest.mark.parametrize("question,history", [
    ("ถ้าผมต้องส่งสินค้ากลับมาตรวจสอบ ต้องจ่ายค่าส่งไหมครับ", []),
    ("ค่าส่งกลับคิดจากผมด้วยไหมครับ",
     [{"role": "assistant", "content": "ทางร้านจะส่งสินค้าคืนหลังตรวจสอบเสร็จครับ"}]),
    ("ต้องจ่ายค่าส่งไปและค่าส่งกลับใช่ไหมคะ",
     [{"role": "assistant", "content": "รบกวนส่งสินค้ากลับมาให้เจ้าหน้าที่ตรวจสอบครับ"}]),
])
def test_who_pays_inspection_shipping_goes_to_admin_without_quoting_a_fee(question, history):
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("inspection_shipping_fee_question"))

    result = engine.answer(question, history=history)

    assert result["handoff_reason"] == "inspection_shipping_fee_question"
    assert result["answer"] == "เดี๋ยวผมประสานทีมแอดมินให้ดูแลต่อครับ"


def test_explicit_inspection_shipment_retains_repair_handoff_and_explains_shipping_cost():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("repair"))
    reply = engine.answer("ขอส่งสินค้ากลับไปตรวจซ่อมครับ")
    assert reply["handoff_reason"] == "repair_requested"
    assert "เที่ยวละ 50 บาท" in reply["answer"]


def test_ordinary_order_shipping_does_not_inherit_inspection_shipping_fee():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("shipping_policy"))
    reply = engine.answer("ค่าส่งของออเดอร์ใหม่คิดเท่าไหร่ครับ", history=[
        {"role": "assistant", "content": "รบกวนส่งสินค้ากลับมาให้เจ้าหน้าที่ตรวจสอบครับ"},
    ])
    assert "เที่ยวละ 50 บาท" not in reply["answer"]


def test_claim_request_without_parcel_instruction_does_not_quote_a_fee():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("warranty_claim"))
    reply = engine.answer("จอทัชไม่ติด ขอเคลมครับ")
    assert reply["handoff_reason"] == "warranty_claim_requested"
    assert "50 บาท" not in reply["answer"]


def test_product_quote_is_removed_without_dropping_a_spec_on_the_same_line():
    class InlinePriceAnswerer(RetailQuoteAnswerer):
        def answer(self, question, evidence, **kwargs):
            return "ราคา 1,299 บาท และรองรับ PD 30W ครับ", "llm_grounded"

    engine = ProductChatEngine(store=Store([{"name": "Acme Charger", "description": "กำลังชาร์จ: PD 30W"}]),
                               answerer=InlinePriceAnswerer("product_info", product_names=["Acme Charger"]))
    reply = engine.answer("Acme Charger ราคาเท่าไหร่และรองรับ PD กี่วัตต์")
    assert "PD 30W" in reply["answer"]
    assert "1,299" not in reply["answer"]


def test_charging_standard_cannot_become_a_brand_filter():
    answerer = GeminiAnswerer(Store([]))
    with patch.object(answerer, "_call", return_value=(
            '{"intent":"product_search","topic":"ค้นหาหัวชาร์จแบรนด์ AVS",'
            '"needs":["หัวชาร์จ AVS"],"requested_brand":"AVS","category":"หัวชาร์จ"}',
            "ok")):
        plan, _ = answerer.extract_intent("มีหัวชาร์จ AVS ไหมครับ", [], [], None,
                                         product_categories=["หัวชาร์จ"], product_brands=["CUKTECH"])
    assert plan["requested_brand"] is None
    assert "AVS" in " ".join(plan["needs"])


@pytest.mark.parametrize("question", [
    "ค่าส่งสินค้านี้เท่าไหร่ครับ",
    "ส่งเลขพัสดุกลับให้ตรวจสอบ ค่าส่งเท่าไหร่ครับ",
])
def test_generic_shipping_does_not_get_prior_inspection_fee(question):
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("shipping_policy"))
    result = engine.answer(question, history=[
        {"role": "assistant", "content": "รบกวนส่งสินค้ากลับมาให้เจ้าหน้าที่ตรวจสอบครับ"},
        {"role": "user", "content": "มีสินค้ารุ่นใหม่ไหมครับ"},
        {"role": "assistant", "content": "รุ่น A ครับ"},
    ])
    assert "50 บาท" not in result["answer"]


def test_price_mention_does_not_bypass_tax_invoice_handoff():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("tax_invoice_request"))
    result = engine.answer("ขอใบกำกับภาษีและขอทราบราคาด้วยครับ")
    assert result["handoff_reason"] == "tax_invoice_requested"


def test_general_warranty_explains_coverage_without_deciding_a_claim():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer(
        "warranty_info", general_warranty_coverage=True))
    reply = engine.answer("เงื่อนไขประกันครอบคลุมอะไรบ้างครับ")
    assert reply["status"] == "answered"
    for clause in ("การผลิต", "ตก", "แช่น้ำ", "ผิดประเภท"):
        assert clause in reply["answer"]


def test_a_customer_reporting_an_actual_incident_keeps_the_claim_handoff():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("warranty_claim"))
    reply = engine.answer("จอของผมแตกครับ ขอเคลม ประกันครอบคลุมไหมครับ")
    assert reply["handoff_reason"] == "warranty_claim_requested"
    assert "อยู่นอกเงื่อนไข" not in reply["answer"]


def test_claim_conversation_answers_the_two_leg_shipping_question():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("inspection_shipping_fee"))
    reply = engine.answer("คือเสียค่าส่งไปเอง แล้วก็มีค่าส่งกลับอีก 50 ใช่ไหมคะ", history=[
        {"role": "assistant", "content": "ได้รับภาพและวิดีโอประกอบการเคลมแล้วค่ะ"},
        {"role": "user", "content": "หัวชาร์จ type C ค่ะ"},
        {"role": "assistant", "content": "เจ้าหน้าที่จะตรวจสอบเงื่อนไขการรับประกันและติดต่อกลับค่ะ"},
    ])
    assert reply["reason"] == "inspection_shipping_fee"
    assert "เที่ยวละ 50 บาท" in reply["answer"]


@pytest.mark.parametrize("platform", ["shopee", "lazada", "tiktok"])
@pytest.mark.parametrize("question", [
    "ทำไมค่าส่ง 50 บาทต้องจ่ายเองคะ",
    "ทำไมราคา 50 ยาทต้องจ่ายเองคะ",
    "เรียกเก็บค่าขนส่งขากลับจากผมด้วยหรือครับ",
    "แล้วแบบนี้ผมต้องควักค่าขนส่งตอนส่งของเข้าไปเองด้วยหรือคะ",
])
def test_disputed_inspection_fee_only_offers_admin_help(platform, question):
    store = Store([])
    store.scope = {**store.scope, "platform": platform}
    engine = ProductChatEngine(store=store, answerer=GeminiAnswerer(store))
    with patch.object(engine.answerer, "_call", return_value=(
            '{"intent":"inspection_shipping_fee_question"}', "llm_grounded")):
        reply = engine.answer(question, history=[
            {"role": "assistant", "content": "รบกวนส่งสินค้ากลับไปตรวจเคลม มีค่าขนส่ง 50 บาทครับ"},
        ])
    assert reply["handoff_reason"] == "inspection_shipping_fee_question"
    assert reply["handoff_acknowledgement_only"] is True
    assert reply["answer"] == "เดี๋ยวผมประสานทีมแอดมินให้ดูแลต่อครับ"


@pytest.mark.parametrize("platform,intent,reason", [
    ("shopee", "warranty_claim", "warranty_claim_requested"),
    ("lazada", "repair", "repair_requested"),
    ("tiktok", "tax_invoice_request", "tax_invoice_requested"),
])
def test_case_already_requested_details_only_confirms_handoff(platform, intent, reason):
    store = Store([])
    store.scope = {**store.scope, "platform": platform}
    engine = ProductChatEngine(store=store, answerer=PlannedAnswerer(intent))
    reply = engine.answer("ส่งไปให้แล้วครับ ช่วยดำเนินการต่อด้วย", history=[
        {"role": "assistant", "content": "รบกวนแจ้งเลขออเดอร์และส่งรูปมาให้ตรวจสอบครับ"},
        {"role": "user", "content": "เรียบร้อยครับ"},
    ])
    assert reply["handoff_reason"] == reason
    assert reply["handoff_acknowledgement_only"] is True
    assert reply["answer"] == "เดี๋ยวผมรีบประสานทีมแอดมินให้ดูแลต่อครับ"


def test_duplicate_order_intake_is_escalated():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("external_purchase"))
    reply = engine.answer("ส่งข้อมูลไปแล้ว ช่วยตรวจสอบต่อให้หน่อยครับ", history=[
        {"role": "assistant", "content": "รบกวนส่งเลขหรือการ์ดออเดอร์ให้ตรวจสอบครับ"},
    ], commerce_lookup=lambda *_: {})
    assert reply["handoff_reason"] == "case_details_already_requested"
    assert reply["handoff_acknowledgement_only"] is True
    assert "เลข" not in reply["answer"]


@pytest.mark.parametrize("same_case", [True, False])
def test_only_requests_selected_for_the_current_case_suppress_intake(same_case):
    store = Store([])
    engine = ProductChatEngine(store=store, answerer=GeminiAnswerer(store))
    candidates = [{"customer_issue": "พาวเวอร์แบงก์ชาร์จไม่เข้า",
                   "shop_request": "รบกวนส่งคลิปตอนชาร์จครับ", "fields": ["video"]}]
    selected = "[1, 19]" if same_case else "[19]"
    with patch.object(engine.answerer, "_call", return_value=(
            f'{{"intent":"warranty_claim","relevant_case_requests":{selected}}}', "llm_grounded")) as classify:
        reply = engine.answer("ขอให้ช่วยดูเรื่องเคลมต่อครับ", history=[
            {"role": "assistant", "content": "รับทราบครับ", "case_requests": candidates},
        ])
    assert "CASE_REQUESTS" in classify.call_args.args[0]
    assert reply["handoff_reason"] == "warranty_claim_requested"
    assert bool(reply.get("handoff_acknowledgement_only")) is same_case


def test_follow_up_on_a_claim_does_not_send_the_same_list_again():
    asked = ("รบกวนขอข้อมูลเพิ่มเติมเพื่อใช้ในการตรวจสอบปัญหาที่เกิดขึ้นหน่อยนะครับ\n\n1. ชื่อ-นามสกุล\n"
             "2. เบอร์โทรติดต่อกลับ (รูปแบบ 0XX-XXXXXXX)\n3. เลขออเดอร์\n4. อาการที่พบ\n"
             "5. ภาพหรือวิดีโอแสดงอาการเสียหาย\n\nตอนนี้ผมได้ทำการส่งเรื่องให้แอดมินดูแลต่อแล้วครับ")
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("warranty_claim"))
    reply = engine.answer("นานจัง ต้องรอกี่วันครับ", history=[
        {"role": "user", "content": "หูฟังเปิดไม่ติดครับ ขอเคลม"}, {"role": "assistant", "content": asked}])
    assert reply["handoff_reason"] == "warranty_claim_requested"
    assert reply["handoff_acknowledgement_only"] is True


@pytest.mark.parametrize("intent", ["product_search", "product_info", "compatibility"])
def test_writing_and_review_both_keep_an_option_with_its_own_line(intent):
    store = Store([])
    store.runtime_config = lambda: {}
    answerer = GeminiAnswerer(store)
    prompts = []

    def call(prompt, *_, **__):
        prompts.append(prompt)
        return '{"answer":"มีสีเทาครับ","handoff_reason":"none"}', "llm_grounded"

    with patch.object(answerer, "_call", side_effect=call):
        answerer.answer("มีของ Air 4 ไหม", "สีเทา (Air 4)\nสีส้ม (4 Lite)", intent=intent)
    assert len(prompts) == 2
    assert all(OPTION_RULE in prompt for prompt in prompts)


def test_photo_and_white_flat_plug_question_points_to_the_shop_page():
    engine = ProductChatEngine(store=Store([{"name": "CUKTECH HA716T", "description": "หัวชาร์จ"}]),
                               answerer=PlannedAnswerer("stock_availability"))
    reply = engine.answer("ไม่มีสีขาว ขาแบนแล้วใช่ไหมคะ", vision_evidence=["อ่านข้อความบนภาพได้ว่า HA716T สีขาว ขาแบน"])
    assert reply["reason"] == "stock_not_provided"
    assert reply["answer"] == SHOP_PAGE_REDIRECT


def test_s3_rephrased_duplicate_from_review_and_a_different_measurement():
    prior = ("เปลี่ยนได้ครับ Black Shark S3 สามารถเปลี่ยนสายได้ โดยตัวเรือนรองรับขนาดสายนาฬิกา "
             "22 มิลลิเมตรครับ น้อง Black Shark ยินดีให้บริการข้อมูลเพิ่มเติมเสมอนะครับ")
    candidate = ("สามารถเปลี่ยนสายได้ครับ สำหรับ Black Shark S3 สามารถเปลี่ยนสายได้ "
                 "โดยตัวสายนาฬิกาจะมีขนาด 22 มิลลิเมตรครับ")
    history = [{"role": "assistant", "content": prior}]
    assert _repeats_recent_answer(candidate, history)
    assert not _repeats_recent_answer(candidate.replace("22", "20"), history)


def test_returned_parcel_sends_a_flag_that_asks_for_nothing_again():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("return_parcel"))
    reply = engine.answer("ส่งของไปทางไปรษณีย์แล้วครับ")

    assert reply["handoff_reason"] == "return_parcel_verification"
    assert reply["handoff_acknowledgement_only"] is True


class ShippingStore(Store):
    def shipping_policy(self, platform):
        return {"policy": {"business_day_rule_th": "จัดส่งเฉพาะวันทำการ",
                           "raw_data": "กทม. และปริมณฑล 1-2 วัน ต่างจังหวัด 3-5 วัน"},
                "methods": [{"method_code": "spx_express", "display_name_th": "SPX Express"}]}


class ShippingAnswerer(PlannedAnswerer):
    def _call(self, *args, **kwargs):
        return '{"method_code": null}', "llm_grounded"

    def answer(self, question, evidence, **kwargs):
        self.evidence = evidence
        return "จัดส่งเฉพาะวันทำการ กทม. 1-2 วันครับ", "llm_grounded"


def test_shipping_question_without_a_carrier_gets_the_general_policy():
    answerer = ShippingAnswerer("shipping_policy")
    reply = ProductChatEngine(store=ShippingStore([]), answerer=answerer).answer("ส่งเวลาไหนครับ")

    assert reply["status"] == "answered"
    assert reply["reason"] == "shipping_policy_general"
    assert "ต่างจังหวัด 3-5 วัน" in answerer.evidence
    assert not reply.get("handoff_required")


def test_general_warranty_question_gets_the_shop_terms():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer(
        "warranty_info", general_warranty_coverage=True))
    reply = engine.answer("สินค้ามีรับประกันไหม")

    assert reply["answer"] == WARRANTY_TERMS
    assert "ภายใน 7 วัน" in reply["answer"]


def test_model_warranty_answer_includes_the_shop_terms():
    class DurationAnswerer(PlannedAnswerer):
        def answer(self, question, evidence, **kwargs):
            return "Acme Charger รับประกัน 1 ปีครับ", "llm_grounded"

    engine = ProductChatEngine(store=Store([{"name": "Acme Charger", "description": "รับประกัน 1 ปี"}]),
                               answerer=DurationAnswerer("warranty_info", product_names=["Acme Charger"]))
    reply = engine.answer("Acme Charger ประกันกี่ปี", product_name="Acme Charger")

    assert reply["answer"].startswith("Acme Charger รับประกัน 1 ปีครับ")
    assert reply["answer"].endswith(WARRANTY_TERMS)


@pytest.mark.parametrize("label,answered", [
    ("Acme C10 (สายชาร์จ)", True),
    ("Acme C10 (Limited Edition)", False),
    ("Acme C10P (สายชาร์จ)", False),
])
def test_warranty_answer_sees_faqs_stored_under_the_name_with_its_type(label, answered):
    class EvidenceAnswerer(PlannedAnswerer):
        evidence = ""

        def answer(self, question, evidence, **kwargs):
            self.evidence = evidence
            return "ตอบตามข้อมูลร้านครับ", "llm_grounded"

    products = [{"name": "Acme C10", "description": "ประเภท: สายชาร์จ", "category": "สายชาร์จ"},
                {"name": label, "description": "สายชาร์จ ยี่ห้อ Acme", "category": "สายชาร์จ"}]
    faqs = [{"model_name": label, "question": "รับประกันนานเท่าไหร่?", "answer": "ระยะเวลาการรับประกัน 2 ปี"}]
    answerer = EvidenceAnswerer("warranty_info", product_names=["Acme C10"])
    ProductChatEngine(store=Store(products, faqs), answerer=answerer).answer("ประกันกี่ปี", product_name="Acme C10")

    assert ("รับประกัน 2 ปี" in answerer.evidence) is answered


def test_warranty_terms_are_not_a_request_for_case_details():
    assert requested_case_details(WARRANTY_TERMS) == set()

    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("warranty_claim"))
    reply = engine.answer("ขอเคลมครับ", history=[{"role": "assistant", "content": WARRANTY_TERMS}])

    assert reply["handoff_reason"] == "warranty_claim_requested"
    assert not reply.get("handoff_acknowledgement_only")


def test_acknowledgement_does_not_assume_the_customer_was_troubleshooting():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("acknowledgement"))
    reply = engine.answer("กำลังดูอยู่ครับ", history=[{"role": "assistant", "content": "แนะนำรุ่นนี้ครับ"}])

    assert "คำแนะนำก่อนหน้า" not in reply["answer"]


@pytest.mark.parametrize("intent", ["compatibility", "product_search", "product_info"])
def test_every_charging_stage_separates_normal_and_fast_charging(intent):
    answerer = GeminiAnswerer(RuntimeStore([]))
    reply = '{"answer": "ชาร์จแบบปกติได้ครับ ส่วนชาร์จเร็วยังยืนยันไม่ได้", "handoff_reason": "none"}'
    with patch.object(answerer, "_call", return_value=(reply, "llm_grounded")) as call:
        answerer.answer("ใช้กับมือถือผมได้ไหม", "หัวชาร์จมีพอร์ต USB-C", intent=intent)

    prompts = [item.args[0] for item in call.call_args_list]
    assert len(prompts) >= 2
    assert all(CHARGING_VERDICT_RULE in prompt for prompt in prompts[:2])


def test_asking_which_cable_fits_a_discussed_charger_searches_the_catalog():
    answerer = GeminiAnswerer(Store([]))
    with patch.object(answerer, "_call", return_value=(None, "llm_unavailable")) as call:
        answerer.extract_intent("แล้วใช้สายชาร์จไหนได้", [], ["Acme Charger"], product_categories=["สายชาร์จ"])

    assert ("already named in this chat is product_search, not compatibility or product_info: category is the wanted "
            "accessory's category, the discussed product stays in product_names as reference, and "
            "product_recommendation_request is true") in call.call_args_list[0].args[0]


def test_accessory_selection_matches_ports_and_the_charger_maximum():
    answerer = GeminiAnswerer(Store([]))
    with patch.object(answerer, "_call", return_value=('{"product_names": []}', "llm_grounded")) as call:
        answerer.select_products("ใช้สายไหนได้", [], [{"name": "Acme Cable", "description": "5A"}])

    assert CABLE_MATCH_RULE in call.call_args_list[0].args[0]


def test_a_request_for_staff_is_flagged_even_when_it_reads_like_a_greeting():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer(
        "smalltalk", admin_handoff_reason="customer_requested_agent"))
    reply = main._finalize_handoff_reply(engine.answer("ติดต่อเจ้าหน้าที่"))

    assert reply["handoff_required"] is True
    assert reply["handoff_reason"] == "customer_requested_agent"


def test_the_classifier_can_report_a_request_for_staff():
    answerer = GeminiAnswerer(Store([]))
    reply = '{"intent": "smalltalk", "admin_handoff_reason": "customer_requested_agent"}'
    with patch.object(answerer, "_call", return_value=(reply, "llm_grounded")) as call:
        plan, reason = answerer.extract_intent("จะได้คุยกับคนไหม", [], [])

    assert plan["admin_handoff_reason"] == "customer_requested_agent"
    assert "customer_requested_agent" in call.call_args_list[0].args[0]


def test_an_unknown_intent_is_retried_with_the_allowed_list():
    answerer = GeminiAnswerer(Store([]))
    replies = [('{"intent": "faq_question"}', "llm_grounded"), ('{"intent": "product_info"}', "llm_grounded")]
    with patch.object(answerer, "_call", side_effect=replies) as call:
        plan, reason = answerer.extract_intent("เปลี่ยนสายอย่างไร", [], [])

    retry = call.call_args_list[1].args[0]
    assert (plan["intent"], reason) == ("product_info", "intent_resolved")
    assert "'faq_question' is not an intent" in retry
    assert "troubleshooting" in retry.split("\n")[0]


def test_classifier_prompt_states_the_intent_boundaries():
    answerer = GeminiAnswerer(Store([]))
    with patch.object(answerer, "_call", return_value=(None, "llm_unavailable")) as call:
        answerer.extract_intent("มีรุ่นไหนบ้าง", [], [])

    for rule in (
        "faq_question is true for requests for usage instructions, setup or a known FAQ, not for specifications or "
        "compatibility. It is never an intent value.",
        "- product_info: what one named model itself has, offers or supports, such as plug versions, slots, SIM or "
        "network support",
        "including how fast or at how many watts it charges a named device",
        "for a device the customer already owns, named now or earlier in this chat",
        "Without such a device it is product_search.",
        "a whole category (naming no model, feature or requirement)",
    ):
        assert rule in call.call_args_list[0].args[0]


def test_asking_for_a_part_without_an_owned_device_searches_the_catalog():
    class FilterAnswerer(PlannedAnswerer):
        def select_products(self, *args, **kwargs):
            return ["Acme Filter"], "products_selected"

        def answer(self, question, evidence, **kwargs):
            return "ร้านมี Acme Filter ครับ", "llm_grounded"

    store = Store([{"name": "Acme Filter", "category": "ไส้กรอง", "description": "ไส้กรองอากาศ"}])
    engine = ProductChatEngine(store=store, answerer=FilterAnswerer("spare_part", category="ไส้กรอง"))
    reply = engine.answer("มีไส้กรองขายไหมครับ")

    assert reply["status"] == "answered"
    assert reply.get("handoff_reason") != "spare_part_not_listed"
    assert "Acme Filter" in reply["answer"]


def test_a_brand_wide_speed_entry_does_not_confirm_a_model():
    assert "brand-wide entry does not name the model" in CHARGING_VERDICT_RULE


@pytest.mark.parametrize("open_request,continues,intent,expected", [
    ("tax_invoice_request", True, "shipping_policy", "tax_invoice_request"),
    ("warranty_claim", True, "order_status", "warranty_claim"),
    ("tax_invoice_request", False, "shipping_policy", "shipping_policy"),
    ("tax_invoice_request", True, "acknowledgement", "acknowledgement"),
    ("repair", True, "troubleshooting", "troubleshooting"),
    (None, True, "shipping_policy", "shipping_policy"),
    ("something_else", True, "shipping_policy", "shipping_policy"),
])
def test_follow_up_keeps_the_topic_staff_are_already_handling(open_request, continues, intent, expected):
    answerer = GeminiAnswerer(RuntimeStore([]))
    reply = json.dumps({"open_request": open_request, "continues_open_request": continues, "topic": "ระยะเวลา",
                        "intent": intent, "needs": [], "product_names": []}, ensure_ascii=False)
    with patch.object(answerer, "_call", return_value=(reply, "llm_grounded")):
        plan, reason = answerer.extract_intent("นานจังเลยอะตั้ง 30 วัน", [], [])

    assert (plan["intent"], reason) == (expected, "intent_resolved")
