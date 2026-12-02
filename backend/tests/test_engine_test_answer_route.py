import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import main
from backend.tests.test_customer_service_routes import PlannedAnswerer


class EngineTestAnswerRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(main.app)

    def test_test_answer_requires_the_engine_bearer_token(self):
        response = self.client.post("/api/engine/test-answer", json={
            "question": "รุ่นนี้กันน้ำไหม",
            "platform": "shopee",
            "shop_id": "111",
        })
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "legacy_engine_unauthorized")

    def test_testchat_card_marker_prompts_for_model_when_listing_has_two_variants(self):
        item_id = "24275104356"
        token = "t" * 40
        scope = {"platform": "shopee", "shop_id": "987863120", "shop_name": "CUKTECH Thailand"}
        products = [{"name": "CUKTECH AD1404U"}, {"name": "CUKTECH AD1404T"}]
        with patch.dict(os.environ, {"LEGACY_ENGINE_TOKEN": token}), \
             patch.object(main, "_shop_context", return_value=(scope, {"products": products, "faqs": []})), \
             patch.object(main.legacy_data, "resolve_legacy_shop_name", return_value="CukTechThailand"), \
             patch.object(main.legacy_data, "shop_alias_is_unique", return_value=True), \
             patch.object(main.legacy_data, "product_identities_by_ids", return_value={item_id: {
                 "name": "CUKTECH GaN3 AD1404U / AD1404T 140W 3x USB-C / 1x USB-A"}}) as lookup:
            reply = self.client.post("/api/engine/test-answer", json={
                "question": f"[สินค้า: {item_id}]", "item_ids": [item_id],
                "platform": scope["platform"], "shop_id": scope["shop_id"],
            }, headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(reply.status_code, 200, reply.text)
        data = reply.json()
        self.assertFalse(data["handoff_required"])
        self.assertEqual(data["reason"], "product_card_followup")
        for value in ("CUKTECH AD1404U", "CUKTECH AD1404T", "รุ่นไหน"):
            self.assertIn(value, data["answer"])
        lookup.assert_called_once_with([item_id], "CukTechThailand")

    def test_testchat_hands_off_claim_with_or_without_an_order_reference(self):
        token = "t" * 40
        scope = {"platform": "shopee", "shop_id": "111", "shop_name": "Black Shark Thailand"}
        knowledge = {"products": [], "faqs": []}
        with patch.dict(os.environ, {"LEGACY_ENGINE_TOKEN": token}), \
             patch.object(main, "_shop_context", return_value=(scope, knowledge)), \
             patch("backend.app.engine_v2.GeminiAnswerer", return_value=PlannedAnswerer("warranty_claim")), \
             patch.object(main.legacy_data, "find_customer_order") as lookup:
            for extra, expected_order in (
                ({}, None),
                ({"order_sn": "261202QATEST42"}, "261202QATEST42"),
                ({"question": "ขอเคลมครับ 261202QATEST42"}, "261202QATEST42"),
            ):
                with self.subTest(extra=extra):
                    response = self.client.post("/api/engine/test-answer", json={
                        "platform": "shopee", "shop_id": "111", "question": "ขอเคลมครับ", **extra,
                    }, headers={"Authorization": f"Bearer {token}"})
                    self.assertEqual(response.status_code, 200, response.text)
                    reply = response.json()
                    self.assertTrue(reply["handoff_required"])
                    self.assertEqual(reply["handoff_reason"], "warranty_claim_requested")
                    self.assertEqual(reply.get("order_reference"), expected_order)
        lookup.assert_not_called()

    def test_test_answer_uses_shop_scope_card_and_vision_evidence(self):
        token = "t" * 40
        scope = {"platform": "shopee", "shop_id": "111", "shop_name": "Black Shark Thailand"}
        knowledge = {"products": [{"name": "Black Shark GS3", "description": "กันน้ำ 5ATM", "source": {}}],
                     "faqs": []}
        card = {"item_id": "56067346193", "name": "BLACK SHARK GS3", "models": []}
        captured = {}

        class FakeEngine:
            def __init__(self, store):
                captured["store"] = store

            def answer(self, question, **kwargs):
                captured["question"] = question
                captured["kwargs"] = kwargs
                return {"status": "answered", "intent": "product_info", "answer": "รองรับ 5ATM ครับ",
                        "products": [card], "sources": []}

        payload = {
            "question": "ใส่ว่ายน้ำได้ไหม",
            "platform": "shopee",
            "shop_id": "111",
            "shop_name": "Black Shark Thailand",
            "persona": {
                "bot_name": "น้องร้านเรา", "persona_text": "เป็นกันเองและสุภาพ",
                "friendliness": 80, "length": "medium", "detail_level": 55, "voice": "female",
            },
            "history": [{"role": "assistant", "content": "ก่อนหน้านี้คุยเรื่อง GS3"}],
            "images": ["https://cf.shopee.co.th/photo.jpg"],
            "item_ids": ["56067346193"],
            "item_names": ["BLACK SHARK GS3"],
        }

        with patch.dict(os.environ, {"LEGACY_ENGINE_TOKEN": token}), \
             patch.object(main, "_shop_context", return_value=(scope, knowledge)), \
             patch.object(main, "_describe_legacy_media", return_value=["ภาพนาฬิกาสีดำ"]), \
             patch.object(main.legacy_data, "resolve_legacy_shop_name", return_value="BlackShark"), \
             patch.object(main.legacy_data, "shop_alias_is_unique", return_value=True), \
             patch.object(main.legacy_data, "product_identities_by_ids", return_value={card["item_id"]: card}), \
             patch.object(main, "ProductChatEngine", FakeEngine):
            response = self.client.post("/api/engine/test-answer", json=payload,
                                        headers={"Authorization": f"Bearer {token}"})

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["answer"], "รองรับ 5ATM ครับ")
        self.assertEqual(body["status"], "answered")
        self.assertEqual(body["product_cards"][0]["item_id"], "56067346193")
        self.assertEqual(body["image_desc"], "ภาพนาฬิกาสีดำ")
        self.assertEqual(captured["question"], payload["question"])
        self.assertEqual(captured["kwargs"]["history"][0]["content"], "ก่อนหน้านี้คุยเรื่อง GS3")
        self.assertEqual(captured["kwargs"]["vision_evidence"], ["ภาพนาฬิกาสีดำ"])
        self.assertEqual(captured["kwargs"]["card_context"], [{"item_id": "56067346193",
            "name": "Black Shark GS3", "product_name": "Black Shark GS3"}])
        self.assertEqual(captured["store"].persona()["bot_name"], "น้องร้านเรา")
        self.assertEqual(captured["store"].persona()["voice"], "female")


if __name__ == "__main__":
    unittest.main()
