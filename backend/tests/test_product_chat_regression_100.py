"""100-question live intent regression corpus.

Run the live cases with RUN_LIVE_PRODUCT_REGRESSION=1. Normal pytest runs keep
the corpus contract test and skip provider calls.
"""

import os
from pathlib import Path

import pytest


def _case(case_id, shop, question, intent, *tags, **checks):
    return {"id": case_id, "shop": shop, "question": question, "intent": intent,
            "tags": set(tags), "checks": checks}


CASES = [
    _case("c01", "cuktech", "มีหัวชาร์จ AVS ไหมครับ", "product_search", "protocol", "charger", no_brand=True, needs="AVS"),
    _case("c02", "cuktech", "หัวชาร์จที่รองรับ PD 3.0 มีรุ่นไหนบ้าง", "product_search", "protocol", "charger", no_brand=True, needs="PD 3.0"),
    _case("c03", "cuktech", "มีหัวชาร์จ PD 2.0 ไหมครับ", "product_search", "protocol", "charger", no_brand=True, needs="PD 2.0"),
    _case("c04", "cuktech", "ร้านมีหัวชาร์จ PD 3.1 รุ่นไหนบ้าง", "product_search", "protocol", "charger", no_brand=True, needs="PD 3.1"),
    _case("c05", "cuktech", "มีหัวชาร์จที่ใช้ MiPPS ได้ไหม", "product_search", "protocol", "charger", no_brand=True, needs="MiPPS"),
    _case("c06", "cuktech", "หัวชาร์จตัวไหนรองรับ Xiaomi HyperCharge", "product_search", "protocol", "charger", no_brand=True, needs="HyperCharge"),
    _case("c07", "cuktech", "มีรุ่นไหนรองรับ Xiaomi QC 5.0 บ้างครับ", "product_search", "protocol", "charger", no_brand=True, needs="QC 5.0"),
    _case("c08", "cuktech", "หัวชาร์จรองรับ QC 3.0 มีไหม", "product_search", "protocol", "charger", no_brand=True, needs_any=["QC 3.0", "Quick Charge 3.0"]),
    _case("c09", "cuktech", "มีหัวชาร์จที่รองรับ PPS ไหมครับ", "product_search", "protocol", "charger", no_brand=True, needs="PPS"),
    _case("c10", "cuktech", "มีหัวชาร์จที่รองรับ UFCS รุ่นไหน", "product_search", "protocol", "charger", no_brand=True, needs="UFCS"),
    _case("c11", "cuktech", "มีหัวชาร์จที่รองรับ SCP หรือเปล่าครับ", "product_search", "protocol", "charger", no_brand=True, needs="SCP"),
    _case("c12", "cuktech", "หัวชาร์จของร้านมี AFC ไหม", "product_search", "protocol", "charger", no_brand=True, needs="AFC"),
    _case("c13", "cuktech", "มีหัวชาร์จ GaN กี่วัตต์บ้าง", "product_search", "protocol", "charger", no_brand=True, needs="GaN"),
    _case("c14", "cuktech", "ขอหัวชาร์จ 120W มีรุ่นอะไรบ้าง", "product_search", "charger", no_brand=True, needs="120W"),
    _case("c15", "cuktech", "อยากได้หัวชาร์จหลายพอร์ตที่จ่ายพร้อมกันได้ มีไหม", "product_search", "charger", no_brand=True),
    _case("c16", "cuktech", "AD902S รองรับ AVS หรือไม่", "product_info", "protocol", "charger", no_brand=True, needs="AVS"),
    _case("c17", "cuktech", "AD1003 รองรับ MiPPS กี่วัตต์ครับ", "product_info", "protocol", "charger", no_brand=True, needs="MiPPS"),
    _case("c18", "cuktech", "AD1204U รองรับ PD 3.0 ไหม", "product_info", "protocol", "charger", no_brand=True, needs="PD 3.0"),
    _case("c19", "cuktech", "หัวชาร์จ CUKTECH ตัวไหนมีช่อง USB-C สองช่อง", "product_search", "charger", needs="USB-C"),
    _case("c20", "cuktech", "เทียบกำลังไฟ AD1404T กับ AD1204U ให้หน่อย", "comparison", "charger", no_brand=True),
    _case("c21", "cuktech", "AD1204U ใช้ชาร์จ Samsung S22 Ultra ได้ไหมครับ", "compatibility", "charger_compatibility"),
    _case("c22", "cuktech", "AD1204U ชาร์จ Samsung S22 Ultra แบบเร็วได้กี่วัตต์", "compatibility", "charger_compatibility", "handoff"),
    _case("c23", "cuktech", "AD1204U ใช้กับ Samsung S25 Ultra ได้หรือไม่", "compatibility", "charger_compatibility"),
    _case("c24", "cuktech", "หัวชาร์จ CUKTECH ใช้กับ OPPO Reno 13F ได้ไหม", "compatibility", "charger_compatibility"),
    _case("c25", "cuktech", "OPPO Reno 13F ใช้ AD1204U แล้วชาร์จเร็วเต็มกำลังไหม", "compatibility", "charger_compatibility", "handoff"),
    _case("c26", "cuktech", "ขอหัวชาร์จชาร์จ Mi 17 Ultra ได้ fast charge เต็มกำลัง มีรุ่นไหน", "product_search", "charger", "charger_compatibility", "handoff", no_brand=True),
    _case("c27", "cuktech", "AD1003 ใช้ชาร์จ Xiaomi Mi 17 Ultra ได้ไหมครับ", "compatibility", "charger_compatibility", "handoff"),
    _case("c28", "cuktech", "หัวชาร์จ AD1204U ใช้กับ MacBook Air M4 ได้ไหม", "compatibility", "charger_compatibility"),
    _case("c29", "cuktech", "หัวชาร์จ USB-C ของร้านใช้กับ iPhone 17 ได้ไหม", "compatibility", "charger_compatibility"),
    _case("c30", "cuktech", "AD1204U ใช้กับ iPad Pro USB-C ได้หรือเปล่า", "compatibility", "charger_compatibility"),
    _case("c31", "cuktech", "หัวชาร์จ PD ใช้กับมือถือ Samsung รุ่นใหม่ได้ไหม", "compatibility", "charger_compatibility"),
    _case("c32", "cuktech", "AD1404T ชาร์จ Xiaomi ผ่านช่อง USB-C ได้ไหม", "compatibility", "charger_compatibility"),
    _case("c33", "cuktech", "AD1204U ใช้กับ Samsung S22 Ultra และ OPPO Reno 13F ได้ไหม", "compatibility", "charger_compatibility"),
    _case("c34", "cuktech", "Powerbank PB200U ชาร์จโน้ตบุ๊ก USB-C ได้ไหม", "compatibility", "charger_compatibility"),
    _case("c35", "cuktech", "สาย CTC620P ใช้กับหัวชาร์จ AD1404T ได้ไหม", "compatibility", "charger_compatibility"),
    _case("c36", "cuktech", "สาย CTC620P รองรับกระแสสูงสุดกี่แอมป์", "product_info", "product_spec", needs_any=["กระแส", "current", "amp"]),
    _case("c37", "cuktech", "สาย C2C515 ยาวกี่เมตรและหัวต่อเป็นแบบไหน", "product_info", "product_spec"),
    _case("c38", "cuktech", "Powerbank PB200U ความจุเท่าไหร่", "product_info", "product_spec"),
    _case("c39", "cuktech", "PB200U จ่ายไฟออกช่อง USB-C ได้สูงสุดเท่าไร", "product_info", "product_spec"),
    _case("c40", "cuktech", "PB200N มีสายชาร์จติดตัวมาให้หรือไม่", "product_info", "product_spec"),
    _case("c41", "cuktech", "AD1404T ช่อง USB-C1 จ่ายไฟได้กี่วัตต์", "product_info", "product_spec"),
    _case("c42", "cuktech", "AD1204U มีช่องเสียบและกำลังจ่ายแต่ละช่องเท่าไหร่", "product_info", "product_spec"),
    _case("c43", "cuktech", "AD1203P มีขาปลั๊กแบนหรือขาปลั๊กกลมบ้าง", "product_info", "product_spec", "charger"),
    _case("c44", "cuktech", "หัวชาร์จ AD653W ขนาดกับน้ำหนักเท่าไหร่", "product_info", "product_spec"),
    _case("c45", "cuktech", "P23 ชาร์จตัวเองเข้าทางพอร์ตไหนได้บ้าง", "product_info", "product_spec"),
    _case("c46", "cuktech", "มีพาวเวอร์แบงก์ 20000mAh รุ่นไหนบ้าง", "product_search", "category_search"),
    _case("c47", "cuktech", "ร้านมีพาวเวอร์แบงก์ไร้สายไหม", "product_search", "category_search"),
    _case("c48", "cuktech", "มีหัวชาร์จในรถแบบมีสายดึงเก็บได้ไหม", "product_search", "category_search"),
    _case("c49", "cuktech", "หาสาย USB-C to USB-C รองรับ 6A ให้หน่อย", "product_search", "category_search"),
    _case("c50", "cuktech", "ส่งการ์ด AD1404T มาแล้ว หาสายชาร์จใช้กับหัวนี้มีแนะนำไหมครับ", "product_search", "category_search", "charger_compatibility", card_product="AD1404T"),
    _case("c51", "cuktech", "มีหัวชาร์จแบรนด์ Anker ไหมครับ", "product_search", "outside_brand", brand="Anker"),
    _case("c52", "cuktech", "ร้านมีสายชาร์จ UGREEN หรือเปล่า", "product_search", "outside_brand", brand="UGREEN"),
    _case("c53", "cuktech", "ขอรายชื่อเครื่องบันทึกเสียง PLAUD รุ่นที่มีในร้านหน่อย", "product_search", "brand_availability", brand="PLAUD"),
    _case("c54", "cuktech", "อยากได้หัวชาร์จยี่ห้ออื่นที่ไม่ใช่ CUKTECH", "product_search", "brand_alternative"),
    _case("c55", "cuktech", "หัวชาร์จ ZMI มีรุ่นไหนบ้าง", "product_search", "brand_availability", brand="ZMI"),
    _case("c56", "cuktech", "ร้าน Black Shark มีนาฬิการุ่นไหนที่มี GPS บ้างครับ", "out_of_scope", "other_store", shop_scope="other_store", intent_any=["out_of_scope", "product_search"]),
    _case("c57", "cuktech", "ร้าน Xiaomi Official มีหัวชาร์จที่รองรับ HyperCharge ไหม", "product_search", "other_store", shop_scope="other_store"),
    _case("c58", "cuktech", "AD1204U รองรับ Xiaomi Mi 17 Ultra ชาร์จเร็วเต็มกำลังไหม", "compatibility", "no_evidence", "charger_compatibility", "handoff"),
    _case("c59", "cuktech", "หัวชาร์จรุ่นไหนรองรับอุปกรณ์ที่ใช้โปรโตคอล XYZ-77", "product_search", "no_evidence", "handoff", no_brand=True),
    _case("c60", "cuktech", "AD1204U ใช้กับมือถือทั่วไปได้ไหมและรองรับ fast charge หรือไม่", "compatibility", "charger_compatibility", "handoff"),

    _case("b01", "blackshark", "หานาฬิกาที่มี GPS ในตัวให้หน่อย", "product_search", "watch_feature", "non_charging", no_brand=True, needs="GPS"),
    _case("b02", "blackshark", "Black Shark GS3 รองรับ GPS ไหม", "product_info", "watch_feature", "non_charging", needs="GPS"),
    _case("b03", "blackshark", "Black Shark Run มี GPS ในตัวหรือเปล่า", "product_info", "watch_feature", "non_charging", needs="GPS"),
    _case("b04", "blackshark", "GS3 Ultra รองรับดาวเทียมนำทางระบบไหนบ้าง", "product_info", "watch_feature", "non_charging", needs_any=["GPS", "ดาวเทียม"]),
    _case("b05", "blackshark", "นาฬิกาทุกรุ่นที่มี GPS ของร้านมีรุ่นอะไรบ้าง", "product_search", "watch_feature", "non_charging", no_brand=True, needs="GPS"),
    _case("b06", "blackshark", "Black Shark S3 มี GPS หรือไม่", "product_info", "watch_feature", "non_charging", needs="GPS"),
    _case("b07", "blackshark", "Black Shark A3 มี GPS ไหมครับ", "product_info", "watch_feature", "non_charging", needs="GPS"),
    _case("b08", "blackshark", "ขอนาฬิกาวิ่งที่จับ GPS ได้โดยไม่พกมือถือ", "product_search", "watch_feature", "non_charging", no_brand=True, needs="GPS"),
    _case("b09", "blackshark", "GS3 Sport มี GPS กี่เครือข่าย", "product_info", "watch_feature", "non_charging", needs="GPS"),
    _case("b10", "blackshark", "นาฬิกา GS3 ใช้ GPS นำทางได้ไหม", "product_info", "watch_feature", "non_charging", needs="GPS"),
    _case("b11", "blackshark", "Black Shark GS3 วัดอัตราการเต้นหัวใจได้หรือไม่", "product_info", "watch_spec", "non_charging"),
    _case("b12", "blackshark", "GS3 Ultra วัดออกซิเจนในเลือดได้ไหม", "product_info", "watch_spec", "non_charging"),
    _case("b13", "blackshark", "Black Shark GS3 Sport มีโหมดกีฬาอะไรบ้าง", "product_info", "watch_spec", "non_charging"),
    _case("b14", "blackshark", "GS3 กันน้ำได้ระดับไหน", "product_info", "watch_spec", "non_charging"),
    _case("b15", "blackshark", "นาฬิการุ่นไหนมีหน้าจอ AMOLED บ้าง", "product_search", "watch_feature", "non_charging", needs="AMOLED"),
    _case("b16", "blackshark", "Black Shark Run แบตเตอรี่ใช้งานได้นานกี่วัน", "product_info", "watch_spec", "non_charging"),
    _case("b17", "blackshark", "GS3 รับสายโทรศัพท์ผ่าน Bluetooth ได้ไหม", "product_info", "watch_spec", "non_charging"),
    _case("b18", "blackshark", "นาฬิกา Black Shark แจ้งเตือนข้อความจากมือถือได้หรือเปล่า", "product_info", "watch_spec", "non_charging"),
    _case("b19", "blackshark", "GS3 มีวัดการนอนและสรุปการนอนไหม", "product_info", "watch_spec", "non_charging"),
    _case("b20", "blackshark", "เปรียบเทียบ Black Shark GS3 กับ GS3 Sport เรื่อง GPS และโหมดกีฬา", "comparison", "watch_spec", "non_charging"),
    _case("b21", "blackshark", "มีสายสำหรับ Black Shark GS3 ขายแยกไหม", "spare_part", "accessory", "non_charging"),
    _case("b22", "blackshark", "สายชาร์จของ GS3 ใช้กับ GS3 Sport ได้หรือไม่", "compatibility", "accessory", "non_charging"),
    _case("b23", "blackshark", "ร้านมีสายรัดข้อมือรุ่นไหนที่ใช้กับ Black Shark S3 Classic ได้", "product_search", "accessory", "non_charging"),
    _case("b24", "blackshark", "ขอซื้อแท่นชาร์จนาฬิกา Black Shark แยกได้ไหม", "spare_part", "accessory", "non_charging"),
    _case("b25", "blackshark", "GS3 รองรับ Bluetooth เวอร์ชันอะไร", "product_info", "watch_spec", "non_charging"),
    _case("b26", "blackshark", "Black Shark S3 Classic โทรออกจากนาฬิกาได้ไหม", "product_info", "watch_spec", "non_charging"),
    _case("b27", "blackshark", "นาฬิการุ่นไหนรองรับการติดตามการนอน", "product_search", "watch_feature", "non_charging"),
    _case("b28", "blackshark", "Black Shark GT3 มีเข็มทิศหรือ altimeter ไหม", "product_info", "no_evidence", "handoff", "non_charging"),
    _case("b29", "blackshark", "มีนาฬิกาสำหรับแจ้งเตือนสุขภาพและวัดชีพจรไหม", "product_search", "watch_feature", "non_charging"),
    _case("b30", "blackshark", "แท็บเล็ต Black Shark Pad 7 Pro จอขนาดเท่าไหร่", "product_info", "tablet_spec", "non_charging"),
    _case("b31", "blackshark", "Black Shark Pad 7 รุ่น LTE ใส่ซิมได้ไหม", "product_info", "tablet_spec", "non_charging"),
    _case("b32", "blackshark", "FunCooler 5 Neo ใช้กับ iPhone รุ่นไหนได้บ้าง", "compatibility", "accessory", "non_charging"),
    _case("b33", "blackshark", "พัดลมระบายความร้อน Black Shark ปรับแรงลมได้กี่ระดับ", "product_info", "accessory", "non_charging"),
    _case("b34", "blackshark", "หูฟัง Black Shark T11 แบตเตอรี่ฟังเพลงได้นานเท่าไหร่", "product_info", "audio_spec", "non_charging"),
    _case("b35", "blackshark", "มีหูฟัง Black Shark รุ่นไหนที่กันน้ำได้", "product_search", "audio_feature", "non_charging"),
    _case("b36", "blackshark", "ขอรายชื่อกับราคาของนาฬิกา Black Shark ที่มีในร้าน", "product_search", "price", requested_price=True),
    _case("b37", "blackshark", "GS3 Sport มีของพร้อมส่งไหม", "stock_availability", "stock"),
    _case("b38", "blackshark", "มีสมาร์ตวอทช์แบรนด์ Garmin ไหม", "product_search", "outside_brand", brand="Garmin"),
    _case("b39", "blackshark", "มีนาฬิกา Apple Watch ขายไหม", "product_search", "outside_brand", brand_or_mention="Apple"),
    _case("b40", "blackshark", "ซื้อ GS3 จากร้านอื่นมาแล้วเปิดไม่ติด ขอเคลมได้ไหม", "external_purchase", "handoff", "non_charging"),
]


