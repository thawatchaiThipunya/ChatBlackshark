"""Cards whose listing names one KB model code, or sells several KB models as variations."""
from unittest.mock import patch

from backend.app import legacy_data, main
from backend.app.chat_inputs import normalize_chat_input
from backend.app.product_identity import match_catalog_product

SCOPE = {"platform": "shopee", "shop_id": "1", "shop_name": "Shop A"}
HA716T = {"name": "CUKTECH HA716T", "category": "หัวชาร์จ", "description": "หัวชาร์จ 20W"}
HA716C = {"name": "CUKTECH HA716C", "category": "หัวชาร์จ", "description": "หัวชาร์จ 20W"}
A18T = {"name": "CUKTECH A18T", "category": "หัวชาร์จ", "description": "หัวชาร์จ 18W"}
COMBINED = {"item_id": "123", "name": "CUKTECH (รวมอุปกรณ์ชาร์จ) หัวชาร์จ สายชาร์จ สำหรับ iPad",
            "models": {"8": "A18T ขาว (ขากลม)", "9": "HA716C เทา (ขาแบน)", "7": "สายชาร์จ 1 เมตร"}}


def resolve(identity, **kwargs):
    with patch.object(legacy_data, "shop_alias_is_unique", return_value=True), \
            patch.object(legacy_data, "product_identities_by_ids", return_value={identity["item_id"]: identity}):
        return main._resolve_shop_cards(SCOPE, "Shop A", [identity["item_id"]], [""],
                                        [HA716T, HA716C, A18T], **kwargs)


def test_long_title_with_one_kb_model_code_resolves_without_description_support():
    title = ("CUKTECH HA716T 20W GaN หัวชาร์จสำหรับ iPhone รองรับเทคโนโลยี PD "
             "ระบบความปลอดภัยถึง 7 ชั้น")
    assert match_catalog_product(title, [HA716T, HA716C]) == "CUKTECH HA716T"


def test_model_code_followed_by_a_variant_word_stays_unresolved():
    products = [{"name": "Dreame L10s", "category": "หุ่นยนต์ดูดฝุ่น"}]
    assert match_catalog_product("Dreame L10s Ultra หุ่นยนต์ดูดฝุ่น ถูพื้น", products) is None


def test_model_code_inside_an_accessory_listing_stays_unresolved():
    products = [{"name": "Kieslect KS2E", "category": "นาฬิกา"}]
    assert match_catalog_product("สายนาฬิกา Kieslect KS2E ซิลิโคน นิ่ม", products) is None


def test_two_kb_model_codes_in_one_title_stay_unresolved():
    assert match_catalog_product("CUKTECH HA716T เทียบ HA716C หัวชาร์จ", [HA716T, HA716C]) is None


def test_variation_card_model_id_picks_the_chosen_kb_model():
    rows, unresolved = resolve(COMBINED, model_ids=["9"])
    assert [row["product_name"] for row in rows] == ["CUKTECH HA716C"]
    assert unresolved == []


def test_customer_text_picks_one_model_sold_by_the_card():
    rows, unresolved = resolve(COMBINED, customer_text="HA716C ใช้กับ iPad ได้ไหมครับ")
    assert [row["product_name"] for row in rows] == ["CUKTECH HA716C"]
    assert unresolved == []


def test_customer_text_naming_a_model_the_card_does_not_sell_is_ignored():
    rows, unresolved = resolve(COMBINED, customer_text="HA716T ใช้กับ iPad ได้ไหมครับ")
    assert rows == []
    assert unresolved == ["123"]


def test_unresolved_combined_card_reports_its_kb_variants_and_that_mongo_found_it():
    details = {}
    rows, unresolved = resolve(COMBINED, details=details)
    assert rows == [] and unresolved == ["123"]
    assert details["identified"] == {"123"}
    assert details["variant_options"] == {"123": ["CUKTECH A18T", "CUKTECH HA716C"]}


def test_variation_card_payload_keeps_the_chosen_model_id():
    event = normalize_chat_input({"message_type": "variation_card", "content": {
        "product_id": 25064823709, "shop_id": 1191420560, "model_id": 233684378779}})
    assert event.item_ids == ("25064823709",)
    assert event.metadata["card_model_ids"] == {"25064823709": "233684378779"}


