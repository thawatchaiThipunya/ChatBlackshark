"""A card sells the KB models its variations and title name, however the shop writes them."""
from unittest.mock import patch

import pytest

from backend.app import legacy_data, main

SCOPE = {"platform": "shopee", "shop_id": "1", "shop_name": "Shop A"}


def kb(name, brand, category="", description=""):
    return {"name": name, "brand": brand, "category": category, "description": description}


def resolve(title, labels, products, chosen=None, **kwargs):
    identity = {"item_id": "9", "name": title, "models": {str(n): label for n, label in enumerate(labels)}}
    details = {}
    with patch.object(legacy_data, "shop_alias_is_unique", return_value=True), \
            patch.object(legacy_data, "product_identities_by_ids", return_value={"9": identity}):
        rows, _ = main._resolve_shop_cards(
            SCOPE, "Shop A", ["9"], [""], products, details=details,
            model_ids=[str(labels.index(chosen))] if chosen else None, **kwargs)
    return [row["product_name"] for row in rows], details.get("variant_options", {}).get("9")


GS3 = kb("Black Shark GS3", "Black Shark", "สมาร์ทวอทช์")
GS3_ULTRA = kb("Black Shark GS3 Ultra", "Black Shark", "สมาร์ทวอทช์")
AD652S = kb("CUKTECH AD652S", "CUKTECH", "หัวชาร์จ")
AD902S = kb("CUKTECH AD902S 90W Gan Air Charger", "CUKTECH", "หัวชาร์จ")
A18T = kb("CUKTECH A18T", "CUKTECH", "หัวชาร์จ")
CL315P = kb("CUKTECH CL315P", "CUKTECH", "สายชาร์จ")


def test_every_model_sold_as_a_variation_is_found_even_when_the_title_matches_one():
    names, _ = resolve("Black Shark GS3 / GS3 Ultra สมาร์ทวอทช์ คุยโทรศัพท์ได้",
                       ["GS3 (Green)", "GS3 Ultra (Black)🆕"], [GS3, GS3_ULTRA])
    assert sorted(names) == ["Black Shark GS3", "Black Shark GS3 Ultra"]


def test_kb_name_with_a_description_after_the_model_code_is_found():
    names, _ = resolve("CUKTECH AD902S AVS 90W / AD652S 65W หัวชาร์จ USB-C 2 พอร์ต",
                       ["AD652S ดำ (ขาแบน)", "AD902S ดำ (ขาแบน)", "AD654T ขาว (ขากลม)"], [AD652S, AD902S])
    assert sorted(names) == ["CUKTECH AD652S", "CUKTECH AD902S 90W Gan Air Charger"]


@pytest.mark.parametrize("title,product", [
    ("iSUPER SoundActiv Swim หูฟังว่ายน้ำ / หูฟังวิ่ง", kb("iSUPER Sound Activ Swim", "iSUPER", "หูฟัง")),
    ("Lagenio Watch Phone K9 Ai สมาร์ทวอทช์เด็ก", kb("Lagenio K 9", "Lagenio", "นาฬิกาเด็ก")),
    ("IMILAB C30 Dual กล้องวงจรปิด 2 เลนส์ คมชัด 3K", kb("IMILAB C30 Dual", "IMILAB", "กล้องวงจรปิด")),
    ("IMILAB C21 (GB V.) กล้องวงจรปิด wifi", kb("IMILAB C21 (GB V.) Xiaomi Home Ver.", "IMILAB", "กล้องวงจรปิด")),
])
def test_spacing_and_kb_notes_do_not_hide_the_model(title, product):
    assert resolve(title, ["Black", "Blue"], [product])[0] == [product["name"]]


def test_model_the_kb_does_not_have_is_not_answered_with_its_neighbour():
    zl311 = kb("ZTEC ZL311", "ZTEC", "สายชาร์จ")
    names, options = resolve("ZTEC ZL311P / ZL341 สายชาร์จ USB-C to Lightning",
                             ["ZL311P ดำ 1.5 เมตร", "ZL311/341 ขาว1เมตร"], [zl311])
    assert names == [] and options is None


def test_kb_row_named_only_after_its_brand_matches_no_card():
    assert resolve("Xiaomi Redmi Buds 6 Play หูฟังไร้สาย", ["Black"],
                   [kb("Xiaomi", "Xiaomi", "กล้องวงจรปิด", "หูฟังไร้สาย Bluetooth Redmi Buds")])[0] == []


def test_same_product_on_two_kb_rows_uses_the_row_with_more_facts():
    products = [kb("CUKTECH WPB100P (Powerbank)", "CUKTECH", "powerbank", "10000 mAh"),
                kb("CUKTECH WPB100P", "CUKTECH", "powerbank", "10000 mAh ชาร์จไร้สาย 25W พร้อมสเปกพอร์ตครบ")]
    assert resolve("CUKTECH WPB100P Powerbank มาตรฐาน CCC", ["WPB100P เทา"], products)[0] == ["CUKTECH WPB100P"]


def test_exact_model_wins_over_an_edition_that_shares_its_code():
    products = [kb("Kieslect AI Smartwatch Elite2 Noir Edition", "Kieslect"), kb("Kieslect Elite2", "Kieslect")]
    assert resolve("Kieslect AI Smartwatch Elite2 สมาร์ทวอทช์", ["Black"], products)[0] == ["Kieslect Elite2"]


def test_chosen_bundle_variation_is_all_the_models_in_it():
    names, _ = resolve("CUKTECH AD652S / A18T หัวชาร์จ", ["AD652S ดำ", "A18T + CL315P ขาว"],
                       [AD652S, A18T, CL315P], chosen="A18T + CL315P ขาว")
    assert names == ["CUKTECH A18T", "CUKTECH CL315P"]


def test_add_on_named_inside_a_variation_does_not_replace_the_listed_product():
    products = [kb("iSuper Dash Cam Pro 2", "iSUPER", "กล้องติดรถยนต์"), kb("iSuper Hardware Kit", "iSUPER", "อุปกรณ์")]
    label = "เฉพาะกล้องหน้า,เพิ่ม Hardware Kit"
    for chosen in (None, label):
        assert resolve("iSUPER Dash Cam Pro 2 กล้องติดรถยนต์ 4K", [label], products, chosen=chosen)[0] == [
            "iSuper Dash Cam Pro 2"]


def test_versions_that_share_a_code_are_each_listed_once():
    products = [kb(f"CUKTECH PB200U Ver.{version}{note}", "CUKTECH", "powerbank", facts)
                for version in ("CN", "GB") for note, facts in ((" (Powerbank)", "สั้น"), ("", "สเปกเต็มทุกพอร์ต"))]
    assert resolve("CUKTECH PB200U พาวเวอร์แบงค์ 20000 mAh", ["PB200U เทา GB.V CE"], products)[0] == [
        "CUKTECH PB200U Ver.CN", "CUKTECH PB200U Ver.GB"]
