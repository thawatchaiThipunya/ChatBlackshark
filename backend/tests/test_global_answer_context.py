import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.app import legacy_data, main
from backend.tests.test_customer_service_routes import PlannedAnswerer


PLATFORMS = ("shopee", "lazada", "tiktok")
QUESTION = "สายชาร์จเส้นนี้ใช้กับนาฬิการุ่นไหนครับ"
ORDER_ID = "5800000000000000002"
ITEM_ID = "1729000000000000001"
PHOTO = {
    "shopee": "https://cf.shopee.co.th/file/photo.jpg",
    "lazada": "https://th-live-01.slatic.net/p/photo.jpg",
    "tiktok": "https://p16-oec-sg.ibyteimg.com/photo.jpg",
}


def payload(platform, kind):
    if platform == "lazada":
        template, content = {
            "card": (10006, {"item_id": ITEM_ID}),
            "image": (3, {"img_url": PHOTO[platform]}),
            "order": (10007, {"order_id": ORDER_ID}),
        }[kind]
        return {"data": {"template_id": template, "content": json.dumps(content)}}
    if platform == "tiktok":
        message_type, content = {
            "card": ("PRODUCT_CARD", {"product_id": ITEM_ID}),
            "image": ("IMAGE", {"url": PHOTO[platform]}),
            "order": ("ORDER_CARD", {"order_id": ORDER_ID}),
        }[kind]
        return {"data": {"type": message_type, "content": json.dumps(content)}}
    message_type, content = {
        "card": ("item", {"item_id": ITEM_ID}),
        "image": ("image", {"url": PHOTO[platform]}),
        "order": ("order", {"order_sn": ORDER_ID}),
    }[kind]
    return {"data": {"content": {"message_type": message_type, "content": content}}}


def run_worker(platform, event, media, history, matched=True, sent=None):
    scope = {"platform": platform, "shop_id": "123", "shop_name": "Test Shop",
             "commerce_shop_name": "ShopAlias"}
    product = {"name": "Model A", "item_ids": [ITEM_ID], "description": "ทดสอบ", "source": {}}
    request = main.TicketAnswerRequest(platform=platform, shop_id="123", conversation_id="chat", message_id="msg")
    with patch.object(main.legacy_data, "get_inbound_message", return_value={
            "event": event, "media": media, "created_timestamp": sent}), \
         patch.object(main.legacy_data, "get_conversation", return_value={"customer_id": "buyer"}), \
         patch.object(main.legacy_data, "history_for_conversation", return_value=history), \
         patch.object(main.legacy_data, "product_identities_by_ids",
                      return_value={ITEM_ID: {"name": "Model A"}} if matched else {}), \
         patch.object(main, "_describe_legacy_media", return_value=["ภาพอุปกรณ์"] if media else []) as describe, \
         patch.object(main, "ProductChatEngine") as engine:
        answer = engine.return_value.answer
        answer.return_value = {"status": "answered", "answer": "test"}
        reply = main._answer_scoped_legacy_message(request, scope, {"products": [product] if matched else [], "faqs": []})
        return reply, answer, describe


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("kind", ("card", "image", "order"))
def test_pending_question_survives_next_platform_payload(platform, kind):
    event, payload_meta = legacy_data._message_event(payload(platform, kind), "", platform=platform)
    _, answer, describe = run_worker(platform, event, payload_meta["media"], [
        {"role": "user", "content": QUESTION, "pending": True},
        {"role": "assistant", "content": "ร่างที่ยังไม่ได้ส่ง"},
    ])
    assert answer.call_args.args[0] == QUESTION
    assert answer.call_args.kwargs["intent_hint"] is None
    if kind == "card":
        assert answer.call_args.kwargs["card_context"][0]["item_id"] == ITEM_ID
    elif kind == "order":
        assert answer.call_args.kwargs["order_reference"] == ORDER_ID
    else:
        assert describe.call_args.args == (payload_meta["media"], QUESTION)
        assert payload_meta["media"][0]["url"] == PHOTO[platform]


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("text", ("", "แบบนี้ค่ะ"))
@pytest.mark.parametrize("days, continues", ((2, True), (16, False)))
def test_a_photo_alone_only_continues_a_recent_conversation(platform, text, days, continues):
    _, meta = legacy_data._message_event(payload(platform, "image"), "", platform=platform)
    event = legacy_data.NormalizedChatInput("image_with_text" if text else "image", text)
    sent = datetime(2026, 12, 29, 2, 51, tzinfo=timezone.utc)
    _, answer, _ = run_worker(platform, event, meta["media"], [
        {"role": "user", "content": QUESTION, "pending": True, "sent_at": sent - timedelta(days=days)},
        {"role": "assistant", "content": "ส่งภาพตะกร้ามาให้ช่วยดูได้เลยค่ะ"},
    ], sent=sent)
    assert (answer.call_args.args[0] == QUESTION) is continues
    assert bool(answer.call_args.kwargs["history"]) is continues
    if not text and not continues:
        assert answer.call_args.kwargs["intent_hint"] == "media_received"


