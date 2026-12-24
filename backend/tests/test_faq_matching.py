"""Matching FAQs to products must stay quick for a shop with thousands of FAQ rows."""
import time

from backend.app.engine_v2 import ProductChatEngine
from backend.tests.test_customer_service_routes import PlannedAnswerer, Store


class RecordingAnswerer(PlannedAnswerer):
    offered = None

    def select_faqs(self, question, faqs, *args, **kwargs):
        self.offered = [faq["answer"] for faq in faqs]
        return [0], "faq_selected"

    def answer(self, question, evidence, **kwargs):
        return "ใช้ได้ 6 ถึง 12 เดือนครับ", "llm_grounded"


def _large_shop(asked_labels):
    products = [{"name": f"Acme Gadget Model {number}", "category": "อุปกรณ์",
                 "description": "รายละเอียดสินค้า"} for number in range(400)]
    products.append({"name": "Acme Filter", "category": "ไส้กรอง", "description": "ไส้กรองอากาศ"})
    faqs = [{"model_name": f"Acme Gadget Model {row % 400}", "question": f"คำถาม {row}", "answer": f"คำตอบ {row}"}
            for row in range(6000)]
    faqs += [{"model_name": label, "question": f"ไส้กรองใช้ได้นานแค่ไหน {label}", "answer": f"6 ถึง 12 เดือน {label}"}
             for label in asked_labels]
    return products, faqs


def test_product_question_in_a_large_shop_matches_faqs_quickly():
    labels = ["Acme Filter สีเทา", "ACME  filter (ไส้กรอง)", "Acme Gadget Model 1, Acme Filter"]
    answerer = RecordingAnswerer("product_info", product_names=["Acme Filter"])
    engine = ProductChatEngine(store=Store(*_large_shop(labels)), answerer=answerer)

    started = time.process_time()
    result = engine.answer("Acme Filter ใช้ได้นานแค่ไหน", product_name="Acme Filter")
    seconds = time.process_time() - started

    assert result["status"] == "answered"
    assert answerer.offered == [f"6 ถึง 12 เดือน {label}" for label in labels]
    assert seconds < 1
