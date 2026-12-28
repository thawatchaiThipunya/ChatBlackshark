import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.app import lazada_video, legacy_data, main
from backend.app.chat_inputs import card_references
from backend.app.store import SupabaseStore

COVER_HTTP = "http://lzd-social-img.oss-ap-southeast-1.aliyuncs.com/a1b2_1_1700000000.000000.jpg"
COVER = COVER_HTTP.replace("http://", "https://", 1)
PLAYBACK = "https://cloud.video.lazada.com/play/u/1/p/1/e/6/t/1/123.mp4"


def lazada_payload(template, content):
    """Shape of the rows Sellcenter mirrors into messages_shp (camelCase content, JSON string)."""
    return {"type": 1, "template_id": template, "content": json.dumps(content),
            "auto_reply": False, "status": 0, "process_msg": ""}


class LazadaInputTests(unittest.TestCase):
    def parse(self, template, content, fallback=""):
        return legacy_data._message_event(lazada_payload(template, content), fallback, platform="lazada")

    def test_text_reads_txt(self):
        event, _ = self.parse("1", {"txt": "รุ่นนี้กันน้ำไหม"})
        self.assertEqual((event.message_type, event.text), ("text", "รุ่นนี้กันน้ำไหม"))

    def test_product_card_reads_camel_case_item_id_and_title(self):
        event, _ = self.parse("10006", {"itemId": "4567890123", "skuId": "99", "title": "Model A Black",
                                        "price": "990", "actionUrl": "https://www.lazada.co.th/x"})
        self.assertEqual(event.message_type, "item")
        self.assertEqual(card_references(event), [("4567890123", "Model A Black")])

    def test_order_card_reads_camel_case_order_id(self):
        event, _ = self.parse("10007", {"orderId": "123456789012345", "subOrderId": "1", "title": "x"})
        self.assertEqual((event.message_type, event.order_sn), ("order", "123456789012345"))

    def test_snake_case_payloads_still_work(self):
        item, _ = self.parse("10006", {"item_id": "4567890123", "item_name": "Model A"})
        order, _ = self.parse("10007", {"order_id": "123456789012345"})
        self.assertEqual(card_references(item), [("4567890123", "Model A")])
        self.assertEqual(order.order_sn, "123456789012345")

    def test_image_reads_img_url_and_upgrades_lazada_http_to_https(self):
        image = "http://lzd-staging-th-im-m.oss-ap-southeast-1.aliyuncs.com/photo.jpg"
        event, media = self.parse("3", {"imgUrl": image, "width": 720, "height": 960})
        self.assertEqual(event.message_type, "image")
        self.assertEqual(media["media"], [{"url": image.replace("http://", "https://", 1), "kind": "image"}])
        _, slatic = self.parse("3", {"imgUrl": "https://sg-live.slatic.net/p/photo.jpg"})
        self.assertEqual(slatic["media"], [{"url": "https://sg-live.slatic.net/p/photo.jpg", "kind": "image"}])
        self.assertTrue(main._trusted_media_url("https://sg-live-01.slatic.net/p/photo.jpg"))

    def test_untrusted_hosts_are_dropped(self):
        for url in ("https://attacker.oss-ap-southeast-1.aliyuncs.com/x.jpg",
                    "https://sg-live.slatic.net.evil.example/x.jpg",
                    "http://example.com/x.jpg",
                    "https://user:pw@sg-live.slatic.net/x.jpg"):
            with self.subTest(url=url):
                _, media = self.parse("3", {"imgUrl": url})
                self.assertEqual(media["media"], [])
        self.assertFalse(main._trusted_media_url("http://lzd-social-img.oss-ap-southeast-1.aliyuncs.com/a.jpg"))

    def test_sticker_is_a_sticker_with_its_image(self):
        event, media = self.parse("4", {"imgUrl": "https://sg-live-01.slatic.net/sticker.png", "txt": "[ยิ้ม]",
                                        "smallImgUrl": "https://sg-live-01.slatic.net/small.png"})
        self.assertEqual((event.message_type, event.text), ("sticker", "[ยิ้ม]"))
        self.assertEqual(media["media"], [{"url": "https://sg-live-01.slatic.net/sticker.png", "kind": "image"}])

    def test_video_without_a_url_keeps_the_cover_and_video_id(self):
        event, media = self.parse("6", {"imgUrl": COVER_HTTP, "videoId": "30012345678", "videoKey": "abc%2Fdef",
                                        "videoDuration": 31, "width": 984, "height": 2136})
        self.assertEqual(event.message_type, "video")
        self.assertEqual(media["media"], [{"url": COVER, "kind": "image", "cover_only": "true",
                                           "lazada_video_id": "30012345678"}])

    def test_video_url_in_payload_is_used_directly(self):
        _, media = self.parse("6", {"imgUrl": COVER, "videoUrl": PLAYBACK, "videoId": "1"})
        self.assertEqual(media["media"], [{"url": PLAYBACK, "kind": "video", "fallback_url": COVER}])

    def test_seller_engagement_is_not_a_customer_message(self):
        event, media = self.parse("200016", {"txt": "โปรวันนี้ลด 50%", "topic": "Seller Engagement",
                                             "sellerId": "100674752181", "taskId": "1", "ext": "{}"})
        self.assertEqual(event.message_type, "seller_broadcast")
        self.assertEqual(media["media"], [])


