import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.app import legacy_data, main
from backend.app.chat_inputs import card_references
from backend.app.store import SupabaseStore


def tiktok_payload(kind, content):
    return {"type": 33, "data": {"type": kind, "content": json.dumps(content)}}


class TikTokInputTests(unittest.TestCase):
    def parse(self, kind, content, fallback=""):
        return legacy_data._message_event(tiktok_payload(kind, content), fallback, platform="tiktok")

    def test_text_uses_tiktok_content_and_preserves_numeric_text(self):
        event, _ = self.parse("TEXT", {"content": "รุ่นนี้กันน้ำไหม"})
        self.assertEqual((event.message_type, event.text), ("text", "รุ่นนี้กันน้ำไหม"))
        event, _ = self.parse("TEXT", {"content": "1234567890123456789"})
        self.assertEqual((event.message_type, event.text), ("text", "1234567890123456789"))

    def test_cards_keep_the_full_string_id_for_mongo(self):
        product_id = "1729000000000000001"
        order_id = "5800000000000000002"
        product, _ = self.parse("PRODUCT_CARD", {"product_id": product_id}, "(สินค้า)")
        order, _ = self.parse("ORDER_CARD", {"order_id": order_id}, "(คำสั่งซื้อ)")
        self.assertEqual(card_references(product), [(product_id, "")])
        self.assertEqual((order.message_type, order.order_sn, order.text), ("order", order_id, ""))

    def test_media_uses_explicit_tiktok_cdn_and_keeps_the_video_cover(self):
        image = "https://p16-oec-sg.ibyteimg.com/photo"
        video = "https://v16m-default.tiktokcdn.com/video.mp4?auth=example"
        _, picture = self.parse("IMAGE", {"url": image})
        event, clips = self.parse("VIDEO", {"url": video, "cover": image})
        self.assertEqual(picture["media"], [{"url": image, "kind": "image"}])
        self.assertEqual(event.message_type, "video")
        self.assertEqual(clips["media"], [{"url": video, "kind": "video", "fallback_url": image}])
        self.assertTrue(main._trusted_media_url(video))
        _, unwanted = self.parse("IMAGE", {"url": "https://v16m-default.tiktokcdn.com.evil.example/photo"})
        self.assertEqual(unwanted["media"], [])

    def test_video_download_can_fall_back_to_its_cover(self):
        video = "https://v16m-default.tiktokcdn.com/video.mp4"
        cover = "https://p16-oec-sg.ibyteimg.com/cover"
        with patch.object(main, "_download_legacy_media", side_effect=[OSError(), (b"cover", "image/jpeg")]) as download, \
             patch.object(main.store, "runtime_config", return_value={"provider": "openrouter"}), \
             patch.object(main, "describe_openrouter_batch",
                          return_value=[SimpleNamespace(description="ภาพจากปกคลิป")]):
            result = main._describe_legacy_media([{"url": video, "kind": "video", "fallback_url": cover}], "ช่วยดูคลิป")
        self.assertEqual(download.call_args.args[0], {"url": cover, "kind": "image"})
        self.assertEqual(result, ["เห็นเฉพาะภาพปกวิดีโอ: ภาพจากปกคลิป"])

    def test_engine_routes_five_tiktok_events_using_the_shop_kb(self):
        catalog = {"name": "Model A", "description": "ข้อมูลรุ่นที่ผูกกับร้าน", "source": {"file": "shop.xlsx"}}
        faq = {"model_name": "Model A", "question": "กันน้ำไหม", "answer": "กันน้ำได้",
               "source": {"file": "shop.xlsx"}}
        store = SupabaseStore(url="https://example.supabase.co", publishable_key="test")

        def read_kb(path):
            if path.startswith("kb_version?"):
                return [{"version": 1}]
            if path.startswith("platforms?"):
                return [{"p_id": 1, "code": "tiktok"}]
            if path.startswith("shopnames?"):
                return [{"s_id": 1, "p_id": 1, "shop_id": "987", "code_81": "Alias", "shop_name": "Shop"}]
            if path.startswith("shop_files?"):
                return [{"s_id": 1, "shop_id": "987", "file_name": "shop.xlsx"}]
            if path.endswith("offset=0"):
                return [catalog, {**catalog, "name": "Other shop", "source": {"file": "other.xlsx"}}] \
                    if path.startswith("bot_products?") else [faq]
            return []

        product_id = "1729000000000000001"
        order_id = "5800000000000000002"
        image = "https://p16-oec-sg.ibyteimg.com/photo"
        video = "https://v16m-default.tiktokcdn.com/video.mp4"
        cases = (("TEXT", {"content": "Model A กันน้ำไหม"}),
                 ("PRODUCT_CARD", {"product_id": product_id}),
                 ("ORDER_CARD", {"order_id": order_id}),
                 ("IMAGE", {"url": image}), ("VIDEO", {"url": video}))
        store._request = read_kb
        request = main.LegacyEngineAnswerRequest(conversation_id="tt-conv", message_id="tt-msg",
                                                platform="tiktok", shop_id="Alias")
        for kind, content in cases:
            with self.subTest(kind=kind):
                messages = MagicMock()
                messages.find_one.return_value = {"raw_payload": tiktok_payload(kind, content)}
                review = MagicMock()
                order_result = {}

                def answer(question, **kwargs):
                    if kind == "ORDER_CARD":
                        order_result.update(kwargs["commerce_lookup"]("order_card", [], []))
                    return {"answer": faq["answer"], "status": "answered", "sources": [faq["source"]]}

                review.answer.side_effect = answer
                with patch.dict(os.environ, {"LEGACY_ENGINE_TOKEN": "t" * 40}), \
                     patch.object(main, "store", store), \
                     patch.object(main, "ProductChatEngine", return_value=review) as engine, \
                     patch.object(legacy_data, "_message_collection", return_value=messages), \
                     patch.object(legacy_data, "get_conversation", return_value={"customer_id": "buyer"}), \
                     patch.object(legacy_data, "history_for_conversation", return_value=[]), \
                     patch.object(legacy_data, "product_identities_by_ids", return_value={
                         product_id: {"name": "Model A"},
                     }) as products, \
                     patch.object(legacy_data, "find_order_by_id", return_value={
                         "order_id": order_id, "status": "SHIPPED", "items": [{"name": "Model A"}],
                     }) as orders, \
                     patch.object(main, "_describe_legacy_media", return_value=["ข้อมูลจากสื่อ"]) as vision:
                    response = main.legacy_engine_answer(request, authorization=f"Bearer {'t' * 40}")

                self.assertEqual((response["platform"], response["shop_id"]), ("tiktok", "987"))
                self.assertEqual(response["sources"], [{"file": "shop.xlsx"}])
                kb = engine.call_args.kwargs["store"].knowledge()
                self.assertEqual([item["name"] for item in kb["products"]], ["Model A"])
                self.assertEqual(kb["faqs"][0]["answer"], "กันน้ำได้")
                self.assertEqual(messages.find_one.call_args.args[0]["shop_id"]["$in"][0], "987")
                if kind == "TEXT":
                    self.assertEqual(review.answer.call_args.args[0], "Model A กันน้ำไหม")
                elif kind == "PRODUCT_CARD":
                    products.assert_called_once_with([product_id], "Alias", platform="tiktok")
                    self.assertEqual(review.answer.call_args.kwargs["card_context"][0]["name"], "Model A")
                elif kind == "ORDER_CARD":
                    orders.assert_called_once_with("tiktok", "Alias", order_id, customer_id="buyer")
                    self.assertEqual(order_result["orders"][0]["items"], [{"name": "Model A"}])
                else:
                    self.assertEqual(vision.call_args.args[0][0]["url"], content["url"])
                    self.assertEqual(response["image_description"], "ข้อมูลจากสื่อ")
