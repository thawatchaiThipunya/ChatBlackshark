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


def test_claim_distinguishes_expired_active_and_unknown_delivery_date():
    from datetime import datetime, timedelta, timezone

    class WarrantyAnswerer(PlannedAnswerer):
        def _call(self, prompt, **kwargs):
            assert "ประกัน 12 เดือน" in prompt
            return '{"quote":"ประกัน 12 เดือน"}', "llm_grounded"

    engine = ProductChatEngine(store=Store([{"name": "Model One", "description": "ประกัน 12 เดือน"}]),
                               answerer=WarrantyAnswerer("warranty_claim"))
    today = datetime.now(timezone.utc)
    for date_value, expected in [
        (today - timedelta(days=20), "warranty_claim_in_period"),
        (today - timedelta(days=500), "warranty_claim_expired"),
        (None, "warranty_delivery_date_unverified"),
    ]:
        data = {"orders": [{"order_sn": "ORDER-123", "items": [{"name": "Model One"}],
                            "delivered_at": date_value.isoformat() if date_value else None}]}
        reply = engine.answer("อยากเคลม ORDER-123", commerce_lookup=lambda *_args: data)
        assert reply["handoff_reason"] == expected


def test_claim_without_order_hands_off_for_intake():
    engine = ProductChatEngine(store=Store([]), answerer=PlannedAnswerer("warranty_claim"))
    reply = main._finalize_handoff_reply(engine.answer("สินค้ามีปัญหา ขอเคลมครับ",
        commerce_lookup=lambda *_args: {"order_reference": ""}))
    assert reply["handoff_required"] is True
    assert reply["handoff_reason"] == "warranty_claim_requested"
    assert reply["order_reference"] is None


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


def test_warranty_extraction_does_not_accept_an_unrelated_quoted_duration():
    from backend.app.engine_v2 import _verified_warranty_duration

    answerer = PlannedAnswerer("warranty_claim")
    with patch.object(answerer, "_call", return_value=('{"quote":"7 วัน"}', "llm_grounded")):
        assert _verified_warranty_duration(answerer, "Model One", "แบตใช้งาน 7 วัน ประกัน 12 เดือน") is None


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