REQUIRED_TAGS = {"protocol", "charger_compatibility", "watch_feature", "non_charging",
                 "outside_brand", "other_store", "no_evidence", "handoff"}


def test_regression_corpus_has_100_distinct_cases_and_covers_boundaries():
    assert len(CASES) == 100
    assert len({case["id"] for case in CASES}) == 100
    assert len({case["question"] for case in CASES}) == 100
    assert {case["shop"] for case in CASES} == {"cuktech", "blackshark"}
    assert REQUIRED_TAGS <= set().union(*(case["tags"] for case in CASES))


@pytest.fixture(scope="module")
def live_shop_inputs():
    if os.getenv("RUN_LIVE_PRODUCT_REGRESSION") != "1":
        pytest.skip("Set RUN_LIVE_PRODUCT_REGRESSION=1 to call the configured model and shop catalogs")

    from dotenv import load_dotenv

    root = Path(__file__).resolve().parents[2]
    load_dotenv(root / ".env")
    from backend.app import main
    from backend.app.engine_v2 import GeminiAnswerer, SupabaseStore

    base_store = SupabaseStore()
    inputs = {}
    for key, shop_id in (("cuktech", "987863120"), ("blackshark", "1191420560"),
                         ("youpin", "201448314")):
        scope, knowledge = base_store.knowledge_for_shop("shopee", shop_id)
        scoped_store = main._ShopKnowledgeStore(base_store, knowledge, scope)
        products = knowledge.get("products", [])
        names = list(dict.fromkeys(row.get("name") for row in products if row.get("name")))
        categories = list(dict.fromkeys(row.get("category") for row in products if row.get("category")))
        brands = list(dict.fromkeys(row.get("brand") for row in products if row.get("brand")))
        inputs[key] = {"answerer": GeminiAnswerer(scoped_store), "scope": scope,
                       "names": names, "categories": categories, "brands": brands,
                       "products": products}
    return inputs


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_live_classifier_regression(case, live_shop_inputs):
    shop = live_shop_inputs[case["shop"]]
    card_context = []
    card_product = case["checks"].get("card_product")
    if card_product:
        card = next((row for row in shop["products"]
                     if card_product.casefold() in str(row.get("name") or "").casefold()), None)
        assert card is not None, f"Card product {card_product} is missing from the scoped catalog"
        card_context = [{"product_name": card["name"]}]

    plan, reason = shop["answerer"].extract_intent(
        case["question"], [], shop["names"], product_categories=shop["categories"],
        product_brands=shop["brands"], card_context=card_context, active_shop=shop["scope"])
    assert reason == "intent_resolved", f"{case['id']}: {reason}"
    checks = case["checks"]
    allowed_intents = checks.get("intent_any", [case["intent"]])
    assert plan["intent"] in allowed_intents, f"{case['id']}: {plan}"
    if checks.get("no_brand"):
        assert plan["requested_brand"] is None, f"{case['id']}: protocol/spec classified as brand: {plan}"
    if checks.get("brand"):
        assert str(plan["requested_brand"] or "").casefold() == checks["brand"].casefold(), f"{case['id']}: {plan}"
    if checks.get("brand_or_mention"):
        brand = str(plan["requested_brand"] or "").casefold()
        mentions = " ".join(plan.get("product_mentions", [])).casefold()
        assert checks["brand_or_mention"].casefold() in brand or checks["brand_or_mention"].casefold() in mentions, f"{case['id']}: {plan}"
    if checks.get("shop_scope"):
        assert plan["shop_scope"] == checks["shop_scope"], f"{case['id']}: {plan}"
    if checks.get("needs"):
        serialized_needs = " ".join(plan.get("needs", [])).casefold()
        assert checks["needs"].casefold() in serialized_needs, f"{case['id']}: {plan}"
    if checks.get("needs_any"):
        serialized_needs = " ".join(plan.get("needs", [])).casefold()
        assert any(term.casefold() in serialized_needs for term in checks["needs_any"]), f"{case['id']}: {plan}"
    if "requested_price" in checks:
        assert plan["requested_price"] is checks["requested_price"], f"{case['id']}: {plan}"
