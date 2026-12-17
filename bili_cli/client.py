"""Bilibili API client — thin async wrappers around bilibili-api-python.

All public functions are async and accept an optional Credential for
authenticated operations (subtitles, favorites, etc.).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
from typing import Any
from urllib.parse import urlparse

import aiohttp
from bilibili_api import comment, dynamic, favorite_list, homepage, hot, rank, search, user, video
from bilibili_api.exceptions import (
    ApiException,
    CredentialNoBiliJctException,
    CredentialNoSessdataException,
    NetworkException,
    ResponseCodeException,
    ResponseException,
)
from bilibili_api.utils.network import Credential

from .exceptions import AuthenticationError, BiliError, InvalidBvidError, NetworkError, NotFoundError, RateLimitError

logger = logging.getLogger(__name__)

_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/133.0.0.0 Safari/537.36"
)


# ---------------------------------------------------------------------------
# BV ID helpers
# ---------------------------------------------------------------------------

_BVID_RE = re.compile(r"\bBV[0-9A-Za-z]{10}\b")


def extract_bvid(url_or_bvid: str) -> str:
    """Extract BV ID from a Bilibili URL or return as-is if already a BV ID."""
    match = _BVID_RE.search(url_or_bvid)
    if match:
        return match.group(0)
    raise InvalidBvidError(f"无法提取 BV 号: {url_or_bvid}")


def _map_api_error(action: str, exc: Exception) -> BiliError:
    """Map third-party API exceptions into stable local exception types."""
    if isinstance(exc, BiliError):
        return exc

    if isinstance(exc, (CredentialNoSessdataException, CredentialNoBiliJctException)):
        return AuthenticationError(f"{action}: {exc}")

    if isinstance(exc, ResponseCodeException):
        code = getattr(exc, "code", None)
        # Auth failures
        if code in {-101, -111}:
            return AuthenticationError(f"{action}: {exc}")
        # Not found
        if code in {-404, 62002, 62004}:
            return NotFoundError(f"{action}: {exc}")
        # Rate limit / anti-scraping
        if code in {-412, 412}:
            return RateLimitError(f"{action}: {exc}")
        return BiliError(f"{action}: [{code}] {exc}")

    if isinstance(exc, (NetworkException, ResponseException, aiohttp.ClientError, asyncio.TimeoutError)):
        return NetworkError(f"{action}: {exc}")

    if isinstance(exc, ApiException):
        return BiliError(f"{action}: {exc}")

    return BiliError(f"{action}: {exc}")


async def _call_api(action: str, awaitable):
    """Run an awaitable and normalize API/network/auth errors."""
    try:
        return await awaitable
    except Exception as exc:
        raise _map_api_error(action, exc) from exc


# ---------------------------------------------------------------------------
# Video
# ---------------------------------------------------------------------------


async def get_video_info(bvid: str, credential: Credential | None = None) -> dict[str, Any]:
    """Fetch video metadata (title, duration, stats, owner, etc.)."""
    v = video.Video(bvid=bvid, credential=credential)
    return await _call_api("获取视频信息", v.get_info())


def format_subtitle_timeline(
    raw: list[dict[str, Any]] | None,
    output_format: str = "timeline",
) -> str:
    """Format subtitle items with timestamps."""
    if not raw:
        return ""

    if output_format == "srt":
        lines: list[str] = []
        for index, item in enumerate(raw, 1):
            lines.append(str(index))
            lines.append(
                f"{_format_subtitle_srt_time(item.get('from', 0.0))} --> "
                f"{_format_subtitle_srt_time(item.get('to', 0.0))}"
            )
            lines.append(item.get("content", ""))
            lines.append("")
        return "\n".join(lines)

    return "\n".join(
        (
            f"[{_format_subtitle_time(item.get('from', 0.0))} --> "
            f"{_format_subtitle_time(item.get('to', 0.0))}] "
            f"{item.get('content', '')}"
        )
        for item in raw
    )


def _format_subtitle_time(seconds: float) -> str:
    """Format seconds as MM:SS.mmm."""
    minutes = int(seconds // 60)
    secs = seconds % 60
    return f"{minutes:02d}:{secs:06.3f}"


def _format_subtitle_srt_time(seconds: float) -> str:
    """Format seconds as HH:MM:SS,mmm for SRT output."""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:06.3f}".replace(".", ",")


async def get_video_subtitle(
    bvid: str, credential: Credential | None = None
) -> tuple[str, list]:
    """Fetch video subtitle content.

    Returns (plain_text, raw_subtitle_items).
    An empty tuple element means no subtitle available.
    """
    v = video.Video(bvid=bvid, credential=credential)

    # Get cid from first page
    pages = await _call_api("获取视频分P信息", v.get_pages())
    if not pages:
        logger.warning("No pages found for %s", bvid)
        return "", []

    cid = pages[0].get("cid")
    if not cid:
        logger.warning("No cid found for %s", bvid)
        return "", []

    # Get subtitle list from player info
    player_info = await _call_api("获取播放器信息", v.get_player_info(cid=cid))
    subtitle_info = player_info.get("subtitle", {})

    if not subtitle_info or not subtitle_info.get("subtitles"):
        return "", []

    subtitle_list = subtitle_info["subtitles"]

    # Prefer Chinese subtitles
    subtitle_url = None
    for sub in subtitle_list:
        if "zh" in sub.get("lan", "").lower():
            subtitle_url = sub.get("subtitle_url", "")
            break

    if not subtitle_url and subtitle_list:
        subtitle_url = subtitle_list[0].get("subtitle_url", "")

    if not subtitle_url:
        return "", []

    # Ensure absolute URL
    if subtitle_url.startswith("//"):
        subtitle_url = "https:" + subtitle_url

    # Download subtitle JSON
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(subtitle_url) as resp:
                resp.raise_for_status()
                subtitle_data = await resp.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        raise NetworkError(f"下载字幕失败: {e}") from e

    if "body" in subtitle_data:
        raw = subtitle_data["body"]
        texts = [item.get("content", "") for item in raw]
        return "\n".join(texts), raw

    return "", []


# ---------------------------------------------------------------------------
# User
# ---------------------------------------------------------------------------


async def get_user_info(uid: int, credential: Credential | None = None) -> dict[str, Any]:
    """Fetch user profile information."""
    u = user.User(uid=uid, credential=credential)
    return await _call_api("获取用户信息", u.get_user_info())


async def get_user_relation_info(uid: int, credential: Credential | None = None) -> dict[str, Any]:
    """Fetch user relation stats (follower count, following count)."""
    u = user.User(uid=uid, credential=credential)
    return await _call_api("获取用户关系信息", u.get_relation_info())


async def get_user_videos(
    uid: int, count: int = 10, credential: Credential | None = None
) -> list[dict[str, Any]]:
    """Fetch a user's latest videos.

    Returns list of video dicts (bvid, title, play, length, etc.).
    """
    u = user.User(uid=uid, credential=credential)

    results: list[dict[str, Any]] = []
    page = 1
    per_page = min(count, 50)

    while len(results) < count:
        try:
            data = await _call_api("获取用户视频列表", u.get_videos(ps=per_page, pn=page))
        except BiliError as e:
            if page == 1:
                raise
            logger.warning("Failed to get videos page %d: %s", page, e)
            break

        vlist = data.get("list", {}).get("vlist", [])
        if not vlist:
            break

        for v in vlist:
            results.append(v)
            if len(results) >= count:
                break

        page += 1
        if page > 20:
            break

    return results


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


async def search_user(keyword: str, page: int = 1) -> list[dict[str, Any]]:
    """Search for users by keyword.

    Returns list of user result dicts.
    """
    res = await _call_api("搜索用户", search.search_by_type(
        keyword=keyword,
        search_type=search.SearchObjectType.USER,
        page=page,
    ))
    return res.get("result", [])


# ---------------------------------------------------------------------------
# Favorites
# ---------------------------------------------------------------------------


async def get_self_info(credential: Credential) -> dict[str, Any]:
    """Get logged-in user's own info."""
    return await _call_api("获取当前登录用户信息", user.get_self_info(credential))