def test_a_typed_question_keeps_the_older_conversation():
    sent = datetime(2026, 12, 29, 2, 51, tzinfo=timezone.utc)
    _, answer, _ = run_worker("shopee", legacy_data.NormalizedChatInput("text", "แล้วรุ่นนี้ล่ะคะ"), [], [
        {"role": "user", "content": QUESTION, "sent_at": sent - timedelta(days=16)}], sent=sent)
    assert answer.call_args.kwargs["history"]


def test_history_says_when_the_customer_last_wrote():
    sent = datetime(2026, 12, 13, 9, 18, tzinfo=timezone.utc)
    rows = [{"role": "user", "message_id": "text", "text": QUESTION, "created_timestamp": sent},
            {"role": "admin", "direction": "out", "text": "ส่งภาพมาได้เลยค่ะ", "created_timestamp": sent + timedelta(days=1)}]
    with patch.object(legacy_data, "_message_rows", return_value=rows), \
         patch.object(legacy_data, "_shadow_rows", return_value=[]):
        history = legacy_data.history_for_conversation("chat", "123", "shopee", "Shop")
    assert history[0]["sent_at"] == sent


@pytest.mark.parametrize("platform", PLATFORMS)
def test_card_alone_without_match_greets_on_all_platforms(platform):
    event, meta = legacy_data._message_event(payload(platform, "card"), "", platform=platform)
    reply, answer, _ = run_worker(platform, event, meta["media"], [], matched=False)
    assert reply["reason"] == "product_card_followup"
    assert reply["handoff_required"] is False
    assert reply["answer"] == (
        "สวัสดีครับ ไม่ทราบว่าต้องการสอบถามข้อมูลเพิ่มเติมสินค้ารุ่นใดในด้านไหนครับ "
        "เช่น รายละเอียดสินค้า วิธีใช้งาน หรือการใช้งานร่วมกับอุปกรณ์อื่นครับ"
    )
    answer.assert_not_called()


def test_tiktok_evidence_caption_is_preserved():
    raw = {"data": {"type": "IMAGE", "content": json.dumps({"url": PHOTO["tiktok"], "text": "ใช้กับรุ่นนี้ไหม"})}}
    event, _ = legacy_data._message_event(raw, "", platform="tiktok")
    assert event.text == "ใช้กับรุ่นนี้ไหม"


def test_draft_does_not_mark_chat_as_answered_and_pending_media_is_available():
    rows = [{"role": "user", "message_id": "text", "text": QUESTION},
            {"role": "user", "message_id": "photo", "raw_payload": payload("shopee", "image")}]
    shadow = {"inbound_message_id": "text", "bot_reply_text": "ยังเป็นร่าง"}
    with patch.object(legacy_data, "_message_rows", return_value=rows), \
         patch.object(legacy_data, "_shadow_rows", return_value=[shadow]):
        history = legacy_data.history_for_conversation("chat", "123", "shopee", "Shop")
    assert history[0]["pending"] is True
    assert history[0]["pending_question"] == QUESTION
    assert history[0]["media"][0]["url"] == PHOTO["shopee"]