def test_shopee_identity_lookup_returns_variation_names():
    class Cursor(list):
        def limit(self, _count):
            return self

    class Collection:
        projection = None

        def find(self, _query, projection):
            Collection.projection = projection
            return Cursor([{"item_id": 123, "item_name": "Combined",
                            "model": [{"model_id": 9, "model_name": "HA716C เทา"}, {"model_name": "no id"}]}])

    with patch.object(legacy_data, "_products_collection", return_value=Collection()):
        found = legacy_data.product_identities_by_ids(["123"], "Shop A")
    assert found == {"123": {"item_id": "123", "name": "Combined", "models": {"9": "HA716C เทา"}}}
    assert Collection.projection["model.model_id"] == 1 and Collection.projection["model.model_name"] == 1


def test_reason_names_a_found_listing_that_matches_no_kb_product():
    assert main._unresolved_card_reason(["123"], {"123"}) == "card_not_in_shop_kb"
    assert main._unresolved_card_reason(["123", "456"], {"123"}) == "item_id_not_found"
    assert main._unresolved_card_reason([], set()) == "card_not_in_shop_kb"


def test_card_only_combined_listing_asks_which_model():
    reply = main._variant_choice_reply(["CUKTECH A18T", "CUKTECH HA716C"], ["123"])
    assert reply["handoff_required"] is False
    assert reply["reason"] == "product_card_variant_choice"
    assert "CUKTECH A18T" in reply["answer"] and "CUKTECH HA716C" in reply["answer"]
    assert reply["variant_options"] == ["CUKTECH A18T", "CUKTECH HA716C"]


def test_title_with_a_second_kb_model_code_outside_its_aliases_stays_unresolved():
    products = [{"name": "CUKTECH AD652S", "category": "หัวชาร์จ"},
                {"name": "CUKTECH AD902S 90W Gan Air Charger", "category": "หัวชาร์จ"}]
    assert match_catalog_product("CUKTECH AD902S AVS 90W / AD652S 65W หัวชาร์จ USB-C", products) is None


def test_slash_joined_codes_do_not_pick_the_one_the_kb_happens_to_list():
    products = [{"name": "ZTEC ZA251", "category": "หัวชาร์จ"}]
    assert match_catalog_product("ZTEC ZA201 / ZA251 Adapter GaN 25W หัวชาร์จเร็ว", products) is None


def test_one_code_shared_by_two_kb_models_is_offered_as_a_choice():
    products = [{"name": "CUKTECH AD1204U ขาปลั๊กกลม"}, {"name": "CUKTECH AD1204U ขาปลั๊กแบน"}]
    identity = {"item_id": "5", "name": "CUKTECH AD1204U หัวชาร์จ 120W 4 พอร์ต"}
    details = {}
    with patch.object(legacy_data, "shop_alias_is_unique", return_value=True), \
            patch.object(legacy_data, "product_identities_by_ids", return_value={"5": identity}):
        rows, _ = main._resolve_shop_cards(SCOPE, "Shop A", ["5"], [""], products, details=details)
    assert rows == []
    assert details["variant_options"]["5"] == ["CUKTECH AD1204U ขาปลั๊กกลม", "CUKTECH AD1204U ขาปลั๊กแบน"]


def test_chosen_variation_without_a_kb_model_does_not_ask_which_model():
    details = {}
    identity = {**COMBINED, "models": {**COMBINED["models"], "6": "ZL311P ขาว"}}
    rows, unresolved = resolve(identity, model_ids=["6"], details=details)
    assert rows == [] and unresolved == ["123"]
    assert "variant_options" not in details


def test_bundle_title_naming_one_kb_code_stays_unresolved():
    products = [{"name": "CUKTECH AL870", "category": "สายชาร์จ"}]
    for title in ("ZMI HA716 + AL870 + QB817 Special Set for iPhone",
                  "ZMI HA722 หัวชาร์จ 30W กับ ZMI AL870 สายชาร์จ Type C"):
        assert match_catalog_product(title, products) is None
    assert match_catalog_product("CUKTECH AL870 สายชาร์จ ใช้ได้กับ iPhone ทุกรุ่น", products) == "CUKTECH AL870"


def test_specification_slashes_and_plus_signs_do_not_make_a_bundle():
    products = [{"name": "CUKTECH PB200N", "category": "แบตสำรอง"}]
    assert match_catalog_product("CUKTECH AURA PB200N แบตสำรอง CE / CCC ชาร์จเร็ว 20000 mAh", products) == "CUKTECH PB200N"
    assert match_catalog_product("CUKTECH AURA PB200N แบตสำรอง USB-C 30W + USB-A 33W", products) == "CUKTECH PB200N"
