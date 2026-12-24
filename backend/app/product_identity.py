"""Conservative matching between exact marketplace listing names and KB models."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any


_TYPE_LINE = re.compile(r"^(?:ชื่อรุ่นสินค้าย่อ|รุ่นย่อ|รุ่นสินค้า):\s*(.+)$", re.I)
_GENERIC_PHRASES = (
    "smart watch", "smartwatch", "watch", "new arrival", "newarrival",
    "global version", "official store", "official", "global", "version",
)
_SKU_CAPACITY = re.compile(r"\b\d+\s*/\s*\d+\s*(?:gb|tb)\b", re.I)
_WORD = re.compile(r"[a-z0-9]+|[\u0e00-\u0e7f]+", re.I)
_VARIANT_WORDS = {"pro", "max", "ultra", "plus", "lite", "neo"}
# English word beside the model name, Thai word that starts the accessory's own name, and the
# name/category of products that may carry those words. Chargers are only checked against watches.
_ACCESSORIES = (
    (re.compile(r"strap|band"), re.compile(r"สายนาฬิกา"), re.compile(r"strap|band|สายนาฬิกา|สายรัด", re.I)),
    (re.compile(r"charger"), re.compile(r"สายชาร์จ|แท่นชาร์จ"), re.compile(r"^(?!.*watch)|charg|ชาร์จ", re.I)),
    (re.compile(r"case"), re.compile(r"เคส"), re.compile(r"case|เคส", re.I)),
    (re.compile(r"film"), re.compile(r"ฟิล์ม"), re.compile(r"film|ฟิล์ม", re.I)),
)


def _model_words(value: str) -> tuple[str, ...]:
    normalized = _SKU_CAPACITY.sub(" ", value.casefold())
    for phrase in _GENERIC_PHRASES:
        normalized = re.sub(rf"(?<![\w]){re.escape(phrase)}(?![\w])", " ", normalized, flags=re.I)
    return tuple(_WORD.findall(normalized))


def _aliases(product: dict[str, Any]) -> list[tuple[str, ...]]:
    candidates = [str(product.get("name") or "")]
    for line in str(product.get("description") or "").splitlines():
        match = _TYPE_LINE.match(line.strip())
        if match:
            candidates.extend(part.strip() for part in match.group(1).split(","))
    return list(dict.fromkeys(words for value in candidates if (words := _model_words(value))))


_MODEL_CODE = re.compile(r"(?=[a-z0-9]*[a-z])(?=[a-z0-9]*\d)[a-z0-9]{4,}")
_MEASURE = re.compile(r"\d+(?:w|mah|gb|k|hz|mm|v)")


def _listing_aliases(product: dict[str, Any]) -> list[tuple[str, ...]]:
    aliases = _aliases(product)
    name_words = _model_words(str(product.get("name") or ""))
    if name_words and _MODEL_CODE.fullmatch(name_words[-1]):
        aliases.append((name_words[-1],))
    return aliases


def _contains_catalog_alias(listing_words: tuple[str, ...], products: list[dict[str, Any]]) -> bool:
    return any(
        len(alias) >= 1 and any(
            listing_words[index:index + len(alias)] == alias
            for index in range(len(listing_words) - len(alias) + 1)
        )
        for product in products
        for alias in _aliases(product)
    )


def _names_other_item(listing_name: str, words: tuple[str, ...], start: int, end: int,
                      product: dict[str, Any]) -> bool:
    """True when the words around a model name sell a different variant or its accessory."""
    if words[end:end + 1] and words[end] in _VARIANT_WORDS and not re.search(
            rf"{re.escape(words[end - 1])}\s*/\s*{words[end]}\b", listing_name, re.I):
        return True
    if not product.get("category"):
        return False
    identity = f"{product.get('name') or ''} {product['category']}"
    return any(not own.search(identity) and (
        any(english.fullmatch(word) for word in words[end:end + 2])
        or any(thai.match(word) for word in (*words[:start], *words[end:end + 1])))
        for english, thai, own in _ACCESSORIES)


def _is_composite_listing(listing_name: str, products: list[dict[str, Any]]) -> bool:
    """Treat operators as bundle separators only when their operands name products.

    Marketplace titles also use ampersands and multiplication signs between
    specifications (for example, water-resistance ratings), so the operator by
    itself is not proof that the listing contains multiple products.
    """
    slash_title = _SKU_CAPACITY.sub(" ", listing_name)
    if "/" in slash_title:
        product_aliases = [(str(product.get("name") or ""), _listing_aliases(product))
                           for product in products if product.get("name")]
        for match in re.finditer(r"/", slash_title):
            left = _model_words(slash_title[:match.start()])
            right = _model_words(slash_title[match.end():])
            left_models = {name for name, aliases in product_aliases
                           if any(left[-len(alias):] == alias for alias in aliases)}
            right_models = {name for name, aliases in product_aliases
                            if any(right[:len(alias)] == alias for alias in aliases)}
            if left_models - right_models and right_models - left_models:
                return True
    for match in re.finditer(r"[+&×]", listing_name):
        left, right = listing_name[:match.start()], listing_name[match.end():]
        left_has_product = _contains_catalog_alias(_model_words(left), products)
        right_has_product = _contains_catalog_alias(_model_words(right), products)
        # A plus immediately after a number is commonly a feature count (e.g.
        # "150+ sports modes"), not a bundle separator.
        if (match.group() == "+" and match.start() > 0
                and listing_name[match.start() - 1].isdigit() and not right_has_product):
            continue
        if match.group() == "+" and (left_has_product or right_has_product):
            return True
        if match.group() in "&×" and left_has_product and right_has_product:
            return True
    return False


def match_catalog_product(listing_name: str, products: list[dict[str, Any]],
                          item_id: str | int | None = None) -> str | None:
    """Map a listing title to one unique normalized product alias in the KB.

    Exact aliases win. A shortened listing title may match the end of a longer
    KB alias only when that result is unique across the shop catalog. Longer
    marketplace titles can be mapped when their extra terms are supported by
    the KB description. Unsupported suffixes stay unresolved instead of inheriting
    a base model's facts.
    """
    listing_words = _model_words(listing_name)
    id_matches: list[dict[str, Any]] = []
    if item_id is not None:
        requested_id = str(item_id).strip()
        for product in products:
            raw_ids = product.get("item_ids")
            values = raw_ids if isinstance(raw_ids, (list, tuple, set)) else [raw_ids]
            if requested_id and any(str(value).strip() == requested_id for value in values if value is not None):
                id_matches.append(product)
        id_names = list(dict.fromkeys(str(item.get("name") or "") for item in id_matches
                                      if str(item.get("name") or "")))
        if id_matches:
            # Use the card title as a consistency check for the ID crosswalk.
            # A stale/misassigned item_id must not override an explicit model or
            # edition in the title. If the title contains no known KB alias, one
            # unique shop-scoped ID mapping is still a useful identity signal.
            title_match = match_catalog_product(listing_name, products)
            contains_known_alias = _contains_catalog_alias(listing_words, products)
            if title_match in id_names:
                return title_match
            if title_match is not None or contains_known_alias:
                return None
            if len(id_names) == 1:
                return id_names[0]
            # Some catalogs reuse one item ID across editions; with no title
            # evidence that resolves the ambiguity, keep the card unresolved.
            return None

    if not listing_words:
        return None
    composite_listing = _is_composite_listing(listing_name, products)
    exact_matches: list[str] = []
    suffix_matches: list[str] = []
    supported_title_matches: list[tuple[str, int, int, float]] = []
    for product in products:
        name = str(product.get("name") or "")
        aliases = _aliases(product)
        for alias in _aliases(product):
            if alias == listing_words:
                exact_matches.append(name)
                break
            if len(alias) > len(listing_words) and alias[-len(listing_words):] == listing_words:
                suffix_matches.append(name)
        else:
            # A listing title can append supported feature text to a model name.
            # Only use this broader match for one-product titles; '+' and similar
            # separators indicate a composite item that must resolve as a whole.
            # Treat a spaced operator or a tight word/model-code join as a
            # composite separator. A trailing quantity marker such as "150+"
            # is ordinary listing text and must not block identity matching.
            if composite_listing:
                continue
            contained_aliases = [alias for alias in aliases if len(alias) < len(listing_words)
                                 and any(listing_words[index:index + len(alias)] == alias
                                         for index in range(len(listing_words) - len(alias) + 1))]
            if not contained_aliases:
                continue
            longest_alias = max(contained_aliases, key=len)
            start = next(index for index in range(len(listing_words) - len(longest_alias) + 1)
                         if listing_words[index:index + len(longest_alias)] == longest_alias)
            end = start + len(longest_alias)
            # The full name of another KB product around this one is the listing's real identity.
            covering = [(len(alias), other, index) for other in products if other.get("name")
                        for alias in _aliases(other) if len(alias) > len(longest_alias)
                        for index in range(max(0, end - len(alias)), start + 1)
                        if listing_words[index:index + len(alias)] == alias]
            longer = [(size, other) for size, other, index in covering
                      if not _names_other_item(listing_name, listing_words, index, index + size, other)]
            if covering and not longer:
                continue
            if longer:
                size = max(length for length, _ in longer)
                longer_products = {str(other["name"]): other for length, other in longer if length == size}
                if len(longer_products) > 1:
                    continue
                # Its whole name is written in the title, so no description support is needed.
                supported_title_matches.append((next(iter(longer_products)), size, size, 1.0))
                continue
            elif _names_other_item(listing_name, listing_words, start, end, product):
                continue
            remaining = listing_words[:start] + listing_words[end:]
            description_words = set(_model_words(str(product.get("description") or "")))
            remaining_words = set(remaining)
            supported_words = remaining_words & description_words
            if len(supported_words) >= 2 and len(supported_words) / max(len(remaining_words), 1) >= 0.15:
                supported_title_matches.append((name, len(longest_alias), len(supported_words),
                                                len(supported_words) / len(remaining_words)))
    matches = exact_matches or suffix_matches
    if matches:
        winners = list(dict.fromkeys(matches))
        return winners[0] if len(winners) == 1 else None
    if supported_title_matches:
        best_score = max((alias_length, support_ratio, support_count)
                         for _, alias_length, support_count, support_ratio in supported_title_matches)
        winners = list(dict.fromkeys(name for name, alias_length, support_count, support_ratio
                                     in supported_title_matches
                                     if (alias_length, support_ratio, support_count) == best_score))
        if len(winners) == 1:
            return winners[0]

    return None if composite_listing else _unique_model_code_match(listing_name, listing_words, products)


def _sells_several_items(listing_name: str) -> bool:
    """True for "HA716 + AL870", "HA722 กับ ZMI AL870", "ZA302 30W / ZA651": a separator
    followed within two words by another model code. "USB-C / USB-A" or "CE / CCC" is not."""
    for part in re.split(r"\+|/|\sกับ\s", listing_name)[1:]:
        if any(_MODEL_CODE.fullmatch(word) for word in _model_words(part)[:2]):
            return True
    return False


def _unique_model_code_match(listing_name: str, listing_words: tuple[str, ...],
                             products: list[dict[str, Any]]) -> str | None:
    """A long title naming exactly one KB model code (e.g. HA716T) is that model.

    Marketplace titles add Thai feature text the KB description rarely repeats,
    so description support is not required here. The title must sell one item,
    name one KB code, and pass the variant/accessory check.
    """
    if _sells_several_items(listing_name):
        return None
    by_code: dict[str, list[tuple[int, str]]] = {}
    for product in products:
        name = str(product.get("name") or "")
        for alias in _listing_aliases(product) if name else ():
            for index in range(len(listing_words) - len(alias) + 1):
                if listing_words[index:index + len(alias)] != alias:
                    continue
                other_item = _names_other_item(listing_name, listing_words, index, index + len(alias), product)
                for code in (word for word in alias if _MODEL_CODE.fullmatch(word)):
                    by_code.setdefault(code, []).append((-1 if other_item else len(alias), name))
    if len(by_code) != 1:
        return None
    candidates = next(iter(by_code.values()))
    best = max(size for size, _ in candidates)
    names = {name for size, name in candidates if size == best}
    return next(iter(names)) if best > 0 and len(names) == 1 else None


@lru_cache(maxsize=4096)
def _card_forms(name: str, brand: str, category: str) -> tuple[tuple[int, str, str], ...]:
    """How a card may write one KB product: (rank, text without spaces, brand the title must show).

    The KB writes "CUKTECH AD902S 90W Gan Air Charger (หัวชาร์จ)" where a card writes "AD902S ดำ".
    Rank 0 is the whole model name, 1 the name before its (note), 2 the model code alone.
    """
    name = name.casefold().removesuffix(f" ({category})".casefold())
    brand_words = _model_words(brand)
    forms = []
    for rank, text in enumerate((name, name.split("(")[0])):
        words = _model_words(text)
        branded = bool(brand_words) and words[:len(brand_words)] == brand_words
        model = "".join(words[len(brand_words):] if branded else words)
        if model:
            forms.append((rank, model, "".join(brand_words) if branded else ""))
    codes = {word for word in _model_words(name) if _MODEL_CODE.fullmatch(word) and not _MEASURE.fullmatch(word)}
    if len(codes) == 1:
        forms.append((2, codes.pop(), ""))
    return tuple(forms)


def find_card_models(text: str, title: str, products: list[dict[str, Any]]) -> list[tuple[int, str]]:
    """KB models named in a card's title or in one variation label, as (word position, KB name).

    The longest name wins, then the most complete form. KB rows that share a whole model name are
    one product, so only the row with the most facts is used.
    """
    rows: dict[tuple[str, str], tuple[int, str, tuple[tuple[int, str, str], ...], dict[str, Any]]] = {}
    for product in products:
        name = str(product.get("name") or "")
        forms = _card_forms(name, str(product.get("brand") or ""), str(product.get("category") or ""))
        facts = len(str(product.get("description") or ""))
        if forms and (forms[0][1:] not in rows or facts > rows[forms[0][1:]][0]):
            rows[forms[0][1:]] = (facts, name, forms, product)
    words = _model_words(text)
    title_text = "".join(_model_words(title))
    spans: dict[str, list[tuple[int, int]]] = {}
    for start in range(len(words)):
        for end in range(start + 1, len(words) + 1):
            spans.setdefault("".join(words[start:end]), []).append((start, end))
    hits = [(-len(form), rank, name, span) for _, name, forms, product in rows.values()
            for rank, form, brand in forms if brand in title_text
            for span in spans.get(form, ()) if not _names_other_item(text, words, *span, product)]
    taken: dict[tuple[int, int], int] = {}
    found = []
    for _, rank, name, span in sorted(hits):
        overlaps = [other for other in taken if span[0] < other[1] and other[0] < span[1]]
        if not overlaps or (overlaps == [span] and taken[span] == rank):
            taken[span] = rank
            found.append((span[0], name))
    return sorted(found)


def match_catalog_products(listing_name: str, products: list[dict[str, Any]],
                           item_id: str | int | None = None) -> list[str]:
    """Return all shop KB models represented by one marketplace listing."""
    listing_words = _model_words(listing_name)
    title_matches: list[tuple[int, int, str]] = []
    for product in products:
        name = str(product.get("name") or "")
        for alias in _listing_aliases(product):
            for index in range(len(listing_words) - len(alias) + 1):
                if listing_words[index:index + len(alias)] == alias:
                    title_matches.append((index, index + len(alias), name))
    occupied: set[int] = set()
    title_names: list[str] = []
    for start, end, name in sorted(title_matches, key=lambda row: (row[1] - row[0]), reverse=True):
        if name and not any(index in occupied for index in range(start, end)):
            title_names.append(name)
            occupied.update(range(start, end))
    if len(title_names) > 1 and _is_composite_listing(listing_name, products):
        return title_names[:10]
    if item_id is not None:
        requested = str(item_id).strip()
        names = list(dict.fromkeys(
            str(product.get("name") or "") for product in products
            if requested and any(str(value).strip() == requested for value in
                                 (product.get("item_ids") if isinstance(product.get("item_ids"), (list, tuple, set))
                                  else [product.get("item_ids")]) if value is not None)
            and product.get("name")))
        if title_names:
            matched = match_catalog_product(listing_name, products, item_id=item_id)
            return [matched] if matched else []
        if len(names) > 1:
            return names[:10] if not listing_words else []
        if len(names) == 1:
            exact = match_catalog_product(listing_name, products, item_id=item_id)
            if exact:
                return list(dict.fromkeys([exact, *title_names]))[:10]
            return title_names[:10] if len(title_names) > 1 else []
    matched = match_catalog_product(listing_name, products)
    return [matched] if matched else []
