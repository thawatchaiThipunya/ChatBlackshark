import json
from unittest.mock import Mock, patch

import pytest

from backend.app import legacy_data, main
from backend.app.engine_v2 import ProductChatEngine
from backend.tests.test_engine_policy_flow import Answerer, Store


def test_mongo_title_wins_over_supabase_item_id_and_does_not_supply_facts():
    scope = {"platform": "shopee", "shop_id": "1", "shop_name": "Shop A"}
    products = [{"name": "Model One"}, {"name": "Model Two", "item_ids": ["123"]}]
    with patch.object(legacy_data, "shop_alias_is_unique", return_value=True), patch.object(
        legacy_data, "product_identities_by_ids",
        return_value={"123": {"name": "Model One", "description": "external facts"}},
    ) as lookup:
        rows, missing = main._resolve_shop_cards(scope, "Shop A", ["123", "456"], [], products)
    lookup.assert_called_once_with(["123", "456"], "Shop A")
    assert rows == [{"item_id": "123", "name": "Model One", "product_name": "Model One"}]
    assert missing == ["456"]


def test_ambiguous_mongo_shop_only_uses_current_supabase_catalog():
    scope = {"platform": "shopee", "shop_id": "1", "shop_name": "Shop A"}
    with patch.object(legacy_data, "shop_alias_is_unique", return_value=False), patch.object(
        legacy_data, "product_identities_by_ids",
    ) as lookup:
        rows, missing = main._resolve_shop_cards(scope, "Shop A", ["123", "456"], [],
                                                [{"name": "Model One", "item_ids": [123]}])
    lookup.assert_not_called()
    assert [row["product_name"] for row in rows] == ["Model One"]
    assert missing == ["456"]


def test_order_summary_preserves_pickup_deadline_and_top_level_tracking():
    result = legacy_data._order_summary({
        "order_status": "PROCESSED", "pickup_done_time": 1760000000,
        "ship_by_date": 1760001000, "tracking_no": "TRACK-001", "update_time": 1760002000,
    })
    assert result["order_status"] == "กำลังเตรียมสินค้า"
    assert result["pickup_at"] == legacy_data._iso(1760000000)
    assert result["ship_by_at"] == legacy_data._iso(1760001000)
    assert result["delivered_at"] is None
    assert result["tracking_numbers"] == ["TRACK-001"]


def test_card_with_multiple_models_asks_for_model():
    products = [{"name": "Model One"}, {"name": "Model Two"}]
    engine = ProductChatEngine(store=Store(products), answerer=Answerer("product_info"))
    reply = engine.answer("การ์ดสินค้า", card_context=[{"product_name": p["name"]} for p in products],
                          intent_hint="card_followup")
    assert "รุ่นไหน" in reply["answer"]
    assert all(p["name"] in reply["answer"] for p in products)


def test_repair_has_its_own_handoff_reason():
    engine = ProductChatEngine(store=Store([]), answerer=Answerer("repair"))
    assert engine.answer("ส่งเครื่องซ่อมได้ไหม")["handoff_reason"] == "repair_requested"


def test_delivery_date_is_from_delivered_tracking_event_only():
    base = {
        "order_status": "COMPLETED", "update_time": 1760009000,
        "tracking_info": [
            {"logistics_status": "PICKED_UP", "update_time": 1760000000},
            {"logistics_status": "DELIVERED", "update_time": 1760006000},
            {"logistics_status": "RETURNED", "update_time": 1760008000},
        ],
    }
    assert legacy_data._order_summary(base)["delivered_at"] == legacy_data._iso(1760006000)
    base["package_list"] = [{"logistics_status": "LOGISTICS_DELIVERY_DONE"},
                            {"logistics_status": "LOGISTICS_DELIVERY_FAILED"}]
    assert legacy_data._order_summary(base)["delivered_at"] is None


class PlannedAnswerer(Answerer):
    def __init__(self, intent, **plan):
        super().__init__(intent)
        self.plan = plan

    def extract_intent(self, *args, **kwargs):
        plan, reason = super().extract_intent(*args, **kwargs)
        return {**plan, **self.plan}, reason


def test_partial_card_does_not_substitute_verified_item_for_unverified_item():
    product = {"name": "Model One", "description": "Example verified description"}
    answerer = PlannedAnswerer("product_info", card_reference="unverified")
    engine = ProductChatEngine(store=Store([product]), answerer=answerer)
    reply = engine.answer("ขอสเปคของชิ้นที่สอง", card_context=[{"product_name": product["name"]}],
                          partial_card=True)
    assert reply["reason"] == "card_product_unverified"
    assert reply["sources"] == []
    assert answerer.evidence == ""


def test_partial_card_answer_uses_only_verified_product_and_reports_gap():
    products = [{"name": "Model One", "description": "VERIFIED"},
                {"name": "Model Two", "description": "UNRELATED"}]
    answerer = PlannedAnswerer("product_info", product_names=["Model One", "Model Two"], card_reference="all")
    engine = ProductChatEngine(store=Store(products), answerer=answerer)
    reply = engine.answer("ขอสเปคของทั้งสองชิ้น", card_context=[{"product_name": "Model One"}],
                          partial_card=True)
    assert reply["reason"] == "source_match"
    assert "VERIFIED" in answerer.evidence
    assert "UNRELATED" not in answerer.evidence
    assert "รายการอื่น" in reply["answer"]


@pytest.mark.parametrize(("intent", "message", "reason"), [
    ("warranty_claim", "ทัชไม่ได้ ขอเคลมครับ", "warranty_claim_requested"),
    ("product_damage", "จอแตก ขอส่งเคลมครับ", "product_damage_reported"),
    ("severe_product_damage", "หัวชาร์จช็อตแล้วไหม้ครับ", "severe_product_damage"),
    ("repair", "ขอส่งตรวจซ่อมครับ", "repair_requested"),
    ("tax_invoice_request", "ออกใบกำกับภาษีได้ไหมครับ", "tax_invoice_requested"),
])
@pytest.mark.parametrize("order_reference", [None, "261202QATEST42"])
def test_after_sales_handoff_does_not_look_up_an_order(intent, message, reason, order_reference):
    lookup = Mock(side_effect=AssertionError("handoff intake must not query an order"))
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer(intent))
    reply = main._finalize_handoff_reply(engine.answer(
        message, commerce_lookup=lookup, order_reference=order_reference))
    assert reply["handoff_required"] is True
    assert reply["handoff_reason"] == reason
    assert reply.get("order_reference") == order_reference
    lookup.assert_not_called()


def test_missing_order_after_external_purchase_is_distinct_from_database_failure():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("external_purchase"))
    for data, expected in [
        ({"order_reference": ""}, "order_reference_required"),
        ({"order_reference": "ORDER-123", "orders": []}, "external_purchase_order_not_found"),
        ({"unavailable": True}, "order_lookup_unavailable"),
    ]:
        assert engine.answer("ซื้อจากร้านอื่น", commerce_lookup=lambda *_args: data)["reason"] == expected


def test_delivery_route_never_uses_outbound_lookup_for_return_parcel():
    engine = ProductChatEngine(store=Store([]),
                               answerer=PlannedAnswerer("return_parcel", return_tracking_numbers=["RETURN-001"]))
    lookup = Mock(side_effect=AssertionError("return topic must not query outgoing order"))
    reply = engine.answer("ส่งของกลับแล้ว", vision_evidence=["เลขติดตามพัสดุขากลับ RETURN-001"],
                          commerce_lookup=lookup)
    lookup.assert_not_called()
    assert reply["return_tracking_numbers"] == ["RETURN-001"]
    assert reply["handoff_reason"] == "return_parcel_verification"


