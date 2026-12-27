"""Download the best available DASH streams without transcoding."""

import shutil
import subprocess
import tempfile
from pathlib import Path

import click

from .. import client
from . import common


def best_stream(records):
    candidates = [r for r in records if client._stream_url(r)]
    if not candidates:
        raise click.ClickException("缺少可用的 DASH 流")
    return max(candidates, key=lambda r: (r.get("id", 0), r.get("bandwidth", 0)))


async def fetch(bvid, credential, directory):
    video = client.video.Video(bvid=bvid, credential=credential)
    data = await client._call_api("获取下载地址", video.get_download_url(page_index=0))
    dash = data.get("dash") or {}
    picture = best_stream(dash.get("video") or [])
    sound = best_stream(dash.get("audio") or [])
    click.echo(f"{picture.get('width')}x{picture.get('height')} {picture.get('codecs')}")
    for name, record in (("video", picture), ("audio", sound)):
        url = client._stream_url(record)
        assert url is not None
        urls = client._stream_urls(data, url)
        await client.download_audio(urls, str(directory / name))


@click.command()
@click.argument("video_id")
@click.option("-o", "--output", type=click.Path(path_type=Path, dir_okay=False))
def download(video_id, output):
    """用登录态下载首 P 最高可用画质和标准音轨（AV/BV/链接，需要 ffmpeg）。"""
    bvid = common.extract_bvid_or_exit(video_id)
    target = (output or Path(f"{bvid}.mp4")).resolve()
    if target.exists():
        raise click.ClickException(f"文件已存在: {target}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise click.ClickException("请先安装 ffmpeg")
    credential = common.get_credential(mode="read")
    if not credential:
        click.echo("未登录，使用游客画质", err=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        directory = Path(tmp)
        common.run_or_exit(fetch(bvid, credential, directory), "下载媒体")
        result = subprocess.run([
            ffmpeg, "-nostdin", "-v", "error", "-n", "-i", str(directory / "video"),
            "-i", str(directory / "audio"), "-c", "copy", str(directory / "out.mp4"),
        ])
        if result.returncode:
            raise click.ClickException("ffmpeg 合并失败")
        try:
            target.hardlink_to(directory / "out.mp4")
        except OSError as exc:
            raise click.ClickException(str(exc)) from exc
    click.echo(str(target))
