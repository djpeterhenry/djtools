import json
import os

import pytest

import names

GOLDEN = os.path.join(os.path.dirname(__file__), "golden", "title_cleaning.json")
with open(GOLDEN, encoding="utf-8") as f:
    CASES = json.load(f)["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_title_cleaning(case):
    assert names.strip_copy_suffix(case["name"]) == case["clean"]
    assert names.display_title(case["name"]) == case["display"]


def test_vocal_title():
    assert names.vocal_title("Say My Name") == "Say My Name (Vocal)"
    assert names.vocal_title("Say My Name (Acapella)") == "Say My Name (Vocal)"
