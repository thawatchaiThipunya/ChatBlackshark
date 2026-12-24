import json
import unittest

from backend.app.engine_v2 import GeminiAnswerer, ProductChatEngine, supported_wording


class FakeStore:
    def __init__(self, products, faqs=(), keys=("test-key",)):
        self.data = {"products": products, "faqs": list(faqs), "support_models": []}
        self.keys = keys

    def knowledge(self):
        return self.data

    def next_key(self):
        return (self.keys[0], 0, len(self.keys)) if self.keys else (None, None, 0)


class IntentFlowTests(unittest.TestCase):
    def test_image_price_number_is_not_grounded_by_vision_text(self):
        answerer = GeminiAnswerer(FakeStore([]), lambda key, prompt: '{"answer":"ราคา 1,299 บาทครับ","handoff_reason":"none"}')
        answer, reason = answerer.answer("ภาพนี้ราคาเท่าไหร่", "ภาพมีป้ายราคา 1,299 บาท",
                                         intent="image_understanding", numeric_evidence="")
        self.assertIsNone(answer)
        self.assertEqual(reason, "llm_unsupported_number")

    def test_all_ten_rate_limited_keys_stop_with_temporary_error(self):
        class RateLimited(Exception):
            code = 429
        used = []
        def generate(key, prompt):
            used.append(key)
            raise RateLimited()
        products = [{"name": "Black Shark GS3", "description": "สาย 22 มม.", "source": {}}]
        store = FakeStore(products)
        store.key_cycle = lambda: [(f"key-{index}", index) for index in range(10)]
        engine = ProductChatEngine(store=store, answerer=GeminiAnswerer(store, generate))

        result = engine.answer("อยากทราบวิธีเปลี่ยนสาย gs3")

        self.assertEqual(result["reason"], "llm_rate_limited")
        self.assertEqual(result["status"], "temporarily_unavailable")
        self.assertFalse(result["handoff_sent"])
        self.assertNotIn("เจ้าหน้าที่", result["answer"])
        self.assertEqual(used, [f"key-{index}" for index in range(10)])

    def test_rate_limited_faq_selection_stops_before_answer_call(self):
        prompts = []
        class RateLimited(Exception):
            code = 429
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "strap", "needs": ["change strap"],
                                   "product_names": ["Black Shark GS3"], "unresolved": False})
            raise RateLimited()
        engine = self.engine([{"name": "Black Shark GS3", "description": "วิธีใส่สาย youtu.be/Oen126kBRzI", "source": {}}],
                             generate, [{"model_name": "Black Shark GS3 Smart Watch", "question": "เปลี่ยนสายได้ไหม",
                                         "answer": "เปลี่ยนสายได้", "source": {}}])

        result = engine.answer("เปลี่ยนสาย GS3 อย่างไร")

        self.assertEqual(result["status"], "temporarily_unavailable")
        self.assertEqual(result["reason"], "llm_rate_limited")
        self.assertEqual(len(prompts), 2)
        self.assertFalse(result["handoff_sent"])

    def engine(self, products, generate, faqs=()):
        store = FakeStore(products, faqs)
        return ProductChatEngine(store=store, answerer=GeminiAnswerer(store, generate))

    def test_comparison_followup_uses_previous_product_scope_when_intent_omits_names(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "comparison", "topic": "battery", "needs": ["battery life"],
                                   "product_names": [], "unresolved": False})
            if "COMPARISON TABLE REFORMAT" in prompt:
                return json.dumps({"answer": "| คุณสมบัติ | Black Shark GS3 | Black Shark GS3 Ultra |\n"
                                           "|---|---|---|\n| แบตเตอรี่ | 21 วัน | 18 วัน |"}, ensure_ascii=False)
            return "GS3 อยู่ได้ 21 วัน ส่วน GS3 Ultra อยู่ได้ 18 วันครับ"
        products = [
            {"name": "Black Shark GS3", "description": "แบตเตอรี่ 21 วัน", "source": {}},
            {"name": "Black Shark GS3 Ultra", "description": "แบตเตอรี่ 18 วัน", "source": {}},
        ]
        history = [{"role": "user", "content": "เทียบ GS3 กับ GS3 Ultra", "product_scope": {
            "question": "เทียบ GS3 กับ GS3 Ultra", "product_names": ["Black Shark GS3", "Black Shark GS3 Ultra"]}},
            {"role": "assistant", "content": "เทียบให้แล้วครับ"}]

        result = self.engine(products, generate).answer("ตัวไหนแบตอึดกว่า", history=history)

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["intent_analysis"]["product_names"],
                         ["Black Shark GS3", "Black Shark GS3 Ultra"])
        self.assertIn("แบตเตอรี่ 21 วัน", prompts[-1])
        self.assertIn("แบตเตอรี่ 18 วัน", prompts[-1])

    def test_new_explicit_edition_does_not_reuse_previous_model_as_fact_source(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "GPS battery", "needs": ["GPS battery"],
                                   "product_names": [], "product_mentions": ["Ultra"], "unresolved": False})
            return "รุ่นนี้ยังไม่มีข้อมูล GPS ครับ"
        products = [
            {"name": "Black Shark RUN", "description": "GPS 10 ชั่วโมง", "source": {}},
            {"name": "Black Shark GS3 Ultra", "description": "GPS 25 ชั่วโมง", "source": {}},
        ]

        result = self.engine(products, generate).answer(
            "ถ้าเอา Ultra เปิด GPS แบตได้กี่ชม", product_name="Black Shark RUN")

        self.assertNotIn("Black Shark RUN", result["intent_analysis"]["product_names"])
        self.assertFalse(any("GPS 10 ชั่วโมง" in prompt for prompt in prompts[1:]))

    def test_explicit_same_model_keeps_current_kb_context_if_intent_omits_name(self):
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "battery", "needs": ["battery life"],
                                   "product_names": [], "product_mentions": ["GS3"], "unresolved": False})
            return "GS3 ใช้ได้ 21 วันครับ"
        engine = self.engine([{"name": "Black Shark GS3", "description": "แบตเตอรี่ 21 วัน", "source": {}}], generate)

        result = engine.answer("GS3 แบตได้กี่วัน", product_name="Black Shark GS3")

        self.assertEqual(result["intent_analysis"]["product_names"], ["Black Shark GS3"])
        self.assertEqual(result["status"], "answered")

    def test_singular_followup_does_not_assume_one_of_two_prior_models(self):
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "compatibility", "topic": "swimming", "needs": ["swimming"],
                                   "product_names": [], "unresolved": False})
            return "ยังระบุรุ่นไม่ได้ครับ"
        products = [{"name": "Black Shark GS3", "description": "5ATM", "source": {}},
                    {"name": "Black Shark GS3 Ultra", "description": "5ATM", "source": {}}]
        history = [{"role": "user", "content": "เทียบสองรุ่น", "product_scope": {
            "product_names": ["Black Shark GS3", "Black Shark GS3 Ultra"]}},
            {"role": "assistant", "content": "เทียบแล้วครับ"}]

        result = self.engine(products, generate).answer("ใส่ว่ายน้ำได้ไหม", history=history)

        self.assertEqual(result["intent_analysis"]["product_names"], [])

    def test_usage_answer_can_use_product_guide_alongside_faq(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "change watch strap",
                    "needs": ["how to change strap"], "product_names": ["Black Shark GS3"], "unresolved": False})
            if "Select every FAQ" in prompt:
                return '{"index":0}'
            return "GS3 เปลี่ยนสายได้ครับ ดูวิธีใส่สายที่ https://youtu.be/Oen126kBRzI"
        engine = self.engine([{"name": "Black Shark GS3",
            "description": "วิธีการใส่สายนาฬิกา: https://youtu.be/Oen126kBRzI",
            "source": {"file": "product.xlsx"}}], generate,
            [{"model_name": "Black Shark GS3 Smart Watch", "question": "เปลี่ยนสายได้ไหม",
              "answer": "สามารถเปลี่ยนสายได้", "source": {"file": "faq.xlsx"}}])

        result = engine.answer("อยากทราบวิธีเปลี่ยนสาย gs3")

        self.assertEqual(result["status"], "answered")
        self.assertIn("youtu.be/Oen126kBRzI", result["answer"])
        self.assertIn("วิธีการใส่สายนาฬิกา", prompts[-1])
        self.assertIn("https://youtu.be/Oen126kBRzI", prompts[-1])
        self.assertIn("สามารถเปลี่ยนสายได้", prompts[-1])
        self.assertEqual(len(result["sources"]), 2)

    def test_usage_answer_uses_product_guide_when_faq_has_no_match(self):
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "change watch strap",
                    "needs": ["how to change strap"], "product_names": ["Black Shark GS3"], "unresolved": False})
            if "Select every FAQ" in prompt:
                return '{"index":null}'
            return "ดูวิธีใส่สาย GS3 ได้ที่ https://youtu.be/Oen126kBRzI"
        engine = self.engine([{"name": "Black Shark GS3",
            "description": "วิธีการใส่สายนาฬิกา: https://youtu.be/Oen126kBRzI",
            "source": {"file": "product.xlsx"}}], generate,
            [{"model_name": "Black Shark GS3 Smart Watch", "question": "เปลี่ยนสายได้ไหม",
              "answer": "สามารถเปลี่ยนสายได้", "source": {"file": "faq.xlsx"}}])

        result = engine.answer("อยากทราบวิธีเปลี่ยนสาย gs3")

        self.assertEqual(result["status"], "answered")
        self.assertIn("youtu.be/Oen126kBRzI", result["answer"])

    def test_mongo_color_evidence_is_not_available_to_product_answer(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "available colors",
                                   "needs": ["available colors"],
                                   "product_names": ["Black Shark GS3 Ultra"], "unresolved": False})
            return "เอกสารของร้านยังไม่ได้ระบุสีของ Black Shark GS3 Ultra ครับ"
        product = {"name": "Black Shark GS3 Ultra", "description": "นาฬิกา GPS", "source": {"file": "kb.xlsx"}}
        faq = {"model_name": "Black Shark GS3 Ultra Smart Watch", "question": "มี GPS ไหม",
               "answer": "มี GPS", "source": {"file": "faq.xlsx", "cell": "C3"}}
        listing = {"item_id": "123", "name": "Black Shark GS3 Ultra", "description": "",
                   "availability": "available", "tier_variation": [],
                   "models": [{"model_name": "Black", "available": 3},
                              {"model_name": "Glacier Silver", "available": 4}]}
        result = self.engine([product], generate, [faq]).answer(
            "Black Shark GS3 Ultra มีสีอะไรบ้าง", commerce_lookup=lambda *_: {"products": [listing]})
        self.assertNotIn("Glacier Silver", prompts[-1])
        self.assertNotIn("Glacier Silver", result["answer"])
        self.assertEqual(result["sources"], [product["source"]])

    def test_faq_selection_excludes_other_catalog_models_with_shared_name_prefix(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "charging",
                                   "needs": ["charging steps"],
                                   "product_names": ["Black Shark GS3"], "unresolved": False})
            if "Select every FAQ" in prompt:
                return '{"indices":[0]}'
            return "ลองตรวจขั้วชาร์จของ GS3 ครับ"
        products = [
            {"name": "Black Shark GS3", "description": "GS3 facts", "source": {}},
            {"name": "Black Shark GS3 Sport", "description": "Sport facts", "source": {}},
            {"name": "Black Shark GS3 Ultra", "description": "Ultra facts", "source": {}},
        ]
        faqs = [
            {"model_name": "Black Shark GS3 Sport Smart Watch", "question": "ชาร์จไม่เข้า",
             "answer": "Sport-only steps", "source": {"cell": "C14"}},
            {"model_name": "Black Shark GS3 Smart Watch", "question": "ชาร์จไม่เข้า",
             "answer": "GS3-only steps", "source": {"cell": "C22"}},
            {"model_name": "Black Shark GS3 Ultra Smart Watch", "question": "ชาร์จไม่เข้า",
             "answer": "Ultra-only steps", "source": {"cell": "C38"}},
        ]
        result = self.engine(products, generate, faqs).answer("GS3 ชาร์จไม่เข้า")
        selection_prompt = next(prompt for prompt in prompts if "Select every FAQ" in prompt)
        self.assertIn("GS3-only steps", selection_prompt)
        self.assertNotIn("Sport-only steps", selection_prompt)
        self.assertNotIn("Ultra-only steps", selection_prompt)
        self.assertEqual(result["matched_question"], "ชาร์จไม่เข้า")

    def test_intent_extracts_needs_and_product_from_this_chat(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            return json.dumps({"intent": "compatibility", "topic": "swimming", "needs": ["can swim"],
                               "product_names": ["Black Shark GS3 Ultra"], "unresolved": False})
        store = FakeStore([{"name": "Black Shark GS3 Ultra", "description": "5ATM", "source": {}}])
        plan, reason = GeminiAnswerer(store, generate).extract_intent(
            "ใส่ลงสระได้ปะ", [{"role": "assistant", "content": "รุ่นนี้ครับ", "product_name": "Black Shark GS3 Ultra"}],
            ["Black Shark GS3 Ultra"])
        self.assertEqual(reason, "intent_resolved")
        self.assertEqual(plan["needs"], ["can swim"])
        self.assertEqual(plan["product_names"], ["Black Shark GS3 Ultra"])
        self.assertIn("Black Shark GS3 Ultra", prompts[0])

    def test_intent_keeps_only_product_mentions_present_in_customer_text(self):
        def generate(key, prompt):
            return json.dumps({"intent": "stock_availability", "topic": "S3 Special Edition stock",
                "needs": ["silver stock"], "product_names": [],
                "product_mentions": ["S3 Special Edition", "Black Shark GS3 Ultra"],
                "unresolved": False})
        store = FakeStore([])
        plan, _ = GeminiAnswerer(store, generate).extract_intent(
            "Black Shark S3 Special Edition สีเงินมีของไหม", [], [])

        self.assertEqual(plan["product_mentions"], ["S3 Special Edition"])

    def test_explicit_other_store_request_is_answered_without_handoff_or_product_search(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            return json.dumps({
                "intent": "product_search", "topic": "Youpin inventory", "needs": ["list products"],
                "product_names": [], "product_mentions": [], "shop_scope": "other_store",
                "requested_store_name": "Youpin Online Store", "unresolved": False,
            }, ensure_ascii=False)

        engine = self.engine([{"name": "Black Shark GS3", "description": "นาฬิกา", "source": {}}], generate)
        engine.store.scope = {"platform": "shopee", "shop_id": "current-shop-id",
                             "shop_name": "Black Shark Thailand"}

        result = engine.answer("ขอดูสินค้าของร้าน Youpin Online Store หน่อยครับ",
                               store_label="Black Shark Thailand")

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["reason"], "other_store_requested")
        self.assertFalse(result["handoff_sent"])
        self.assertFalse(result["handoff_mock"])
        self.assertEqual(result["sources"], [])
        self.assertIsNone(result.get("product_name"))
        self.assertIn("Black Shark Thailand", result["answer"])
        self.assertIn("สอบถาม", result["answer"])
        self.assertNotIn("ยืนยัน", result["answer"])
        self.assertNotIn("Black Shark GS3", result["answer"])
        self.assertEqual(len(prompts), 1, "other-store intent should stop before product search or answer generation")
        self.assertIn('"shop_id": "current-shop-id"', prompts[0])
        self.assertIn('"shop_name": "Black Shark Thailand"', prompts[0])

    def test_intent_distinguishes_another_brand_from_another_store(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            return json.dumps({
                "intent": "product_search", "topic": "watch brand availability", "needs": ["Kieslect watch"],
                "product_names": [], "product_mentions": [], "shop_scope": "current_store",
                "requested_store_name": "", "category": "smart watch", "unresolved": False,
            }, ensure_ascii=False)

        store = FakeStore([])
        plan, reason = GeminiAnswerer(store, generate).extract_intent(
            "ร้านนี้มีนาฬิกา Kieslect ขายไหม", [], [], product_categories=["smart watch"],
            active_shop={"platform": "shopee", "shop_id": "active-shop-id", "shop_name": "Current Shop"})

        self.assertEqual(reason, "intent_resolved")
        self.assertEqual(plan["shop_scope"], "current_store")
        self.assertIsNone(plan["requested_store_name"])
        self.assertIn("brand or product name alone does not mean another store", prompts[0].casefold())
        self.assertIn('"shop_id": "active-shop-id"', prompts[0])
        self.assertIn("defines which shop the customer is currently speaking to", prompts[0].casefold())

    def test_intent_routes_alternative_brand_request_to_current_catalog(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            return json.dumps({
                "intent": "out_of_scope", "topic": "recommend a different brand",
                "needs": ["find a brand alternative"], "product_names": [], "product_mentions": [],
                "brand_alternative_request": True, "excluded_brands": ["Black Shark"],
                "shop_scope": "other_store", "requested_store_name": None,
            }, ensure_ascii=False)

        plan, reason = GeminiAnswerer(FakeStore([]), generate).extract_intent(
            "ช่วยแนะนำสินค้าแบรนด์อื่นแทน Black Shark หน่อย", [], [],
            product_brands=["Black Shark"],
            active_shop={"platform": "shopee", "shop_id": "active-shop-id", "shop_name": "Current Shop"})

        self.assertEqual(reason, "intent_resolved")
        self.assertTrue(plan["brand_alternative_request"])
        self.assertEqual(plan["excluded_brands"], ["Black Shark"])
        self.assertEqual(plan["intent"], "product_search")
        self.assertEqual(plan["shop_scope"], "current_store")
        self.assertIn("a request for a different brand remains a request against the current shop catalog", prompts[0].casefold())

    def test_intent_does_not_turn_a_product_alternative_request_into_full_inventory(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            return json.dumps({
                "intent": "product_search", "topic": "alternative model from this shop",
                "needs": ["recommend an available alternative"], "product_names": [],
                "product_mentions": [], "category": None, "list_all": False,
                "product_recommendation_request": True, "shop_scope": "current_store",
            }, ensure_ascii=False)

        plan, reason = GeminiAnswerer(FakeStore([]), generate).extract_intent(
            "ถ้าไม่มีรุ่นที่ถาม ขอรุ่นที่ร้านนี้มีจริงแทน", [], [])

        self.assertEqual(reason, "intent_resolved")
        self.assertFalse(plan["list_all"])
        self.assertTrue(plan["product_recommendation_request"])
        self.assertIn("a request for an alternative or replacement product is a recommendation request", prompts[0].casefold())

    def test_intent_extracts_shop_listing_confirmation_as_distinct_from_authenticity(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            return json.dumps({"intent": "product_info", "topic": "shop listing confirmation",
                               "needs": ["confirm the item is listed by this shop"],
                               "product_names": [], "product_mentions": [],
                               "shop_listing_confirmation": True, "shop_scope": "current_store"}, ensure_ascii=False)

        plan, reason = GeminiAnswerer(FakeStore([]), generate).extract_intent(
            "สินค้าที่คุณแนะนำเป็นของร้าน Black Shark Thailand ใช่ไหม", [], [],
            active_shop={"platform": "shopee", "shop_id": "shop-1", "shop_name": "Black Shark Thailand"})

        self.assertEqual(reason, "intent_resolved")
        self.assertTrue(plan["shop_listing_confirmation"])
        self.assertIn("not as a claim that the product is genuine", prompts[0].casefold())

    def test_answer_prompt_preserves_connection_standard_and_frequency(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            return json.dumps({"answer": "รองรับ Wi-Fi 802.11 ac/a/b/g/n ทั้ง 2.4G และ 5G ครับ",
                               "handoff_reason": "none"}, ensure_ascii=False)

        result, reason = GeminiAnswerer(FakeStore([]), generate).answer(
            "Black Shark Pad 7 LTE รองรับเครือข่ายอะไรครับ",
            "KB_PRODUCT: Black Shark Pad 7 LTE\nWi-Fi 802.11 ac/a/b/g/n (2.4G / 5G); Bluetooth 5.0",
            intent="product_info")

        self.assertEqual(reason, "llm_grounded")
        self.assertIn("when answering connection or network questions, preserve the documented standard", prompts[0].casefold())
        self.assertIn("2.4g", prompts[0].casefold())

    def test_answer_prompt_preserves_supported_subtypes_when_a_broad_fact_is_partial(self):
        prompts = []
        answer = ("Black Shark Pad 7 LTE รองรับ Wi-Fi 802.11 ac/a/b/g/n ทั้ง 2.4G และ 5G ครับ "
                  "ส่วนย่านเครือข่ายมือถือยังไม่มีระบุในข้อมูลรุ่นนี้")

        def generate(key, prompt):
            prompts.append(prompt)
            return json.dumps({"answer": answer, "handoff_reason": "none"}, ensure_ascii=False)

        evidence = ("KB_PRODUCT: Black Shark Pad 7 LTE\n"
                    "Wi-Fi 802.11 ac/a/b/g/n (2.4G / 5G); Bluetooth 5.0; USB-C 18W")
        result, reason = GeminiAnswerer(FakeStore([]), generate).answer(
            "Black Shark Pad 7 LTE รองรับเครือข่ายอะไรครับ", evidence, intent="product_info")

        self.assertEqual(reason, "llm_grounded")
        self.assertIn("Wi-Fi 802.11", result)
        self.assertIn("answer the supported subtypes and identify which subtype is unconfirmed", prompts[0].casefold())
        self.assertIn("lead with supported facts before stating which subtype is unconfirmed", prompts[0].casefold())

    def test_answer_prompt_separates_shop_listing_from_authenticity(self):
        prompts = []
        answer = ("สินค้าที่แนะนำอยู่ในรายการสินค้าของร้านนี้ครับ แต่ข้อมูลที่มีไม่ได้ยืนยันว่าเป็นของแท้ "
                  "หรือร้านทางการ")

        def generate(key, prompt):
            prompts.append(prompt)
            return json.dumps({"answer": answer, "handoff_reason": "none"}, ensure_ascii=False)

        evidence = "KB_PRODUCT: Black Shark Pad 7 LTE\nข้อมูลสินค้าจาก catalog ของร้าน Black Shark Thailand"
        result, reason = GeminiAnswerer(FakeStore([]), generate).answer(
            "สินค้าที่คุณแนะนำเป็นของร้าน Black Shark Thailand ใช่ไหม", evidence,
            intent="product_info")

        self.assertEqual(reason, "llm_grounded")
        self.assertIn("ไม่ได้ยืนยันว่าเป็นของแท้", result)
        self.assertIn("catalog membership proves only that this shop lists the product", prompts[0].casefold())

    def test_requested_store_name_must_be_literal_customer_text(self):
        def generate(key, prompt):
            return json.dumps({
                "intent": "product_search", "topic": "store inventory", "needs": ["list products"],
                "product_names": [], "product_mentions": [], "shop_scope": "other_store",
                "requested_store_name": "Invented Merchant", "unresolved": False,
            }, ensure_ascii=False)

        plan, _ = GeminiAnswerer(FakeStore([]), generate).extract_intent(
            "ขอดูสินค้าของร้านอื่นหน่อย", [], [])

        self.assertEqual(plan["shop_scope"], "other_store")
        self.assertIsNone(plan["requested_store_name"])

    def test_compatibility_answer_prompt_requires_direct_verdict_before_specs(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            if prompt.startswith("ANSWER REVIEW"):
                return json.dumps({"answer": "ได้ครับ รุ่นนี้มีโหมดว่ายน้ำและมาตรฐานกันน้ำ 5ATM ตามข้อมูลร้าน"},
                                  ensure_ascii=False)
            return "ได้ครับ รุ่นนี้มีโหมดว่ายน้ำและมาตรฐานกันน้ำ 5ATM ตามข้อมูลร้าน"

        store = FakeStore([])
        store.runtime_config = lambda: {}
        answer, reason = GeminiAnswerer(store, generate).answer(
            "ใส่ว่ายน้ำได้ไหม", "โหมดกีฬา: ว่ายน้ำ\nกันน้ำ 5ATM", "Black Shark GS3 Ultra",
            intent="compatibility", needs=["swimming suitability"])

        self.assertEqual(reason, "llm_grounded")
        self.assertTrue(answer.startswith("ได้ครับ"))
        self.assertIn("must begin with a clear verdict", prompts[0].casefold())
        self.assertIn("answer the customer's yes/no question before listing specifications", prompts[0].casefold())
        self.assertIn("must begin with a clear, source-supported verdict", prompts[1].casefold())

    def test_multi_product_spec_prompt_covers_all_major_fields_for_each_model(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            return "ตารางสรุปสเปกของทั้งสองรุ่นจากข้อมูลร้านครับ"

        answer, reason = GeminiAnswerer(FakeStore([]), generate).answer(
            "ขอสเปกของแต่ละรุ่น", "KB_PRODUCT: Model A\nหน้าจอ 60 Hz\nGPS 5 ระบบ\n"
            "KB_PRODUCT: Model B\nหน้าจอ 90 Hz\nGPS 6 ระบบ",
            product_name="Model A / Model B", intent="product_info")

        self.assertEqual(reason, "llm_grounded")
        self.assertIsNotNone(answer)
        self.assertIn("all major specifications present in SOURCE", prompts[0])
        self.assertIn("exact model", prompts[0])
        self.assertIn("60 Hz", prompts[0])
        self.assertIn("preserve separators between technology and network names", prompts[0].casefold())

    def test_review_keeps_supported_answer_when_another_compared_model_is_uncertain(self):
        expected = (
            "สำหรับ Black Shark S3 รองรับครับ เพราะมีมาตรฐานการกันน้ำระดับ 5ATM "
            "ที่ช่วยให้หมดกังวลเรื่องกิจกรรมทางน้ำ แต่สำหรับรุ่น Black Shark S3 Classic "
            "ยังยืนยันไม่ได้ครับ เนื่องจากระบุไว้เพียงมาตรฐานการกันน้ำ 3ATM "
            "ที่สามารถกันน้ำ ทนฝน และละอองน้ำได้ โดยข้อมูลในระบบยังไม่มีการระบุชัดเจนว่า "
            "รองรับการใส่ว่ายน้ำครับ"
        )
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            handoff_reason = ("insufficient_shop_evidence" if prompt.startswith("ANSWER REVIEW") else "none")
            return json.dumps({"answer": expected, "handoff_reason": handoff_reason}, ensure_ascii=False)

        store = FakeStore([])
        store.runtime_config = lambda: {}
        answer, reason = GeminiAnswerer(store, generate).answer(
            "ว่ายน้ำได้ทั้งคู่ไหมคะ",
            "สินค้า: Black Shark S3\n11. หมดกังวลเรื่องกิจกรรมทางน้ำ ด้วยมาตรฐานการกันน้ำระดับ 5ATM\n"
            "สินค้า: Black Shark S3 Classic\nมาตรฐานการกันน้ำ 3ATM สามารถกันน้ำ ทนฝน และละอองน้ำ",
            "Black Shark S3 Classic / Black Shark S3", intent="compatibility",
            needs=["swimming suitability for Black Shark S3", "swimming suitability for Black Shark S3 Classic"])

        self.assertEqual(reason, "llm_grounded")
        self.assertEqual(answer, expected)
        self.assertEqual(len(prompts), 2)
        umbrella_activity_rule = "a source statement that a product supports water activities includes swimming"
        self.assertIn(umbrella_activity_rule, prompts[0].casefold())
        self.assertIn(umbrella_activity_rule, prompts[1].casefold())

    def test_text_question_for_product_missing_from_kb_does_not_use_scoped_mongo_evidence(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "stock_availability", "topic": "S3 Special Edition silver stock",
                    "needs": ["silver variant availability"], "product_names": [],
                    "product_mentions": ["S3 Special Edition"], "unresolved": False})
            return ""
        product = {"item_id": "55355455002", "name": "Black Shark S3 Special Edition",
            "description": "Listing facts", "item_status": "NORMAL", "availability": "available",
            "tier_variation": [], "models": [{"model_name": "Silver+สแตนเลสเงิน", "available": 71,
                "stock_known": True, "model_status": "MODEL_NORMAL"}]}
        calls = []
        def commerce_lookup(intent, names, cards, mentions):
            calls.append((intent, names, cards, mentions))
            return {"products": [product]}
        engine = self.engine([], generate)

        result = engine.answer("Black Shark S3 Special Edition สีเงินมีของไหมครับ",
                               commerce_lookup=commerce_lookup)

        self.assertEqual(result["reason"], "stock_not_provided")
        self.assertNotIn("สีเงินมีสินค้าพร้อมส่ง", result["answer"])
        self.assertEqual(calls, [], "external commerce lookup must not run")
        self.assertEqual(result["sources"], [])

    def test_intent_extracts_category_and_complete_inventory_request(self):
        def generate(key, prompt):
            return json.dumps({"intent": "product_search", "topic": "watch inventory", "needs": ["all watch models"],
                               "product_names": [], "category": "smart watch", "list_all": True,
                               "unresolved": False})
        store = FakeStore([])
        plan, reason = GeminiAnswerer(store, generate).extract_intent(
            "ในร้านมีนาฬิกาอะไรบ้างครับ", [], [], product_categories=["smart watch", "Pad"])
        self.assertEqual(reason, "intent_resolved")
        self.assertEqual(plan["category"], "smart watch")
        self.assertTrue(plan["list_all"])

    def test_unavailable_brand_search_hands_off_without_using_whole_shop_inventory(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "IMILAB recommendations",
                                   "needs": ["recommend IMILAB models"], "product_names": [],
                                   "product_mentions": ["IMILAB"], "category": None,
                                   "list_all": True, "unresolved": False})
            if "STORE INVENTORY BY CATEGORY" in prompt:
                answer = ("ร้านนี้มีสินค้า IMILAB รวม 45 รายการ แบ่งเป็นสมาร์ทวอทช์ 15 รุ่น "
                          "แท็บเล็ต 5 รุ่น และหูฟังไร้สาย 7 รุ่นครับ")
            else:
                answer = "พบสินค้า IMILAB ครับ"
            return json.dumps({"answer": answer, "handoff_reason": "none"}, ensure_ascii=False)

        products = []
        for category, label, count in (("smart watch", "Watch", 15), ("Pad", "Pad", 5),
                                       ("หูฟังไร้สาย (TWS)", "Earbuds", 7),
                                       ("ระบบทำความเย็น : Peltier", "Cooler", 11),
                                       ("Accessories", "Accessory", 7)):
            products.extend({"name": f"Black Shark {label} {index}", "description": label,
                             "category": category, "source": {"file": "blackshark.xlsx"}}
                            for index in range(1, count + 1))
        engine = self.engine(products, generate)
        engine.store.scope = {"platform": "shopee", "shop_id": "blackshark-shop-id",
                              "shop_name": "Black Shark Thailand"}

        result = engine.answer("มี IMILAB รุ่นไหนแนะนำบ้าง")

        self.assertEqual(result["status"], "handoff_mock")
        self.assertFalse(result["handoff_sent"])
        self.assertEqual(result["reason"], "insufficient_shop_evidence")
        self.assertTrue(result["handoff_mock"])
        self.assertIn("ส่งต่อให้แอดมิน", result["answer"])
        self.assertNotIn("45 รายการ", result["answer"])
        self.assertNotIn("IMILAB", " ".join(result["intent_analysis"].get("product_names", [])))
        self.assertEqual(len(prompts), 1, "unsupported brand must not trigger broad inventory answer generation")

    def test_unavailable_brand_search_hands_off_without_leaking_another_tenant_name(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "KOSPET availability",
                                   "needs": ["check KOSPET availability"], "product_names": [],
                                   "product_mentions": ["KOSPET"], "category": None,
                                   "list_all": True, "unresolved": False})
            return json.dumps({"answer": "พบสินค้า KOSPET ครับ", "handoff_reason": "none"}, ensure_ascii=False)

        products = [{"name": "Cultech Xiaomi Pad", "description": "แท็บเล็ต", "category": "Pad",
                     "source": {"file": "cultech.xlsx"}}]
        engine = self.engine(products, generate)
        engine.store.scope = {"platform": "shopee", "shop_id": "cultech-shop-id",
                              "shop_name": "Cultech Official Store"}

        result = engine.answer("มี KOSPET รุ่นไหนแนะนำบ้าง")

        self.assertEqual(result["status"], "handoff_mock")
        self.assertEqual(result["reason"], "insufficient_shop_evidence")
        self.assertIn("ส่งต่อให้แอดมิน", result["answer"])
        self.assertNotIn("Black Shark", result["answer"])
        self.assertFalse(result["handoff_sent"])
        self.assertEqual(len(prompts), 1)

    def test_category_inventory_contains_every_category_match(self):
        prompts = []
        names = ["Black Shark GS3", "Black Shark A3", "Black Shark S3"]
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "watch inventory", "needs": ["all watches"],
                                   "product_names": [], "category": "smart watch", "list_all": True,
                                   "unresolved": False})
            return "มีนาฬิกาตามข้อมูลร้านดังนี้ครับ " + " ".join(names)
        products = [{"name": name, "description": "ประเภทสินค้า: smart watch", "category": "smart watch", "source": {}}
                    for name in names]
        products.append({**products[0], "category": None})
        products.append({"name": "Black Shark Pad 7Pro LTE", "description": "ประเภทสินค้า: Pad", "category": "Pad", "source": {}})
        result = self.engine(products, generate).answer("มีนาฬิกาอะไรบ้าง")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["intent_analysis"]["product_names"], names)
        self.assertEqual(len(result["intent_analysis"]["product_names"]), len(set(result["intent_analysis"]["product_names"])))
        self.assertTrue(all(name in result["answer"] for name in names))
        self.assertNotIn("Black Shark Pad 7Pro LTE", result["answer"])
        self.assertEqual(len(prompts), 2)

    def test_generic_thai_category_synonym_does_not_block_inventory(self):
        names = ["Black Shark GS3", "Black Shark A3"]

        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "watch inventory",
                                   "needs": ["list available watch models"], "product_names": [],
                                   "product_mentions": ["นาฬิกา"], "category": "smart watch",
                                   "list_all": True, "unresolved": False}, ensure_ascii=False)
            return "มีนาฬิกา 2 รุ่นครับ " + " และ ".join(names)

        products = [{"name": name, "description": "ประเภทสินค้า: smart watch",
                     "category": "smart watch", "source": {}} for name in names]

        result = self.engine(products, generate).answer("ในร้านมีนาฬิการุ่นอะไรบ้าง")

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["intent_analysis"]["product_names"], names)
        self.assertTrue(all(name in result["answer"] for name in names))

    def test_category_inventory_collapses_identical_kb_rows_with_same_model_alias(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "watch inventory",
                                   "needs": ["list available watch models"], "product_names": [],
                                   "category": "smart watch", "list_all": True,
                                   "unresolved": False}, ensure_ascii=False)
            return "มีนาฬิกา Black Shark PureLoop ครับ"

        description = ("ประเภทสินค้า: smart watch\n\n"
                       "ชื่อรุ่นสินค้าย่อ: PureLoop\n\n"
                       "จุดเด่นสินค้า: ติดตามสุขภาพตลอด 24 ชั่วโมง")
        listing_description = "รายละเอียดสินค้ารุ่น PureLoop สำหรับร้านค้า"
        products = [
            {"name": "Black Shark PureLoop", "description": listing_description, "category": None,
             "source": {"file": "shop.xlsx", "cell": "B3"}},
            {"name": "Black Shark PureLoop", "description": description, "category": "smart watch",
             "source": {"file": "shop.xlsx", "cell": "B16"}},
            {"name": "z Black Shark PureLoop", "description": description, "category": "smart watch",
             "source": {"file": "shop.xlsx", "cell": "B17"}},
        ]

        result = self.engine(products, generate).answer("ในร้านมีนาฬิการุ่นอะไรบ้าง")

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["intent_analysis"]["product_names"],
                         ["Black Shark PureLoop", "z Black Shark PureLoop"])
        self.assertIn("count=2", prompts[-1])
        self.assertEqual({source.get("cell") for source in result["sources"]}, {"B3", "B16", "B17"})

    def test_broad_inventory_summarizes_each_category_and_distinct_product_count(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "store inventory",
                                   "needs": ["categories and counts"], "product_names": [],
                                   "category": None, "list_all": True, "unresolved": False})
            if "STORE INVENTORY BY CATEGORY" in prompt:
                return "มีแท็บเล็ต 2 รุ่น และสมาร์ทวอทช์ 1 รุ่นครับ"
            if "Find products in this one store" in prompt:
                return json.dumps({"product_names": ["Black Shark Pad A"]})
            return "พบสินค้า Black Shark Pad A ครับ"

        products = [
            {"name": "Black Shark Pad A", "category": "Pad", "description": "แท็บเล็ต", "source": {"file": "shop.xlsx"}},
            {"name": "Black Shark Pad A", "category": "Pad", "description": "แท็บเล็ต", "source": {"file": "shop.xlsx"}},
            {"name": "Black Shark Pad B", "category": "Pad", "description": "แท็บเล็ต", "source": {"file": "shop.xlsx"}},
            {"name": "Black Shark GS3", "category": "smart watch", "description": "นาฬิกา", "source": {"file": "shop.xlsx"}},
        ]

        result = self.engine(products, generate).answer("ร้านนี้มีอะไรขายบ้าง")

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["intent_analysis"]["product_names"], [])
        self.assertTrue(any("Pad" in prompt and "count=2" in prompt for prompt in prompts))
        self.assertTrue(any("smart watch" in prompt and "count=1" in prompt for prompt in prompts))
        self.assertFalse(any("Find products in this one store" in prompt for prompt in prompts))

    def test_category_list_uses_category_from_another_duplicate_kb_row(self):
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "watch inventory",
                                   "needs": ["all watches"], "product_names": [],
                                   "category": "smart watch", "list_all": True,
                                   "unresolved": False})
            return "Black Shark GS3 และ Black Shark PureLoop ครับ"

        products = [
            {"name": "Black Shark PureLoop", "description": "คำอธิบายที่มีรายละเอียด",
             "category": "smart watch", "source": {"cell": "B16"}},
            {"name": "Black Shark PureLoop", "description": "ข้อมูลรุ่นเดียวกันอีกแถว",
             "category": None, "source": {"cell": "B59"}},
            {"name": "Black Shark GS3", "description": "นาฬิกา",
             "category": "smart watch", "source": {"cell": "B3"}},
        ]

        result = self.engine(products, generate).answer("มีนาฬิการุ่นอะไรบ้าง")

        self.assertEqual(result["status"], "answered")
        self.assertIn("Black Shark PureLoop", result["intent_analysis"]["product_names"])

    def test_conflicting_duplicate_categories_stay_unclassified_across_requests(self):
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "category inventory",
                                   "needs": ["all products in category"], "product_names": [],
                                   "category": "Pad", "list_all": True, "unresolved": False})
            return "Black Shark Pad B ครับ"

        products = [
            {"name": "Black Shark Pad A", "description": "แท็บเล็ต", "category": "Pad", "source": {}},
            {"name": "Black Shark Pad A", "description": "แท็บเล็ต", "category": "smart watch", "source": {}},
            {"name": "Black Shark Pad B", "description": "แท็บเล็ต", "category": "Pad", "source": {}},
        ]
        engine = self.engine(products, generate)

        first = engine.answer("มี Pad รุ่นอะไรบ้าง")
        second = engine.answer("มี Pad รุ่นอะไรบ้าง")

        self.assertEqual(first["intent_analysis"]["product_names"], ["Black Shark Pad B"])
        self.assertEqual(second["intent_analysis"]["product_names"], ["Black Shark Pad B"])

    def test_large_category_list_returns_ten_examples_without_generating_inventory(self):
        prompts = []
        products = [{"name": f"Watch model {index}", "description": "ประเภทสินค้า: smart watch\n" + ("รายละเอียด " * 1500),
                     "category": "smart watch", "source": {}} for index in range(14)]
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "watch inventory", "needs": ["list watches"],
                                   "product_names": [], "category": "smart watch", "list_all": True,
                                   "unresolved": False})
            return "มีนาฬิกา 14 รุ่นครับ " + ", ".join(item["name"] for item in products)
        result = self.engine(products, generate).answer("นาฬิกามีรุ่นอะไรบ้าง")
        self.assertEqual(result["reason"], "catalog_models")
        self.assertEqual(result["answer"].count("\n- "), 10)
        self.assertIn("ตัวอย่าง", result["answer"])
        self.assertNotIn("Watch model 10", result["answer"])
        self.assertEqual(len(prompts), 1)

    def test_recommendation_selection_sends_only_the_intent_selected_category(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "running watch", "needs": ["GPS"],
                    "product_names": [], "category": "smart watch", "list_all": False, "unresolved": False})
            if "Find products in this one store" in prompt:
                return json.dumps({"product_names": ["Black Shark GS3"]})
            return "GS3 มีข้อมูล GPS ตามคู่มือครับ"
        products = [
            {"name": "Black Shark GS3", "description": "มี GPS", "category": "smart watch", "source": {}},
            {"name": "Black Shark Pad 7", "description": "ไม่มี GPS", "category": "Pad", "source": {}},
        ]
        result = self.engine(products, generate).answer("มีนาฬิกา GPS แนะนำไหม")
        self.assertEqual(result["status"], "answered")
        self.assertIn('"name": "Black Shark GS3"', prompts[1])
        self.assertNotIn("Black Shark Pad 7", prompts[1])

    def test_unscoped_product_selection_keeps_prompt_size_bounded(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            return '{"product_names": ["Black Shark 0"]}'
        products = [{"name": f"Black Shark {index}", "description": "ข้อมูลสินค้า " + ("x" * 5000)}
                    for index in range(44)]
        GeminiAnswerer(FakeStore(products), generate).select_products("หารุ่นที่เหมาะ", ["เงื่อนไข"], products)
        self.assertLess(len(prompts[0]), 70000)

    def test_card_model_is_added_to_a_one_model_comparison(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "comparison", "topic": "battery", "needs": ["battery life"],
                                   "product_names": ["Black Shark GS3 Ultra"], "unresolved": False})
            return "| รายการ | Black Shark GS3 | Black Shark GS3 Ultra |\n|---|---|---|\n| แบต | 21 วัน | 18 วัน |"
        products = [
            {"name": "Black Shark GS3", "description": "แบต 21 วัน", "category": "smart watch", "source": {}},
            {"name": "Black Shark GS3 Ultra", "description": "แบต 18 วัน", "category": "smart watch", "source": {}},
        ]
        result = self.engine(products, generate).answer(
            "แล้วต่างจาก Ultra ยังไง", product_name="Black Shark GS3")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["intent_analysis"]["product_names"], ["Black Shark GS3", "Black Shark GS3 Ultra"])
        self.assertIn("แบต 21 วัน", prompts[-1])
        self.assertIn("แบต 18 วัน", prompts[-1])

    def test_comparison_prompt_keeps_each_product_fact_under_its_model(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            return "ตามข้อมูลที่แยกตามรุ่นครับ"
        products = [
            {"name": "Black Shark GS3", "description": "อุปกรณ์ภายในกล่อง: สายผ้า", "source": {}},
            {"name": "Black Shark GS3 Ultra", "description": "อุปกรณ์ภายในกล่อง: ตัวเรือน สายชาร์จ คู่มือ", "source": {}},
        ]
        def intent(key, prompt):
            prompts.append(prompt)
            return json.dumps({"intent": "comparison", "topic": "box contents", "needs": ["included straps"],
                               "product_names": ["Black Shark GS3", "Black Shark GS3 Ultra"], "unresolved": False})
        engine = self.engine(products, intent)
        engine.answer("ตัวไหนแถมสาย", product_name="Black Shark GS3")
        self.assertIn("สินค้า: Black Shark GS3\nอุปกรณ์ภายในกล่อง: สายผ้า", prompts[-1])
        self.assertIn("สินค้า: Black Shark GS3 Ultra\nอุปกรณ์ภายในกล่อง: ตัวเรือน สายชาร์จ คู่มือ", prompts[-1])

    def test_package_evidence_is_repeated_at_prompt_end_and_conflicts_are_explicit(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "box contents", "needs": ["package contents"],
                    "product_names": ["Black Shark GS3"], "unresolved": False})
            return "ตรวจสอบรายการในกล่องก่อนสั่งซื้อครับ"
        description = (
            "จุดเด่นสินค้า:\n"
            "1. มาพร้อมสายนาฬิกาถึง 2 เส้น เลือกใช้ได้อย่างอิสระ\n"
            "   สายซิลิโคน เหมาะสำหรับออกกำลังกาย\n"
            "   สายผ้า Woven Strap ระบายอากาศดี\n\n"
            "อุปกรณ์ที่ได้รับในแพ็กเกจ:\n"
            "1. Black Shark GS3\n2. สายผ้า (Woven Strap)\n3. สายชาร์จ\n4. คู่มือการใช้งาน\n\n"
            "หมายเหตุสำคัญ: ข้อมูลอื่น"
        )
        engine = self.engine([{"name": "Black Shark GS3", "description": description, "source": {}}], generate)

        result = engine.answer("GS3 ในกล่องมีสายอะไรบ้าง")

        self.assertEqual(result["status"], "answered")
        final_prompt = prompts[-1]
        self.assertIn("สายผ้า (Woven Strap)", final_prompt)
        self.assertIn("มาพร้อมสายนาฬิกาถึง 2 เส้น", final_prompt)
        self.assertNotIn("PACKAGE EVIDENCE CHECK", final_prompt)

    def test_unselected_faqs_are_not_shown_as_answer_sources(self):
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "box contents", "needs": ["package contents"],
                    "product_names": ["Black Shark GS3"], "unresolved": False})
            if "Select every FAQ" in prompt:
                return '{"indices": []}'
            return "ในกล่องมีตัวเรือน สายผ้า สายชาร์จ และคู่มือครับ"
        product_source = {"file": "product.xlsx", "cell": "B3"}
        faqs = [
            {"model_name": "Black Shark GS3", "question": "ปุ่มกดไม่ได้", "answer": "ลองทำความสะอาดปุ่ม", "source": {"file": "faq.xlsx", "cell": "C9"}},
            {"model_name": "Black Shark GS3", "question": "ชาร์จไม่เข้า", "answer": "ตรวจสอบขั้วชาร์จ", "source": {"file": "faq.xlsx", "cell": "C17"}},
        ]
        engine = self.engine([{"name": "Black Shark GS3", "description": "อุปกรณ์ที่ได้รับในแพ็กเกจ:\nสายผ้า\nสายชาร์จ\nคู่มือ", "source": product_source}], generate, faqs)

        result = engine.answer("GS3 ในกล่องมีอะไรบ้าง")

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["sources"], [product_source])

    def test_card_listing_identity_anchors_answer_without_using_listing_facts(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "compatibility", "topic": "swimming", "needs": ["can swim"],
                    "product_names": [], "unresolved": False})
            return "รุ่นนี้มีข้อมูลการกันน้ำจากรายการสินค้าและข้อมูลรุ่นครับ"
        products = [{"name": "Black Shark GS3 Ultra", "description": "กันน้ำ 5ATM", "source": {"file": "kb.xlsx"}}]
        result = self.engine(products, generate).answer(
            "ใส่ว่ายน้ำได้ไหม", product_name="Black Shark GS3 Ultra",
            card_context=[{"item_id": "123456789", "name": "Black Shark GS3 Ultra", "description": "รองรับโหมดว่ายน้ำ"}])
        self.assertEqual(result["status"], "answered")
        self.assertIn("กันน้ำ 5ATM", prompts[-1])
        self.assertNotIn("รองรับโหมดว่ายน้ำ", prompts[-1])
        self.assertIn("CARD_PRODUCT_IDENTITY", prompts[-1])

    def test_unmapped_card_does_not_get_answered_as_a_similarly_named_kb_product(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "display", "needs": ["display size"],
                    "product_names": ["Black Shark S3"], "unresolved": False})
            return "การ์ดนี้ระบุชื่อ Black Shark S3 Special Edition แต่ไม่มีขนาดจอในข้อมูลรายการครับ"
        products = [{"name": "Black Shark S3", "description": "หน้าจอ AMOLED 1.43 นิ้ว", "source": {}}]
        result = self.engine(products, generate).answer(
            "จอกี่นิ้ว", card_context=[{"item_id": "123456789", "name": "Black Shark S3 Special Edition",
                                        "description": "edition ในรายการขาย"}])
        self.assertEqual(result["status"], "handoff_mock")
        self.assertEqual(result["reason"], "card_not_in_shop_kb")
        self.assertIsNone(result.get("product_name"))
        self.assertNotIn("หน้าจอ AMOLED 1.43 นิ้ว", prompts[-1])
        self.assertNotIn("edition ในรายการขาย", "\n".join(prompts))

    def test_unmapped_listing_cannot_supply_product_facts_or_a_product_card(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "product card", "needs": ["what is this"],
                                   "product_names": [], "unresolved": False})
            return "การ์ดนี้เป็นรายการแท็บเล็ต Pad 7 ครับ"

        listing = {"item_id": "43524489240", "name": "Black Shark Pad 7 / Pad 7 Pro",
                   "description": "รายการขายแท็บเล็ต", "availability": "available",
                   "image_url": "https://example.com/pad7.jpg", "models": []}
        engine = self.engine([{"name": "Black Shark GS3", "description": "นาฬิกา", "source": {}}], generate)

        result = engine.answer("ช่วยดูการ์ดนี้", card_context=[listing],
                               commerce_lookup=lambda intent, names, cards, mentions: {"products": [listing]})

        self.assertEqual(result["status"], "handoff_mock")
        self.assertEqual(result["reason"], "card_not_in_shop_kb")
        self.assertEqual(result.get("product_cards", []), [])
        self.assertNotIn("รายการขายแท็บเล็ต", "\n".join(prompts))

    def test_card_troubleshooting_uses_the_matching_kb_faq(self):
        prompts = []
        faq = {"model_name": "Black Shark GS3 Ultra Smart Watch Global Version",
               "question": "ปุ่มกดค้างทำอย่างไร", "answer": "กดปุ่ม HOME ค้าง 10 วินาทีเพื่อรีสตาร์ต",
               "source": {"file": "faq.xlsx", "cell": "C36"}}
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "stuck button", "needs": ["reset steps"],
                    "product_names": [], "unresolved": False})
            if "Select every FAQ" in prompt:
                return '{"index": 0}'
            return "ลองกดปุ่ม HOME ค้างไว้ 10 วินาทีเพื่อรีสตาร์ตครับ"
        products = [{"name": "Black Shark GS3 Ultra", "description": "หน้าจอ 60Hz", "source": {"file": "product.xlsx"}}]
        result = self.engine(products, generate, [faq]).answer(
            "ปุ่มค้างทำยังไง", product_name="Black Shark GS3 Ultra",
            card_context=[{"item_id": "111111111", "name": "Black Shark GS3 Ultra Smart Watch",
                           "product_name": "Black Shark GS3 Ultra", "description": "รายการการ์ดสินค้า"}])
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["matched_question"], faq["question"])
        self.assertIn(faq["answer"], prompts[-1])

    def test_answers_general_multi_model_question_from_models_mentioned_in_history(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "global version", "needs": ["version"],
                    "product_names": ["Black Shark T23", "Black Shark GS3 Ultra"], "unresolved": False})
            return "ข้อมูลเอกสารระบุชื่อรุ่นแยกตามรายการครับ"
        products = [
            {"name": "Black Shark T23", "description": "T23 product facts", "source": {}},
            {"name": "Black Shark GS3 Ultra", "description": "GS3 Ultra product facts", "source": {}},
        ]
        faqs = [
            {"model_name": "Black Shark T23 In Ear Global Version", "question": "Bluetooth", "answer": "reset", "source": {}},
            {"model_name": "Black Shark GS3 Ultra Smart Watch Global Version", "question": "GPS", "answer": "reset", "source": {}},
        ]
        result = self.engine(products, generate, faqs).answer(
            "ที่คุยมาก่อนเป็น Global Version ทั้งคู่ไหม", history=[
                {"role": "assistant", "content": "Black Shark T23", "product_name": "Black Shark T23"},
                {"role": "assistant", "content": "Black Shark GS3 Ultra", "product_name": "Black Shark GS3 Ultra"},
            ])
        self.assertEqual(result["intent_analysis"]["product_names"], ["Black Shark T23", "Black Shark GS3 Ultra"])
        self.assertIn("FAQ_MODEL_LABELS", prompts[-1])
        self.assertIn("Global Version", prompts[-1])
        self.assertIn("do not infer stock/version", prompts[-1])

    def test_compatibility_answer_ignores_symptom_faq_that_conflicts_with_product_spec(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "compatibility", "topic": "LINE calling", "needs": ["LINE calls on iOS"],
                                   "product_names": ["Black Shark RUN"], "unresolved": False})
            if "Select every FAQ" in prompt:
                self.assertIn("A troubleshooting symptom", prompt)
                return '{"indices":[]}'
            if "ANSWER REVIEW" in prompt:
                return '{"answer":"Black Shark RUN รับสาย LINE บน iOS ได้ครับ ส่วน Android ยังอยู่ระหว่างการพัฒนา"}'
            return "Black Shark RUN รับสาย LINE ผ่านนาฬิกาบน iOS ได้ครับ ส่วน Android ยังอยู่ระหว่างการพัฒนา"
        product_facts = (
            "ฟีเจอร์ ENC Bluetooth Calling รองรับการรับสาย LINE ผ่านนาฬิกาได้โดยตรงสำหรับ iOS "
            "ส่วน Android ยังอยู่ระหว่างการพัฒนา"
        )
        faqs = [
            {"model_name": "Black Shark RUN Smart Watch Global Version Black", "question": "ปัญหาโทร LINE ไม่ได้",
             "answer": "รับสายไลน์ไม่ได้ มีแค่แจ้งเตือน; ไม่รองรับการโทร-รับสายผ่านแอปโซเชียลมีเดีย",
             "source": {"cell": "C17"}},
        ]
        engine = self.engine([{"name": "Black Shark RUN", "description": product_facts, "source": {}}],
                             generate, faqs)
        engine.store.runtime_config = lambda: {}

        result = engine.answer("รับสาย LINE บน iPhone ได้ไหม")

        self.assertEqual(result["status"], "answered")
        self.assertIn("รับสาย LINE บน iOS ได้", result["answer"])
        self.assertIn(product_facts, prompts[-1])
        self.assertFalse(any("FAQ_EVIDENCE" in prompt for prompt in prompts))
        self.assertTrue(any("Select every FAQ" in prompt for prompt in prompts))
        self.assertEqual(result["sources"], [{}])

    def test_compatibility_uses_direct_product_faq_with_category_suffix(self):
        prompts = []
        answer = "ใช้กับ iPhone Duo ได้ รองรับชาร์จเร็วสูงสุด 60W ครับ"

        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "compatibility", "topic": "iPhone Duo charger compatibility",
                                   "needs": ["whether the charger works with iPhone Duo"],
                                   "product_names": ["CUKTECH AD1404T"], "faq_question": False,
                                   "unresolved": False})
            if "Select every FAQ" in prompt:
                self.assertNotIn("AD1404U", prompt.split("\nFAQS:", 1)[1])
                return '{"indices":[0]}'
            if "ANSWER REVIEW" in prompt:
                return json.dumps({"answer": answer}, ensure_ascii=False)
            return json.dumps({"answer": answer}, ensure_ascii=False)

        product = {"name": "CUKTECH AD1404T", "category": "หัวชาร์จ",
                   "description": "USB-C จ่ายไฟสูงสุด 140W", "source": {"file": "cuktech.xlsx"}}
        faq = {"model_name": "CUKTECH AD1404T (หัวชาร์จ)",
               "question": "ใช้กับ iPhone Duo ได้ไหม? (ไอโฟน ดูโอ้)",
               "answer": "ใช้ได้ รองรับชาร์จเร็วสูงสุด 60W",
               "source": {"file": "cuktech.xlsx", "cell": "C42"}}
        products = [product, {**product, "name": "CUKTECH AD1404T (หัวชาร์จ)"},
                    {**product, "name": "CUKTECH AD1404U (หัวชาร์จ)"}]
        other_faq = {**faq, "model_name": "CUKTECH AD1404U (หัวชาร์จ)", "answer": "ไม่รองรับ"}
        engine = self.engine(products, generate, [faq, other_faq])
        engine.store.runtime_config = lambda: {}

        result = engine.answer("ใช้กับ iPhone Duo ได้ไหมครับ", product_name="CUKTECH AD1404T")

        self.assertEqual(result["status"], "answered")
        self.assertIn("60W", result["answer"])
        self.assertEqual(result["matched_question"], faq["question"])
        self.assertIn(faq["source"], result["sources"])
        self.assertTrue(any("Select every FAQ" in prompt for prompt in prompts))
        self.assertTrue(any("FAQ_EVIDENCE" in prompt for prompt in prompts))

    def test_compatibility_repairs_unverified_device_numbers_without_adding_wattage(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            answer = "ยังยืนยันความเร็วเต็มของ Mi 17 Ultra ไม่ได้ครับ"
            if prompt.startswith("Repair the answer"):
                answer = "ยังยืนยันความเร็วเต็มของมือถือรุ่นนี้ไม่ได้ครับ หัวชาร์จจ่ายได้สูงสุด 140W"
            return json.dumps({"answer": answer}, ensure_ascii=False)

        store = FakeStore([])
        store.runtime_config = lambda: {}
        answer, reason = GeminiAnswerer(store, generate).answer(
            "Mi 17 Ultra ชาร์จเต็มความเร็วไหม", "หัวชาร์จจ่ายได้สูงสุด 140W", intent="compatibility")

        self.assertEqual(reason, "llm_grounded")
        self.assertIn("ยังยืนยัน", answer)
        self.assertIn("140W", answer)
        self.assertNotIn("17", answer)
        self.assertEqual(len(prompts), 3)

    def test_store_support_answers_from_relevant_product_faq_before_escalating(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "store_support", "topic": "warranty", "needs": ["warranty period"],
                                   "product_names": ["Black Shark GS3"], "unresolved": False})
            if "Select every FAQ" in prompt:
                return '{"indices":[0]}'
            if "ANSWER REVIEW" in prompt:
                return '{"answer":"Black Shark GS3 รับประกัน 1 ปีครับ"}'
            return "Black Shark GS3 รับประกัน 1 ปีครับ"
        faq = {"model_name": "Black Shark GS3 Smart Watch", "question": "รับประกันกี่ปี",
               "answer": "รับประกัน 1 ปี", "source": {"cell": "F4"}}
        engine = self.engine([{"name": "Black Shark GS3", "description": "สมาร์ทวอทช์", "source": {"cell": "B3"}}],
                             generate, [faq])
        engine.store.runtime_config = lambda: {}

        result = engine.answer("GS3 รับประกันกี่ปี")

        self.assertEqual(result["status"], "answered")
        self.assertIn("รับประกัน 1 ปี", result["answer"])
        self.assertEqual(result["sources"], [{"cell": "B3"}, {"cell": "F4"}])
        self.assertTrue(any("FAQ_EVIDENCE" in prompt for prompt in prompts))

    def test_tax_invoice_without_relevant_faq_handoffs_with_explanation(self):
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "store_support", "topic": "tax invoice",
                                   "needs": ["tax invoice"], "product_names": [], "unresolved": False})
            return '{"indices": []}'

        engine = self.engine([], generate)
        result = engine.answer("ขอใบกำกับภาษีได้ไหม")

        self.assertEqual(result["status"], "handoff_mock")
        self.assertEqual(result["reason"], "sensitive_topic")
        self.assertEqual(result["handoff_reason"], "sensitive_topic")
        self.assertIn("ข้อมูล", result["handoff_explanation"])

    def test_missing_requested_fact_in_kb_returns_handoff_reason(self):
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "display refresh rate",
                    "needs": ["refresh rate"], "product_names": ["Model A"], "unresolved": False})
            if "HANDOFF_REASON" in prompt:
                return json.dumps({"answer": "ยังไม่พบข้อมูลรีเฟรชเรตในเอกสารร้านครับ",
                                   "handoff_reason": "insufficient_shop_evidence"}, ensure_ascii=False)
            return json.dumps({"answer": "ยังไม่พบข้อมูลรีเฟรชเรตในเอกสารร้านครับ",
                               "handoff_reason": "insufficient_shop_evidence"}, ensure_ascii=False)

        result = self.engine([{"name": "Model A", "description": "หน้าจอ AMOLED", "source": {}}], generate).answer(
            "จอ Model A รีเฟรชเรตกี่ Hz")

        # The missing fact goes to staff while the drafted reply tells the customer what is missing.
        self.assertTrue(result["handoff_required"])
        self.assertEqual(result["handoff_reason"], "insufficient_shop_evidence")
        self.assertEqual(result["answer"], "ยังไม่พบข้อมูลรีเฟรชเรตในเอกสารร้านครับ")

    def test_answer_review_cannot_turn_a_supported_answer_into_handoff(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "Bluetooth version", "needs": ["Bluetooth version"],
                                   "product_names": ["Black Shark T18"], "unresolved": False})
            if "ANSWER REVIEW" in prompt:
                return json.dumps({"answer": "รองรับครับ Black Shark T18 ใช้บลูทูธเวอร์ชัน 5.3 ครับ",
                                   "handoff_reason": "insufficient_shop_evidence"}, ensure_ascii=False)
            return json.dumps({"answer": "รองรับครับ Black Shark T18 ใช้บลูทูธเวอร์ชัน 5.3 ครับ",
                               "handoff_reason": "none"}, ensure_ascii=False)

        store = FakeStore([{"name": "Black Shark T18", "description": "Bluetooth 5.3", "source": {}}])
        store.runtime_config = lambda: {}
        result = ProductChatEngine(store=store, answerer=GeminiAnswerer(store, generate)).answer(
            "Black Shark T18 Bluetooth เวอร์ชันอะไรครับ")

        self.assertEqual(result["status"], "answered")
        self.assertIn("5.3", result["answer"])
        self.assertNotIn("handoff_reason", prompts[-1])

    def test_legal_or_platform_dispute_intent_handoffs_before_faq_or_answer(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "store_support", "topic": "formal platform dispute",
                    "needs": ["staff review"], "product_names": [], "unresolved": False,
                    "admin_handoff_reason": "legal_or_platform_dispute"})
            raise AssertionError("risky disputes must hand off before FAQ selection or answer generation")

        result = self.engine([], generate).answer("ต้องการยื่นเรื่องข้อพิพาทกับแพลตฟอร์ม")

        self.assertEqual(result["status"], "handoff_mock")
        self.assertEqual(result["reason"], "legal_or_platform_dispute")
        self.assertEqual(result["handoff_reason"], "legal_or_platform_dispute")
        self.assertIn("ข้อพิพาท", result["handoff_explanation"])
        self.assertEqual(len(prompts), 1)

    def test_followup_still_missing_requested_product_identity_handoffs(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "device problem",
                    "needs": ["identify affected model"], "product_names": [], "unresolved": False,
                    "admin_handoff_reason": "clarification_unresolved"})
            raise AssertionError("repeat unresolved clarification must hand off before answer generation")

        history = [
            {"role": "user", "content": "นาฬิกาที่ซื้อไปชาร์จไม่เข้า"},
            {"role": "assistant", "content": "ช่วยบอกรุ่นนาฬิกาหรือเลขคำสั่งซื้ออีกนิดครับ"},
        ]
        result = self.engine([], generate).answer("ตัวที่ซื้อไปนั่นแหละครับ", history=history)

        self.assertEqual(result["status"], "handoff_mock")
        self.assertEqual(result["reason"], "clarification_unresolved")
        self.assertEqual(result["handoff_reason"], "clarification_unresolved")
        self.assertIn("ถามข้อมูล", result["handoff_explanation"])
        self.assertEqual(len(prompts), 1)

    def test_store_support_handoff_keeps_canonical_intent_and_records_case(self):
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "store_support", "topic": "refund", "needs": ["refund request"],
                                   "product_names": ["Black Shark GS3"], "unresolved": False})
            if "Select every FAQ" in prompt:
                return '{"indices":[]}'
            return '{"answer":"ข้อมูลการคืนเงินส่วนนี้ต้องให้เจ้าหน้าที่ตรวจสอบครับ","handoff_reason":"insufficient_shop_evidence"}'
        store = FakeStore([{"name": "Black Shark GS3", "description": "สมาร์ทวอทช์", "source": {}}], [])
        store.escalate = lambda **kwargs: {"id": 23}
        engine = ProductChatEngine(store=store, answerer=GeminiAnswerer(store, generate))

        result = engine.answer("GS3 ขอคืนเงินได้ไหม", session_id="session-1")

        self.assertEqual(result["status"], "escalated")
        self.assertEqual(result["intent"], "escalation")
        self.assertEqual(result["case_id"], 23)
        self.assertTrue(result["handoff_sent"])

    def test_answer_review_corrects_thai_and_removes_unsupported_claim(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "ANSWER REVIEW" in prompt:
                return '{"answer":"Black Shark GS3 มีโหมดว่ายน้ำครับ แต่เอกสารไม่ได้ระบุว่าเหมาะกับการดำน้ำลึก"}'
            return "Black Shark GS3 มีโหมดว่ายน้ำและเหมาะกับการดำน้ำลึกครับ"
        store = FakeStore([])
        store.runtime_config = lambda: {}
        answerer = GeminiAnswerer(store, generate)

        answer, reason = answerer.answer("GS3 ดำน้ำได้ไหม", "Black Shark GS3\nโหมดกีฬา: ว่ายน้ำ", product_name="Black Shark GS3")

        self.assertEqual(reason, "llm_grounded")
        self.assertIn("ไม่ได้ระบุ", answer)
        self.assertIn("unsupported", prompts[-1])

    def test_simple_comparison_accepts_grounded_prose_without_table(self):
        prompts = []
        bullet_answer = (
            "GS3 ใช้งานทั่วไปได้สูงสุด 21 วัน ส่วน GS3 Ultra ได้ 18 วันครับ"
        )
        def generate(key, prompt):
            prompts.append(prompt)
            if "ANSWER REVIEW" in prompt:
                return json.dumps({"answer": bullet_answer}, ensure_ascii=False)
            return bullet_answer

        store = FakeStore([])
        store.runtime_config = lambda: {}
        answerer = GeminiAnswerer(store, generate)

        answer, reason = answerer.answer(
            "GS3 กับ GS3 Ultra แบตต่างกันยังไง",
            "สินค้า: Black Shark GS3\nแบตเตอรี่ใช้งานทั่วไปสูงสุด 21 วัน\n\n"
            "สินค้า: Black Shark GS3 Ultra\nแบตเตอรี่ใช้งานทั่วไปสูงสุด 18 วัน",
            product_name="Black Shark GS3 / Black Shark GS3 Ultra",
            intent="comparison",
            needs=["battery life"],
        )

        self.assertEqual(reason, "llm_grounded")
        self.assertEqual(answer, bullet_answer)
        self.assertFalse(any("COMPARISON TABLE REFORMAT" in prompt for prompt in prompts))

    def test_comparison_format_reaches_every_answer_stage(self):
        evidence = ("สินค้า: Black Shark GS3\nแบตเตอรี่ใช้งานทั่วไปสูงสุด 21 วัน\n\n"
                    "สินค้า: Black Shark GS3 Ultra\nแบตเตอรี่ใช้งานทั่วไปสูงสุด 18 วัน")
        table = ("สองรุ่นต่างกันดังนี้ครับ\n\n| คุณสมบัติ | Black Shark GS3 | Black Shark GS3 Ultra |\n"
                 "|---|---|---|\n| แบตเตอรี่ | 21 วัน | 18 วัน |\n\nถ้าเน้นแบต เลือก GS3 ครับ")
        table_rule, prose_rule = "MUST contain one Markdown table", "without a table"

        def run(**options):
            prompts = []

            def generate(key, prompt):
                prompts.append(prompt)
                if "Repair the answer for numeric grounding" in prompt:
                    return json.dumps({"answer": table}, ensure_ascii=False)
                # 99 is not in SOURCE, so the numeric repair stage runs as well.
                return json.dumps({"answer": table.replace("18 วัน", "99 วัน")}, ensure_ascii=False)

            store = FakeStore([])
            store.runtime_config = lambda: {}
            result = GeminiAnswerer(store, generate).answer(
                "gs3 gs3 ultra ต่างกันยังไง", evidence, needs=["differences"],
                product_name="Black Shark GS3 / Black Shark GS3 Ultra", **options)
            self.assertEqual(len(prompts), 3)
            return result, prompts

        result, prompts = run(intent="comparison")
        self.assertEqual(result, (table, "llm_grounded"))
        self.assertTrue(all(table_rule in prompt and prose_rule not in prompt for prompt in prompts))

        _, prompts = run(intent="comparison", single_point_comparison=True)
        self.assertTrue(all(prose_rule in prompt and table_rule not in prompt for prompt in prompts))

        _, prompts = run(intent="product_info")
        self.assertFalse(any(table_rule in prompt or prose_rule in prompt for prompt in prompts))

    def test_question_analysis_chooses_the_comparison_format(self):
        products = [{"name": name, "description": "แบตเตอรี่ 21 วัน", "source": {}}
                    for name in ("Black Shark GS3", "Black Shark GS3 Ultra")]
        for single_point, expected in ((True, "without a table"), (False, "MUST contain one Markdown table"),
                                       (None, "MUST contain one Markdown table")):
            prompts = []

            def generate(key, prompt):
                prompts.append(prompt)
                if "Return ONLY JSON with keys: intent" in prompt:
                    return json.dumps({"intent": "comparison", "topic": "differences", "needs": ["differences"],
                                       "product_names": [item["name"] for item in products], "unresolved": False,
                                       **({} if single_point is None else {"single_point_comparison": single_point})})
                return "ตามข้อมูลที่แยกตามรุ่นครับ"

            with self.subTest(single_point=single_point):
                reply = self.engine(products, generate).answer("GS3 กับ GS3 Ultra ต่างกันยังไง")
                self.assertEqual(reply["intent"], "comparison")
                self.assertIn("single_point_comparison is true only when", prompts[0])
                self.assertIn(expected, prompts[-1])

    def test_order_status_does_not_claim_all_orders_when_selection_is_ambiguous(self):
        def generate(key, prompt):
            return json.dumps({"intent": "order_status", "topic": "delivery status", "needs": ["status"],
                               "product_names": [], "unresolved": False})

        engine = self.engine([], generate)
        result = engine.answer("ของที่สั่งส่งถึงไหนแล้วครับ", commerce_lookup=lambda *args: {
            "orders": [
                {"order_sn": "ORDER-ONE", "items": [{"name": "Black Shark GS3"}]},
                {"order_sn": "ORDER-TWO", "items": [{"name": "Black Shark S3"}]},
            ],
            "needs_clarification": True,
        })

        self.assertEqual(result["status"], "need_model")
        self.assertEqual(result["reason"], "order_context_ambiguous")
        self.assertNotIn("ORDER-ONE", result["answer"])

    def test_troubleshooting_can_resolve_model_from_one_customer_order_then_use_kb_faq(self):
        prompts = []

        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "screen problem",
                                   "needs": ["screen troubleshooting"], "product_names": [],
                                   "product_mentions": [], "unresolved": True})
            if "Select every FAQ" in prompt:
                return '{"indices":[0]}'
            if "ANSWER REVIEW" in prompt:
                return json.dumps({"answer": "ลองรีสตาร์ตนาฬิกาตามขั้นตอนในคู่มือก่อนนะครับ"}, ensure_ascii=False)
            return "ลองรีสตาร์ตนาฬิกาตามขั้นตอนในคู่มือก่อนนะครับ"

        product = {"name": "Black Shark GS3", "description": "สมาร์ทวอทช์", "source": {"cell": "B3"}}
        faq = {"model_name": "Black Shark GS3", "question": "หน้าจอเป็นลายแก้อย่างไร",
               "answer": "กดปุ่ม HOME ค้าง 10–25 วินาทีเพื่อรีสตาร์ต", "source": {"cell": "C18"}}
        engine = self.engine([product], generate, [faq])
        engine.store.runtime_config = lambda: {}

        result = engine.answer("จอนาฬิกาที่ซื้อไปเป็นลาย ทำยังไงดีครับ", commerce_lookup=lambda *args: {
            "orders": [{"order_sn": "ORDER-ONE", "items": [
                {"name": "Black Shark GS3 Smart Watch", "model_name": "Black Shark GS3"}]}]})

        self.assertEqual(result["status"], "need_model")
        self.assertEqual(result["reason"], "product_reference_missing")
        self.assertFalse(any("FAQ_EVIDENCE" in prompt for prompt in prompts))

    def test_troubleshooting_asks_which_order_when_purchased_models_are_ambiguous(self):
        def generate(key, prompt):
            return json.dumps({"intent": "troubleshooting", "topic": "device issue", "needs": ["fix"],
                               "product_names": [], "product_mentions": [], "unresolved": False})

        products = [
            {"name": "Black Shark GS3", "description": "สมาร์ทวอทช์", "source": {}},
            {"name": "Black Shark S3", "description": "สมาร์ทวอทช์", "source": {}},
        ]
        engine = self.engine(products, generate)
        result = engine.answer("นาฬิกาที่ซื้อไปจอมีปัญหาครับ", commerce_lookup=lambda *args: {
            "orders": [
                {"order_sn": "ORDER-ONE", "items": [{"name": "Black Shark GS3"}]},
                {"order_sn": "ORDER-TWO", "items": [{"name": "Black Shark S3"}]},
            ]})

        self.assertEqual(result["status"], "need_model")
        self.assertEqual(result["reason"], "product_reference_missing")
        self.assertIn("รุ่น", result["answer"])

    def test_troubleshooting_answer_still_uses_relevant_faq(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "LINE call not showing", "needs": ["check call settings"],
                                   "product_names": ["Black Shark RUN"], "unresolved": False})
            if "Select every FAQ" in prompt:
                return '{"indices":[0]}'
            return "ลองตรวจสิทธิ์การแจ้งเตือนและเปิดใช้ฟังก์ชันโทรร่วมกับ iPhone ครับ"
        faq = {"model_name": "Black Shark RUN Smart Watch Global Version Black",
               "question": "รับสายไลน์ไม่ได้ มีแค่แจ้งเตือน",
               "answer": "เปิดสิทธิ์ LINE และเปิดใช้ฟังก์ชันโทรร่วมกับ iPhone",
               "source": {"cell": "C17"}}
        engine = self.engine([{"name": "Black Shark RUN", "description": "รองรับ LINE บน iOS", "source": {}}],
                             generate, [faq])

        result = engine.answer("ใช้ RUN กับ iPhone แล้วสาย LINE ไม่ขึ้นที่นาฬิกา")

        self.assertEqual(result["status"], "answered")
        self.assertIn("Select every FAQ", prompts[1])
        self.assertIn("เปิดใช้ฟังก์ชันโทรร่วมกับ iPhone", prompts[-1])

    def test_troubleshooting_faq_model_list_matches_each_listed_catalog_model(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "phone connection", "needs": ["connection steps"],
                                   "product_names": ["BLACK SHARK RUN"], "unresolved": False})
            if "Select every FAQ" in prompt:
                return '{"indices":[0]}'
            return "เปิดแอปแล้วเลือกอุปกรณ์เพื่อซิงค์ใหม่ครับ"

        faq = {"model_name": "Black Shark GS3, Black Shark S3 Classic, Black Shark S3, Black Shark RUN, โทรออก-รับสายไม่ได้",
               "question": "เชื่อมต่อโทรศัพท์ไม่ได้ทำอย่างไร", "answer": "เปิดแอปแล้วเลือกอุปกรณ์เพื่อซิงค์ใหม่",
               "source": {"file": "faq.xlsx", "cell": "C62"}}
        engine = self.engine([
            {"name": "BLACK SHARK RUN", "description": "นาฬิกา", "source": {}},
            {"name": "Black Shark GS3", "description": "นาฬิกา", "source": {}},
        ], generate, [faq])

        result = engine.answer("RUN เชื่อมกับมือถือไม่ได้ ควรลองอะไร")

        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["matched_question"], faq["question"])
        self.assertIn("FAQ_ANSWER: เปิดแอปแล้วเลือกอุปกรณ์เพื่อซิงค์ใหม่", prompts[-1])

    def test_troubleshooting_without_faq_or_usage_steps_returns_handoff_flag(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "device issue", "needs": ["fix"],
                                   "product_names": ["PureLoop"], "unresolved": False})
            return json.dumps({"answer": "ข้อมูลร้านไม่มีวิธีแก้ปัญหานี้ครับ",
                               "handoff_reason": "insufficient_shop_evidence"}, ensure_ascii=False)

        result = self.engine([{"name": "PureLoop", "description": "สีดำ Bluetooth 5.3", "source": {}}],
                             generate).answer("PureLoop เชื่อมต่อไม่ได้ทำอย่างไร")

        self.assertTrue(result["handoff_required"])
        self.assertEqual(result["handoff_reason"], "insufficient_shop_evidence")
        self.assertEqual(len(prompts), 2, "the model must inspect product guidance before deciding that none exists")

    def test_short_followup_reuses_recent_guidance_instead_of_repeating_it(self):
        calls = []
        def generate(key, prompt):
            calls.append(prompt)
            return json.dumps({"answer": "รองรับระบบ iOS และใช้แอป Shark Wearable ครับ",
                               "handoff_reason": "none"}, ensure_ascii=False)

        history = [
            {"role": "user", "content": "ขอวิธีเชื่อม Black Shark RUN กับระบบ iOS ครับ"},
            {"role": "assistant", "content": "สำหรับระบบ iOS ใช้แอป Shark Wearable และดูคลิปสอนวิธีเชื่อมต่อได้ที่ https://youtu.be/example"},
        ]
        answer, reason = GeminiAnswerer(FakeStore([]), generate).answer(
            "ios ค่ะ", "KB_PRODUCT: BLACK SHARK RUN\nรองรับ iOS", product_name="BLACK SHARK RUN",
            intent="compatibility", needs=["iOS compatibility"], history=history)

        self.assertEqual(reason, "repeated_answer_followup")
        self.assertIn("ลองทำตามคำแนะนำ", answer)
        self.assertEqual(calls, [], "a short reply already covered by the previous guidance should not trigger another answer generation")

    def test_duplicate_kb_product_rows_preserve_conflicting_facts_and_sources(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "refresh rate", "needs": ["refresh rate"],
                                   "product_names": ["Black Shark GS3 Ultra"], "unresolved": False})
            return json.dumps({"answer": "ข้อมูลระบุ 30Hz และ 60Hz ต่างกัน จึงยังยืนยันค่ารีเฟรชเรตไม่ได้ครับ",
                               "handoff_reason": "none"}, ensure_ascii=False)

        products = [
            {"name": "Black Shark GS3 Ultra", "description": "หน้าจอ Refresh rate 60Hz", "source": {"file": "kb.xlsx", "cell": "B6"}},
            {"name": "Black Shark GS3 Ultra", "description": "หน้าจอ Refresh rate 30Hz", "source": {"file": "kb.xlsx", "cell": "B7"}},
        ]
        result = self.engine(products, generate).answer("Black Shark GS3 Ultra รีเฟรชเรตกี่ Hz ครับ")

        self.assertIn("Refresh rate 60Hz", prompts[-1])
        self.assertIn("Refresh rate 30Hz", prompts[-1])
        self.assertEqual({source.get("cell") for source in result["sources"]}, {"B6", "B7"})
        self.assertIn("30Hz", result["answer"])
        self.assertIn("60Hz", result["answer"])

    def test_image_answer_prompt_can_play_with_context_without_forcing_a_product(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "image_understanding", "topic": "guitar sheet music", "needs": ["react to image"],
                                   "product_names": [], "unresolved": False})
            return "ดูเหมือนกำลังซ้อมกีตาร์อยู่เลยครับ"
        result = self.engine([], generate).answer("ช่วยดูภาพหน่อย", vision_evidence=["ภาพเป็นแท็บกีตาร์"])
        self.assertEqual(result["status"], "answered")
        self.assertIn("Never answer by describing the image back to the customer", prompts[-1])
        self.assertIn("do not force a sales pitch", prompts[-1])

    def test_swimming_followup_uses_full_product_evidence_and_direct_answer(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "compatibility", "topic": "swimming", "needs": ["swimming suitability"],
                                   "product_names": ["Black Shark GS3 Ultra"], "unresolved": False})
            return "ใส่ว่ายน้ำได้ครับ GS3 Ultra มีโหมดว่ายน้ำและกันน้ำ 5ATM ตามข้อมูลร้าน"
        engine = self.engine([{"name": "Black Shark GS3 Ultra", "description": "กันน้ำ 5ATM\nโหมดกีฬา: ว่ายน้ำ",
                               "source": {"file": "watch.xlsx"}}], generate)
        result = engine.answer("ใส่ลงสระได้ปะ", history=[{"role": "assistant", "content": "GS3 Ultra ครับ",
                                                  "product_name": "Black Shark GS3 Ultra"}])
        self.assertEqual(result["intent"], "compatibility")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["intent_analysis"]["needs"], ["swimming suitability"])
        self.assertIn("โหมดกีฬา: ว่ายน้ำ", prompts[-1])
        self.assertIn("ได้ครับ", result["answer"])

    def test_comparison_followup_uses_two_models_and_answered_criterion(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "comparison", "topic": "battery life", "needs": ["which lasts longer"],
                                   "product_names": ["Black Shark GS3", "Black Shark GS3 Ultra"], "unresolved": False})
            if "COMPARISON TABLE REFORMAT" in prompt:
                return json.dumps({"answer": "| คุณสมบัติ | Black Shark GS3 | Black Shark GS3 Ultra |\n"
                                           "|---|---|---|\n| แบตเตอรี่ | 21 วัน | 18 วัน |"}, ensure_ascii=False)
            return "ถ้าเน้นแบต GS3 อึดกว่าครับ อยู่ได้สูงสุด 21 วัน ส่วน GS3 Ultra สูงสุด 18 วัน"
        engine = self.engine([
            {"name": "Black Shark GS3", "description": "แบตเตอรี่สูงสุด 21 วัน", "source": {"file": "watch.xlsx"}},
            {"name": "Black Shark GS3 Ultra", "description": "แบตเตอรี่สูงสุด 18 วัน", "source": {"file": "watch.xlsx"}},
        ], generate)
        result = engine.answer("ตัวไหนอึดกว่ากัน", history=[{"role": "user", "content": "GS3 เทียบ GS3 Ultra"}])
        self.assertEqual(result["intent"], "comparison")
        self.assertEqual(result["status"], "answered")
        self.assertIn("แบตเตอรี่สูงสุด 21 วัน", prompts[-1])
        self.assertIn("แบตเตอรี่สูงสุด 18 วัน", prompts[-1])

    def test_search_checks_all_needs_against_catalog_before_answering(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_search", "topic": "exercise watch",
                                   "needs": ["GPS", "Strava", "blood pressure"], "product_names": [], "unresolved": False})
            if "Find products in this one store" in prompt:
                return json.dumps({"product_names": ["Black Shark GS3"]})
            return "แนะนำ GS3 ครับ มี GPS และต่อ Strava ได้ แต่ไม่รองรับการวัดความดัน"
        engine = self.engine([
            {"name": "Black Shark GS3", "description": "GPS: มี\nStrava: รองรับ\nวัดความดัน: ไม่รองรับ", "source": {}},
            {"name": "Black Shark T11", "description": "หูฟังไร้สาย Bluetooth 5.3", "source": {}},
        ], generate)
        result = engine.answer("อยากได้ไว้ซ้อมวิ่ง เห็นเส้นทาง ต่อแอปวิ่ง แล้ววัดความดันด้วย")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["product_name"], "Black Shark GS3")
        self.assertEqual(result["intent_analysis"]["needs"], ["GPS", "Strava", "blood pressure"])
        self.assertIn("ไม่รองรับ", result["answer"])
        self.assertEqual(len(prompts), 3)

    def test_troubleshooting_chooses_faq_from_product_context(self):
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "charging issue", "needs": ["fix charging"],
                                   "product_names": ["Black Shark GS3"], "unresolved": False})
            if "Select every FAQ" in prompt:
                return '{"index":0}'
            return "ลองเช็ดขั้วชาร์จให้แห้งก่อนครับ แล้วทดสอบชาร์จอีกครั้ง"
        engine = self.engine([{"name": "Black Shark GS3", "description": "GPS: มี", "source": {}}], generate,
                             [{"model_name": "Black Shark GS3", "question": "ชาร์จไม่เข้า",
                               "answer": "เช็ดขั้วชาร์จให้แห้งแล้วทดสอบชาร์จ", "source": {"file": "faq.xlsx"}}])
        result = engine.answer("เสียบสายแล้วมันไม่ขึ้นอะไรเลย", history=[{"role": "assistant", "content": "GS3 ครับ",
                                                                     "product_name": "Black Shark GS3"}])
        self.assertEqual(result["intent"], "troubleshooting")
        self.assertEqual(result["matched_question"], "ชาร์จไม่เข้า")
        self.assertEqual(result["sources"][1]["file"], "faq.xlsx")

    def test_long_faq_model_name_stays_with_the_most_specific_product(self):
        selected_options = []
        def generate(key, prompt):
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "troubleshooting", "topic": "charging", "needs": ["fix charging"],
                                   "product_names": ["Black Shark S3 Classic"], "unresolved": False})
            if "Select every FAQ" in prompt:
                selected_options.append(prompt)
                return '{"index":0}'
            return "ลองทำความสะอาดขั้วชาร์จของ S3 Classic ครับ"
        engine = self.engine([
            {"name": "Black Shark S3", "description": "GPS", "source": {}},
            {"name": "Black Shark S3 Classic", "description": "3ATM", "source": {}},
        ], generate, [
            {"model_name": "Black Shark S3 Smart Watch", "question": "ชาร์จไม่เข้า S3", "answer": "รีสตาร์ท S3", "source": {}},
            {"model_name": "Black Shark S3 Classic Smart Watch", "question": "ชาร์จไม่เข้า Classic",
             "answer": "ทำความสะอาดขั้วชาร์จของ S3 Classic", "source": {}},
        ])
        result = engine.answer("รุ่นคลาสสิกชาร์จไม่ขึ้น")
        self.assertEqual(result["matched_question"], "ชาร์จไม่เข้า Classic")
        self.assertNotIn("ชาร์จไม่เข้า S3\"", selected_options[0])

    def test_image_question_uses_vision_description_as_source(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "image_understanding", "topic": "screen damage",
                                   "needs": ["describe screen"], "product_names": [], "unresolved": False})
            return "จากภาพ หน้าจอมีเส้นสีขาวพาดอยู่ครับ"
        engine = self.engine([], generate)
        result = engine.answer("จอเป็นอะไรครับ", vision_evidence=["หน้าจอนาฬิกามีเส้นสีขาวพาด"])
        self.assertEqual(result["intent"], "image_understanding")
        self.assertEqual(result["status"], "answered")
        self.assertIn("หน้าจอนาฬิกามีเส้นสีขาวพาด", prompts[-1])

    def test_conflicting_source_values_are_available_to_answer_stage(self):
        prompts = []
        def generate(key, prompt):
            prompts.append(prompt)
            if "Return ONLY JSON with keys: intent" in prompt:
                return json.dumps({"intent": "product_info", "topic": "refresh rate", "needs": ["display refresh rate"],
                                   "product_names": ["Black Shark GS3 Ultra"], "unresolved": False})
            return "ข้อมูล GS3 Ultra ขัดกันครับ จุดหนึ่งบอก 60Hz แต่อีกจุดบอก 30Hz จึงยังยืนยันค่าไม่ได้"
        engine = self.engine([{"name": "Black Shark GS3 Ultra",
                               "description": "จอ Refresh Rate 60Hz\nHz ของจอ: 30Hz", "source": {}}], generate)
        result = engine.answer("จอมันกี่เฮิรตซ์นะ")
        self.assertEqual(result["status"], "answered")
        self.assertIn("60Hz", prompts[-1])
        self.assertIn("30Hz", prompts[-1])
        self.assertIn("ขัดกัน", result["answer"])

    def test_natural_thai_wording_is_not_rejected_for_missing_exact_words(self):
        self.assertTrue(supported_wording("ใส่ลงสระได้ครับ มีโหมดว่ายน้ำ", "โหมดกีฬา: ว่ายน้ำ"))
        self.assertFalse(supported_wording("Gemini API key: AIza123456789012345678901234567890", "สินค้า"))


if __name__ == "__main__":
    unittest.main()
