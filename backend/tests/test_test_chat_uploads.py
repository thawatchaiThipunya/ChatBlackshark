"""Photos uploaded in the admin Test Chat are read from the shared database, wherever the page runs."""
from unittest.mock import patch

import pytest
from bson import Binary, ObjectId
from pymongo.errors import ServerSelectionTimeoutError

from backend.app import main

UPLOAD = "6b2cdfcf806509cbce1d71a7"


class Uploads:
    def __init__(self, error=None):
        self.error = error

    def find_one(self, query, *args, **kwargs):
        if self.error:
            raise self.error
        if query["_id"] == ObjectId(UPLOAD):
            return {"data": Binary(b"photo"), "contentType": "image/jpeg"}
        return None


def load(url, uploads=None):
    with patch.object(main.legacy_data, "_admin_db", return_value={"test_chat_uploads": uploads or Uploads()}), \
         patch.object(main.urllib.request, "build_opener", side_effect=AssertionError("must not use the network")):
        return main._download_legacy_media({"url": url})


@pytest.mark.parametrize("page", ["http://localhost:3000", "https://chat.digital.in.th"])
@pytest.mark.parametrize("token", ["", "?token=t"])
def test_upload_is_read_from_the_database(page, token):
    assert load(f"{page}/api/test-chat/uploads/{UPLOAD}{token}") == (b"photo", "image/jpeg")


def test_missing_upload_or_database_error_counts_as_an_unreadable_photo():
    with pytest.raises(ValueError):
        load("http://localhost:3000/api/test-chat/uploads/" + "0" * 24)
    with pytest.raises(ValueError):
        load(f"http://localhost:3000/api/test-chat/uploads/{UPLOAD}", Uploads(ServerSelectionTimeoutError("down")))


@pytest.mark.parametrize("url", ["http://localhost:3000/other.png", "https://chat.digital.in.th/other.png"])
def test_other_addresses_stay_refused(url):
    with pytest.raises(ValueError, match="untrusted_media_host"):
        load(url)
