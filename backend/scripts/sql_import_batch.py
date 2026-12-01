"""Print one idempotent Supabase SQL import batch from the checked source artifact."""
import argparse
import base64
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

default_data = Path(__file__).resolve().parents[1] / "data" / "knowledge_base.json"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("kind", choices=("products", "faqs"))
parser.add_argument("start", type=int, help="zero-based item position in the input JSON")
parser.add_argument("count", type=int, help="maximum number of items in this batch")
parser.add_argument("--data", type=Path, default=default_data, help="knowledge-base JSON file")
parser.add_argument("--offset", type=int, default=0, help="offset for the database source_index")
args = parser.parse_args()
data = json.loads(args.data.read_text(encoding="utf-8"))
kind, start, count, offset = args.kind, args.start, args.count, args.offset
items = data["products" if kind == "products" else "faqs"]
brand_label = re.compile(r"(?im)(?:^|\n)\s*(?:brand|แบรนด์)\s*:\s*([^\n\r]+)")
known_brands: dict[str, str] = {}
if kind == "products":
    for product in items:
        explicit = product.get("brand") or (match.group(1) if (match := brand_label.search(product.get("description") or "")) else "")
        value = re.sub(r"_x000d_$", "", str(explicit).strip(), flags=re.I).strip()
        if value:
            known_brands.setdefault(value.casefold(), value)
rows = []
for index in range(start, min(start + count, len(items))):
    item = items[index]
    source_index = offset + index
    if kind == "products":
        explicit_match = brand_label.search(item.get("description") or "")
        explicit_brand = re.sub(r"_x000d_$", "", explicit_match.group(1).strip(), flags=re.I).strip() if explicit_match else ""
        source_brand = str(item.get("brand") or "").strip()
        brand = source_brand or explicit_brand
        brand_source = "source_field" if source_brand else "description_label" if explicit_brand else None
        if not brand:
            title = str(item["name"]).casefold()
            matches = [value for key, value in known_brands.items()
                       if title == key or any(title.startswith(key + boundary) for boundary in (" ", "-", "("))]
            if matches:
                brand = max(matches, key=len)
                brand_source = "product_name_prefix_verified_lexicon"
        rows.append({"source_index": source_index, "name": item["name"], "description": item["description"],
                     "source": item["source"],
                     "category": item.get("category"), "brand": brand or None,
                     "brand_source": brand_source})
    else:
        rows.append({"source_index": source_index, "model_name": item["model"], "question": item["question"], "answer": item["answer"], "source": item["source"]})
payload = base64.b64encode(
    json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
).decode("ascii")
if kind == "products":
    print("insert into public.bot_products(source_index,name,description,source,category,brand,brand_source) select source_index,name,description,source,lower(category),brand,brand_source from jsonb_to_recordset(convert_from(decode('" + payload + "','base64'),'UTF8')::jsonb) as x(source_index int,name text,description text,source jsonb,category text,brand text,brand_source text) on conflict(source_index) do update set name=excluded.name,description=excluded.description,source=excluded.source,category=coalesce(excluded.category,bot_products.category),brand=coalesce(excluded.brand,bot_products.brand),brand_source=coalesce(excluded.brand_source,bot_products.brand_source);")
else:
    print("insert into public.bot_faqs(source_index,model_name,question,answer,source) select source_index,model_name,question,answer,source from jsonb_to_recordset(convert_from(decode('" + payload + "','base64'),'UTF8')::jsonb) as x(source_index int,model_name text,question text,answer text,source jsonb) on conflict(source_index) do update set model_name=excluded.model_name,question=excluded.question,answer=excluded.answer,source=excluded.source;")