def test_delay_uses_pickup_tracking_and_matching_shipping_policy():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("delivery_delay"))
    data = {"orders": [{"order_sn": "ORDER-123", "order_status": "จัดส่งแล้ว",
                        "shipping_carrier": "Carrier Two", "pickup_at": "2026-11-26T19:15:00+00:00",
                        "tracking_numbers": ["TRACK-123"]}]}
    reply = engine.answer("ทำไมของยังมาไม่ถึง", commerce_lookup=lambda *_args: data)
    assert "27/11/2026" in reply["answer"]
    assert "TRACK-123" in reply["answer"]
    assert "Carrier Two" in reply["answer"]
    assert "Carrier One" not in reply["answer"]
    assert reply["reason"] == "carrier_delivery_delay_guidance"


def test_brand_inventory_and_missing_brand_alternatives_are_category_scoped():
    class CatalogAnswerer(PlannedAnswerer):
        def select_products(self, question, needs, candidates):
            assert [row["name"] for row in candidates] == ["Model One"]
            return ["Model One"], "products_selected"

    products = [{"name": "Model One", "brand": "Watch Brand", "category": "watch", "description": "GPS"},
                {"name": "Model Two", "brand": "Audio Brand", "category": "audio"}]
    answerer = CatalogAnswerer("product_search", category="watch", catalog_list="brands")
    engine = ProductChatEngine(store=Store(products), answerer=answerer)
    reply = engine.answer("ร้านมีนาฬิกาแบรนด์อะไรบ้าง")
    assert "- Watch Brand" in reply["answer"]
    assert "Audio Brand" not in reply["answer"]
    answerer.plan = {"category": "watch", "requested_brand": "Outside Brand"}
    reply = engine.answer("มีนาฬิกา Outside Brand ไหม")
    assert reply["reason"] == "brand_not_in_shop_catalog"
    assert "Model One" in answerer.evidence
    assert "Model Two" not in answerer.evidence


@pytest.mark.parametrize(("kind", "question", "items"), [
    ("brands", "ร้านมีแบรนด์อะไรบ้าง", ["Watch Brand", "Audio Brand"]),
    ("models", "ร้านมีรุ่นอะไรบ้าง", ["Model One", "Model Two"]),
    ("categories", "ร้านมีหมวดสินค้าอะไรบ้าง", ["watch", "audio"]),
])
def test_catalog_lists_use_compact_bullets_and_vary_the_opening(kind, question, items):
    products = [{"name": "Model One", "brand": "Watch Brand", "category": "watch"},
                {"name": "Model Two", "brand": "Audio Brand", "category": "audio"}]
    engine = ProductChatEngine(store=Store(products),
                               answerer=PlannedAnswerer("product_search", catalog_list=kind))

    reply = engine.answer(question)

    heading, bullets = reply["answer"].split("\n\n")
    assert heading
    assert bullets.splitlines() == [f"- {item}" for item in items]
    followup = engine.answer(question, history=[{"role": "assistant", "content": reply["answer"]}])
    followup_heading, followup_bullets = followup["answer"].split("\n\n")
    assert heading != followup_heading
    assert bullets == followup_bullets


def test_bundle_keeps_product_id_and_title_together_when_a_child_has_no_title():
    from backend.app.chat_inputs import card_references, normalize_chat_input

    event = normalize_chat_input({"message_type": "bundle_message", "children": [
        {"message_type": "item", "item_id": "111"},
        {"message_type": "item", "item_id": "222", "item_name": "Model Two"},
        {"message_type": "item", "item_name": "Model Three"},
    ]})
    assert card_references(event) == [("111", ""), ("222", "Model Two"), ("", "Model Three")]


def test_payload_title_with_unowned_id_cannot_authorize_product_identity():
    scope = {"platform": "shopee", "shop_id": "1", "shop_name": "Shop A"}
    with patch.object(legacy_data, "shop_alias_is_unique", return_value=True), patch.object(
        legacy_data, "product_identities_by_ids", return_value={},
    ):
        rows, missing = main._resolve_shop_cards(scope, "Shop A", ["456"], ["Model One"],
                                                [{"name": "Model One", "item_ids": ["123"]}])
    assert rows == []
    assert missing == ["456"]


def test_latest_unresolved_card_does_not_inherit_old_card_facts():
    answerer = PlannedAnswerer("product_info", product_names=["Model One"], card_reference="unverified")
    engine = ProductChatEngine(store=Store([{"name": "Model One", "description": "OLD CARD"}]),
                               answerer=answerer)
    reply = engine.answer("รุ่นนี้มีสเปคยังไง", history=[
        {"role": "user", "content": "Model One", "card_product_names": ["Model One"]},
        {"role": "user", "content": "[การ์ดสินค้า]", "card_product_names": [], "unresolved_card": True},
    ])
    assert reply["reason"] == "card_product_unverified"
    assert answerer.evidence == ""


def test_model_sku_does_not_pass_as_order_reference():
    assert main._extract_order_number("หูฟัง BS-TWS999 เสีย ขอเคลมครับ") == ""
    assert main._extract_order_number("ขอเคลมออเดอร์ 261128AB12CDEF ครับ") == "261128AB12CDEF"


@pytest.mark.parametrize("selected_indexes", [[], [0]])
def test_spec_evidence_combines_description_with_only_selected_faqs(selected_indexes):
    product = {"name": "Model One", "description": "SPEC DESCRIPTION"}
    faq = {"model_name": "Model One", "question": "FAQ QUESTION", "answer": "FAQ SOURCE"}
    answerer = PlannedAnswerer("product_info", product_names=["Model One"], faq_question=False)
    answerer.select_faqs = Mock(return_value=(selected_indexes, "faq_selected"))
    engine = ProductChatEngine(store=Store([product], [faq]), answerer=answerer)
    reply = engine.answer("ขอสเปครุ่น Model One")
    answerer.select_faqs.assert_called_once()
    assert "SPEC DESCRIPTION" in answerer.evidence
    assert ("FAQ SOURCE" in answerer.evidence) == bool(selected_indexes)
    assert reply["matched_question"] == (faq["question"] if selected_indexes else None)
    assert "FAQ_MODEL_LABELS" not in answerer.evidence


def test_exact_spec_uses_only_the_active_shop_rows_for_the_same_model():
    product = {"name": "Model One", "description": "Bluetooth: 5.4", "source": {"file": "a.xlsx"}}
    other_product = {**product, "description": "Wi-Fi: 802.11ax", "source": {"file": "b.xlsx"}}
    answerer = PlannedAnswerer("product_info", product_names=["Model One"], faq_question=False)
    current_store = Store([product])
    other_store = Store([other_product])
    other_store.scope = {**current_store.scope, "shop_id": "2"}
    current_shop = ProductChatEngine(store=current_store, answerer=answerer)
    other_shop = ProductChatEngine(store=other_store, answerer=answerer)
    question = "Model One ขอรายละเอียดเรื่อง Wi-Fi หน่อยครับ"

    other_reply = other_shop.answer(question)
    current_reply = current_shop.answer(question)

    assert "802.11ax" in other_reply["answer"]
    assert other_reply["sources"] == [{"file": "b.xlsx"}]
    assert "802.11ax" not in current_reply["answer"]
    assert current_reply["sources"] == [{"file": "a.xlsx"}]
    assert "802.11ax" not in answerer.evidence