async def get_favorite_list(credential: Credential) -> list[dict[str, Any]]:
    """List all favorite folders for the logged-in user."""
    me = await get_self_info(credential)
    uid = me.get("mid")
    if uid is None:
        raise BiliError("获取收藏夹列表: 当前用户信息缺少 mid")

    fav_data = await _call_api(
        "获取收藏夹列表",
        favorite_list.get_video_favorite_list(uid=uid, credential=credential),
    )
    return fav_data.get("list", [])


async def get_favorite_videos(
    fav_id: int, credential: Credential, page: int = 1
) -> dict[str, Any]:
    """Get videos in a specific favorite folder.

    Returns the raw response dict with 'medias', 'has_more', etc.
    """
    return await _call_api(
        "获取收藏夹内容",
        favorite_list.get_video_favorite_list_content(
            media_id=fav_id, page=page, credential=credential
        ),
    )


# ---------------------------------------------------------------------------
# Hot & Rank
# ---------------------------------------------------------------------------


async def get_hot_videos(pn: int = 1, ps: int = 20) -> dict[str, Any]:
    """Fetch popular/hot videos."""
    return await _call_api("获取热门视频", hot.get_hot_videos(pn=pn, ps=ps))


async def get_rank_videos(day: int = 3) -> dict[str, Any]:
    """Fetch ranking videos (default: 3-day rank)."""
    day_type = rank.RankDayType.THREE_DAY if day == 3 else rank.RankDayType.WEEK
    return await _call_api("获取排行榜", rank.get_rank(day=day_type))


