"""Video related command."""

from __future__ import annotations

import click
from rich.table import Table

from .. import payloads
from . import common


@click.command()
@click.argument("bv_or_url")
@click.option("--subtitle", "-s", is_flag=True, help="显示字幕内容。")
@click.option("--subtitle-timeline", "-st", is_flag=True, help="显示带时间线的字幕。")
@click.option(
    "--subtitle-format",
    type=click.Choice(["timeline", "srt"]),
    default="timeline",
    help="字幕格式：timeline 或 srt。",
)
@click.option(
    "--comments", "-c", is_flag=True,
    help="显示评论。默认按推荐序取前 500 条有效评论（稳定签名通道）；-p 看单页，--all 全量，--top N 自定义条数。",
)
@click.option(
    "--page",
    "-p",
    "comments_page",
    type=click.IntRange(min=1),
    default=None,
    help="只看指定页（走原单页通道）；不写 -p 则默认走推荐序前 500 条。",
)
@click.option(
    "--all",
    "comments_all",
    is_flag=True,
    help="配合 -c 拉取全部顶层评论：时间序游标全量枚举，节流避风控；被风控时降级热榜并如实标注截断。",
)
@click.option(
    "--top",
    "comments_top",
    type=click.IntRange(min=1),
    is_flag=False,
    flag_value=500,
    default=None,
    help="配合 -c 按推荐（热榜）序取前 N 条，默认 500；走稳定签名通道，量不够就全拿。",
)
@click.option(
    "--min-replies",
    "comments_min_replies",
    type=click.IntRange(min=0),
    default=0,
    help="只保留楼中楼数 ≥ N 的评论（讨论度过滤）。",
)
@click.option(
    "--min-chars",
    "comments_min_chars",
    type=click.IntRange(min=0),
    default=0,
    help="只保留正文字数 ≥ N 的评论。",
)
@click.option("--ai", is_flag=True, help="显示 AI 总结。")
@click.option("--related", "-r", is_flag=True, help="显示相关推荐视频。")
@common.structured_output_options
def video(
    bv_or_url: str,
    subtitle: bool,
    subtitle_timeline: bool,
    subtitle_format: str,
    comments: bool,
    comments_page: int | None,
    comments_all: bool,
    comments_top: int | None,
    comments_min_replies: int,
    comments_min_chars: int,
    ai: bool,
    related: bool,
    as_json: bool,
    as_yaml: bool,
):
    """查看视频详情。

    BV_OR_URL 可以是 BV 号（如 BV1xxx）或完整 URL。
    """
    from .. import client

    output_format = common.resolve_output_format(as_json=as_json, as_yaml=as_yaml)

    bvid = common.extract_bvid_or_exit(bv_or_url)
    needs_optional_cred = subtitle or subtitle_timeline or comments or ai or related
    cred = common.get_credential(mode="optional") if needs_optional_cred else None

    info = common.run_or_exit(
        client.get_video_info(bvid, credential=None),
        "获取视频信息失败",
    )

    subtitle_text = ""
    subtitle_items: list[dict] = []
    ai_summary = ""
    comments_items: list[dict] = []
    related_items: list[dict] = []
    warnings: list[dict[str, str]] = []

    if subtitle or subtitle_timeline:
        sub_data = common.run_optional(
            client.get_video_subtitle(bvid, credential=cred),
            "获取字幕失败",
        )
        if sub_data is not None:
            subtitle_text, subtitle_items = sub_data
        else:
            warnings.append({"code": "subtitle_unavailable", "message": "获取字幕失败"})

    if ai:
        ai_data = common.run_optional(
            client.get_video_ai_conclusion(bvid, credential=cred),
            "获取 AI 总结失败",
        )
        if ai_data is not None:
            ai_summary = ai_data.get("model_result", {}).get("summary", "")
        else:
            warnings.append({"code": "ai_summary_unavailable", "message": "获取 AI 总结失败"})

    if comments:
        if comments_all and comments_page is not None:
            raise click.UsageError("--page 与 --all 互斥：--all 从第一页翻到结尾。")
        if comments_top is not None and comments_all:
            raise click.UsageError("--top 与 --all 互斥：--top 按推荐序限量，--all 时间序全量。")
        if comments_top is not None and comments_page is not None:
            raise click.UsageError("--page 与 --top 互斥。")
        if comments_all:
            cm_data = common.run_optional(
                client.get_all_video_comments(bvid, credential=cred),
                "获取全部评论失败",
            )
        elif comments_page is not None:
            cm_data = common.run_optional(
                client.get_video_comments(bvid, page=comments_page, credential=cred),
                "获取评论失败",
            )
        else:
            if comments_top is None:
                comments_top = 500
            cm_data = common.run_optional(
                client.get_top_video_comments(bvid, limit=comments_top, credential=cred),
                "获取热门评论失败",
            )
        if cm_data is not None:
            comments_items = cm_data.get("replies") or []
            if comments_all and cm_data.get("truncated"):
                warnings.append({
                    "code": "comments_truncated",
                    "message": (
                        f"全量评论可能不完整：已拉取顶层 {len(comments_items)} 条"
                        "（风控限制，稍后重试可续拉）"
                    ),
                })
        else:
            warnings.append({"code": "comments_unavailable", "message": "获取评论失败"})

    comments_fetched = len(comments_items)
    if comments and (comments_min_replies or comments_min_chars):
        if comments_min_replies:
            comments_items = [
                c for c in comments_items
                if (c.get("rcount") or 0) >= comments_min_replies
            ]
        if comments_min_chars:
            comments_items = [
                c for c in comments_items
                if len(c.get("content", {}).get("message") or "") >= comments_min_chars
            ]

    if related:
        rel_list = common.run_optional(
            client.get_related_videos(bvid, credential=cred),
            "获取相关推荐失败",
        )
        if rel_list is not None:
            related_items = rel_list
        else:
            warnings.append({"code": "related_unavailable", "message": "获取相关推荐失败"})

    structured_payload = payloads.normalize_video_command_payload(
        info,
        subtitle_text=subtitle_text,
        subtitle_items=subtitle_items,
        subtitle_format=subtitle_format if subtitle_timeline else "plain",
        ai_summary=ai_summary,
        comments=comments_items,
        related=related_items,
        warnings=warnings,
    )
    if common.emit_structured(structured_payload, output_format):
        return

    stat = info.get("stat", {})
    owner = info.get("owner", {})

    table = Table(title=f"📺 {info.get('title', bvid)}", show_header=False, border_style="blue")
    table.add_column("Field", style="bold cyan", width=12)
    table.add_column("Value")

    table.add_row("BV号", bvid)
    table.add_row("标题", info.get("title", ""))
    table.add_row("UP主", f"{owner.get('name', '')}  (UID: {owner.get('mid', '')})")
    table.add_row("时长", common.format_duration(info.get("duration", 0)))
    table.add_row("播放", common.format_count(stat.get("view", 0)))
    table.add_row("弹幕", common.format_count(stat.get("danmaku", 0)))
    table.add_row("点赞", common.format_count(stat.get("like", 0)))
    table.add_row("投币", common.format_count(stat.get("coin", 0)))
    table.add_row("收藏", common.format_count(stat.get("favorite", 0)))
    table.add_row("分享", common.format_count(stat.get("share", 0)))
    table.add_row("链接", f"https://www.bilibili.com/video/{bvid}")

    desc = info.get("desc", "").strip()
    if desc:
        table.add_row("简介", desc[:200])

    common.console.print(table)

    if subtitle or subtitle_timeline:
        common.console.print("\n[bold]📝 字幕内容:[/bold]\n")
        if subtitle_timeline and subtitle_items:
            display_content = client.format_subtitle_timeline(subtitle_items, output_format=subtitle_format)
        else:
            display_content = subtitle_text

        if display_content:
            common.console.print(display_content)
        else:
            common.console.print("[yellow]⚠️  无字幕（可能需要登录或视频无字幕）[/yellow]")

    if ai:
        common.console.print("\n[bold]🤖 AI 总结:[/bold]\n")
        if ai_summary:
            common.console.print(ai_summary)
        else:
            common.console.print("[yellow]⚠️  该视频暂无 AI 总结[/yellow]")

    if comments:
        filter_note = (
            f"，过滤后 {len(comments_items)} 条"
            if comments_fetched != len(comments_items)
            else ""
        )
        if comments_all:
            mark = " ⚠️ 被风控截断" if cm_data is not None and cm_data.get("truncated") else ""
            summary = (
                f" [dim](B站计数 {cm_data.get('count', '?')} 条含楼中楼，"
                f"顶层已拉全 {comments_fetched} 条 / "
                f"{cm_data.get('fetched_pages', '?')} 页{mark}{filter_note})[/dim]"
            )
            common.console.print(f"\n[bold]💬 全部评论:[/bold]{summary}\n")
            shown = comments_items
        elif comments_top is not None:
            summary = (
                f" [dim](推荐序取前 {comments_top}，拉到 {comments_fetched} 条 / "
                f"{cm_data.get('fetched_pages', '?')} 页{filter_note})[/dim]"
            )
            common.console.print(f"\n[bold]💬 推荐评论:[/bold]{summary}\n")
            shown = comments_items
        else:
            extra = f" [dim]({comments_fetched} 条{filter_note})[/dim]" if filter_note else ""
            common.console.print(f"\n[bold]💬 热门评论:[/bold]{extra}\n")
            shown = comments_items[:10]
        if not comments_items:
            common.console.print("[yellow]暂无评论[/yellow]")
        else:
            for c in shown:
                member = c.get("member", {})
                content = c.get("content", {}).get("message", "")
                likes = c.get("like", 0)
                rcount = c.get("rcount") or 0
                uname = member.get("uname", "")
                common.console.print(f"  [cyan]{uname}[/cyan]  [dim](👍 {likes} · 💬 {rcount})[/dim]")
                common.console.print(f"  {content[:120]}")
                common.console.print()

    if related:
        common.console.print()
        if related_items:
            table = Table(title="📎 相关推荐", border_style="blue")
            table.add_column("#", style="dim", width=4)
            table.add_column("BV号", style="cyan", width=14)
            table.add_column("标题", max_width=40)
            table.add_column("UP主", width=12)
            table.add_column("播放", width=8, justify="right")

            for i, rv in enumerate(related_items[:10], 1):
                ro = rv.get("owner", {})
                rs = rv.get("stat", {})
                table.add_row(
                    str(i),
                    rv.get("bvid", ""),
                    rv.get("title", "")[:40],
                    ro.get("name", "")[:12],
                    common.format_count(rs.get("view", 0)),
                )
            common.console.print(table)
