import unittest
from unittest.mock import MagicMock, patch

from backend.app import legacy_data


class MongoCommerceTests(unittest.TestCase):
    def test_customer_order_lookup_requires_ownership_in_the_query(self):
        with patch.object(legacy_data, "_orders_collection") as orders:
            orders.return_value.find_one.return_value = None
            self.assertIsNone(legacy_data.find_order_by_id("tiktok", "Shop A", "123", customer_id="buyer"))
            self.assertEqual(orders.return_value.find_one.call_args.args[0],
                             {"shopname": "Shop A", "id": "123", "user_id": "buyer"})
            orders.reset_mock()
            self.assertIsNone(legacy_data.find_order_by_id("lazada", "Shop A", "123", customer_id="buyer"))
            orders.assert_not_called()

    def test_product_card_lookup_uses_platform_listing_id_and_exact_shop(self):
        cases = (
            ("shopee", "ShpProducts", {"item_id": 123, "item_name": "Model A"}, "item_id"),
            ("tiktok", "TikProducts", {"id": "00123", "title": "Model A"}, "id"),
            ("lazada", "OpenLazadaProducts", {"item_id": 123.0, "attributes": {"name": "Model A"}},
             "item_id"),
        )
        for platform, collection, listing, id_field in cases:
            with self.subTest(platform=platform), patch.dict("os.environ", {}, clear=True):
                db = MagicMock()
                products = db[collection]
                db.reset_mock()
                products.find.return_value.limit.return_value = [listing]
                with patch.object(legacy_data, "_commerce_db", return_value=db):
                    results = legacy_data.product_identities_by_ids(["00123"], "Shop A", platform=platform)
                db.__getitem__.assert_called_once_with(collection)
                query = products.find.call_args.args[0]
                self.assertEqual(query["shopname"], "Shop A")
                self.assertIn("00123", query[id_field]["$in"])
                self.assertEqual(123 in query[id_field]["$in"], platform != "tiktok")
                item_id = "00123" if platform == "tiktok" else "123"
                self.assertEqual(results, {item_id: {"item_id": item_id, "name": "Model A"}})

    def test_order_lookup_uses_platform_order_id_type_and_exact_shop(self):
        cases = (
            ("shopee", "ShpOrders", {"shopname": "Shop A", "order_sn": "00123"}, "order_status"),
            ("tiktok", "TikOrders", {"shopname": "Shop A", "id": "00123"}, "status"),
            ("lazada", "OpenLazadaOrders", {"ShopName": "Shop A", "order_id": 123}, "statuses"),
        )
        for platform, collection, query, status_field in cases:
            with self.subTest(platform=platform), patch.dict("os.environ", {}, clear=True):
                db = MagicMock()
                orders = db[collection]
                db.reset_mock()
                listing = {"item_id": 123, "item_name": "Model A"}
                doc = {**query, status_field: "ready"}
                if platform == "shopee":
                    doc["item_list"] = [listing]
                elif platform == "tiktok":
                    doc["line_items"] = [{"product_id": "123", "product_name": "Model A"}]
                else:
                    db["OpenLazadaOrderItems"].find.return_value.limit.return_value = [{"name": "Model A"}]
                    db.reset_mock()
                orders.find_one.return_value = doc
                with patch.object(legacy_data, "_commerce_db", return_value=db):
                    order = legacy_data.find_order_by_id(platform, "Shop A", "00123")
                self.assertEqual(db.__getitem__.call_args_list[0].args, (collection,))
                self.assertEqual(orders.find_one.call_args.args[0], query)
                self.assertEqual(order, {"order_id": "123" if platform == "lazada" else "00123",
                                         "status": "ready",
                                         "items": [{"item_id": "" if platform == "lazada" else "123",
                                                    "name": "Model A"}]})
                if platform == "lazada":
                    items = db["OpenLazadaOrderItems"]
                    self.assertEqual(items.find.call_args.args[0], {"order_id": 123, "ShopName": "Shop A"})