# ---------------------------------------------------------------------------
# Video extras
# ---------------------------------------------------------------------------


def _comment_headers(
    bvid: str, credential: Credential | None = None
) -> dict[str, str]:
    """Browser-like headers with login cookies; required to dodge -352 wbi risk control."""
    headers = {
        "User-Agent": _USER_AGENT,
        "Origin": "https://www.bilibili.com",
        "Referer": f"https://www.bilibili.com/video/{bvid}/",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "sec-ch-ua": '"Chromium";v="133", "Not(A:Brand";v="99", "Google Chrome";v="133"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"macOS"',
    }
    if credential and credential.sessdata:
        cookies = [f"SESSDATA={credential.sessdata}"]
        if credential.bili_jct:
            cookies.append(f"bili_jct={credential.bili_jct}")
        headers["Cookie"] = "; ".join(cookies)
    return headers


async def _get_video_comments_direct(
    aid: int,
    bvid: str,
    page: int,
    credential: Credential | None = None,
) -> dict[str, Any]:
    """Fallback direct API call for video comments when SDK returns empty."""
    api_url = "https://api.bilibili.com/x/v2/reply"
    params = {
        "oid": aid,
        "type": 1,
        "pn": page,
        "ps": 20,
        "sort": 2,  # hot/popular
    }
    headers = _comment_headers(bvid, credential)

    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(api_url, params=params, headers=headers) as resp:
            resp.raise_for_status()
            payload = await resp.json()
    if payload.get("code") != 0:
        raise BiliError(
            f"获取视频评论: [{payload.get('code')}] {payload.get('message', 'Unknown error')}"
        )
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


async def get_video_comments(
    bvid: str, page: int = 1, credential: Credential | None = None
) -> dict[str, Any]:
    """Fetch video comments with SDK-first + direct-API fallback strategy."""
    v = video.Video(bvid=bvid, credential=credential)
    info = await _call_api("获取视频信息", v.get_info())
    aid = info.get("aid")
    if aid is None:
        raise BiliError("获取视频评论: 视频信息缺少 aid")

    sdk_result: dict[str, Any] | None = None
    try:
        sdk_result = await _call_api(
            "获取视频评论",
            comment.get_comments(
                oid=aid,
                type_=comment.CommentResourceType.VIDEO,
                page_index=page,
                order=comment.OrderType.LIKE,
                credential=credential,
            ),
        )
    except BiliError as exc:
        logger.warning("SDK comment fetch failed, fallback to direct API: %s", exc)

    if isinstance(sdk_result, dict) and sdk_result.get("replies"):
        return sdk_result

    try:
        direct_result = await _call_api(
            "获取视频评论",
            _get_video_comments_direct(aid=aid, bvid=bvid, page=page, credential=credential),
        )
        if isinstance(direct_result, dict):
            return direct_result
    except BiliError as exc:
        if isinstance(sdk_result, dict) and sdk_result.get("replies"):
            logger.warning("Direct comment fallback failed, return non-empty SDK result: %s", exc)
            return sdk_result
        logger.warning("Direct comment fallback failed after SDK empty/error: %s", exc)
        raise

    if isinstance(sdk_result, dict):
        return sdk_result
    return {}


