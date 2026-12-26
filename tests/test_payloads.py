"""Structured payload normalization must survive malformed upstream numbers."""

from bili_cli import payloads


def test_non_finite_and_bool_counts_become_zero():
    summary = payloads.normalize_video_summary(
        {"stat": {"view": float("nan"), "like": float("inf"), "coin": True}}
    )
    assert summary["stats"]["view"] == 0
    assert summary["stats"]["like"] == 0
    assert summary["stats"]["coin"] == 0
    assert payloads.normalize_user({"level": True})["level"] == 0


def test_out_of_range_timestamps_become_empty():
    # Millisecond timestamps and other out-of-range values used to crash
    # datetime.fromtimestamp instead of degrading to an empty string.
    history = payloads.normalize_history_item({"history": {"view_at": 1735689600000}})
    assert history["viewed_at"] == ""
    dynamic = payloads.normalize_dynamic_item({"desc": {"timestamp": 99999999999999}})
    assert dynamic["published_at"] == ""


def test_search_title_html_entities_are_unescaped():
    item = payloads.normalize_search_video(
        {"title": 'a &amp; <em class="keyword">b</em> &lt;3'}
    )
    assert item["title"] == "a & b <3"
