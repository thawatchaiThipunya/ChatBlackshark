import unittest

from backend.app.product_identity import match_catalog_product, match_catalog_products


class ProductIdentityTests(unittest.TestCase):
    def test_one_item_id_can_expose_every_kb_model(self):
        products = [
            {"name": "GS3 Ultra", "item_ids": [26893612033]},
            {"name": "GS3 Ultra Refined", "item_ids": [26893612033]},
        ]
        self.assertEqual(match_catalog_products("", products, 26893612033),
                         ["GS3 Ultra", "GS3 Ultra Refined"])

    def test_bundle_title_resolves_both_products(self):
        products = [{"name": "CUKTECH AD1404T"}, {"name": "CUKTECH CTC620P"}]
        self.assertEqual(set(match_catalog_products("CUKTECH AD1404T + CTC620P", products)),
                         {"CUKTECH AD1404T", "CUKTECH CTC620P"})

    def test_slash_separates_two_documented_model_codes_but_not_specifications(self):
        products = [{"name": "CUKTECH AD1404U"}, {"name": "CUKTECH AD1404T"}]
        listing = "CUKTECH GaN3 AD1404U / AD1404T 140W จ่ายไฟ 3x USB-C / 1x USB-A"
        self.assertEqual(match_catalog_products(listing, products),
                         ["CUKTECH AD1404U", "CUKTECH AD1404T"])
        # The slash between specifications is not a bundle; the one model code names the listing.
        self.assertEqual(match_catalog_products("CUKTECH AD1404T 2x USB-C / USB-A", products),
                         ["CUKTECH AD1404T"])

    def test_long_marketplace_title_matches_unique_kb_model_alias(self):
        products = [{
            "name": "Black Shark PureLoop",
            "description": "ชื่อรุ่นสินค้าย่อ: PureLoop\nติดตามสุขภาพ 24 ชั่วโมง",
        }]
        listing_title = (
            "(NewArrival) Black Shark PureLoop Smart Health Tracker "
            "สายรัดข้อมืออัจฉริยะ ติดตามสุขภาพ 24 ชม. ใช้งานได้ 14 วัน -1Y"
        )

        self.assertEqual(match_catalog_product(listing_title, products), "Black Shark PureLoop")

    def test_item_id_maps_to_exact_kb_product_when_title_is_unhelpful(self):
        products = [{"name": "Black Shark GS3 Smartwatch Charger", "item_ids": [46057699735]}]

        self.assertEqual(
            match_catalog_product("(NewArrival) Official store charger listing", products, item_id="46057699735"),
            "Black Shark GS3 Smartwatch Charger",
        )

    def test_conflicting_item_id_does_not_override_explicit_unknown_edition(self):
        products = [
            {"name": "Black Shark S3", "description": "ชื่อรุ่นสินค้าย่อ: S3", "item_ids": [55355455002]},
            {"name": "Black Shark S3 Classic", "description": "ชื่อรุ่นสินค้าย่อ: S3 Classic"},
        ]

        self.assertIsNone(match_catalog_product(
            "Black Shark S3 Special Edition", products, item_id="55355455002"
        ))

    def test_duplicate_item_id_can_be_disambiguated_by_full_kb_title(self):
        products = [
            {"name": "Black Shark GS3 Ultra", "description": "ชื่อรุ่นสินค้าย่อ: GS3 Ultra", "item_ids": [26893612033]},
            {"name": "Black Shark GS3 Ultra (REFINED EDITION)",
             "description": "ชื่อรุ่นสินค้าย่อ: GS3 Ultra Refined Edition", "item_ids": [26893612033]},
        ]

        self.assertEqual(
            match_catalog_product("Black Shark GS3 Ultra Refined Edition", products, item_id="26893612033"),
            "Black Shark GS3 Ultra (REFINED EDITION)",
        )

    def test_spec_ampersand_does_not_make_gs3_ultra_card_look_like_a_bundle(self):
        base_description = (
            "ชื่อรุ่นสินค้าย่อ: GS3 Ultra\n"
            "มาตรฐาน MIL-STD 810H; GPS Dual-Band; กันน้ำ 5ATM และ IP69K; "
            "หน้าจอ AMOLED 60Hz; Bluetooth Calling"
        )
        refined_description = base_description.replace(
            "ชื่อรุ่นสินค้าย่อ: GS3 Ultra",
            "ชื่อรุ่นสินค้าย่อ: GS3 Ultra REFINED EDITION",
        )
        products = [
            {"name": "Black Shark GS3 Ultra", "description": base_description,
             "item_ids": [26893612033]},
            {"name": "Black Shark GS3 Ultra (REFINED EDITION)",
             "description": refined_description, "item_ids": [26893612033]},
        ]
        listing_title = (
            "Black Shark GS3 Ultra Smartwatch สมาร์ทวอทช์ GPS โทรออกได้ "
            "กันน้ำ 5ATM & IP69K มาตรฐาน MIL-STD 810H -1Y"
        )

        self.assertEqual(
            match_catalog_product(listing_title, products, item_id=26893612033),
            "Black Shark GS3 Ultra",
        )

    def test_unknown_edition_is_not_mapped_to_base_model(self):
        products = [
            {"name": "Black Shark S3", "description": "ชื่อรุ่นสินค้าย่อ: S3"},
            {"name": "Black Shark S3 Classic", "description": "ชื่อรุ่นสินค้าย่อ: S3 Classic"},
        ]

        self.assertIsNone(match_catalog_product("Black Shark S3 Special Edition", products))

    def test_composite_listing_is_not_mapped_to_only_one_component(self):
        products = [
            {"name": "Black Shark GS3", "description": "ชื่อรุ่นสินค้าย่อ: GS3"},
            {"name": "Black Shark GS3 Smartwatch Charger", "description": "ชื่อรุ่นสินค้าย่อ: GS3 Charger"},
        ]

        self.assertIsNone(match_catalog_product("Black Shark GS3 + charger bundle", products))

    def test_long_title_does_not_drop_an_unknown_model_variant(self):
        products = [{"name": "Black Shark FunCooler 4", "category": "พัดลม",
                     "description": "พัดลมเกมมิ่ง ระบายความร้อน เย็นเร็ว RGB"}]
        features = " พัดลมเกมมิ่ง ระบายความร้อน เย็นเร็ว RGB"

        self.assertEqual(match_catalog_products("Black Shark FunCooler 4 Pro" + features, products), [])
        self.assertEqual(match_catalog_products("Black Shark FunCooler 4" + features, products),
                         ["Black Shark FunCooler 4"])
        # An old ID mapping must not bring the wrong model back.
        products[0]["item_ids"] = ["111"]
        self.assertEqual(match_catalog_products("Black Shark FunCooler 4 Pro" + features, products, "111"), [])

    def test_accessory_listing_is_not_the_watch_it_fits(self):
        features = " GPS AMOLED ขนาด 22mm"
        watch = {"name": "Black Shark GS3", "category": "Smart Watch", "description": "GPS AMOLED ขนาด 22mm"}
        for title in ("Black Shark GS3 Smart Watch Strap สายนาฬิกาสำรอง", "Black Shark GS3 Magnetic Strap",
                      "Black Shark GS3 Smartwatch Charger สายชาร์จ", "สายนาฬิกา Black Shark GS3"):
            with self.subTest(title=title):
                self.assertEqual(match_catalog_products(title + features, [watch]), [])
        self.assertEqual(match_catalog_products("Black Shark GS3 สมาร์ทวอทช์" + features, [watch]),
                         ["Black Shark GS3"])

    def test_accessory_words_do_not_reject_an_accessory_or_a_feature(self):
        strap = {"name": "Black Shark Genuine Leather", "category": "สายนาฬิกา", "description": "GPS AMOLED"}
        self.assertEqual(match_catalog_products("Black Shark Genuine Leather Strap GPS AMOLED", [strap]),
                         ["Black Shark Genuine Leather"])
        earbuds = {"name": "Black Shark Rokas 3", "category": "หูฟัง", "description": "Gaming RGB"}
        self.assertEqual(match_catalog_products("Black Shark Rokas 3 หูฟังไร้สาย เคสหมุนได้ Gaming RGB", [earbuds]),
                         ["Black Shark Rokas 3"])

    def test_variant_and_accessory_checks_keep_the_listed_product(self):
        cases = (
            ("ZTEC ZC321P", "pad", "ZTEC ZC321P สายชาร์จ USB-C 240W PD"),
            ("ZTEC ZH841", "USB C Hub", "ZTEC ZH841 Mini Hub USB-C 240W PD"),
            ("iSuper Dash Cam Lite Plus", "กล้องติดรถยนต์", "iSuper Dash Cam Lite Plus / Pro 2 USB-C 240W PD"),
        )
        for name, category, title in cases:
            with self.subTest(title=title):
                product = {"name": name, "category": category, "description": "USB-C 240W PD"}
                self.assertEqual(match_catalog_products(title, [product]), [name])

    def test_full_accessory_name_beats_the_watch_name_inside_it(self):
        products = [
            {"name": "Black Shark GS3", "category": "Smart Watch", "description": "GPS AMOLED"},
            {"name": "Black Shark GS3 Smartwatch Charger", "category": "สายชาร์จ", "description": "สายชาร์จ"},
        ]
        self.assertEqual(match_catalog_products("Black Shark GS3 Smartwatch Charger สำหรับรุ่น GPS AMOLED", products),
                         ["Black Shark GS3 Smartwatch Charger"])

    def test_strap_for_a_longer_watch_name_is_not_the_shorter_watch(self):
        products = [
            {"name": "Black Shark GS3", "category": "smart watch", "description": "GPS AMOLED ซิลิโคน"},
            {"name": "Black Shark GS3 Sport", "category": "smart watch", "description": "GPS AMOLED ซิลิโคน"},
        ]
        self.assertEqual(match_catalog_products("Black Shark GS3 Sport Silicone Strap GPS AMOLED ซิลิโคน", products), [])

    def test_case_for_long_named_earbuds_is_not_the_earbuds(self):
        products = [
            {"name": "iSuper Evo Buds ANC", "category": "หูฟัง", "description": "Bluetooth ANC"},
            {"name": "iSuper Evo Buds ANC Compact", "category": "หูฟัง", "description": "Bluetooth ANC"},
        ]
        self.assertEqual(match_catalog_products("เคสหูฟัง ใช้สำหรับรุ่น iSuper Evo Buds ANC Compact Bluetooth", products), [])


if __name__ == "__main__":
    unittest.main()