@pytest.mark.parametrize("sent", [False, True])
def test_handoff_intake_history_counts_sent_messages_instead_of_drafts(sent):
    rows = [{"role": "user", "message_id": "text", "text": "ขอเคลมครับ"}]
    if sent:
        rows.extend([
            {"role": "admin", "direction": "out", "text": "รับทราบครับ"},
            {"role": "admin", "direction": "out", "text": "รบกวนส่งเลขออเดอร์และรูปครับ"},
        ])
    shadow = {"inbound_message_id": "text", "bot_reply_text": "ขอชื่อรุ่นสินค้าครับ"}
    with patch.object(legacy_data, "_message_rows", return_value=rows), \
         patch.object(legacy_data, "_shadow_rows", return_value=[shadow]):
        history = legacy_data.history_for_conversation("chat", "123", "shopee", "Shop")
    assert history[-1]["requested_case_details"] == (["order", "photo"] if sent else [])


def test_sent_case_intake_remains_available_outside_recent_turns():
    rows = [
        {"role": "user", "message_id": "claim", "text": "พาวเวอร์แบงก์ชาร์จไม่เข้า"},
        {"role": "admin", "direction": "out", "text": "รบกวนส่งคลิปตอนชาร์จครับ"},
    ]
    for i in range(6):
        rows.extend([
            {"role": "user", "message_id": f"followup-{i}", "text": f"ติดตามรอบที่ {i}"},
            {"role": "admin", "direction": "out", "text": "รับทราบครับ"},
        ])
    with patch.object(legacy_data, "_message_rows", return_value=rows), \
         patch.object(legacy_data, "_shadow_rows", return_value=[]):
        history = legacy_data.history_for_conversation("chat", "123", "shopee", "Shop", max_pairs=5)
    assert len(history) == 10
    assert history[-1]["case_requests"] == [{
        "customer_issue": "พาวเวอร์แบงก์ชาร์จไม่เข้า",
        "shop_request": "รบกวนส่งคลิปตอนชาร์จครับ",
        "fields": ["video"],
    }]


def test_already_answered_question_is_not_repeated_for_card():
    event, meta = legacy_data._message_event(payload("shopee", "card"), "", platform="shopee")
    _, answer, _ = run_worker("shopee", event, meta["media"], [
        {"role": "user", "content": QUESTION, "pending": False},
        {"role": "assistant", "content": "ใช้กับรุ่น A ได้ครับ"},
    ])
    assert answer.call_args.kwargs["intent_hint"] == "card_followup"


def test_latest_explicit_question_overrides_pending_question():
    event, _ = legacy_data._message_event(
        {"message_type": "item", "content": {"item_id": ITEM_ID, "text": "กันน้ำไหม"}}, "", platform="shopee")
    _, answer, _ = run_worker("shopee", event, [], [{"role": "user", "content": QUESTION, "pending": True}])
    assert answer.call_args.args[0] == "กันน้ำไหม"


@pytest.mark.parametrize("platform", PLATFORMS)
def test_order_number_alone_uses_pending_shipping_request(platform):
    event, _ = legacy_data._message_event({}, ORDER_ID, platform=platform)
    question = "พัสดุออเดอร์นี้จะส่งถึงวันไหนครับ"
    _, answer, _ = run_worker(platform, event, [], [{"role": "user", "content": question, "pending": True}])
    assert answer.call_args.args[0] == question
    assert answer.call_args.kwargs["order_reference"] == ORDER_ID
    assert answer.call_args.kwargs["card_context"] == []


def test_cover_is_labeled_and_bad_video_does_not_hide_a_valid_image():
    video = {"url": "https://v16m-default.tiktokcdn.com/a.mp4", "kind": "video"}
    cover = {"url": PHOTO["tiktok"], "kind": "image", "cover_only": "true"}
    photo = {"url": PHOTO["shopee"], "kind": "image"}

    def download(item):
        if item["kind"] == "video":
            raise OSError("unavailable video")
        return item["url"].encode(), "image/jpeg"

    def describe(media, *_args):
        return [SimpleNamespace(description="เห็นภาพ") for _ in media]

    with patch.object(main, "_download_legacy_media", side_effect=download), \
         patch.object(main.store, "runtime_config", return_value={"provider": "openrouter"}), \
         patch.object(main, "describe_openrouter_batch", side_effect=describe):
        result = main._describe_legacy_media([video, cover, photo], QUESTION)
    assert result == ["", "เห็นเฉพาะภาพปกวิดีโอ: เห็นภาพ", "เห็นภาพ"]


