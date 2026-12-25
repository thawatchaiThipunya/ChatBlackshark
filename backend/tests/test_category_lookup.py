"""A question is answered from the type of item it asks about, whatever that type is."""
import json

import pytest

from backend.app.engine_v2 import GeminiAnswerer, ProductChatEngine
from backend.tests.test_customer_service_routes import PlannedAnswerer, Store


class LookupAnswerer(PlannedAnswerer):
    """Picks the products in `finds`, and keeps what each step was given."""

    def __init__(self, intent, finds=(), **plan):
        super().__init__(intent, **plan)
        self.finds, self.looked_up, self.offered = list(finds), None, None

    def select_products(self, question, needs, products, *, history=None):
        self.looked_up, self.lookup_history = [item["name"] for item in products], history
        return self.finds, "products_selected"

    def select_faqs(self, question, faqs, *args, **kwargs):
        self.offered = [faq["question"] for faq in faqs]
        return [0], "faq_selected"


def shop(device, device_type, item, item_type):
    return [
        {"name": device, "category": device_type, "description": f"ข้อมูลของ {device}"},
        {"name": item, "category": item_type, "description": f"ข้อมูลของ {item}"},
        {"name": f"{item} รุ่นอื่น", "category": item_type, "description": "ใช้กับเครื่องอื่น"},
        {"name": "Acme Lamp", "category": "โคมไฟ", "description": "โคมไฟ"},
    ]


ITEM_TYPES = [
    ("Acme Air 4", "เครื่องฟอกอากาศ", "Acme Air Filter", "ไส้กรอง"),
    ("Acme Buds", "หูฟัง", "Acme Buds Case", "เคสหูฟัง"),
    ("Acme Watch", "smart watch", "Acme Strap", "สายนาฬิกา"),
    ("Acme Cam", "กล้องวงจรปิด", "Acme Solar", "solar panel"),
]


@pytest.mark.parametrize("device,device_type,item,item_type", ITEM_TYPES)
def test_a_question_about_an_accessory_is_answered_from_the_accessory(device, device_type, item, item_type):
    answerer = LookupAnswerer("product_info", finds=[item], product_names=[device], category=item_type)
    history = [{"role": "user", "content": f"มี {item_type} ของ {device} ไหม"}]

    result = ProductChatEngine(store=Store(shop(device, device_type, item, item_type)), answerer=answerer).answer(
        "ทำจากวัสดุอะไรครับ", history=history)

    # The device stays in the answer anyway. Offered here, the AI picked it over its own accessory.
    assert answerer.looked_up == [item, f"{item} รุ่นอื่น"]
    assert answerer.lookup_history == history
    assert result["status"] == "answered"
    assert f"ข้อมูลของ {item}" in answerer.evidence
    assert f"ข้อมูลของ {device}" in answerer.evidence


@pytest.mark.parametrize("device,device_type,item,item_type", ITEM_TYPES)
def test_an_item_the_ai_did_not_name_is_found_by_its_type(device, device_type, item, item_type):
    answerer = LookupAnswerer("product_info", finds=[item], product_names=[], category=item_type)

    result = ProductChatEngine(store=Store(shop(device, device_type, item, item_type)), answerer=answerer).answer(
        "ใช้ได้นานแค่ไหน")

    assert result["status"] == "answered"
    assert f"ข้อมูลของ {item}" in answerer.evidence


@pytest.mark.parametrize("device,device_type,item,item_type", ITEM_TYPES)
def test_an_answer_that_is_only_in_an_faq_reaches_the_reply(device, device_type, item, item_type):
    faqs = [{"model_name": item, "question": "ใช้ได้กี่เดือน", "answer": "6 ถึง 12 เดือน"},
            {"model_name": device, "question": "เปิดเครื่องยังไง", "answer": "กดปุ่มค้าง"}]
    answerer = LookupAnswerer("product_info", finds=[item], product_names=[device], category=item_type)

    ProductChatEngine(store=Store(shop(device, device_type, item, item_type), faqs), answerer=answerer).answer(
        "ต้องเปลี่ยนเมื่อไหร่")

    assert "6 ถึง 12 เดือน" in answerer.evidence


def product_prompt(**options):
    prompts = []
    answerer = GeminiAnswerer(store=object())
    answerer._call = lambda prompt, *args, **kwargs: (
        prompts.append(prompt) or '{"product_names":["Acme Air Filter"]}', "llm_grounded")
    names, _ = answerer.select_products("ต้องเปลี่ยนทุกกี่เดือน", ["อายุไส้กรอง"], shop(*ITEM_TYPES[0]), **options)
    assert names == ["Acme Air Filter"]
    return prompts[0]


def test_the_lookup_asks_which_item_is_meant_and_not_which_item_has_the_answer():
    # Asking for an item with evidence returned nothing whenever the answer was only in an FAQ.
    prompt = product_prompt(history=[{"role": "user", "content": "มีไส้กรอง Air 4 ไหม"}])

    assert "not whether its facts answer the question" in prompt
    assert "empty array when it is none of them" in prompt
    assert "satisfy the customer's needs" not in prompt
    # The task and the chat stand outside the customer's text, which the AI is told not to obey.
    customer = prompt.split("CUSTOMER: ", 1)[1].split("\n", 1)[0]
    assert json.loads(customer) == "ต้องเปลี่ยนทุกกี่เดือน"
    assert "มีไส้กรอง Air 4 ไหม" in prompt.split("HISTORY: ", 1)[1].split("\n", 1)[0]


def test_a_product_search_still_asks_for_evidence():
    prompt = product_prompt()

    assert "satisfy the customer's needs using only CATALOG_FACTS" in prompt
    assert "HISTORY: " not in prompt