def test_conflicting_exact_spec_rows_continue_to_grounded_answer():
    products = [{"name": "Model One", "description": "Bluetooth: 5.4"},
                {"name": "Model One", "description": "Bluetooth: 5.3"}]
    answerer = PlannedAnswerer("product_info", product_names=["Model One"], faq_question=False)
    engine = ProductChatEngine(store=Store(products), answerer=answerer)
    engine.answer("Model One ขอรายละเอียดเรื่อง Bluetooth หน่อยครับ")

    assert "Bluetooth: 5.4" in answerer.evidence
    assert "Bluetooth: 5.3" in answerer.evidence


@pytest.mark.parametrize(("intent", "field", "description", "value"), [
    ("product_search", "อุปกรณ์ภายในกล่อง", "อุปกรณ์ภายในกล่อง: เครื่องโกนหนวดและคู่มือ", "เครื่องโกนหนวดและคู่มือ"),
    ("product_info", "- มีให้เลือก 2 สี", "- มีให้เลือก 2 สี: สีดำและสีฟ้า", "สีดำและสีฟ้า"),
    ("product_info", "ขนาดภาพที่ฉาย", "ขนาดภาพที่ฉาย: 40 - 120 นิ้ว_x000d_", "40 - 120 นิ้ว"),
])
def test_explicit_scoped_field_requires_documented_value(intent, field, description, value):
    product = {"name": "Model One", "description": description, "source": {"file": "shop.xlsx"}}
    answerer = PlannedAnswerer(intent, product_names=["Model One"] if intent == "product_info" else [],
                              requested_brand="Model",
                              product_recommendation_request=intent == "product_search", faq_question=False)
    reply = ProductChatEngine(store=Store([product]), answerer=answerer).answer(
        f"Model One ขอรายละเอียดเรื่อง {field} หน่อยครับ")

    assert reply["intent"] == "product_info"
    assert value in reply["answer"]
    assert "_x000d_" not in reply["answer"]
    assert reply["sources"] == [{"file": "shop.xlsx"}]


def test_exact_spec_faq_wins_over_similarly_worded_output_faq():
    product = {"name": "Model One", "description": "พาวเวอร์แบงก์", "source": {"file": "shop.xlsx"}}
    incoming = {"model_name": "Model One", "question": "ชาร์จเข้าได้กี่วัตต์?", "answer": "รับไฟสูงสุด 90W",
                "source": {"file": "shop.xlsx", "cell": "C4"}}
    outgoing = {**incoming, "question": "จ่ายไฟได้กี่วัตต์?", "answer": "จ่ายไฟสูงสุด 120W"}
    answerer = PlannedAnswerer("product_info", product_names=["Model One"], faq_question=False)
    answerer.select_faqs = Mock(side_effect=AssertionError("Exact FAQ should be selected without another call"))
    engine = ProductChatEngine(store=Store([product], [outgoing, incoming]), answerer=answerer)

    reply = engine.answer("Model One ชาร์จเข้าได้กี่วัตต์?")

    assert reply["matched_question"] == incoming["question"]
    assert "90W" in answerer.evidence
    assert "120W" not in answerer.evidence


def test_spare_part_model_must_match_verified_compatible_model():
    class SpareAnswerer(PlannedAnswerer):
        def select_products(self, question, needs, candidates):
            return ["Charge Cable Z"], "products_selected"

        def _call(self, prompt, **kwargs):
            return ('{"name":"Charge Cable Z","quote":"รองรับ Model Two Plus",'
                    '"compatible_model":"Model Two Plus"}'), "llm_grounded"

    products = [{"name": "Model Two", "description": "Watch model"},
                {"name": "Model Two Plus", "description": "Watch model plus"},
                {"name": "Charge Cable Z", "description": "รองรับ Model Two Plus"}]
    answerer = SpareAnswerer("spare_part", product_names=["Model Two"])
    engine = ProductChatEngine(store=Store(products), answerer=answerer)
    reply = engine.answer("มีสายชาร์จ Model Two ขายแยกไหม")
    assert reply["handoff_reason"] == "spare_part_not_listed"
    assert answerer.evidence == ""
    answerer.plan = {"product_names": ["Model Two Plus"]}
    result = engine.answer("มีสายชาร์จ Model Two Plus ขายแยกไหม")
    assert result["reason"] == "source_match"
    assert "Charge Cable Z" in answerer.evidence


def test_botworker_order_card_and_followup_use_same_scoped_order():
    from contextlib import ExitStack
    from backend.app.chat_inputs import NormalizedChatInput

    scope = {"platform": "shopee", "shop_id": "1", "shop_name": "Shop A"}
    knowledge = {"products": [], "faqs": []}
    card = NormalizedChatInput(message_type="order", order_sn="261128AB12CDEF")
    followup = NormalizedChatInput(message_type="text", text="ทำไมของยังมาไม่ถึง")
    request = main.LegacyEngineAnswerRequest(conversation_id="conv-1", message_id="msg-1",
                                             shop_id="1", platform="shopee")
    order = {"order_sn": "261128AB12CDEF", "order_status": "จัดส่งแล้ว",
             "items": [{"name": "Purchased Watch"}], "pickup_at": "2026-11-28T00:00:00Z",
             "shipping_carrier": "Carrier Two", "tracking_numbers": ["TRACK-001"]}
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("delivery_delay"))
    with ExitStack() as stack:
        def mock(obj, name, **kwargs):
            return stack.enter_context(patch.object(obj, name, **kwargs))

        mock(main, "_authorize_engine_request")
        mock(main, "_shop_context", return_value=(scope, knowledge))
        messages = mock(legacy_data, "get_inbound_message")
        mock(legacy_data, "get_conversation",
             return_value={"legacy_shop_name": "Shop A", "customer_id": "buyer-1"})
        history = mock(legacy_data, "history_for_conversation", return_value=[])
        mock(legacy_data, "shop_alias_is_unique", return_value=True)
        lookup = mock(legacy_data, "find_customer_order", return_value=order)
        mock(main, "ProductChatEngine", return_value=engine)

        messages.return_value = {"event": card, "media": []}
        reply = main.legacy_engine_answer(request)
        assert reply["reason"] == "order_card_followup"
        assert all(value in reply["answer"] for value in ("261128AB12CDEF", "Purchased Watch"))
        assert "TRACK-001" not in reply["answer"]
        assert reply["handoff_required"] is False
        lookup.assert_called_once_with("buyer-1", "Shop A", "261128AB12CDEF")

        lookup.reset_mock()
        messages.return_value = {"event": followup, "media": []}
        history.return_value = [{"role": "user", "content": "[การ์ดคำสั่งซื้อ]", "order_sn": card.order_sn}]
        reply = main.legacy_engine_answer(request)
        assert reply["reason"] == "carrier_delivery_delay_guidance"
        assert "TRACK-001" in reply["answer"]
        assert "3–5 วัน" not in reply["answer"]
        assert reply["handoff_required"] is False
        lookup.assert_called_once_with("buyer-1", "Shop A", "261128AB12CDEF")


