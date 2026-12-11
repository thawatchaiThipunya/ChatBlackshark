import pytest

from backend.app.history_context import pending_evidence_question, requested_case_details
from backend.app.legacy_data import _status_label


@pytest.mark.parametrize("text", ["ขอบคุณครับ", "ขอบคุณมากค่ะ", "ขอบใจนะ"])
def test_thanks_is_not_a_pending_question(text):
    assert pending_evidence_question([{"role": "user", "content": text}])[0] == ""


def test_a_real_request_is_still_pending():
    assert pending_evidence_question([{"role": "user", "content": "ขอวิธีรีเซ็ตด้วยครับ"}])[0]


def test_thank_you_message_does_not_count_as_asking_for_evidence():
    assert requested_case_details("ขอบคุณครับ ทางร้านจัดส่งตามรูปแบบปกติ") == set()


@pytest.mark.parametrize("status", ["AWAITING_SHIPMENT", "AWAITING_COLLECTION", "IN_TRANSIT", "DELIVERED",
                                    "COMPLETED", "CANCELLED", "UNPAID"])
def test_every_tiktok_order_status_has_a_thai_label(status):
    assert _status_label(status) != status
