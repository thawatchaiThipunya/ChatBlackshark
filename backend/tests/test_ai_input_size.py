import json

from backend.app.engine_v2 import GeminiAnswerer


def selection(candidates, reply):
    prompts = []
    answerer = GeminiAnswerer(store=object())
    answerer._call = lambda prompt, *args, **kwargs: (prompts.append(prompt) or reply, "llm_grounded")
    return answerer.select_faqs("4 Lite ใช้ตัวไหน", candidates), prompts[0]


def test_an_faq_text_shared_by_many_models_is_sent_once_with_every_model():
    models = [f"Filter {number} Lite" for number in range(34)]
    faqs = [{"model_name": model, "question": "ใช้กับเครื่องรุ่นไหน", "answer": "เลือกให้ตรงรุ่น " * 40}
            for model in models]

    (indexes, _), prompt = selection(faqs, '{"indices":[20]}')

    assert prompt.count("ใช้กับเครื่องรุ่นไหน") == 1
    assert prompt.count(json.dumps(faqs[0]["answer"][:700], ensure_ascii=False)) == 1
    assert all(model in prompt for model in models)
    assert indexes == [20] and faqs[indexes[0]]["model_name"] == "Filter 20 Lite"


def test_faqs_with_different_texts_all_stay_available():
    faqs = [{"model_name": "Filter", "question": f"คำถาม {number}", "answer": f"คำตอบ {number}"}
            for number in range(3)]

    (indexes, _), prompt = selection(faqs, '{"indices":[2,0]}')

    listed = json.loads(prompt.rsplit("FAQS: ", 1)[1])
    assert [(row["issue"], row["resolution"], row["models"]) for row in listed] == [
        (f"คำถาม {number}", f"คำตอบ {number}", [[number, "Filter"]]) for number in range(3)]
    assert indexes == [2, 0]


def intent_plan(reply):
    prompts = []
    answerer = GeminiAnswerer(store=object())
    answerer._call = lambda prompt, *args, **kwargs: (prompts.append(prompt) or json.dumps(reply), "llm_grounded")
    plan, _ = answerer.extract_intent("GS3 กันน้ำไหม", [], ["Black Shark GS3"], product_categories=["Smart Watch"])
    return plan, prompts[0]


CORE_REPLY = {
    "open_request": None, "continues_open_request": False, "topic": "กันน้ำ", "intent": "product_info",
    "needs": ["กันน้ำ"], "product_names": ["Black Shark GS3"], "product_mentions": ["GS3"], "category": None,
    "catalog_list": None, "faq_question": False, "card_reference": "none", "shop_scope": "current_store",
}


def test_the_rules_sent_with_every_message_stay_short():
    _, prompt = intent_plan(CORE_REPLY)
    assert len(prompt.split("ACTIVE_SHOP_CONTEXT: ")[0]) < 16000


def test_the_rules_count_a_swollen_battery_as_a_dangerous_incident():
    _, prompt = intent_plan(CORE_REPLY)
    danger = prompt.split("severe_product_damage: an actual incident", 1)[1].split("\n", 1)[0]
    assert "swollen battery" in danger


def test_the_rules_count_a_product_very_hot_to_the_touch_as_a_dangerous_incident():
    _, prompt = intent_plan(CORE_REPLY)
    danger = prompt.split("severe_product_damage: an actual incident", 1)[1].split("\n", 1)[0]
    assert "very hot to the touch" in danger


def test_a_reply_that_leaves_out_unused_keys_means_the_same_as_the_full_one():
    unused = {
        "staff_requests": [], "requested_brand": None, "brand_alternative_request": False, "excluded_brands": [],
        "product_recommendation_request": False, "requested_price": False,
        "price_only": False, "list_all": False, "charging_compatibility": False, "return_tracking_numbers": [],
        "unresolved": False, "requested_store_name": "", "admin_handoff_reason": "none",
        "relevant_case_requests": [], "general_warranty_coverage": False, "single_point_comparison": False,
    }
    short, prompt = intent_plan(CORE_REPLY)
    assert short == intent_plan({**CORE_REPLY, **unused})[0]
    core, optional = prompt.split("Then add only the keys that are true or not empty: ")
    assert all(key in core for key in CORE_REPLY)
    assert all(key in optional.split(".")[0] for key in unused)


def test_the_rules_ask_for_needs_as_plain_text():
    # A real run wrote needs as objects, which extract_intent drops, so later steps lost what the customer asked.
    _, prompt = intent_plan(CORE_REPLY)
    assert "needs is an array of short plain-text strings" in prompt