def test_botworker_sticker_uses_conversation_without_calling_vision_again():
    from backend.app.chat_inputs import NormalizedChatInput

    class StickerAnswerer(Answerer):
        def answer(self, question, evidence, **kwargs):
            assert kwargs["history"][-1]["content"] == "ขอบคุณที่ช่วยตรวจสอบนะคะ"
            assert "ห้ามบรรยายภาพ" in evidence
            return "ยินดีที่ได้ช่วยนะคะ", "llm_grounded"

    scope = {"platform": "shopee", "shop_id": "1", "shop_name": "Shop A"}
    message = {"event": NormalizedChatInput("sticker"), "media": [{"url": "https://example.test/sticker.png"}]}
    request = main.TicketAnswerRequest(conversation_id="conv-1", message_id="msg-1",
                                       shop_id="1", platform="shopee")
    with patch.object(main, "_shop_context", return_value=(scope, {"products": [], "faqs": []})), \
         patch.object(legacy_data, "get_inbound_message", return_value=message), \
         patch.object(legacy_data, "get_conversation", return_value={ "legacy_shop_name": "Shop A"}), \
         patch.object(legacy_data, "history_for_conversation",
                      return_value=[{"role": "user", "content": "ขอบคุณที่ช่วยตรวจสอบนะคะ"}]), \
         patch.object(main, "_describe_legacy_media") as vision, \
         patch.object(main, "ProductChatEngine", return_value=ProductChatEngine(
             store=Store([]), answerer=StickerAnswerer("smalltalk"))):
        reply = main._answer_legacy_message(request)
    vision.assert_not_called()
    assert reply["reason"] == "sticker_received"
    assert reply["answer"] == "ยินดีที่ได้ช่วยนะคะ"


def test_tax_invoice_request_goes_directly_to_admin_with_its_own_reason():
    from backend.app.engine_v2 import GeminiAnswerer

    store = Store([])
    answerer = GeminiAnswerer(store)
    engine = ProductChatEngine(store=store, answerer=answerer)
    with patch.object(answerer, "_call", return_value=(
        '{"intent":"tax_invoice_request","topic":"issue a tax invoice","needs":["invoice"],"requested_price":true}',
        "intent_resolved",
    )) as model_call:
        reply = main._finalize_handoff_reply(engine.answer("รบกวนออกใบกำกับภาษีให้หน่อยครับ"))
    assert reply["handoff_required"] is True
    assert reply["handoff_reason"] == "tax_invoice_requested"
    assert reply["answer"] == "ได้ครับ เดี๋ยวผมประสานแอดมินให้ติดต่อเรื่องใบกำกับภาษีนะครับ"
    model_call.assert_called_once()


def test_partial_card_can_answer_verified_models_when_model_marks_card_partly_unverified():
    from backend.app.engine_v2 import GeminiAnswerer

    store = Store([{"name": "Model One", "description": "VERIFIED DESCRIPTION"}])
    answerer = GeminiAnswerer(store)
    engine = ProductChatEngine(store=store, answerer=answerer)
    with patch.object(answerer, "_call", side_effect=[
        ('{"intent":"product_info","product_names":["Model One"],"product_mentions":["ทั้งสองชิ้น"],'
         '"card_reference":"unverified"}', "intent_resolved"),
        ('{"card_reference":"all"}', "intent_resolved"),
    ]) as classify, patch.object(answerer, "answer", return_value=("ข้อมูลของ Model One ครับ", "llm_grounded")) as answer:
        reply = engine.answer("ขอสเปกของทั้งสองชิ้นที่ส่งมา",
                              card_context=[{"product_name": "Model One"}], partial_card=True)
    assert reply["reason"] == "source_match"
    assert "VERIFIED DESCRIPTION" in answer.call_args.args[1]
    assert "รายการอื่น" in reply["answer"]
    assert classify.call_args.kwargs["source"] == "chat.card_scope"


def test_named_brand_availability_is_preserved_when_classifier_also_requests_alternatives():
    from backend.app.engine_v2 import GeminiAnswerer

    answerer = GeminiAnswerer(Store([]))
    with patch.object(answerer, "_call", return_value=(
        '{"intent":"product_search","requested_brand":"Demo Outside","brand_alternative_request":true}',
        "intent_resolved",
    )):
        plan, _ = answerer.extract_intent("มีนาฬิกาแบรนด์ Demo Outside ไหม", [], [])
    assert plan["requested_brand"] == "Demo Outside"
    assert not plan["brand_alternative_request"]


@pytest.mark.parametrize(("question", "category", "need"), [
    ("มีหัวชาร์จ avs ไหมครับ", "หัวชาร์จ", "รองรับ AVS"),
    ("pd 3.0 มีไหมครับ", "หัวชาร์จ", "รองรับ PD 3.0"),
    ("มีหัวชาร์จ pd 2.0 ไหม", "หัวชาร์จ", "รองรับ PD 2.0"),
    ("มีตัวไหนรองรับ mipps ไหม", "หัวชาร์จ", "รองรับ MiPPS"),
    ("มีตัวไหนใช้ gps ได้บ้า", "นาฬิกา", "มี GPS ในตัว"),
])
def test_feature_search_uses_the_category_and_required_spec(question, category, need):
    from backend.app.engine_v2 import GeminiAnswerer

    product = {"name": "Model A", "description": need, "category": category, "brand": "Example"}
    store = Store([product])
    answerer = GeminiAnswerer(store)
    history = [{"role": "user", "content": f"อยากได้{category}"}]

    def model(prompt, *, source):
        if source == "chat.intent":
            assert "Use product_search when the customer asks which products meet a feature" in prompt
            assert "feature, protocol, version, or technical requirement in needs" in prompt
            assert "use the category from recent customer context" in prompt
            mentions = ["หัวชาร์จ avs"] if question.startswith("มีหัวชาร์จ avs") else []
            return json.dumps({"intent": "product_search", "category": category, "needs": [need],
                               "product_mentions": mentions, "catalog_list": "models" if mentions else None,
                               "requested_brand": None, "list_all": bool(mentions)}, ensure_ascii=False), "llm_grounded"
        if source == "chat.catalog_scope":
            return '{"catalog_list":null,"product_mentions":[],"feature_search":true}', "llm_grounded"
        assert source == "chat.product_selection"
        assert need in prompt
        return '{"product_names":["Model A"]}', "llm_grounded"

    with patch.object(answerer, "_call", side_effect=model), patch.object(
        answerer, "answer", return_value=("มี Model A ครับ", "llm_grounded")
    ):
        reply = ProductChatEngine(store=store, answerer=answerer).answer(question, history=history)
    assert reply["reason"] == "source_match"
    assert reply["intent_analysis"]["product_names"] == ["Model A"]


def test_intent_prompt_separates_product_specs_compatibility_and_catalog_presence():
    from backend.app.engine_v2 import GeminiAnswerer

    answerer = GeminiAnswerer(Store([]))
    with patch.object(answerer, "_call", return_value=(
        '{"intent":"product_info","product_names":[],"needs":["PD 3.0"]}', "intent_resolved",
    )) as call:
        answerer.extract_intent("AD1204U รองรับ PD 3.0 ไหม", [], [])

    prompt = call.call_args.args[0]
    assert "compatibility requires a separate receiving device" in prompt
    assert "listing or variant they name, send, or show in a photo" in prompt
    assert "not a form link" in prompt
    assert "asking that product's specification or device compatibility" in prompt
    assert "For a category or multi-model price list, use product_search" in prompt
    assert "which models/items/accessories in a category fit a named device" in prompt
    assert "retain its exact literal name in product_mentions" in prompt
    assert "not a request to list brands or all category models" in prompt


