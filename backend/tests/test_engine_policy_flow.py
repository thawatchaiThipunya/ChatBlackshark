import unittest

from backend.app.engine_v2 import ProductChatEngine


class Store:
    scope = {"platform": "shopee", "shop_id": "1191420560", "shop_name": "Black Shark"}

    def __init__(self, products, faqs=()):
        self.products = products
        self.faqs = list(faqs)

    def knowledge(self):
        return {"products": self.products, "faqs": self.faqs}

    def shipping_policy(self, platform):
        return {"platform": platform, "policy": {"business_day_rule_th": "จัดส่งเฉพาะวันทำการ"},
                "methods": [{"method_code": "carrier_one", "display_name_th": "Carrier One",
                             "metro_min_days": 1, "metro_max_days": 2},
                            {"method_code": "carrier_two", "display_name_th": "Carrier Two",
                             "metro_min_days": 3, "metro_max_days": 5}]}


class Answerer:
    def __init__(self, intent):
        self.intent = intent
        self.evidence = ""

    def extract_intent(self, *args, **kwargs):
        return ({"intent": self.intent, "topic": "test", "needs": [], "product_names": [],
                 "product_mentions": [], "category": None, "list_all": False, "unresolved": False,
                 "shop_scope": "current_store", "requested_store_name": "",
                 "admin_handoff_reason": "none"}, "intent_resolved")

    def answer(self, question, evidence, **kwargs):
        self.evidence = evidence
        return "ข้อมูลตามรุ่น A และรุ่น B", "llm_grounded"

    def select_products(self, *args, **kwargs):
        return [], "products_selected"

    def _call(self, prompt, **kwargs):
        return '{"method_code":"carrier_two"}', "llm_grounded"