class LazadaVideoResolveTests(unittest.TestCase):
    def test_resolver_is_off_by_default(self):
        with patch.dict(os.environ, {}, clear=False), patch.object(lazada_video, "_lookup") as lookup:
            os.environ.pop("LAZADA_VIDEO_LOOKUP_ENABLED", None)
            item = {"url": COVER, "kind": "image", "cover_only": "true", "lazada_video_id": "1"}
            self.assertEqual(legacy_data._resolve_lazada_videos([item], "100674752181"), [item])
        lookup.assert_not_called()

    def test_resolved_video_plays_with_cover_fallback(self):
        item = {"url": COVER, "kind": "image", "cover_only": "true", "lazada_video_id": "30012345678"}
        with patch.object(lazada_video, "resolve_video_url", return_value=PLAYBACK) as resolve:
            media = legacy_data._resolve_lazada_videos([item, {"url": COVER, "kind": "image"}], "100674752181")
        resolve.assert_called_once_with("30012345678", "100674752181")
        self.assertEqual(media, [{"url": PLAYBACK, "kind": "video", "fallback_url": COVER},
                                 {"url": COVER, "kind": "image"}])

    def test_resolved_url_must_pass_the_download_allowlist(self):
        item = {"url": COVER, "kind": "image", "cover_only": "true", "lazada_video_id": "1"}
        with patch.object(lazada_video, "resolve_video_url", return_value="https://other.alicdn.com/v.mp4"):
            self.assertEqual(legacy_data._resolve_lazada_videos([item], "1"), [item])

    def test_failed_lookup_keeps_the_cover(self):
        item = {"url": COVER, "kind": "image", "cover_only": "true", "lazada_video_id": "1"}
        with patch.object(lazada_video, "resolve_video_url", return_value=None):
            self.assertEqual(legacy_data._resolve_lazada_videos([item], "1"), [item])

    def test_lookup_signs_the_request_and_normalizes_the_url(self):
        env = {"LAZADA_VIDEO_LOOKUP_ENABLED": "true", "SELLCENTER_SERVICE_TOKEN": "svc_test",
               "LAZADA_CHAT_APP_SECRET": "secret"}
        calls = []

        def fake_get(url, headers, timeout):
            calls.append((url, headers))
            if "api/lazada/token" in url:
                return {"success": True, "seller_id": "100674752181", "app_key": "145941",
                        "access_token": "tok", "api_host": "https://api.lazada.co.th/rest",
                        "expire_at": 4_102_444_800}
            return {"code": "0", "data": {"video_url": PLAYBACK.replace("https://", "http://", 1),
                                          "state": "AUDIT_SUCCESS"}}

        lazada_video._token_cache.clear()
        with patch.dict(os.environ, env), patch.object(lazada_video, "_get_json", side_effect=fake_get):
            self.assertEqual(lazada_video.resolve_video_url("30012345678", "100674752181"), PLAYBACK)
        token_url, token_headers = calls[0]
        self.assertEqual(token_headers, {"x-service-token": "svc_test"})
        self.assertIn("seller_id=100674752181", token_url)
        video_url = calls[1][0]
        self.assertTrue(video_url.startswith("https://api.lazada.co.th/rest/media/video/get?"))
        params = dict(item.split("=", 1) for item in video_url.split("?", 1)[1].split("&"))
        expected = lazada_video.sign("/media/video/get", {k: v for k, v in params.items() if k != "sign"}, "secret")
        self.assertEqual(params["sign"], expected)
        self.assertEqual(params["videoId"], "30012345678")

    def test_lookup_rejects_bad_tokens_hosts_and_expired_links(self):
        env = {"LAZADA_VIDEO_LOOKUP_ENABLED": "true", "SELLCENTER_SERVICE_TOKEN": "svc_test",
               "LAZADA_CHAT_APP_SECRET": "secret"}
        good_token = {"success": True, "seller_id": "1", "app_key": "145941", "access_token": "tok",
                      "api_host": "https://api.lazada.co.th/rest", "expire_at": 4_102_444_800}
        cases = {
            "wrong seller": ({**good_token, "seller_id": "2"}, {"code": "0", "video_url": PLAYBACK}),
            "wrong api host": ({**good_token, "api_host": "https://evil.example/rest"},
                               {"code": "0", "video_url": PLAYBACK}),
            "untrusted video host": (good_token, {"code": "0", "video_url": "https://evil.example/v.mp4"}),
            "expired link": (good_token, {"code": "0", "video_url": "https://cloud.video.lazada.com/v.mp4?auth_key=100-0-0-x"}),
            "api error": (good_token, {"code": "InsufficientPermission"}),
        }
        for name, (token, video) in cases.items():
            with self.subTest(name), patch.dict(os.environ, env), \
                 patch.object(lazada_video, "_get_json", side_effect=[token, video]):
                lazada_video._token_cache.clear()
                self.assertIsNone(lazada_video.resolve_video_url("9", "1"))

    def test_access_token_error_refetches_the_token_once(self):
        env = {"LAZADA_VIDEO_LOOKUP_ENABLED": "true", "SELLCENTER_SERVICE_TOKEN": "svc_test",
               "LAZADA_CHAT_APP_SECRET": "secret"}
        token = {"success": True, "seller_id": "1", "app_key": "145941", "access_token": "tok",
                 "api_host": "https://api.lazada.co.th/rest", "expire_at": 4_102_444_800}
        lazada_video._token_cache.clear()
        with patch.dict(os.environ, env), patch.object(lazada_video, "_get_json", side_effect=[
                token, {"code": "IllegalAccessToken"}, token, {"code": "0", "video_url": PLAYBACK}]) as get:
            self.assertEqual(lazada_video.resolve_video_url("9", "1"), PLAYBACK)
        self.assertEqual(get.call_count, 4)

    def test_missing_secrets_skip_the_lookup(self):
        lazada_video._token_cache.clear()
        with patch.dict(os.environ, {"LAZADA_VIDEO_LOOKUP_ENABLED": "true"}, clear=True), \
             patch.object(lazada_video, "_get_json") as get:
            self.assertIsNone(lazada_video.resolve_video_url("9", "1"))
        get.assert_not_called()