def test_spec_search_can_use_shop_faq_with_the_exact_requested_version():
    from backend.app.engine_v2 import GeminiAnswerer

    products = [
        {"name": "Model A", "category": "หัวชาร์จ", "description": "USB-C"},
        {"name": "Model B", "category": "หัวชาร์จ", "description": "รองรับ PD 3.2"},
    ]
    faq = {"model_name": "Model A", "question": "รองรับชาร์จเร็วอะไรบ้าง",
           "answer": "รองรับ PD 3.0", "source": {"table": "bot_faqs", "cell": "C33"}}
    duplicate = {**faq, "source": {"table": "bot_faqs", "cell": "C34"}}
    store = Store(products, [faq, duplicate])
    answerer = GeminiAnswerer(store)

    def model(prompt, *, source):
        if source == "chat.intent":
            return '{"intent":"product_search","category":"หัวชาร์จ","needs":["PD 3.0"]}', "llm_grounded"
        if source == "chat.faq_selection":
            assert len(json.loads(prompt.rsplit("FAQS: ", 1)[1])) == 1
            return '{"indices":[0]}', "llm_grounded"
        assert source == "chat.product_selection"
        assert faq["answer"] in prompt
        return '{"product_names":["Model A"]}', "llm_grounded"

    with patch.object(answerer, "_call", side_effect=model), patch.object(
        answerer, "answer", return_value=("มี Model A รองรับ PD 3.0 ครับ", "llm_grounded")
    ) as answer:
        reply = ProductChatEngine(store=store, answerer=answerer).answer("มีหัวชาร์จ PD 3.0 ไหม")
    assert faq["answer"] in answer.call_args.args[1]
    assert faq["source"] in reply["sources"]
    assert duplicate["source"] in reply["sources"]


def test_charger_search_can_recommend_a_partial_match_and_handoff_unverified_speed():
    from backend.app.engine_v2 import GeminiAnswerer

    products = [
        {"name": "Charger A", "category": "หัวชาร์จ", "description": "Example = Hyper Charge (120W)"},
        {"name": "Charger B", "category": "หัวชาร์จ", "description": "กำลังไฟรวม 150W\nExample = Hyper Charge (90W)"},
    ]
    store = Store(products)
    answerer = GeminiAnswerer(store)
    question = "มีหัวชาร์จที่ชาร์จ Example Ultra ได้เร็วเต็มกำลังไหม"

    def model(prompt, *, source):
        if source == "chat.intent":
            return ('{"intent":"product_search","category":"หัวชาร์จ","needs":["full speed on Example Ultra"]}',
                    "llm_grounded")
        assert source == "chat.product_selection"
        assert "charging_speed_unverified" in prompt
        return ('{"product_names":["Charger B"],"charging_speed_unverified":true,'
                '"receiving_brand":"Example"}', "llm_grounded")

    with patch.object(answerer, "_call", side_effect=model), patch.object(
        answerer, "answer", return_value=("Charger A เป็นตัวเลือก แต่ยังยืนยันชาร์จเร็วเต็มกำลังไม่ได้ครับ", "llm_grounded")
    ) as answer:
        reply = main._finalize_handoff_reply(ProductChatEngine(store=store, answerer=answerer).answer(question))
    assert reply["status"] == "answered"
    assert reply["handoff_required"] is True
    assert reply["handoff_reason"] == "charging_speed_unverified"
    assert "CHARGING_PARTIAL_MATCH" in answer.call_args.args[1]
    assert "KB_PRODUCT: Charger A" in answer.call_args.args[1]
    assert "KB_PRODUCT: Charger B" not in answer.call_args.args[1]
    assert "ยังยืนยันชาร์จเร็วเต็มกำลังไม่ได้" in reply["answer"]


def test_charging_review_checks_model_evidence_before_confirming_fast_charge():
    from backend.app.engine_v2 import GeminiAnswerer

    class ReviewStore(Store):
        def runtime_config(self):
            return {}

    basic = "รองรับการชาร์จผ่าน USB-C กับ Samsung และ OPPO"
    brand_speed = "Samsung รองรับชาร์จเร็ว 60W"
    model_speed = "OPPO Reno 13F รองรับชาร์จเร็ว 30W"
    evidence = "\n".join((basic, brand_speed, model_speed))
    question = "ใช้กับ Samsung S22 Ultra และ OPPO Reno 13F ได้ไหม"
    draft = {"answer": "ชาร์จเร็วได้ทั้งสองรุ่นครับ", "handoff_reason": "none"}
    reviewed_answer = ("ทั้งสองรุ่นใช้ชาร์จผ่าน USB-C ได้ครับ สำหรับ OPPO Reno 13F "
                       "ข้อมูลยืนยันชาร์จเร็ว 30W ส่วนความเร็วของ Samsung S22 Ultra "
                       "ยังยืนยันไม่ได้ เดี๋ยวให้แอดมินตรวจสอบครับ")
    review = {"answer": reviewed_answer, "handoff_reason": "charging_speed_unverified"}
    answerer = GeminiAnswerer(ReviewStore([]))
    with patch.object(answerer, "_call", side_effect=[
        (json.dumps(draft, ensure_ascii=False), "llm_grounded"),
        (json.dumps(review, ensure_ascii=False), "llm_grounded"),
    ]) as call:
        text, reason = answerer.answer(question, evidence, intent="compatibility")
    review_prompt = call.call_args.args[0]
    assert evidence in review_prompt
    assert "A brand-level protocol or wattage table is not model-level evidence" in review_prompt
    assert reason == "charging_speed_unverified"
    assert text == reviewed_answer


