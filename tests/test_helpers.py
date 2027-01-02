"""Tests for pure helper functions — no mocking needed."""

import pytest

from bili_cli.cli import _format_count, _format_duration
from bili_cli.client import extract_bvid
from bili_cli.exceptions import InvalidBvidError
from bili_cli.payloads import normalize_video_summary


class TestFormatCount:
    def test_zero(self):
        assert _format_count(0) == "0"

    def test_small(self):
        assert _format_count(999) == "999"

    def test_exactly_10000(self):
        assert _format_count(10000) == "1.0万"

    def test_wan(self):
        assert _format_count(15000) == "1.5万"

    def test_large(self):
        assert _format_count(15291000) == "1529.1万"

    def test_numeric_string(self):
        assert _format_count("12000") == "1.2万"

    def test_invalid_string(self):
        assert _format_count("abc") == "0"


class TestFormatDuration:
    def test_zero(self):
        assert _format_duration(0) == "00:00"

    def test_seconds_only(self):
        assert _format_duration(45) == "00:45"

    def test_minutes_and_seconds(self):
        assert _format_duration(125) == "02:05"

    def test_exact_minute(self):
        assert _format_duration(60) == "01:00"

    def test_hours(self):
        assert _format_duration(3661) == "1:01:01"

    def test_exact_hour(self):
        assert _format_duration(3600) == "1:00:00"

    def test_numeric_string(self):
        assert _format_duration("125") == "02:05"

    def test_invalid_string(self):
        assert _format_duration("abc") == "00:00"


class TestExtractBvid:
    def test_raw_bvid(self):
        assert extract_bvid("BV1ABcsztEcY") == "BV1ABcsztEcY"

    def test_full_url(self):
        assert extract_bvid("https://www.bilibili.com/video/BV1ABcsztEcY") == "BV1ABcsztEcY"

    def test_url_with_params(self):
        assert extract_bvid("https://www.bilibili.com/video/BV1ABcsztEcY?p=1&t=30") == "BV1ABcsztEcY"

    def test_mobile_url(self):
        assert extract_bvid("https://m.bilibili.com/video/BV1ABcsztEcY") == "BV1ABcsztEcY"

    def test_invalid_raises(self):
        with pytest.raises(InvalidBvidError, match="无法提取"):
            extract_bvid("not-a-bvid")

    def test_empty_raises(self):
        with pytest.raises(InvalidBvidError):
            extract_bvid("")

    def test_numeric_only_raises(self):
        with pytest.raises(InvalidBvidError):
            extract_bvid("12345678")

    def test_short_bvid_raises(self):
        with pytest.raises(InvalidBvidError):
            extract_bvid("BV123")


class TestNormalizeVideoSummaryDuration:
    """user-videos reports ``length`` as "MM:SS"; structured output must keep it."""

    def test_mm_ss_length(self):
        summary = normalize_video_summary({"bvid": "BV1new", "length": "01:23"})
        assert summary["duration_seconds"] == 83
        assert summary["duration"] == "01:23"

    def test_hh_mm_ss_length(self):
        summary = normalize_video_summary({"bvid": "BV1new", "length": "1:02:03"})
        assert summary["duration_seconds"] == 3723
        assert summary["duration"] == "1:02:03"

    def test_integer_duration_still_wins(self):
        summary = normalize_video_summary({"bvid": "BV1new", "duration": 125, "length": "01:23"})
        assert summary["duration_seconds"] == 125
        assert summary["duration"] == "02:05"

    @pytest.mark.parametrize(
        ("length", "seconds", "formatted"),
        [
            ("0:05", 5, "00:05"),
            ("00:05", 5, "00:05"),
            ("5:00", 300, "05:00"),
            ("75:30", 4530, "1:15:30"),  # leading minutes may exceed 59
            ("1:2", 62, "01:02"),
            (" 01:23 ", 83, "01:23"),
            ("83", 83, "01:23"),
            (83, 83, "01:23"),
        ],
    )
    def test_length_shapes(self, length, seconds, formatted):
        summary = normalize_video_summary({"bvid": "BV1new", "length": length})
        assert summary["duration_seconds"] == seconds
        assert summary["duration"] == formatted

    @pytest.mark.parametrize("duration", [0, -5, "abc", "01:60", True, None])
    def test_unusable_duration_falls_back_to_length(self, duration):
        summary = normalize_video_summary({"bvid": "BV1new", "duration": duration, "length": "01:23"})
        assert summary["duration_seconds"] == 83
        assert summary["duration"] == "01:23"

    def test_colon_string_duration_wins_over_length(self):
        summary = normalize_video_summary({"bvid": "BV1new", "duration": "02:00", "length": "01:23"})
        assert summary["duration_seconds"] == 120
        assert summary["duration"] == "02:00"

    @pytest.mark.parametrize(
        "length",
        [
            "abc",
            "1:2:3:4",
            "-1:30",
            "",
            None,
            True,
            "01:60",  # seconds segment must be < 60
            "1:99:00",  # minutes segment must be < 60 in HH:MM:SS
            "1:00:60",
            "1::30",
            "1:30.5",
            "+1:30",
            "²:30",  # isdigit() is True but int() rejects it
            float("nan"),
            float("inf"),
        ],
    )
    def test_invalid_length_falls_back_to_zero(self, length):
        summary = normalize_video_summary({"bvid": "BV1new", "length": length})
        assert summary["duration_seconds"] == 0
        assert summary["duration"] == "00:00"
