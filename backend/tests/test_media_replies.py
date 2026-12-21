"""Replies to caption-less stickers, images and videos follow the conversation (admin review 2026-12)."""
from backend.app.engine_v2 import ProductChatEngine
from backend.tests.test_engine_policy_flow import Answerer, Store

WATCH = [{"name": "Black Shark GS3", "description": "สมาร์ทวอทช์"}]
CHARGER_TALK = [{"role": "user", "content": "สอบถามสายชาร์จนาฬิกาค่ะ"},
                {"role": "assistant", "content": "ร้านมีสายชาร์จสำหรับสมาร์ทวอทช์ครับ ใช้กับรุ่นไหนครับ"}]


def engine(intent="image_understanding"):
    answerer = Answerer(intent)
    return ProductChatEngine(store=Store(WATCH), answerer=answerer), answerer


def test_sticker_without_conversation_is_a_short_thanks_without_a_question():
    chat, _ = engine()
    reply = chat.answer("สติกเกอร์จากลูกค้า", intent_hint="sticker",
                        vision_evidence=["สติกเกอร์สุนัขทำมือโอเค"])
    assert reply["answer"] == "ขอบคุณครับ"
    assert "สุนัข" not in reply["answer"]


def test_sticker_in_a_conversation_may_not_ask_or_offer_more_help():
    chat, answerer = engine()
    chat.answer("สติกเกอร์จากลูกค้า", intent_hint="sticker", history=CHARGER_TALK)
    assert "ห้ามถามคำถาม" in answerer.evidence
    assert "ห้ามเสนอความช่วยเหลือเพิ่ม" in answerer.evidence


def test_first_image_with_no_conversation_asks_what_to_check():
    chat, _ = engine()
    reply = chat.answer("ช่วยอ่าน", intent_hint="media_received", vision_evidence=["นาฬิกาสีดำ"])
    assert reply["reason"] == "media_question_required"


def test_image_during_a_conversation_is_answered_in_that_context():
    chat, answerer = engine()
    reply = chat.answer("ช่วยอ่าน", intent_hint="media_received", history=CHARGER_TALK,
                        vision_evidence=["ด้านหลังนาฬิกา Black Shark สายสีส้ม"])
    assert reply["reason"] != "media_question_required"
    assert "ด้านหลังนาฬิกา" in answerer.evidence


def test_caption_less_video_goes_to_staff():
    chat, _ = engine()
    reply = chat.answer("ช่วยอ่าน", intent_hint="video_received", history=CHARGER_TALK,
                        vision_evidence=["เห็นเฉพาะภาพปกวิดีโอ: นาฬิกา"])
    assert reply["handoff_mock"] is True
    assert reply["handoff_reason"] == "customer_media_review"
    assert "เจ้าหน้าที่" in reply["answer"]


def test_unreadable_media_tells_the_customer_it_goes_to_staff_not_to_resend():
    chat, _ = engine()
    reply = chat.answer("ช่วยอ่าน", intent_hint="media_received", history=CHARGER_TALK, vision_evidence=[])
    assert reply["reason"] == "vision_unavailable"
    assert "ลองส่งใหม่" not in reply["answer"]
