"""Tests for 分P page selection helpers (extract_page / _pick_cid)."""

import pytest

from bili_cli.client import _pick_cid, extract_page
from bili_cli.exceptions import InvalidBvidError


def test_extract_page_from_url_query():
    assert extract_page("https://www.bilibili.com/video/BV1fakevideo1?p=3") == 3


def test_extract_page_from_query_with_other_params():
    assert extract_page("https://www.bilibili.com/video/BV1fakevideo1?t=1&p=5") == 5


def test_extract_page_from_fragment():
    assert extract_page("https://www.bilibili.com/video/BV1fakevideo1#p=12") == 12


def test_extract_page_returns_none_without_page():
    assert extract_page("https://www.bilibili.com/video/BV1fakevideo1") is None
    assert extract_page("BV1fakevideo1") is None


def test_extract_page_rejects_zero():
    assert extract_page("https://www.bilibili.com/video/BV1fakevideo1?p=0") is None


PAGES = [
    {"cid": 111, "page": 1},
    {"cid": 222, "page": 2},
    {"cid": 333, "page": 3},
]


def test_pick_cid_defaults_to_first_page():
    assert _pick_cid(PAGES, None, what="x") == 111


def test_pick_cid_selects_requested_page():
    assert _pick_cid(PAGES, 3, what="x") == 333


def test_pick_cid_raises_on_out_of_range_page():
    with pytest.raises(InvalidBvidError):
        _pick_cid(PAGES, 4, what="x")
    with pytest.raises(InvalidBvidError):
        _pick_cid(PAGES, 0, what="x")
