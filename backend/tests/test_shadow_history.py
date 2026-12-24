"""Shadow pages answer a stored message the way Bot Worker does, but with their own conversation."""
from datetime import datetime, timezone
from unittest.mock import patch

from backend.app import main
from backend.app.chat_inputs import NormalizedChatInput

SCOPE = {"platform": "lazada", "shop_id": "100", "shop_name": "Test shop"}
OWN = [{"role": "user", "text": "[image]", "image_desc": "เครื่องฟอกอากาศสีขาว"},
       {"role": "model", "text": "คำตอบของหน้าทดสอบ"}]


def ask(history):
    media = [{"url": "https://th-live-01.slatic.net/cover.jpg", "kind": "image", "cover_only": "true"}]
    message = {"event": NormalizedChatInput("video", ""), "media": media,
               "created_timestamp": datetime.now(timezone.utc)}
    extra = {} if history is None else {"history": history}
    request = main.LegacyEngineAnswerRequest(conversation_id="c", message_id="m", shop_id="100",
                                             platform="lazada", **extra)
    with patch.object(main, "_global_answer_context", return_value=(SCOPE, {"products": [], "faqs": []})), \
         patch.object(main.legacy_data, "get_inbound_message", return_value=message), \
         patch.object(main.legacy_data, "get_conversation", return_value={"customer_id": "1"}), \
         patch.object(main.legacy_data, "history_for_conversation",
                      return_value=[{"role": "user", "content": "ประวัติจริง"}]) as stored, \
         patch.object(main, "_describe_legacy_media", return_value=["ภาพปก"]) as vision, \
         patch.object(main.ProductChatEngine, "answer", return_value={"status": "answered", "answer": "ok"}) as answer:
        main._answer_legacy_message(request)
    return stored, vision, answer.call_args.kwargs, media


def test_own_history_replaces_the_stored_one_and_media_comes_from_the_stored_message():
    stored, vision, sent, media = ask(OWN)
    stored.assert_not_called()
    assert vision.call_args.args[0] == media
    assert sent["intent_hint"] == "video_received"
    assert [turn["content"] for turn in sent["history"]] == ["[image]", "คำตอบของหน้าทดสอบ"]
    assert sent["history"][1]["role"] == "assistant"
    assert sent["history"][0]["vision_descriptions"] == ["เครื่องฟอกอากาศสีขาว"]


def test_an_empty_own_history_is_a_first_turn():
    stored, _, sent, _ = ask([])
    stored.assert_not_called()
    assert sent["history"] == []


def test_bot_worker_still_reads_the_stored_history():
    stored, _, sent, _ = ask(None)
    stored.assert_called_once()
    assert sent["history"][0]["content"] == "ประวัติจริง"