class LazadaEngineTests(unittest.TestCase):
    def store(self):
        store = SupabaseStore(url="https://example.supabase.co", publishable_key="test")
        catalog = {"name": "Model A", "description": "ข้อมูลรุ่น", "source": {"file": "shop.xlsx"}}

        def read_kb(path):
            if path.startswith("kb_version?"):
                return [{"version": 1}]
            if path.startswith("platforms?"):
                return [{"p_id": 2, "code": "lazada"}]
            if path.startswith("shopnames?"):
                return [{"s_id": 2, "p_id": 2, "shop_id": "100674752181", "code_81": "LzAlias", "shop_name": "Shop"}]
            if path.startswith("shop_files?"):
                return [{"s_id": 2, "shop_id": "100674752181", "file_name": "shop.xlsx"}]
            if path.endswith("offset=0") and path.startswith("bot_products?"):
                return [catalog]
            return []

        store._request = read_kb
        return store

    def answer(self, payload, product_ids=None):
        messages = MagicMock()
        messages.find_one.return_value = {"raw_payload": payload}
        review = MagicMock()
        review.answer.return_value = {"answer": "ตอบแล้ว", "status": "answered", "sources": []}
        request = main.LegacyEngineAnswerRequest(conversation_id="lz_1_2", message_id="lz_msg_1",
                                                platform="lazada", shop_id="100674752181")
        with patch.dict(os.environ, {"LEGACY_ENGINE_TOKEN": "t" * 40}), \
             patch.object(main, "store", self.store()), \
             patch.object(main, "ProductChatEngine", return_value=review), \
             patch.object(legacy_data, "_message_collection", return_value=messages), \
             patch.object(legacy_data, "get_conversation", return_value={"customer_id": "buyer"}), \
             patch.object(legacy_data, "history_for_conversation", return_value=[]), \
             patch.object(legacy_data, "product_identities_by_ids", return_value=product_ids or {}) as products, \
             patch.object(main, "_describe_legacy_media", return_value=["ภาพปกคลิป"]) as vision:
            response = main.legacy_engine_answer(request, authorization=f"Bearer {'t' * 40}")
        return response, review, products, vision

    def test_seller_broadcast_gets_no_reply_without_calling_the_model(self):
        response, review, _, _ = self.answer(lazada_payload("200016", {"txt": "โปร", "topic": "Seller Engagement"}))
        review.answer.assert_not_called()
        self.assertEqual((response["answer"], response["source"], response["handoff_required"]),
                         ("", "no_reply", False))

    def test_product_card_looks_up_the_lazada_item(self):
        response, review, products, _ = self.answer(
            lazada_payload("10006", {"itemId": "4567890123", "title": "Model A Black"}),
            {"4567890123": {"name": "Model A"}})
        self.assertEqual(products.call_args.args[:2], (["4567890123"], "LzAlias"))
        self.assertEqual(products.call_args.kwargs, {"platform": "lazada"})
        review.answer.assert_called_once()

    def test_video_cover_reaches_vision(self):
        _, _, _, vision = self.answer(lazada_payload("6", {"imgUrl": COVER, "videoId": "1"}))
        self.assertEqual(vision.call_args.args[0][0]["url"], COVER)