async def _get_video_comments_main_page(
    aid: int,
    bvid: str,
    next_cursor: int = 0,
    mode: int = 3,
    ps: int = 30,
    credential: Credential | None = None,
) -> dict[str, Any]:
    """One page via cursor-based /x/v2/reply/main.

    mode=3 walks ALL comments chronologically (hot mode=2 only covers the
    ranked subset); `next` is a 1-based page number, ps is server-clamped to 30.
    """
    api_url = "https://api.bilibili.com/x/v2/reply/main"
    params = {
        "oid": aid,
        "type": 1,
        "mode": mode,
        "ps": ps,
        "next": next_cursor,
    }
    headers = _comment_headers(bvid, credential)

    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(api_url, params=params, headers=headers) as resp:
            resp.raise_for_status()
            payload = await resp.json()
    if payload.get("code") != 0:
        raise BiliError(
            f"获取视频评论: [{payload.get('code')}] {payload.get('message', 'Unknown error')}"
        )
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


async def get_all_video_comments(
    bvid: str,
    credential: Credential | None = None,
    main_interval: float = 1.0,
) -> dict[str, Any]:
    """Fetch ALL top-level comments.

    Primary: time-ordered /x/v2/reply/main cursor walk (mode=3) — the only
    full enumeration; hot-order endpoints (SDK pn, mode=2) only cover the
    ranked subset. Throttled, with minute-scale backoff on gateway 412 risk
    control. If /main is unusable from the start, falls back to the stable
    wbi-signed SDK hot walk, which is partial by nature → truncated=True.

    Returns {'replies': [...], 'count': server-side total (top-level + nested,
    i.e. the number B站 displays), 'fetched_pages': n, 'truncated': bool}.
    """
    v = video.Video(bvid=bvid, credential=credential)
    info = await _call_api("获取视频信息", v.get_info())
    aid = info.get("aid")
    if aid is None:
        raise BiliError("获取视频评论: 视频信息缺少 aid")

    all_replies: list[dict[str, Any]] = []
    seen_rpids: set[int] = set()
    count: int | None = None
    pages = 0
    truncated = False

    def _add(replies: list[dict[str, Any]]) -> None:
        for r in replies:
            rpid = r.get("rpid")
            if rpid is not None and rpid in seen_rpids:
                continue
            if rpid is not None:
                seen_rpids.add(rpid)
            all_replies.append(r)

    next_page = 0
    retries_412 = 0
    while True:
        try:
            data = await _call_api(
                "获取视频评论",
                _get_video_comments_main_page(
                    aid=aid, bvid=bvid, next_cursor=next_page, credential=credential
                ),
            )
        except BiliError as exc:
            if "412" not in str(exc):
                raise
            retries_412 += 1
            # Observed blocks last ~15 min; waits 60/120/300/600s ride one out.
            if retries_412 > 4:
                truncated = True
                logger.warning(
                    "全量评论被风控截断: 已取顶层 %s 条 (%s)", len(all_replies), exc
                )
                break
            await asyncio.sleep(60 * retries_412 * (5 if retries_412 > 2 else 1))
            continue
        retries_412 = 0
        pages += 1
        cursor = data.get("cursor") or {}
        if count is None:
            count = cursor.get("all_count")
            if not isinstance(count, int):
                count = None
        _add(data.get("replies") or [])
        if cursor.get("is_end"):
            break
        nxt = cursor.get("next") or 0
        if nxt <= next_page:
            truncated = True
            logger.warning("全量评论游标不再前进: 已取顶层 %s 条", len(all_replies))
            break
        next_page = nxt
        await asyncio.sleep(main_interval)

    # Fallback: /main unusable from the very start → signed SDK hot walk.
    # Hot order only covers the ranked subset, so always flag as possibly partial.
    if pages == 0:
        truncated = True
        pn = 1
        while True:
            data = await _call_api(
                "获取视频评论",
                comment.get_comments(
                    oid=aid,
                    type_=comment.CommentResourceType.VIDEO,
                    page_index=pn,
                    order=comment.OrderType.LIKE,
                    credential=credential,
                ),
            )
            pages += 1
            if count is None:
                count = (data.get("page") or {}).get("count")
                if not isinstance(count, int):
                    count = None
            replies = data.get("replies") or []
            if not replies:
                break
            _add(replies)
            pn += 1
            await asyncio.sleep(0.35)

    return {
        "replies": all_replies,
        "count": count if count is not None else len(all_replies),
        "fetched_pages": pages,
        "truncated": truncated,
    }