@pytest.mark.parametrize(("draft_reason", "review_reason", "needs_numeric_repair"), [
    ("charging_speed_unverified", "charging_speed_unverified", False),
    ("none", "charging_speed_unverified", False),
    ("none", "charging_speed_unverified", True),
    ("none", "none", False),
])
def test_botworker_engine_preserves_compatibility_answer_with_optional_handoff(
    draft_reason, review_reason, needs_numeric_repair
):
    from backend.app.chat_inputs import NormalizedChatInput
    from backend.app.engine_v2 import GeminiAnswerer

    scope = {"platform": "shopee", "shop_id": "1", "shop_name": "Shop A"}
    question = "AD1204U ใช้กับ Samsung S22 Ultra และ OPPO Reno 13F ได้ไหม"
    if needs_numeric_repair:
        question += " Samsung S22 Ultra รองรับ 100W ไหม"
    description = "ใช้ชาร์จ Samsung ซีรีส์ S22 ผ่าน USB-C\nข้อมูลตามแบรนด์: Samsung = 60W, OPPO = 47W"
    answer = "**Samsung S22 Ultra:** ใช้ชาร์จได้ครับ"
    fast_charge_unverified = review_reason == "charging_speed_unverified"
    if fast_charge_unverified:
        answer += "\n\nOPPO Reno 13F ยังยืนยันไม่ได้ครับ ขอให้แอดมินตรวจสอบความเข้ากันได้และชาร์จเร็วเพิ่มเติมครับ"
        answer += "\n\nSamsung ยังยืนยันการชาร์จเร็วไม่ได้ครับ"
    else:
        description += " Samsung S22 Ultra และ OPPO Reno 13F รองรับชาร์จเร็ว"
        answer += " และรองรับชาร์จเร็วครับ\n\n**OPPO Reno 13F:** ใช้ชาร์จและรองรับชาร์จเร็วครับ"
    product = {"name": "AD1204U", "description": description}
    faq = {"model_name": "AD1204U", "question": "ใช้กับเครื่องรุ่นไหนได้บ้าง?",
           "answer": "อุปกรณ์ที่รองรับ - Samsung - OPPO"}
    request = main.LegacyEngineAnswerRequest(conversation_id="conv-1", message_id="msg-1",
                                             shop_id="1", platform="shopee")
    message = {"event": NormalizedChatInput("text", text=question), "media": []}

    def model(_self, prompt, _stage="intent", *, source):
        if source == "chat.intent":
            return '{"intent":"compatibility","product_names":["AD1204U"],"charging_compatibility":true}', "llm_grounded"
        if source == "chat.faq_selection":
            return '{"indices":[0]}', "llm_grounded"
        if source == "chat.answer":
            assert "A brand-level protocol or wattage table is not model-level evidence" in prompt
            assert faq["answer"] in prompt
            return json.dumps({"answer": answer, "handoff_reason": draft_reason}, ensure_ascii=False), "llm_grounded"
        assert source == "chat.answer_review"
        if needs_numeric_repair and prompt.startswith("ANSWER REVIEW"):
            return json.dumps({"answer": "**Samsung S22 Ultra รองรับ 100W:** ใช้ชาร์จได้ครับ",
                               "handoff_reason": "none"}, ensure_ascii=False), "llm_grounded"
        return json.dumps({"answer": answer, "handoff_reason": review_reason}, ensure_ascii=False), "llm_grounded"

    with patch.object(main, "_authorize_engine_request"), \
         patch.object(main, "_shop_context", return_value=(scope, {"products": [product], "faqs": [faq]})), \
         patch.object(legacy_data, "get_inbound_message", return_value=message), \
         patch.object(legacy_data, "get_conversation", return_value={"legacy_shop_name": "Shop A"}), \
         patch.object(legacy_data, "history_for_conversation", return_value=[]), \
         patch.object(GeminiAnswerer, "_call", autospec=True, side_effect=model):
        reply = main.legacy_engine_answer(request)
    assert reply["answer"] == answer
    assert reply["bot_status"] == "answered"
    assert reply["handoff_required"] is fast_charge_unverified
    assert reply["handoff_reason"] == ("charging_speed_unverified" if fast_charge_unverified else None)
    assert (reply["conversation_id"], reply["message_id"]) == ("conv-1", "msg-1")


def test_catalog_scope_review_recovers_brand_list_from_generic_inventory_plan():
    from backend.app.engine_v2 import GeminiAnswerer

    store = Store([{"name": "Model One", "brand": "Brand One", "category": "watch"}])
    answerer = GeminiAnswerer(store)
    engine = ProductChatEngine(store=store, answerer=answerer)
    with patch.object(answerer, "_call", side_effect=[
        ('{"intent":"product_search","list_all":true,"catalog_list":null}', "intent_resolved"),
        ('{"catalog_list":"brands","product_mentions":[]}', "intent_resolved"),
    ]):
        reply = engine.answer("ร้านมีแบรนด์อะไรบ้าง ขอลิสต์ครับ")
    assert reply["reason"] == "catalog_brands"
    assert "- Brand One" in reply["answer"]


def test_catalog_scope_review_discards_generic_category_from_exact_model_mentions():
    from backend.app.engine_v2 import GeminiAnswerer

    answerer = GeminiAnswerer(Store([]))
    with patch.object(answerer, "_call", side_effect=[
        ('{"intent":"product_search","category":"smart watch","product_mentions":["นาฬิกา"],'
         '"product_recommendation_request":true,"product_names":[]}', "intent_resolved"),
        ('{"catalog_list":null,"product_mentions":[]}', "intent_resolved"),
    ]):
        plan, _ = answerer.extract_intent("อยากได้นาฬิกาไว้วิ่ง ขอรุ่นที่มี GPS ครับ", [],
                                         ["Model One"], product_categories=["smart watch"])
    assert plan["category"] == "smart watch"
    assert plan["product_mentions"] == []


def test_catalog_scope_review_preserves_a_model_list_in_the_requested_category():
    from backend.app.engine_v2 import GeminiAnswerer

    store = Store([{"name": "Model One", "category": "watch"}])
    answerer = GeminiAnswerer(store)
    engine = ProductChatEngine(store=store, answerer=answerer)
    with patch.object(answerer, "_call", side_effect=[
        ('{"intent":"product_search","category":"watch","list_all":true,"catalog_list":null}', "intent_resolved"),
        ('{"catalog_list":"categories","product_mentions":[]}', "intent_resolved"),
    ]), patch.object(answerer, "answer", return_value=("มี Model One ครับ", "llm_grounded")):
        reply = engine.answer("ขอรายชื่อนาฬิกาทุกรุ่นในร้านครับ")
    assert reply["status"] == "answered"
    assert "Model One" in reply["answer"]


def test_spare_part_can_recommend_the_listed_accessory_when_it_is_in_the_detected_names():
    class SpareAnswerer(PlannedAnswerer):
        def select_products(self, question, needs, candidates):
            return [row["name"] for row in candidates], "products_selected"

        def _call(self, prompt, **kwargs):
            return ('{"name":"Charge Cable Z","quote":"รองรับ Model One",'
                    '"compatible_model":"Model One"}'), "llm_grounded"

    products = [{"name": "Model One", "category": "watch"},
                {"name": "Charge Cable Z", "category": "charger", "description": "รองรับ Model One"}]
    engine = ProductChatEngine(store=Store(products), answerer=SpareAnswerer(
        "spare_part", category="charger", product_names=["Model One", "Charge Cable Z"]))
    assert engine.answer("ร้านมีสายชาร์จของ Model One ขายแยกไหมครับ")["reason"] == "source_match"


def test_troubleshooting_sends_existing_flag_after_all_documented_methods_fail():
    import json
    from backend.app.engine_v2 import GeminiAnswerer

    steps = ["ชาร์จด้วยสายเดิม", "กดปุ่มเปิดเครื่องค้าง 10 วินาที", "เปลี่ยนอะแดปเตอร์"]
    history = [
        {"role": "user", "content": "Model One เปิดไม่ติด"},
        {"role": "assistant", "content": steps[0]},
        {"role": "user", "content": "ลองแล้วไม่หาย"},
        {"role": "assistant", "content": steps[1]},
        {"role": "user", "content": "ลองแล้ว ยังไม่หาย"},
        {"role": "assistant", "content": steps[2]},
    ]
    store = Store([{"name": "Model One", "description": "\n".join(steps)}])
    answerer = GeminiAnswerer(store)

    def generate(prompt, stage="intent", source=None):
        if source == "chat.intent":
            return json.dumps({"intent": "troubleshooting", "product_names": ["Model One"],
                               "needs": ["เปิดไม่ติด"], "unresolved": True}), "ok"
        if source == "chat.troubleshooting_progress":
            return json.dumps({"all_applicable_methods_failed": True, "attempts": [
                {"source_quote": step, "advice_turn": advice, "failure_turn": advice + 1}
                for step, advice in zip(steps, [1, 3, 5])
            ]}, ensure_ascii=False), "ok"
        raise AssertionError(f"unexpected provider stage {source}")

    with patch.object(answerer, "_call", side_effect=generate):
        reply = main._finalize_handoff_reply(ProductChatEngine(store=store, answerer=answerer).answer(
            "ลองแล้วครับ ยังไม่หาย", history=history))
    assert reply["handoff_required"] is True
    assert reply["handoff_reason"] == "unresolved_issue"
    assert reply["case_category"] == "warranty_troubleshooting"
    assert reply["troubleshooting_attempts"] == steps