class LazadaHistoryTests(unittest.TestCase):
    def test_history_skips_seller_broadcasts(self):
        rows = [
            {"message_id": "lz_msg_1", "role": "user", "platform": "lazada",
             "raw_payload": lazada_payload("200016", {"txt": "โปร", "topic": "Seller Engagement"})},
            {"message_id": "lz_msg_2", "role": "user", "platform": "lazada",
             "raw_payload": lazada_payload("1", {"txt": "สวัสดีครับ"}), "text": "สวัสดีครับ"},
        ]
        with patch.object(legacy_data, "_message_rows", return_value=rows), \
             patch.object(legacy_data, "_shadow_rows", return_value=[]):
            history = legacy_data.history_for_conversation("lz_1_2", "1", "lazada", "Shop")
        self.assertEqual([turn["content"] for turn in history if turn["role"] == "user"], ["สวัสดีครับ"])

    def test_message_list_shows_seller_broadcast_as_shop_message(self):
        row = {"message_id": "lz_msg_1", "role": "user", "platform": "lazada", "text": "โปร",
               "raw_payload": lazada_payload("200016", {"txt": "โปร", "topic": "Seller Engagement"})}
        formatted = legacy_data._format_message(row, "Shop", {}, {}, "lz_1_2", "1", "lazada")
        self.assertEqual(formatted["role"], "assistant")


if __name__ == "__main__":
    unittest.main()