class EnginePolicyFlowTests(unittest.TestCase):
    def test_category_inventory_does_not_treat_category_word_as_missing_model(self):
        class CategoryInventoryAnswerer(Answerer):
            def extract_intent(self, *args, **kwargs):
                return ({"intent": "product_search", "topic": "headphone inventory",
                         "needs": ["all headphone models"], "product_names": [],
                         "product_mentions": ["หูฟัง"], "category": "หูฟังไร้สาย (tws)",
                         "list_all": True, "unresolved": False, "shop_scope": "current_store",
                         "requested_store_name": "", "admin_handoff_reason": "none"}, "intent_resolved")

        products = [
            {"name": "Black Shark T11", "description": "หูฟัง", "category": "หูฟังไร้สาย (tws)"},
            {"name": "Black Shark T18", "description": "หูฟัง", "category": "หูฟังไร้สาย (tws)"},
        ]
        answerer = CategoryInventoryAnswerer("product_search")
        engine = ProductChatEngine(store=Store(products), answerer=answerer)

        reply = engine.answer("หูฟังในร้านมีรุ่นไหนให้เลือก")

        self.assertEqual(reply["status"], "answered")
        self.assertEqual(reply["intent_analysis"]["product_names"],
                         ["Black Shark T11", "Black Shark T18"])
        self.assertIn("count=2", answerer.evidence)

    def test_unlisted_product_search_requires_handoff(self):
        engine = ProductChatEngine(store=Store([{"name": "GS3", "description": "นาฬิกา"}]),
                                   answerer=Answerer("product_search"))
        reply = engine.answer("มีเคสกันกระแทกสำหรับ GS3 ไหม")
        self.assertEqual(reply["status"], "handoff_mock")
        self.assertEqual(reply["reason"], "insufficient_shop_evidence")

    def test_stock_question_without_matching_shop_listing_requires_handoff(self):
        class StockAvailabilityAnswerer(Answerer):
            def extract_intent(self, *args, **kwargs):
                return ({"intent": "stock_availability", "topic": "accessory availability",
                         "needs": ["confirm requested item availability"], "product_names": [],
                         "product_mentions": ["Black Shark GS3"], "category": None,
                         "list_all": False, "unresolved": False, "shop_scope": "current_store",
                         "requested_store_name": "", "admin_handoff_reason": "none"}, "intent_resolved")

        engine = ProductChatEngine(
            store=Store([{"name": "Black Shark GS3 Ultra", "description": "Smart watch"}]),
            answerer=StockAvailabilityAnswerer("stock_availability"))

        reply = engine.answer("ทางร้านมีเคสกันกระแทกของ Black Shark GS3 ไหมครับ",
                              commerce_lookup=lambda *args: {"products": []})

        self.assertEqual(reply["status"], "handoff_mock")
        self.assertEqual(reply["reason"], "commerce_unavailable")
        self.assertTrue(reply["handoff_mock"])
        self.assertIn("ส่งต่อให้แอดมิน", reply["answer"])

    def test_acknowledgement_without_context_does_not_escalate(self):
        engine = ProductChatEngine(store=Store([]), answerer=Answerer("acknowledgement"))
        reply = engine.answer("ครับ")
        self.assertEqual(reply["status"], "answered")
        self.assertIn("รับทราบ", reply["answer"])

    def test_troubleshooting_without_matching_faq_requires_handoff(self):
        class NoGuidanceAnswerer(Answerer):
            def answer(self, question, evidence, **kwargs):
                self.evidence = evidence
                return None, "handoff:insufficient_shop_evidence"

        answerer = NoGuidanceAnswerer("troubleshooting")
        engine = ProductChatEngine(store=Store([{"name": "PureLoop", "description": "สเปกสินค้า"}]),
                                   answerer=answerer)
        reply = engine.answer("PureLoop เปิดไม่ติด", product_name="PureLoop")
        self.assertEqual(reply["reason"], "insufficient_shop_evidence")
        self.assertEqual(reply["status"], "handoff_mock")
        self.assertIn("KB_PRODUCT: PureLoop", answerer.evidence)
        self.assertIn("สเปกสินค้า", answerer.evidence)

    def test_order_card_uses_only_order_identity_to_ask_what_customer_needs(self):
        engine = ProductChatEngine(store=Store([]), answerer=Answerer("product_info"))
        order = {"order_sn": "123", "order_status": "จัดส่งแล้ว", "order_status_raw": "SHIPPED",
                 "shipping_carrier": "SPX Express", "shipping_method": "SPX Express",
                 "items": [{"name": "สินค้า A", "quantity": 2}],
                 "packages": [{"shipping_carrier": "SPX Express", "logistics_status": "รับพัสดุแล้ว",
                               "tracking_number": "TH123"}]}
        reply = engine.answer("การ์ดคำสั่งซื้อ 123", intent_hint="order_card", order_reference="123",
                              commerce_lookup=lambda *args: {"orders": [order]})
        self.assertEqual(reply["intent"], "order_status")
        self.assertEqual(reply["reason"], "order_card_followup")
        self.assertIn("123", reply["answer"])
        self.assertIn("สินค้า A", reply["answer"])
        self.assertNotIn("TH123", reply["answer"])

    def test_one_card_exposes_all_catalog_products_for_specs(self):
        answerer = Answerer("product_info")
        engine = ProductChatEngine(store=Store([{"name": "A", "description": "รายละเอียด A"},
                                                {"name": "B", "description": "รายละเอียด B"}]),
                                   answerer=answerer)
        engine.answer("สเปกอะไรบ้าง", card_context=[{"item_id": "1", "product_name": "A"},
                                                  {"item_id": "1", "product_name": "B"}])
        self.assertIn("รายละเอียด A", answerer.evidence)
        self.assertIn("รายละเอียด B", answerer.evidence)

    def test_unmatched_product_card_never_falls_through_to_storewide_inventory(self):
        class CardSearchAnswerer(Answerer):
            def extract_intent(self, *args, **kwargs):
                return ({"intent": "product_search", "topic": "card product information",
                         "needs": ["identify and explain the card products"], "product_names": [],
                         "product_mentions": [], "category": None, "list_all": True,
                         "unresolved": False, "shop_scope": "current_store",
                         "requested_store_name": "", "admin_handoff_reason": "none"}, "intent_resolved")

        engine = ProductChatEngine(
            store=Store([{"name": "Black Shark T11", "description": "หูฟัง", "category": "TWS"}]),
            answerer=CardSearchAnswerer("product_search"))

        reply = engine.answer("การ์ดนี้มีสินค้าอะไรบ้าง ขอทราบสเปกของแต่ละรุ่นครับ",
                              card_context=[{"item_id": "unknown", "name": "CUKTECH AD1404T + CTC620P"}])

        self.assertEqual(reply["status"], "handoff_mock")
        self.assertEqual(reply["reason"], "card_not_in_shop_kb")
        self.assertFalse(reply["handoff_sent"])

    def test_shipping_policy_uses_selected_supabase_method_only(self):
        answerer = Answerer("shipping_policy")
        engine = ProductChatEngine(store=Store([]), answerer=answerer)
        reply = engine.answer("Carrier Two ส่งกี่วัน")
        self.assertEqual(reply["status"], "answered")
        self.assertIn("Carrier Two", reply["answer"])
        self.assertNotIn("Carrier One", reply["answer"])
        self.assertTrue(reply["answer"].startswith("1. "))
        self.assertEqual(reply["sources"][0]["table"], "platform_shipping_policies")

    def test_missing_brand_with_incomplete_brand_data_hands_off(self):
        class BrandAnswerer(Answerer):
            def extract_intent(self, *args, **kwargs):
                plan, reason = super().extract_intent(*args, **kwargs)
                return {**plan, "requested_brand": "Acme"}, reason

        engine = ProductChatEngine(store=Store([{"name": "Product X", "description": "facts",
                                               "brand": None}]), answerer=BrandAnswerer("product_search"))
        reply = engine.answer("มีแบรนด์ Acme ไหม")
        self.assertEqual(reply["reason"], "brand_catalog_incomplete")

    def test_missing_brand_with_complete_brand_data_names_verified_alternatives(self):
        class BrandAnswerer(Answerer):
            def extract_intent(self, *args, **kwargs):
                plan, reason = super().extract_intent(*args, **kwargs)
                return {**plan, "requested_brand": "Acme"}, reason

        engine = ProductChatEngine(store=Store([{"name": "Product X", "description": "facts",
                                               "brand": "Other", "category": "watch"}]),
                                   answerer=BrandAnswerer("product_search"))
        reply = engine.answer("มีแบรนด์ Acme ไหม")
        self.assertEqual(reply["reason"], "brand_not_in_shop_catalog")
        self.assertIn("Other", reply["answer"])
        self.assertIn("watch", reply["answer"])

    def test_alternative_brand_request_reports_current_catalog_when_no_alternatives_exist(self):
        class AlternativeBrandAnswerer(Answerer):
            def extract_intent(self, *args, **kwargs):
                return ({"intent": "out_of_scope", "topic": "brand alternatives", "needs": [],
                         "product_names": [], "product_mentions": [], "category": None,
                         "requested_brand": None, "brand_alternative_request": True,
                         "excluded_brands": ["Black Shark"], "list_all": False,
                         "unresolved": False, "shop_scope": "other_store",
                         "requested_store_name": None, "admin_handoff_reason": "none"}, "intent_resolved")

            def select_products(self, *args, **kwargs):
                raise AssertionError("There are no alternative brands to recommend")

        products = [
            {"name": "Black Shark GS3", "brand": "Black Shark", "category": "smart watch",
             "source": {"file": "shop.xlsx", "row": 1}},
            {"name": "Black Shark Pad 7", "brand": "Black Shark", "category": "pad",
             "source": {"file": "shop.xlsx", "row": 2}},
        ]
        engine = ProductChatEngine(store=Store(products), answerer=AlternativeBrandAnswerer("product_search"))

        reply = engine.answer("ช่วยแนะนำสินค้าแบรนด์อื่นแทน Black Shark หน่อย")

        self.assertEqual(reply["status"], "answered")
        self.assertEqual(reply["intent"], "product_search")
        self.assertEqual(reply["reason"], "brand_alternatives_unavailable")
        self.assertIn("Black Shark", reply["answer"])
        self.assertIn("smart watch", reply["answer"])
        self.assertIn("pad", reply["answer"])
        self.assertFalse(reply["handoff_mock"])
        self.assertFalse(reply["handoff_sent"])

    def test_unscoped_product_recommendation_asks_for_need_before_selecting_items(self):
        class GenericRecommendationAnswerer(Answerer):
            def extract_intent(self, *args, **kwargs):
                return ({"intent": "product_search", "topic": "alternative product", "needs": [],
                         "product_names": [], "product_mentions": [], "category": None,
                         "requested_brand": None, "product_recommendation_request": True,
                         "list_all": False, "unresolved": False,
                         "shop_scope": "current_store", "requested_store_name": None,
                         "admin_handoff_reason": "none"}, "intent_resolved")

            def select_products(self, *args, **kwargs):
                raise AssertionError("A recommendation without a product scope must clarify first")

        engine = ProductChatEngine(
            store=Store([{"name": "Black Shark GS3", "brand": "Black Shark", "category": "smart watch"}]),
            answerer=GenericRecommendationAnswerer("product_search"))

        reply = engine.answer("ถ้าไม่มีรุ่นที่ถาม ขอรุ่นที่ร้านนี้มีจริงแทน")

        self.assertEqual(reply["status"], "need_model")
        self.assertEqual(reply["reason"], "recommendation_scope_required")
        self.assertIn("ประเภทสินค้า", reply["answer"])
        self.assertIn("การใช้งาน", reply["answer"])

    def test_shop_listing_confirmation_confirms_listing_without_claiming_authenticity(self):
        class ListingConfirmationAnswerer(Answerer):
            def extract_intent(self, *args, **kwargs):
                return ({"intent": "product_info", "topic": "shop listing confirmation", "needs": [],
                         "product_names": [], "product_mentions": [], "category": None,
                         "requested_brand": None, "shop_listing_confirmation": True,
                         "list_all": False, "unresolved": False, "shop_scope": "current_store",
                         "requested_store_name": None, "admin_handoff_reason": "none"}, "intent_resolved")

        products = [{"name": "Black Shark GS3", "brand": "Black Shark", "category": "smart watch",
                     "source": {"file": "shop.xlsx", "row": 1}}]
        reply = ProductChatEngine(store=Store(products), answerer=ListingConfirmationAnswerer("product_info")) \
            .answer("สินค้าที่คุณแนะนำเป็นของร้าน Black Shark Thailand ใช่ไหม")

        self.assertEqual(reply["status"], "answered")
        self.assertEqual(reply["reason"], "shop_listing_confirmed")
        self.assertIn("รายการสินค้าของร้าน Black Shark", reply["answer"])
        self.assertIn("คำแนะนำสินค้าในแชทนี้", reply["answer"])
        self.assertNotIn("ของแท้", reply["answer"])
        self.assertNotIn("official", reply["answer"].casefold())

    def test_brand_availability_takes_priority_over_conflicting_listing_confirmation(self):
        class ConflictingIntentAnswerer(Answerer):
            def extract_intent(self, *args, **kwargs):
                return ({"intent": "product_search", "topic": "brand availability", "needs": [],
                         "product_names": [], "product_mentions": [], "category": None,
                         "requested_brand": "Acme", "shop_listing_confirmation": True,
                         "list_all": False, "unresolved": False, "shop_scope": "current_store",
                         "requested_store_name": None, "admin_handoff_reason": "none"}, "intent_resolved")

        products = [{"name": "Other Watch", "brand": "Other", "category": "watch"}]
        reply = ProductChatEngine(store=Store(products), answerer=ConflictingIntentAnswerer("product_search")) \
            .answer("มีนาฬิกา Acme ไหม")

        self.assertEqual(reply["reason"], "brand_not_in_shop_catalog")
        self.assertIn("Acme", reply["answer"])
        self.assertNotIn("ใช่ครับ", reply["answer"])


if __name__ == "__main__":
    unittest.main()