def test_troubleshooting_with_a_remaining_method_continues_without_handoff():
    import json
    from backend.app.engine_v2 import GeminiAnswerer

    store = Store([{"name": "Model One", "description": "ชาร์จด้วยสายเดิม\nเปลี่ยนอะแดปเตอร์"}])
    answerer = GeminiAnswerer(store)
    with patch.object(answerer, "extract_intent", return_value=({
        "intent": "troubleshooting", "topic": "เปิดไม่ติด", "needs": ["เปิดไม่ติด"],
        "product_names": ["Model One"], "unresolved": True,
    }, "ok")), patch.object(answerer, "_call", return_value=(
        json.dumps({"all_applicable_methods_failed": False, "attempts": []}), "ok",
    )) as check, patch.object(answerer, "answer", return_value=("ลองเปลี่ยนอะแดปเตอร์ครับ", "ok")):
        reply = main._finalize_handoff_reply(ProductChatEngine(store=store, answerer=answerer).answer(
            "ลองแล้วครับ ยังไม่หาย", history=[{"role": "user", "content": "Model One เปิดไม่ติด"},
            {"role": "assistant", "content": "ชาร์จด้วยสายเดิม"}]))
    assert reply["handoff_required"] is False
    assert reply["answer"] == "ลองเปลี่ยนอะแดปเตอร์ครับ"
    assert check.call_args.kwargs["source"] == "chat.troubleshooting_progress"


def test_product_card_charger_can_find_a_separately_listed_compatible_cable():
    charger = {
        "name": "CUKTECH AD1404T",
        "category": "หัวชาร์จ",
        "description": "USB-C1 และ USB-C2 จ่ายไฟสูงสุด 20V/6A; รวมสูงสุด 140W",
    }
    cable = {
        "name": "CUKTECH CTC620P",
        "category": "สายชาร์จ",
        "description": "USB/C To USB/C; รองรับกระแสไฟ 6A; มี E-Marker; ยาว 2 เมตร",
    }

    class CardCableAnswerer(PlannedAnswerer):
        def __init__(self):
            super().__init__("product_search", category="สายชาร์จ", product_names=[charger["name"]],
                             needs=["สาย USB-C to USB-C ใช้กับหัวชาร์จ AD1404T"])
            self.candidates = []

        def select_products(self, question, needs, candidates):
            self.candidates = candidates
            return [cable["name"]], "products_selected"

        def answer(self, question, evidence, **kwargs):
            self.evidence = evidence
            return ("แนะนำ CUKTECH CTC620P ค่ะ เป็นสาย USB-C to USB-C รองรับ 6A ",
                    "llm_grounded")

    answerer = CardCableAnswerer()
    engine = ProductChatEngine(store=Store([charger, cable]), answerer=answerer)

    reply = engine.answer("ส่งการ์ด AD1404T มาแล้ว หาสายชาร์จใช้กับหัวนี้มีแนะนำไหมครับ",
                          card_context=[{"product_name": charger["name"]}])

    assert reply["reason"] == "source_match"
    assert reply["intent_analysis"]["product_names"] == [cable["name"]]
    assert [item["name"] for item in answerer.candidates] == [cable["name"]]
    assert "CUKTECH AD1404T" in answerer.evidence
    assert "USB-C1" in answerer.evidence
    assert "CUKTECH CTC620P" in answerer.evidence


def test_model_inventory_shows_at_most_ten_examples():
    products = [{"name": f"Model {i:02}", "category": "สายชาร์จ"} for i in range(14)]
    engine = ProductChatEngine(
        store=Store(products),
        answerer=PlannedAnswerer("product_search", category="สายชาร์จ", catalog_list="models"),
    )
    result = engine.answer("มีสายชาร์จทุกรุ่นอะไรบ้าง")
    assert result["answer"].count("\n- ") == 10
    assert "ตัวอย่าง" in result["answer"]


def test_catalog_scope_keeps_search_criteria_and_drops_receiving_device():
    from backend.app.engine_v2 import GeminiAnswerer

    answerer = GeminiAnswerer(Store([]))
    with patch.object(answerer, "_call", side_effect=[
        ('{"intent":"product_search","category":"charger","catalog_list":"models",'
         '"list_all":true,"needs":["fast charging"],"product_mentions":["Phone 17"]}', "ok"),
        ('{"catalog_list":null,"feature_search":true,"needs":["fast charging for Phone 17"],'
         '"product_mentions":[]}', "ok"),
    ]) as call:
        plan, _ = answerer.extract_intent("หัวไหนชาร์จ Phone 17 ได้เร็ว", [], [], product_categories=["charger"])
    assert plan["needs"] == ["fast charging for Phone 17"]
    assert plan["product_mentions"] == []
    assert not plan["list_all"]
    assert "purchasing target" in call.call_args.args[0]


def test_bare_model_uses_base_kb_instead_of_classifier_inferred_listing_variant():
    base = {"name": "Brand AD1204U (หัวชาร์จ)", "brand": "Brand", "category": "หัวชาร์จ",
            "description": "BASE DOCUMENTATION"}
    variant = {**base, "name": "Brand AD1204U With Cable", "description": "LISTING DOCUMENTATION"}
    answerer = PlannedAnswerer("compatibility", charging_compatibility=True,
                              product_names=[variant["name"]], product_mentions=["AD1204U"])
    engine = ProductChatEngine(store=Store([base, variant]), answerer=answerer)
    engine.answer("AD1204U ใช้กับมือถือได้ไหม")
    assert "BASE DOCUMENTATION" in answerer.evidence
    assert "LISTING DOCUMENTATION" not in answerer.evidence


def test_feature_search_can_report_exact_match_in_other_category_as_alternative():
    from backend.app.engine_v2 import GeminiAnswerer

    products = [
        {"name": "Charger A", "category": "หัวชาร์จ", "description": "PD3.0"},
        {"name": "Bank A", "category": "powerbank", "description": "USB-C"},
    ]
    faq = {"model_name": "Bank A", "question": "Supported standards", "answer": "Protocol PD2.0"}
    store = Store(products, [faq])
    answerer = GeminiAnswerer(store)

    def model(prompt, *, source):
        if source == "chat.intent":
            return '{"intent":"product_search","category":"หัวชาร์จ","needs":["PD 2.0"],"catalog_list":null}', "ok"
        if source == "chat.catalog_scope":
            return '{"feature_search":true,"product_mentions":[]}', "ok"
        if source == "chat.faq_selection":
            return '{"indices":[0]}', "ok"
        assert source == "chat.product_selection"
        if "Bank A" not in prompt:
            return '{"product_names":[]}', "ok"
        assert "Protocol PD2.0" in prompt
        return '{"product_names":["Bank A"]}', "ok"

    with patch.object(answerer, "_call", side_effect=model), patch.object(
        answerer, "answer", return_value=("ยังไม่พบหัวชาร์จในข้อมูล แต่ Bank A รองรับ PD2.0 ครับ", "llm_grounded")
    ) as answer:
        result = main._finalize_handoff_reply(ProductChatEngine(store=store, answerer=answerer).answer(
            "มีหัวชาร์จ PD 2.0 ไหม"))
    assert result["status"] == "answered"
    assert not result["handoff_required"]
    assert "ALTERNATIVE_CATEGORY" in answer.call_args.args[1]
    assert "powerbank" in answer.call_args.args[1]