async def get_top_video_comments(
    bvid: str, limit: int = 500, credential: Credential | None = None
) -> dict[str, Any]:
    """Fetch up to `limit` top-level comments in 推荐/hot order.

    Uses the stable wbi-signed SDK pn path (most risk-control-tolerant channel);
    stops at `limit`, at the end of the hot pool (empty page), or when deduped
    pages stop yielding new comments. `count` is the server-side total
    (top-level + nested, i.e. the number B站 displays).
    """
    v = video.Video(bvid=bvid, credential=credential)
    info = await _call_api("获取视频信息", v.get_info())
    aid = info.get("aid")
    if aid is None:
        raise BiliError("获取视频评论: 视频信息缺少 aid")

    all_replies: list[dict[str, Any]] = []
    seen_rpids: set[int] = set()
    count: int | None = None
    pages = 0
    pn = 1
    while len(all_replies) < limit:
        data = await _call_api(
            "获取视频评论",
            comment.get_comments(
                oid=aid,
                type_=comment.CommentResourceType.VIDEO,
                page_index=pn,
                order=comment.OrderType.LIKE,
                credential=credential,
            ),
        )
        pages += 1
        if count is None:
            count = (data.get("page") or {}).get("count")
            if not isinstance(count, int):
                count = None
        replies = data.get("replies") or []
        if not replies:
            break
        added = 0
        for r in replies:
            rpid = r.get("rpid")
            if rpid is not None and rpid in seen_rpids:
                continue
            if rpid is not None:
                seen_rpids.add(rpid)
            all_replies.append(r)
            added += 1
        if added == 0:
            break
        pn += 1
        await asyncio.sleep(0.35)
    return {
        "replies": all_replies[:limit],
        "count": count if count is not None else len(all_replies),
        "fetched_pages": pages,
        "truncated": False,
    }


async def get_video_ai_conclusion(
    bvid: str, credential: Credential | None = None
) -> dict[str, Any]:
    """Fetch AI-generated video summary."""
    v = video.Video(bvid=bvid, credential=credential)
    pages = await _call_api("获取视频分P信息", v.get_pages())
    if not pages:
        return {}
    cid = pages[0].get("cid")
    if not cid:
        return {}
    return await _call_api("获取 AI 总结", v.get_ai_conclusion(cid=cid))


async def get_related_videos(
    bvid: str, credential: Credential | None = None
) -> list[dict[str, Any]]:
    """Fetch related/recommended videos."""
    v = video.Video(bvid=bvid, credential=credential)
    data = await _call_api("获取相关推荐", v.get_related())
    if isinstance(data, list):
        return data
    return []


# ---------------------------------------------------------------------------
# Search (video)
# ---------------------------------------------------------------------------


async def search_video(keyword: str, page: int = 1) -> list[dict[str, Any]]:
    """Search for videos by keyword."""
    res = await _call_api("搜索视频", search.search_by_type(
        keyword=keyword,
        search_type=search.SearchObjectType.VIDEO,
        page=page,
    ))
    return res.get("result", [])


# ---------------------------------------------------------------------------
# Following & Toview
# ---------------------------------------------------------------------------


async def get_followings(
    uid: int, pn: int = 1, ps: int = 20, credential: Credential | None = None
) -> dict[str, Any]:
    """Fetch user's following list."""
    u = user.User(uid=uid, credential=credential)
    return await _call_api("获取关注列表", u.get_followings(pn=pn, ps=ps))


async def modify_user_relation(
    uid: int,
    relation: user.RelationType,
    credential: Credential,
) -> dict[str, Any]:
    """Modify relation to a user (subscribe/unsubscribe/block...)."""
    u = user.User(uid=uid, credential=credential)
    return await _call_api("修改用户关系", u.modify_relation(relation=relation))


async def unfollow_user(uid: int, credential: Credential) -> dict[str, Any]:
    """Unfollow a user by UID."""
    return await modify_user_relation(
        uid=uid,
        relation=user.RelationType.UNSUBSCRIBE,
        credential=credential,
    )


async def get_watch_history(
    page: int = 1, count: int = 30, credential: Credential | None = None
) -> dict[str, Any]:
    """Fetch watch history (观看历史)."""
    if credential is None:
        raise AuthenticationError("credential is required for watch history")
    per_page = max(1, min(count, 100))
    return await _call_api(
        "获取观看历史",
        user.get_self_history(page_num=page, per_page_item=per_page, credential=credential),
    )


async def get_toview(credential: Credential) -> dict[str, Any]:
    """Fetch watch-later (稍后再看) list."""
    data = await _call_api("获取稍后再看列表", homepage.get_favorite_list_and_toview(credential))
    if not isinstance(data, list):
        logger.warning("Unexpected toview payload type: %s", type(data).__name__)
        return {"list": [], "count": 0}
    # data is a list; the item with name="稍后再看" contains toview videos
    for item in data:
        if item.get("name") == "稍后再看" or item.get("id") == 2:
            resp = item.get("mediaListResponse", {})
            return {
                "list": resp.get("list", []),
                "count": resp.get("count", 0),
            }
    return {"list": [], "count": 0}


