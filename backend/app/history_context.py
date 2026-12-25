from __future__ import annotations

import re
from typing import Any


# The shop's warranty policy tells buyers what to keep or record. It asks nothing about the current case.
WARRANTY_TERMS_HEADING = "เงื่อนไขการรับประกันสินค้าเบื้องต้น"
ORDER_EVIDENCE = r"เลข(?:ที่)?(?:คำสั่งซื้อ|ออเดอร์)|(?:เลขหรือ)?การ์ด(?:คำสั่งซื้อ|ออเดอร์)"


def requested_case_details(text: str) -> set[str]:
    text = text.split(WARRANTY_TERMS_HEADING)[0]
    # A request often lists its details below it, one per line: read the list as part of the request.
    text = re.sub(r"\n\s*(?:\d+[.)]|[-•*])\s*", " ", text)
    requests = re.findall(
        r"(?:รบกวน|กรุณา|ขอ(?!บคุณ|บใจ)(?:ทราบ|ข้อมูล|ให้)?|ช่วย)\s*"
        r"(?:แจ้ง|ส่ง|แนบ|ระบุ|บอก|ถ่าย)?\s*([^.!?\n]{1,140})",
        text,
    )
    requested = " ".join(requests)
    fields = {
        "order": ORDER_EVIDENCE,
        "tracking": r"เลข(?:ติดตาม|พัสดุ)|tracking",
        "model": r"(?:ชื่อ|เลข|รหัส)รุ่น|รุ่นสินค้า",
        "symptom": r"อาการ|รายละเอียดปัญหา",
        "photo": r"ภาพ|รูป",
        "video": r"คลิป|วิดีโอ",
        "contact": r"ชื่อผู้ติดต่อ|ชื่อ[-–]นามสกุล|เบอร์โทร|ที่อยู่",
        "document": r"ใบเสร็จ|ใบกำกับภาษี|เอกสาร|หลักฐานการซื้อ",
    }
    return {name for name, pattern in fields.items() if re.search(pattern, requested, re.I)}


def asks_for_evidence(text: str) -> bool:
    return bool(re.search(
        rf"(?:ขอ|ส่ง|แจ้ง|แนบ|บอก).{{0,45}}(?:ชื่อรุ่น|รุ่นสินค้า|{ORDER_EVIDENCE}|ภาพ|รูป|วิดีโอ|คลิป)",
        text,
    ))


def pending_evidence_question(history: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """Return the latest customer request still waiting for supporting evidence."""
    for index in range(len(history) - 1, -1, -1):
        turn = history[index]
        if turn.get("role") != "user":
            continue
        later = history[index + 1:]
        last_reply = next((row for row in reversed(later) if row.get("role") == "assistant"), None)
        if turn.get("pending") is False or (last_reply and not turn.get("pending")
                and not asks_for_evidence(str(last_reply.get("content") or ""))):
            break
        text = str(turn.get("pending_question", turn.get("content")) or "").strip()
        if re.search(r"[?？]|ไหม|มั้ย|หรือเปล่า|หรือไม่|เท่าไหร่|เท่าไร|กี่|ยังไง|วันไหน|แบบไหน|รุ่นไหน|อย่างไร|"
                     r"อะไรบ้าง|อะไรได้บ้าง|สเป[กค]|specifications?|สอบถาม|ช่วย|เช็ค|ตรวจสอบ|ชาร์จไม่เข้า|เปิดไม่ติด|"
                     r"เสีย|ประกัน|ขอเคลม|ราคา|ค่าขนส่ง|มี.+ขาย|ขอ(?!บคุณ|บใจ).+", text, re.I):
            if last_reply and re.search(ORDER_EVIDENCE, str(last_reply.get("content") or "")):
                return text[:1000], {**turn, "awaiting_order": True}
            return text[:1000], turn
        if last_reply:
            break
    return "", {}


def recent_context(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return five customer turns and their replies, plus the last two product scopes."""
    groups: list[list[dict[str, Any]]] = []
    for row in messages:
        if row.get("role") == "user":
            groups.append([row])
        elif row.get("role") == "assistant" and groups:
            groups[-1].append(row)
    selected = groups[-5:]
    history: list[dict[str, Any]] = []
    for group in selected:
        for row in group[:2]:
            payload = row.get("payload") or {}
            turn = {"role": row["role"], "content": row.get("content") or "",
                    "product_name": payload.get("product_name"),
                    "card_title": payload.get("card_title")}
            if row["role"] == "user":
                if "customer_text" in payload:
                    turn["pending_question"] = payload["customer_text"]
                descriptions = payload.get("vision_descriptions") or []
                turn["vision_descriptions"] = [str(value) for value in descriptions if value]
                if payload.get("unresolved_item_ids"):
                    turn["unresolved_card"] = True
                    turn["card_product_names"] = [str(card["product_name"])
                        for card in payload.get("product_cards") or []
                        if isinstance(card, dict) and card.get("product_name")]
            elif payload.get("status") == "need_model" and group[0]["role"] == "user":
                history[-1]["pending"] = True
            history.append(turn)
    scopes: list[dict[str, Any]] = []
    for group in groups[-2:]:
        user = group[0]
        reply = group[1] if len(group) > 1 else {}
        analysis = (reply.get("payload") or {}).get("intent_analysis") or {}
        scope = {"question": user.get("content") or ""}
        if analysis.get("list_all") and analysis.get("category"):
            scope["category"] = analysis["category"]
        else:
            names = analysis.get("product_names") or []
            scope["product_names"] = [str(name) for name in names[:3]]
        scopes.append(scope)
    return history, scopes
