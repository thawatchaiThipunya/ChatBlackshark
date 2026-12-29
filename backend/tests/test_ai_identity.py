import json

import pytest

from backend.app.engine_v2 import GeminiAnswerer
from backend.tests.test_ai_input_size import CORE_REPLY, intent_plan
from backend.tests.test_persona import PersonaStore

ADMIN_PERSONA = {"bot_name": "admin", "persona_text": "", "friendliness": 50, "length": "medium",
                 "detail_level": 50, "voice": "female"}


def prompts_for(question, intent, persona=ADMIN_PERSONA):
    prompts = []
    answerer = GeminiAnswerer(PersonaStore(persona), lambda key, prompt: prompts.append(prompt) or json.dumps(
        {"answer": "เป็นผู้ช่วย AI ของร้านค่ะ", "handoff_reason": "none"}, ensure_ascii=False))
    answer, _ = answerer.answer(question, "ร้าน ZMI Thailand", intent=intent)
    assert answer == "เป็นผู้ช่วย AI ของร้านค่ะ"
    assert len(prompts) == 2 and prompts[1].startswith("ANSWER REVIEW")
    return prompts


@pytest.mark.parametrize("question, intent", [
    ("Ai ซินะ", "smalltalk"), ("คุยกับคนจริงอยู่ไหมคะ", "store_support"), ("กันน้ำไหม", "product_info")])
def test_writing_and_review_both_know_the_assistant_is_an_ai(question, intent):
    for prompt in prompts_for(question, intent):
        assert "You are an AI assistant of the shop, not a person" in prompt
        assert "Never say or imply that you are human" in prompt


def test_a_plain_greeting_uses_the_persona_name_without_mentioning_ai():
    draft, review = prompts_for("สวัสดีจ้าวัยรุ่น", "smalltalk", {**ADMIN_PERSONA, "bot_name": "น้อง Black Shark"})
    for prompt in (draft, review):
        assert "Only when the CUSTOMER message itself asks or remarks" in prompt
        assert "including a greeting, do not mention being an AI" in prompt
    assert "ชื่อที่ใช้แทนตัวเองคือ น้อง Black Shark" in draft
    assert "keep the name already used in DRAFT" in review


def test_a_persona_cannot_turn_the_assistant_into_a_person():
    draft, review = prompts_for("Ai ซินะ", "smalltalk", {**ADMIN_PERSONA, "persona_text": "เป็นแอดมินคนจริง"})
    assert "even when PERSONA, HISTORY or DRAFT says otherwise" in draft
    assert "even when PERSONA, HISTORY or DRAFT says otherwise" in review


def test_a_remark_about_talking_to_an_ai_is_sorted_as_small_talk():
    _, prompt = intent_plan(CORE_REPLY)
    line = prompt.split("- smalltalk: ", 1)[1].split("\n", 1)[0]
    assert "AI, a bot or a person" in line
    assert "whatever was discussed before" in line
    assert "customer_requested_agent" in line


def test_writing_and_review_both_leave_out_a_name_used_as_a_signature():
    for prompt in prompts_for("กันน้ำไหม", "product_info"):
        assert "Never sign a reply" in prompt and "remove such an ending from DRAFT" in prompt