# ---------------------------------------------------------------------------
# Dynamic Feed
# ---------------------------------------------------------------------------


async def get_dynamic_feed(
    offset: str | int | None = "", credential: Credential | None = None
) -> dict[str, Any]:
    """Fetch dynamic feed (动态时间线)."""
    if credential is None:
        raise AuthenticationError("credential is required for dynamic feed")
    if offset in ("", None):
        parsed_offset = None
    elif isinstance(offset, int):
        parsed_offset = offset
    elif isinstance(offset, str):
        try:
            parsed_offset = int(offset)
        except ValueError as e:
            raise BiliError(f"获取动态时间线: offset 非法: {offset}") from e
    else:
        raise BiliError(f"获取动态时间线: offset 类型不支持: {type(offset).__name__}")

    return await _call_api(
        "获取动态时间线",
        dynamic.get_dynamic_page_info(
            credential=credential,
            pn=1,
            offset=parsed_offset,
        ),
    )


async def post_text_dynamic(text: str, credential: Credential) -> dict[str, Any]:
    """Publish a plain-text dynamic."""
    content = text.strip()
    if not content:
        raise BiliError("发布动态: 文本不能为空")
    info = dynamic.BuildDynamic.empty().add_text(content)
    return await _call_api(
        "发布动态",
        dynamic.send_dynamic(info=info, credential=credential),
    )


async def get_user_dynamics(
    uid: int,
    offset: int = 0,
    need_top: bool = False,
    credential: Credential | None = None,
) -> dict[str, Any]:
    """Fetch a user's own dynamics timeline."""
    u = user.User(uid=uid, credential=credential)
    return await _call_api(
        "获取用户动态",
        u.get_dynamics(offset=offset, need_top=need_top),
    )


async def delete_dynamic(dynamic_id: int, credential: Credential) -> dict[str, Any]:
    """Delete a dynamic by dynamic id."""
    d = dynamic.Dynamic(dynamic_id=dynamic_id, credential=credential)
    return await _call_api("删除动态", d.delete())


# ---------------------------------------------------------------------------
# Interactions (like, coin, triple)
# ---------------------------------------------------------------------------


async def like_video(bvid: str, credential: Credential, undo: bool = False) -> dict[str, Any]:
    """Like or unlike a video."""
    v = video.Video(bvid=bvid, credential=credential)
    return await _call_api("点赞视频", v.like(status=not undo))


async def coin_video(bvid: str, credential: Credential, num: int = 1) -> dict[str, Any]:
    """Give coins to a video (1 or 2)."""
    v = video.Video(bvid=bvid, credential=credential)
    return await _call_api("投币", v.pay_coin(num=num))


async def triple_video(bvid: str, credential: Credential) -> dict[str, Any]:
    """Triple (like + coin + favorite) a video."""
    v = video.Video(bvid=bvid, credential=credential)
    return await _call_api("一键三连", v.triple())


# ---------------------------------------------------------------------------
# Audio extraction
# ---------------------------------------------------------------------------

_DOWNLOAD_HEADERS = {
    "User-Agent": _USER_AGENT,
    "Referer": "https://www.bilibili.com",
}