def test_charger_search_validates_named_device_before_confirming_full_speed():
    from backend.app.engine_v2 import GeminiAnswerer

    products = [
        {"name": "Charger A", "description": "USB-C", "linked_faqs": [
            {"answer": "Example = Hyper Charge (120W)"},
        ]},
        {"name": "Charger B", "description": "Example = Hyper Charge (90W)"},
    ]
    answerer = GeminiAnswerer(Store(products))
    with patch.object(answerer, "_call", return_value=(
        '{"product_names":["Charger B"],"charging_speed_unverified":false}', "ok",
    )):
        result = answerer.select_products("หาเครื่องชาร์จ Example Ultra เต็มกำลัง", [], products,
                                          charging_target={"device": "Example Ultra", "brand": "Example"})
    assert result == (["Charger A"], "charging_speed_unverified")


@pytest.mark.parametrize(("review_reason", "expected_reason"), [
    ("none", "llm_grounded"),
    ("insufficient_shop_evidence", "insufficient_shop_evidence"),
])
def test_accessory_fit_handles_review_handoff_without_a_receiving_device(review_reason, expected_reason):
    from backend.app.engine_v2 import GeminiAnswerer

    class ReviewStore(Store):
        def runtime_config(self):
            return {}

    answerer = GeminiAnswerer(ReviewStore([]))
    draft = {"answer": "ใช้กับพอร์ต USB-C ได้ครับ", "handoff_reason": "none"}
    reviewed = {"answer": "ใช้กับพอร์ต USB-C ได้ครับ" if expected_reason == "llm_grounded" else
                "ทั้งสองชิ้นเป็น USB-C แต่ยังยืนยันว่าใช้ร่วมกันได้ไหม เดี๋ยวแอดมินตรวจสอบครับ",
                "handoff_reason": review_reason}
    with patch.object(answerer, "_call", side_effect=[
        (json.dumps(draft), "ok"),
        (json.dumps(reviewed), "ok"),
    ]):
        result = answerer.answer("Cable A ใช้กับ Charger B ได้ไหม", "ทั้งสองชิ้นใช้ USB-C",
                                 intent="compatibility", charging_pairing=False)
    assert result == (reviewed["answer"], expected_reason)


def test_device_charger_recommendation_uses_product_search_before_a_charger_is_selected():
    from backend.app.engine_v2 import GeminiAnswerer

    answerer = GeminiAnswerer(Store([]))
    with patch.object(answerer, "_call", side_effect=[
        ('{"intent":"compatibility","category":"charger","charging_compatibility":true,'
         '"product_recommendation_request":true,"product_mentions":["Phone 17"],'
         '"product_names":[],"needs":["full speed"]}', "ok"),
        ('{"feature_search":true,"product_mentions":[],'
         '"charging_target":{"device":"Phone 17","brand":"Example"}}', "ok"),
    ]):
        plan, _ = answerer.extract_intent("หัวไหนชาร์จ Phone 17 ได้เต็มกำลัง", [], [],
                                         product_categories=["charger"])
    assert plan["intent"] == "product_search"
    assert plan["product_mentions"] == []
    assert plan["charging_target"] == {"device": "Phone 17", "brand": "Example"}


@pytest.mark.parametrize("faq_selection", [([21], "faq_selected"), (None, "llm_unavailable")])
def test_multi_product_compatibility_uses_base_models_and_keeps_each_models_faq(faq_selection):
    models = [
        {"name": "Brand Cable A (สายชาร์จ)", "brand": "Brand", "category": "สายชาร์จ",
         "description": "USB-C to USB-C"},
        {"name": "Brand Adapter B (หัวชาร์จ)", "brand": "Brand", "category": "หัวชาร์จ",
         "description": "USB PD"},
    ]
    listings = [{"name": "Brand Cable A Blue Bundle"}, {"name": "Brand Adapter B Travel Kit"}]
    troubleshooting = [
        {"model_name": model["name"], "question": f"Incident {index}", "answer": "Repair procedure"}
        for model in models for index in range(21)
    ]
    compatibility = [
        {"model_name": model["name"], "question": "Which devices are supported?",
         "answer": f"{model['name']} supports Phone X"}
        for model in models
    ]
    answerer = PlannedAnswerer("compatibility", charging_compatibility=True,
                              product_names=[item["name"] for item in listings],
                              product_mentions=["Cable A", "Adapter B"])
    store = Store([*models, *listings], [*troubleshooting, *compatibility])
    with patch.object(answerer, "select_faqs", create=True, return_value=faq_selection) as select_faqs:
        reply = ProductChatEngine(store=store, answerer=answerer).answer(
            "Cable A กับ Adapter B ใช้ชาร์จ Phone X ได้ไหม"
        )
    assert reply["intent_analysis"]["product_names"] == [model["name"] for model in models]
    assert [call.args[1][-1] for call in select_faqs.call_args_list] == compatibility
    cable_block, charger_block = answerer.evidence.split(f"KB_PRODUCT: {models[1]['name']}")
    assert compatibility[0]["answer"] in cable_block and compatibility[0]["answer"] not in charger_block
    assert compatibility[1]["answer"] in charger_block and compatibility[1]["answer"] not in cable_block


def test_compatibility_keeps_a_component_resolved_from_recent_context():
    models = [
        {"name": "Cable A", "description": "USB-C cable"},
        {"name": "Adapter B", "description": "USB-C adapter"},
        {"name": "Adapter C", "description": "USB-C adapter"},
    ]
    names = [model["name"] for model in models]
    answerer = PlannedAnswerer("compatibility", charging_compatibility=True,
                              product_names=names, product_mentions=names[1:])
    history = [{"role": "user", "content": "ขอข้อมูล Cable A",
                "product_scope": {"product_names": [names[0]]}}]
    result = ProductChatEngine(store=Store(models), answerer=answerer).answer(
        "แล้วสายรุ่นที่คุยกัน ใช้ชาร์จ Phone X กับ Adapter B และ Adapter C ได้ไหม", history=history
    )
    assert set(result["intent_analysis"]["product_names"]) == set(names)
    assert models[0]["description"] in answerer.evidence


@pytest.mark.parametrize("asked, already_asked", [
    ("ช่วยบอกรุ่นสินค้าที่มีปัญหาอีกนิดครับ ผมจะได้แนะนำขั้นตอนจากคู่มือของรุ่นนั้นให้ตรงครับ", False),
    ("รบกวนแจ้งชื่อรุ่น เลขออเดอร์ และวิดีโออาการครับ", True),
])
@pytest.mark.parametrize("intent, reason", [
    ("troubleshooting", "unresolved_issue"), ("warranty_claim", "warranty_claim_requested")])
def test_asking_only_for_the_model_leaves_the_case_details_to_be_requested(intent, reason, asked, already_asked):
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer(intent, unresolved=True))
    reply = engine.answer("ผมลองกด reset ที่นาฬิกาแล้ว ก็ยังมีปัญหาเหมือนเดิมครับ", history=[
        {"role": "user", "content": "ใส่นาฬิกาเดินแล้วไม่นับก้าวครับ"}, {"role": "assistant", "content": asked}])
    assert reply["handoff_reason"] == reason
    assert bool(reply.get("handoff_acknowledgement_only")) is already_asked