@pytest.mark.parametrize("platform", PLATFORMS)
def test_registered_shop_without_catalog_can_greet_without_handoff(platform):
    shop = {"platform": platform, "shop_id": "123", "shop_name": "Test Shop", "commerce_shop_name": ""}
    with patch.object(main, "_authorize_engine_request"), \
         patch.object(main, "_shop_context", side_effect=HTTPException(
             status_code=403, detail="shop_not_configured_for_knowledge")), \
         patch.object(main.store, "resolve_commerce_shop", return_value=shop):
        response = main.legacy_engine_test_answer(main.LegacyEngineTestAnswerRequest(
            platform=platform, shop_id="123", item_ids=[ITEM_ID]), authorization=None)
    assert response["platform"] == platform
    assert response["reason"] == "product_card_followup"
    assert response["handoff_required"] is False


def test_registered_store_lookup_does_not_allow_an_unknown_shop():
    with patch.object(main, "_shop_context", side_effect=HTTPException(
            status_code=403, detail="shop_not_configured_for_knowledge")), \
         patch.object(main.store, "resolve_commerce_shop", return_value=None):
        with pytest.raises(HTTPException, match="shop_not_configured_for_knowledge"):
            main._global_answer_context("lazada", "unknown")


def test_order_card_before_question_supplies_reference_to_global_answer():
    question = "ออเดอร์นี้จะส่งถึงวันไหนครับ"
    event, _ = legacy_data._message_event({}, question, platform="lazada")
    _, answer, _ = run_worker("lazada", event, [], [
        {"role": "user", "content": "[การ์ดคำสั่งซื้อ]", "order_sn": ORDER_ID, "pending": True},
    ])
    assert answer.call_args.args[0] == question
    assert answer.call_args.kwargs["order_reference"] == ORDER_ID


@pytest.mark.parametrize("platform", PLATFORMS)
def test_global_test_route_asks_for_the_model_after_evidence_request(platform):
    shop = {"platform": platform, "shop_id": "123", "shop_name": "Test Shop", "commerce_shop_name": ""}
    history = [
        {"role": "user", "content": QUESTION},
        {"role": "assistant", "content": "รบกวนส่งชื่อรุ่นหรือการ์ดสินค้ามาให้ตรวจสอบครับ"},
    ]
    with patch.object(main, "_authorize_engine_request"), \
         patch.object(main, "_shop_context", return_value=(shop, {"products": [], "faqs": []})), \
         patch("backend.app.engine_v2.GeminiAnswerer", return_value=PlannedAnswerer("compatibility")):
        reply = main.legacy_engine_test_answer(main.LegacyEngineTestAnswerRequest(
            platform=platform, shop_id="123", history=history, item_ids=[ITEM_ID]), authorization=None)
    assert reply["reason"] == "card_product_unverified"
    assert reply["handoff_required"] is True
    assert reply["handoff_acknowledgement_only"] is True
    assert "รีบประสานทีมแอดมิน" in reply["answer"]


def test_card_and_image_reaches_vision_without_a_catalog_match():
    event, _ = legacy_data._message_event(payload("shopee", "card"), "", platform="shopee")
    media = [{"url": PHOTO["shopee"], "kind": "image"}]
    _, answer, describe = run_worker("shopee", event, media, [], matched=False)
    assert answer.call_args.kwargs["intent_hint"] == "media_received"
    assert answer.call_args.kwargs.get("unresolved_card_reason") is None
    assert describe.call_args.args[0] == media