def _stream_records(download_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Return raw media stream records from a download URL response."""
    video_info = download_data.get("video_info")
    if isinstance(video_info, dict):
        download_data = video_info

    if isinstance(download_data.get("durl"), list):
        return [item for item in download_data["durl"] if isinstance(item, dict)]

    dash = download_data.get("dash")
    if not isinstance(dash, dict):
        return []

    records: list[dict[str, Any]] = []
    for key in ("video", "audio"):
        values = dash.get(key)
        if isinstance(values, list):
            records.extend(item for item in values if isinstance(item, dict))

    for key in ("flac", "dolby"):
        value = dash.get(key)
        if not isinstance(value, dict):
            continue
        audio = value.get("audio")
        if isinstance(audio, dict):
            records.append(audio)
        elif isinstance(audio, list):
            records.extend(item for item in audio if isinstance(item, dict))

    return records


def _stream_url(record: dict[str, Any]) -> str | None:
    for key in ("baseUrl", "base_url", "url"):
        value = record.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _backup_urls(record: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    for key in ("backupUrl", "backup_url"):
        value = record.get(key)
        if isinstance(value, str):
            values = [value]
        elif isinstance(value, list):
            values = value
        else:
            values = []
        urls.extend(item for item in values if isinstance(item, str) and item)
    return list(dict.fromkeys(urls))


def _stream_urls(download_data: dict[str, Any], selected_url: str) -> list[str]:
    """Return the selected stream URL followed by any CDN mirrors."""
    for record in _stream_records(download_data):
        if _stream_url(record) == selected_url:
            return list(dict.fromkeys([selected_url, *_backup_urls(record)]))
    return [selected_url]


async def get_audio_urls(bvid: str, credential: Credential | None = None) -> list[str]:
    """Get the best audio stream URL and any advertised CDN mirrors."""
    from bilibili_api.video import AudioQuality, VideoDownloadURLDataDetecter

    v = video.Video(bvid=bvid, credential=credential)
    download_data = await _call_api("获取下载地址", v.get_download_url(page_index=0))
    detector = VideoDownloadURLDataDetecter(download_data)
    streams = detector.detect_best_streams(
        audio_max_quality=AudioQuality._64K,
        no_dolby_audio=True,
        no_hires=True,
    )

    selected_url = None
    if detector.check_flv_mp4_stream():
        if streams and streams[0] and hasattr(streams[0], "url"):
            selected_url = streams[0].url
    else:
        # DASH: audio is at index 1
        if len(streams) >= 2 and streams[1] is not None and hasattr(streams[1], "url"):
            selected_url = streams[1].url
        else:
            # Fallback: find any stream with audio_quality
            for stream in streams:
                if stream is not None and hasattr(stream, "audio_quality") and hasattr(stream, "url"):
                    selected_url = stream.url
                    break

    if selected_url:
        return _stream_urls(download_data, selected_url)
    raise BiliError("无法获取音频流（可能是会员专属视频）")


async def get_audio_url(bvid: str, credential: Credential | None = None) -> str:
    """Get the best audio stream URL for a video (DASH preferred)."""
    return (await get_audio_urls(bvid, credential=credential))[0]


def _audio_range(response: aiohttp.ClientResponse, offset: int, total: int | None) -> tuple[int, int]:
    """Validate a 206 response and return the exclusive end and full size."""
    value = response.headers.get("Content-Range", "")
    match = re.fullmatch(r"bytes ([0-9]{1,20})-([0-9]{1,20})/([0-9]{1,20})", value, re.IGNORECASE)
    if not match:
        raise NetworkError("206 缺少有效的 Content-Range")
    start, end, size = map(int, match.groups())
    if start != offset or end < start or end >= size or (total is not None and total != size):
        raise NetworkError("206 字节范围或总长度不一致")
    if response.content_length is not None and response.content_length != end - start + 1:
        raise NetworkError("206 Content-Length 与字节范围不符")
    return end + 1, size


async def _download_audio_mirror(session: aiohttp.ClientSession, url: str, path: str) -> int:
    """Start fresh on each mirror, continuing only contiguous ranges from that mirror."""
    headers = {**_DOWNLOAD_HEADERS, "Accept": "*/*", "Accept-Encoding": "identity"}
    offset = 0
    total = None
    etag = None
    with open(path, "wb") as output:
        while True:
            headers["Range"] = f"bytes={offset}-"
            async with session.get(url, headers=headers) as resp:
                resp.raise_for_status()
                if resp.status not in (200, 206):
                    raise NetworkError(str(resp.status))
                if resp.content_type in ("text/html", "application/json", "application/xhtml+xml"):
                    raise NetworkError(f"{resp.status} {resp.content_type}")
                if resp.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise NetworkError("不支持压缩的音频响应")

                expected: int | None
                if resp.status == 206:
                    expected, total = _audio_range(resp, offset, total)
                    current_etag = resp.headers.get("ETag")
                    if offset == 0:
                        etag = current_etag
                        if etag and not etag.startswith("W/"):
                            headers["If-Range"] = etag
                    elif etag and current_etag and current_etag != etag:
                        raise NetworkError("206 音频内容已变更")
                else:
                    if offset or "Content-Range" in resp.headers:
                        raise NetworkError("200 响应与请求范围不符")
                    expected = resp.content_length
                    if expected is None and resp.headers.get("Transfer-Encoding", "").lower() != "chunked":
                        raise NetworkError("200 响应无法确认结束位置")

                async for chunk in resp.content.iter_chunked(256 * 1024):
                    offset += len(chunk)
                    if expected is not None and offset > expected:
                        raise NetworkError("音频数据超出请求范围")
                    output.write(chunk)

                if not offset or (expected is not None and offset != expected):
                    raise NetworkError("音频数据为空或长度不符")
                if total is None or offset == total:
                    return offset


async def download_audio(audio_url: str | list[str], output_path: str) -> int:
    """Download a complete audio file, preserving the previous file on failure."""
    urls = [audio_url] if isinstance(audio_url, str) else audio_url
    candidates = list(dict.fromkeys(url for url in urls if url))
    if not candidates:
        raise NetworkError("音频下载失败: 没有可用的音频镜像")

    directory = os.path.dirname(output_path) or "."
    os.makedirs(directory, exist_ok=True)
    failures: dict[str, str] = {}
    max_attempts = 3
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        partial = os.path.join(tmp, "audio.part")
        async with aiohttp.ClientSession(auto_decompress=False) as session:
            for attempt in range(max_attempts):
                # Try all mirrors before backing off for transient failures.
                retry = []
                for candidate in candidates:
                    try:
                        host = urlparse(candidate).hostname
                    except ValueError:
                        host = None
                    if not host:
                        failures[candidate] = "无效的镜像地址"
                        continue
                    try:
                        size = await asyncio.wait_for(_download_audio_mirror(session, candidate, partial), timeout=300)
                    except aiohttp.ClientResponseError as exc:
                        reason = str(exc.status)
                        if exc.status in (408, 429, 500, 502, 503, 504):
                            retry.append(candidate)
                    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                        reason = type(exc).__name__
                        retry.append(candidate)
                    except NetworkError as exc:
                        reason = str(exc)
                    else:
                        os.replace(partial, output_path)
                        return size

                    failures[candidate] = f"{host}:{reason}"
                    logger.warning("Audio download failed for %s", failures[candidate])

                if not retry:
                    break
                candidates = retry
                if attempt < max_attempts - 1:
                    await asyncio.sleep(2)

    details = ", ".join(failures.values())
    raise NetworkError(f"音频下载失败: 所有镜像均失败 ({details})")


def split_audio(input_path: str, output_dir: str, segment_seconds: int = 25) -> list[str]:
    """Split audio into WAV segments using PyAV.

    Returns list of segment file paths.
    Each segment is 16kHz mono PCM s16le WAV — ready for ASR APIs.
    """
    try:
        import av as pyav
    except ImportError:
        raise BiliError(
            "音频切分需要 PyAV 库。请安装: pip install av\n"
            "或: uv add av"
        ) from None

    if segment_seconds <= 0:
        raise BiliError("segment_seconds 必须大于 0")

    os.makedirs(output_dir, exist_ok=True)

    def _write_segment(frames: list, seg_idx: int) -> str:
        seg_path = os.path.join(output_dir, f"seg_{seg_idx:03d}.wav")
        out = None
        try:
            out = pyav.open(seg_path, "w", format="wav")
            out_stream = out.add_stream("pcm_s16le", rate=16000, layout="mono")
            resampler = pyav.AudioResampler(format="s16", layout="mono", rate=16000)
            for fr in frames:
                fr.pts = None
                for resampled in resampler.resample(fr):
                    for pkt in out_stream.encode(resampled):
                        out.mux(pkt)
            for pkt in out_stream.encode():
                out.mux(pkt)
        finally:
            if out is not None:
                out.close()
        return seg_path

    input_container = None
    try:
        input_container = pyav.open(input_path)
        if not input_container.streams.audio:
            raise BiliError("音频解码失败: 无音频流")

        chunk_paths = []
        current_samples = 0
        segment_frames: list = []
        seg_idx = 0
        samples_per_segment = None
        decoded_any = False

        for frame in input_container.decode(audio=0):
            decoded_any = True
            if samples_per_segment is None:
                frame_rate = frame.sample_rate or 16000
                samples_per_segment = segment_seconds * frame_rate

            segment_frames.append(frame)
            current_samples += frame.samples or 0

            if samples_per_segment and current_samples >= samples_per_segment:
                chunk_paths.append(_write_segment(segment_frames, seg_idx))
                seg_idx += 1
                current_samples = 0
                segment_frames = []

        if not decoded_any:
            raise BiliError("音频解码失败: 无帧数据")

        if segment_frames:
            chunk_paths.append(_write_segment(segment_frames, seg_idx))

        return chunk_paths
    finally:
        if input_container is not None:
            input_container.close()
