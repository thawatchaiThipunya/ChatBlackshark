"""Product selection must see a product's whole description when few products compete."""
import json

from backend.app.engine_v2 import GeminiAnswerer


def facts_sent(products):
    answerer = GeminiAnswerer.__new__(GeminiAnswerer)
    prompts = []

    def call(prompt, *args, **kwargs):
        prompts.append(prompt)
        return json.dumps({"product_names": []}), "ok"

    answerer._call = call
    answerer.select_products("which filter fits my machine", ["fits Air 4"], products)
    return json.loads(prompts[0].rsplit("CATALOG_FACTS: ", 1)[1])


def test_compatibility_at_the_end_of_a_long_description_reaches_selection():
    products = [{"name": f"Filter {i}", "description": "x" * 6000 + " fits Air 4"} for i in range(4)]
    assert all(item["facts"].endswith("fits Air 4") for item in facts_sent(products))


def test_large_catalogs_stay_within_the_existing_prompt_size():
    for count in (10, 20, 40):
        products = [{"name": f"P{i}", "description": "x" * 9000} for i in range(count)]
        assert sum(len(item["facts"]) for item in facts_sent(products)) <= 40000