@pytest.mark.parametrize("platform", PLATFORMS)
def test_spec_question_before_card_does_not_become_a_greeting(platform):
    question = "สินค้ารุ่นนี้มีสเปกอะไรบ้างครับ"
    event, meta = legacy_data._message_event(payload(platform, "card"), "", platform=platform)
    _, answer, _ = run_worker(platform, event, meta["media"], [
        {"role": "user", "content": question, "pending": True},
    ])
    assert answer.call_args.args[0] == question
    assert answer.call_args.kwargs["intent_hint"] is None


def test_tiktok_collection_status_has_thai_label():
    assert legacy_data._status_label("AWAITING_COLLECTION") == "รอขนส่งเข้ารับพัสดุ"


def test_text_after_prior_photo_recovers_the_original_stock_question():
    event, _ = legacy_data._message_event({}, "แบบนี้ค่ะ", platform="shopee")
    photo = [{"url": PHOTO["shopee"], "kind": "image"}]
    stock_question = "ไม่มีสีขาว ขาแบนแล้วใช่ไหมคะ"
    _, answer, describe = run_worker("shopee", event, [], [
        {"role": "user", "content": stock_question + " [รูปภาพ]", "pending_question": stock_question,
         "pending": True, "media": photo},
        {"role": "assistant", "content": "ร่างที่ยังไม่ได้ส่ง"},
    ])
    assert answer.call_args.args[0] == stock_question
    assert describe.call_args.args == (photo, stock_question)


def test_worker_reads_question_after_first_card_in_the_same_active_batch():
    from datetime import datetime, timedelta, timezone
    from unittest.mock import MagicMock

    time = datetime.now(timezone.utc)
    card = {"message_id": "first", "created_timestamp": time, "raw_payload": payload("shopee", "card")}
    followup = {"message_id": "second", "created_timestamp": time + timedelta(seconds=1),
                "raw_payload": {"message_type": "text", "text": "ไม่มีสีขาว ขาแบนแล้วใช่ไหมคะ"}}
    messages = MagicMock()
    messages.find_one.return_value = card
    messages.find.return_value.sort.return_value.limit.return_value = [card, followup]
    buffer = MagicMock()
    buffer.find_one.return_value = {"batch_id": "active"}
    buffer.find.return_value.limit.return_value = [{"message_id": "first"}, {"message_id": "second"}]
    with patch.object(legacy_data, "get_conversation", return_value={"shop_name": "Test Shop"}), \
         patch.object(legacy_data, "_message_collection", return_value=messages), \
         patch.object(legacy_data, "_admin_db", return_value={"buffer_messages": buffer}):
        inbound = legacy_data.get_inbound_message("chat", "first", "123", "shopee", [])
    assert inbound["event"].text == "ไม่มีสีขาว ขาแบนแล้วใช่ไหมคะ"
    assert inbound["event"].item_ids == (ITEM_ID,)
    assert inbound["message_id"] == "first"
    query = buffer.find.call_args.args[0]
    assert query["conversation_id"] == "chat" and query["platform"] == "shopee"
    assert query["status"] == "processing" and query["batch_id"] == "active"


@pytest.mark.parametrize("replies", [
    ["รบกวนส่งเลขออเดอร์ด้วยครับ", "ขอบคุณครับ"],
    ["สักครู่ครับ", "รบกวนส่งเลขออเดอร์ด้วยครับ"],
])
def test_evidence_request_is_found_in_any_of_the_sent_replies(replies):
    rows = [{"role": "user", "message_id": "q", "text": "ของถึงไหนแล้วครับ"},
            *({"role": "admin", "direction": "out", "text": text} for text in replies)]
    with patch.object(legacy_data, "_message_rows", return_value=rows), \
         patch.object(legacy_data, "_shadow_rows", return_value=[]):
        history = legacy_data.history_for_conversation("chat", "123", "shopee", "Shop")
    assert history[0]["pending"] is True
    assert history[0]["awaiting_order"] is True


def test_caption_less_video_is_flagged_as_video_for_the_engine():
    event, _ = legacy_data._message_event(payload("shopee", "image"), "", platform="shopee")
    media = [{"url": "https://cf.shopee.co.th/file/clip.mp4", "kind": "video"}]
    _, answer, _ = run_worker("shopee", event, media, [])
    assert answer.call_args.kwargs["intent_hint"] == "video_received"