def test_the_named_product_is_kept_when_the_type_was_wrong():
    answerer = LookupAnswerer("product_info", finds=[], product_names=["Acme Buds"], category="เคสหูฟัง")

    result = ProductChatEngine(store=Store(shop(*ITEM_TYPES[1])), answerer=answerer).answer("ใช้งานได้กี่ชั่วโมง")

    assert result["status"] == "answered"
    assert "ข้อมูลของ Acme Buds" in answerer.evidence


def test_a_named_product_of_the_asked_type_needs_no_lookup():
    answerer = LookupAnswerer("product_info", product_names=["Acme Strap"], category="สายนาฬิกา")

    ProductChatEngine(store=Store(shop(*ITEM_TYPES[2])), answerer=answerer).answer("ยาวเท่าไหร่")

    assert answerer.looked_up is None


@pytest.mark.parametrize("device,device_type,item,item_type", ITEM_TYPES)
def test_an_accessory_the_ai_named_is_kept_when_the_customer_also_names_the_device(device, device_type, item, item_type):
    # "What is the case of Buds made of?" names the earbuds word for word, and that used to drop the case.
    answerer = LookupAnswerer("product_info", finds=[device], product_names=[item], product_mentions=[device],
                              category=item_type)

    ProductChatEngine(store=Store(shop(device, device_type, item, item_type)), answerer=answerer).answer(
        f"{item_type} ของ {device} ทำจากวัสดุอะไร")

    assert f"ข้อมูลของ {item}" in answerer.evidence
    assert answerer.looked_up is None


def test_the_product_the_customer_names_still_beats_a_similar_one_the_ai_named():
    products = [*shop(*ITEM_TYPES[1]), {"name": "Acme Buds Pro", "category": "หูฟัง", "description": "ข้อมูลของรุ่นโปร"}]
    answerer = LookupAnswerer("product_info", product_names=["Acme Buds Pro"], product_mentions=["Acme Buds"],
                              category="หูฟัง")

    ProductChatEngine(store=Store(products), answerer=answerer).answer("Acme Buds ใช้ได้กี่ชั่วโมง")

    assert "ข้อมูลของ Acme Buds" in answerer.evidence
    assert "ข้อมูลของรุ่นโปร" not in answerer.evidence


def test_the_customer_is_asked_when_several_items_could_be_meant():
    finds = ["Acme Strap", "Acme Strap รุ่นอื่น"]
    answerer = LookupAnswerer("product_info", finds=finds, product_names=[], category="สายนาฬิกา")

    result = ProductChatEngine(store=Store(shop(*ITEM_TYPES[2])), answerer=answerer).answer("ยาวเท่าไหร่")

    assert result["reason"] == "product_reference_missing"


def test_a_search_offers_every_faq_of_a_large_type():
    products = [{"name": f"Acme Watch {number}", "category": "smart watch", "description": "นาฬิกา"}
                for number in range(20)]
    faqs = [{"model_name": f"Acme Watch {row % 20}", "question": f"เปลี่ยนหน้าปัดแบบที่ {row}", "answer": f"วิธีที่ {row}"}
            for row in range(270)]
    faqs.append({"model_name": "Acme Watch 7", "question": "ใส่ว่ายน้ำได้ไหม", "answer": "ใส่ได้"})
    answerer = LookupAnswerer("product_search", finds=["Acme Watch 7"], category="smart watch",
                              needs=["นาฬิกาที่ลงสระได้"])

    ProductChatEngine(store=Store(products, faqs), answerer=answerer).answer("ต้องเปลี่ยนเป็นเรือนไหนถึงลงสระได้")

    assert len(answerer.offered) == 271
    assert "ใส่ว่ายน้ำได้ไหม" in answerer.offered


def faq_prompt(faqs):
    prompts = []
    answerer = GeminiAnswerer(store=object())
    answerer._call = lambda prompt, *args, **kwargs: (prompts.append(prompt) or '{"indices":[0]}', "llm_grounded")
    answerer.select_faqs("ลงสระได้ไหม", faqs)
    return prompts[0], json.loads(prompts[0].rsplit("FAQS: ", 1)[1])


def test_a_long_faq_list_shares_one_text_budget_and_keeps_every_question():
    faqs = [{"model_name": "Acme Watch", "question": f"คำถามที่ {row}", "answer": f"{row} " + "ก" * 900}
            for row in range(270)]

    prompt, listed = faq_prompt(faqs)

    assert [row["issue"] for row in listed] == [faq["question"] for faq in faqs]
    assert sum(len(row["issue"]) + len(row["resolution"]) for row in listed) <= 40000
    assert all(row["resolution"] for row in listed)


def test_a_short_faq_list_keeps_its_answers():
    faqs = [{"model_name": "Acme Watch", "question": f"คำถามที่ {row}", "answer": f"{row} " + "ก" * 900}
            for row in range(40)]

    _, listed = faq_prompt(faqs)

    assert all(len(row["resolution"]) == 700 for row in listed)


@pytest.mark.parametrize("device,device_type,item,item_type", ITEM_TYPES)
def test_a_side_label_never_replaces_the_answer_to_the_question(device, device_type, item, item_type):
    # The AI once added this label to a question about a material, and a fixed "yes, from this shop" was sent.
    answerer = LookupAnswerer("product_info", finds=[item], product_names=[device], category=item_type,
                              shop_listing_confirmation=True)
    reply = ProductChatEngine(store=Store(shop(device, device_type, item, item_type)), answerer=answerer) \
        .answer(f"{item_type}ของ {device} ทำจากอะไร")
    assert reply["reason"] == "source_match"
    assert f"ข้อมูลของ {item}" in answerer.evidence
