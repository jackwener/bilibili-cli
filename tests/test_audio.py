"""Tests for audio extraction command and client functions."""

import asyncio
import io
import wave
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from click.testing import CliRunner

from bili_cli import client
from bili_cli.cli import cli
from bili_cli.exceptions import BiliError, NetworkError


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def mock_video_info():
    return {
        "title": "Test Video",
        "duration": 120,
        "stat": {"view": 1000},
        "owner": {"name": "TestUP", "mid": 123},
    }


# ===== Client tests =====


@pytest.mark.asyncio
async def test_get_audio_url_dash():
    mock_download_data = {"dash": {"audio": [{"baseUrl": "https://example.com/audio.m4s"}]}}
    mock_stream = MagicMock()
    mock_stream.url = "https://example.com/audio.m4s"
    mock_stream.audio_quality = 30216

    with patch("bili_cli.client.video.Video") as MockVideo, \
         patch("bili_cli.client.video.VideoDownloadURLDataDetecter") as MockDetector:
        MockVideo.return_value.get_download_url = AsyncMock(return_value=mock_download_data)
        detector_instance = MockDetector.return_value
        detector_instance.check_flv_mp4_stream.return_value = False
        detector_instance.detect_best_streams.return_value = [None, mock_stream]

        url = await client.get_audio_url("BV1test12345")
        assert url == "https://example.com/audio.m4s"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["dash", "durl"])
async def test_get_audio_urls_includes_only_selected_mirrors(kind):
    primary = "https://primary.example.com/audio.m4s"
    backup = "https://backup.example.com/audio.m4s"
    other = "https://other.example.com/audio.m4s"
    mirrors = {"backupUrl": [primary, backup, None, ""], "backup_url": other}
    if kind == "dash":
        data = {"video_info": {"dash": {
            "video": [],
            "audio": [
                {"id": 30280, "baseUrl": "https://other.example.com/hq", "backupUrl": ["https://wrong.example.com"]},
                {"id": 30216, "base_url": primary, **mirrors},
            ],
        }}}
    else:
        data = {"format": "mp4", "durl": [{"url": primary, **mirrors}]}

    with patch("bili_cli.client.video.Video") as mock_video:
        mock_video.return_value.get_download_url = AsyncMock(return_value=data)
        assert await client.get_audio_urls("BV1test12345") == [primary, backup, other]
        assert await client.get_audio_url("BV1test12345") == primary


@pytest.mark.asyncio
async def test_get_audio_url_no_stream_raises():
    mock_download_data = {}

    with patch("bili_cli.client.video.Video") as MockVideo, \
         patch("bili_cli.client.video.VideoDownloadURLDataDetecter") as MockDetector:
        MockVideo.return_value.get_download_url = AsyncMock(return_value=mock_download_data)
        detector_instance = MockDetector.return_value
        detector_instance.check_flv_mp4_stream.return_value = False
        detector_instance.detect_best_streams.return_value = [None, None]

        with pytest.raises(BiliError, match="无法获取音频流"):
            await client.get_audio_url("BV1test12345")


@pytest.mark.asyncio
async def test_unknown_video_codec_is_skipped_before_detection():
    """An unrecognised video codec must not reach the upstream detector (#23).

    Older bilibili-api-python releases map such a stream to ``video_codecs=None``
    and crash sorting it, even though audio extraction never needs the video
    stream. Known-codec video streams and the audio streams pass through, and
    the caller's download data is left untouched.
    """
    data = {"dash": {
        "video": [
            {"id": 80, "codecs": "vvc1.1.6.L123", "base_url": "https://example.com/unknown.m4s"},
            {"id": 80, "codecs": "avc1.640028", "base_url": "https://example.com/avc.m4s"},
            {"id": 64, "base_url": "https://example.com/no-codec.m4s"},
        ],
        "audio": [{"id": 30216, "codecs": "mp4a.40.2", "base_url": "https://example.com/audio.m4s"}],
    }}
    mock_stream = MagicMock()
    mock_stream.url = "https://example.com/audio.m4s"

    with patch("bili_cli.client.video.Video") as MockVideo, \
         patch("bili_cli.client.video.VideoDownloadURLDataDetecter") as MockDetector:
        MockVideo.return_value.get_download_url = AsyncMock(return_value=data)
        detector_instance = MockDetector.return_value
        detector_instance.check_flv_mp4_stream.return_value = False
        detector_instance.detect_best_streams.return_value = [None, mock_stream]

        assert await client.get_audio_url("BV1test12345") == "https://example.com/audio.m4s"

    seen = MockDetector.call_args.args[0]
    assert [item["base_url"] for item in seen["dash"]["video"]] == ["https://example.com/avc.m4s"]
    assert seen["dash"]["audio"] == data["dash"]["audio"]
    assert len(data["dash"]["video"]) == 3


@pytest.mark.asyncio
async def test_detector_crash_on_unknown_codec_falls_back_to_audio_stream():
    """If the upstream detector still crashes, select the audio stream directly."""
    data = {"dash": {
        "video": [{"id": 80, "codecs": "vvc1.1.6.L123", "baseUrl": "https://example.com/unknown.m4s"}],
        "audio": [
            {"id": 30280, "baseUrl": "https://example.com/audio-192.m4s"},
            {"id": 30216, "baseUrl": "https://example.com/audio-64.m4s",
             "backupUrl": ["https://example.com/audio-64-backup.m4s"]},
        ],
    }}

    with patch("bili_cli.client.video.Video") as MockVideo, \
         patch("bili_cli.client.video.VideoDownloadURLDataDetecter") as MockDetector:
        MockVideo.return_value.get_download_url = AsyncMock(return_value=data)
        MockDetector.return_value.detect_best_streams.side_effect = AttributeError(
            "'NoneType' object has no attribute 'value'"
        )

        assert await client.get_audio_urls("BV1test12345") == [
            "https://example.com/audio-64.m4s",
            "https://example.com/audio-64-backup.m4s",
        ]


@pytest.mark.asyncio
async def test_fallback_degrades_to_lowest_known_audio_quality():
    """No 64K stream: degrade to the lowest known quality, skipping Dolby/Hi-Res/unknown ids."""
    data = {"dash": {"video": [], "audio": [
        {"id": 30251, "baseUrl": "https://example.com/hires.m4s"},
        {"id": 30250, "baseUrl": "https://example.com/dolby.m4s"},
        {"id": 99999, "baseUrl": "https://example.com/unknown.m4s"},
        {"id": 30280, "baseUrl": "https://example.com/audio-192.m4s"},
        {"id": 30232, "baseUrl": "https://example.com/audio-132.m4s"},
    ]}}

    with patch("bili_cli.client.video.Video") as mock_video:
        mock_video.return_value.get_download_url = AsyncMock(return_value=data)
        assert await client.get_audio_url("BV1test12345") == "https://example.com/audio-132.m4s"


def test_split_audio_import_error():
    """split_audio should raise BiliError when PyAV is not installed."""
    import builtins

    original_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "av":
            raise ImportError("no av")
        return original_import(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=fake_import):
        with pytest.raises(BiliError, match="PyAV"):
            client.split_audio("/nonexistent", "/tmp/test_out", segment_seconds=25)


def test_split_audio_invalid_segment_seconds():
    with patch.dict("sys.modules", {"av": MagicMock()}):
        with pytest.raises(BiliError, match="segment_seconds 必须大于 0"):
            client.split_audio("/nonexistent", "/tmp/test_out", segment_seconds=0)


@asynccontextmanager
async def _cdn(*responses):
    """Serve real HTTP responses in order and capture each request."""
    pending = iter(responses)
    requests = []

    async def serve(request):
        requests.append((request.path, request.headers))
        return next(pending, web.Response(status=404))

    app = web.Application()
    app.router.add_get("/{path}", serve)
    async with TestServer(app) as server:
        yield str(server.make_url("/")), requests


def _partial(body, byte_range, **headers):
    return web.Response(status=206, body=body, headers={"Content-Range": f"bytes {byte_range}", **headers})


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 206])
async def test_download_audio_streams_chunks_to_file(tmp_path, status):
    body = bytes(range(256)) * 2049
    response = _partial(body, f"0-{len(body) - 1}/{len(body)}") if status == 206 else web.Response(body=body)
    output = tmp_path / "nested" / "a.m4a"
    async with _cdn(response) as (url, requests):
        assert await client.download_audio(url + "audio", str(output)) == len(body)
    assert output.read_bytes() == body
    [(_, headers)] = requests
    assert headers["User-Agent"] == client._USER_AGENT
    assert headers["Referer"] == "https://www.bilibili.com"
    assert headers["Range"] == "bytes=0-"
    assert headers["Accept"] == "*/*"


@pytest.mark.asyncio
async def test_download_audio_falls_back_and_completes_capped_ranges(tmp_path):
    output = tmp_path / "a.m4a"
    async with _cdn(
        web.Response(status=403),
        web.Response(status=567),
        _partial(b"abc", "0-2/8", ETag='"v1"'),
        _partial(b"def", "3-5/8", ETag='"v1"'),
        _partial(b"gh", "6-7/8", ETag='"v1"'),
    ) as (url, requests):
        urls = [url + name for name in ("primary", "primary", "mirror1", "mirror2")]
        assert await client.download_audio(urls, str(output)) == 8
    assert output.read_bytes() == b"abcdefgh"
    assert [(path, h["Range"]) for path, h in requests] == [
        ("/primary", "bytes=0-"), ("/mirror1", "bytes=0-"),
        ("/mirror2", "bytes=0-"), ("/mirror2", "bytes=3-"), ("/mirror2", "bytes=6-"),
    ]
    assert requests[-1][1]["If-Range"] == '"v1"'


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "body", "headers"), [
    (200, b"", {}),
    (200, b"<html>error</html>", {"Content-Type": "text/html"}),
    (206, b"abc", {}),
    (206, b"abc", {"Content-Range": "nonsense"}),
    (206, b"abc", {"Content-Range": "bytes 0-2/*"}),
    (206, b"abc", {"Content-Range": "bytes 1-3/4"}),
    (206, b"abc", {"Content-Range": "bytes 0-2/2"}),
    (206, b"abc", {"Content-Range": "bytes 0-3/4"}),
    (206, b"abc", {"Content-Range": "bytes 0-1/2"}),
    (206, b"", {"Content-Range": "bytes 0-0/1"}),
])
async def test_download_audio_invalid_response_uses_backup(tmp_path, status, body, headers):
    output = tmp_path / "a.m4a"
    async with _cdn(web.Response(status=status, body=body, headers=headers), web.Response(body=b"good")) as (url, requests):
        assert await client.download_audio([url + "bad", url + "good"], str(output)) == 4
    assert [path for path, _ in requests] == ["/bad", "/good"]
    assert output.read_bytes() == b"good"


@pytest.mark.asyncio
@pytest.mark.parametrize(("byte_range", "etag"), [
    ("0-1/4", '"v1"'),  # repeated
    ("3-3/4", '"v1"'),  # gap
    ("2-3/5", '"v1"'),  # changed total
    ("2-3/4", '"v2"'),  # different representation
])
async def test_download_audio_never_splices_mirrors(tmp_path, byte_range, etag):
    output = tmp_path / "a.m4a"
    async with _cdn(
        _partial(b"aa", "0-1/4", ETag='"v1"'),
        _partial(b"bb", byte_range, ETag=etag),
        _partial(b"good", "0-3/4"),
    ) as (url, requests):
        assert await client.download_audio([url + "primary", url + "backup"], str(output)) == 4
    assert [(path, h["Range"]) for path, h in requests] == [
        ("/primary", "bytes=0-"), ("/primary", "bytes=2-"), ("/backup", "bytes=0-"),
    ]
    assert output.read_bytes() == b"good"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 206])
async def test_download_audio_chunked_body(tmp_path, status):
    output = tmp_path / "a.m4a"
    # The first chunked response ends early despite its declared range.
    short = _partial(b"abc", "0-3/4")
    good = _partial(b"good", "0-3/4") if status == 206 else web.Response(body=b"good")
    short.enable_chunked_encoding()
    good.enable_chunked_encoding()
    async with _cdn(short, good) as (url, requests):
        assert await client.download_audio([url + "bad", url + "good"], str(output)) == 4
    assert [path for path, _ in requests] == ["/bad", "/good"]
    assert output.read_bytes() == b"good"


@pytest.mark.asyncio
async def test_download_audio_invalid_mirror_and_ignored_continuation(tmp_path):
    output = tmp_path / "a.m4a"
    async with _cdn(_partial(b"ab", "0-1/4"), web.Response(body=b"abcd"), web.Response(body=b"good")) as (url, requests):
        urls = ["https://[invalid", url + "primary", url + "backup"]
        assert await client.download_audio(urls, str(output)) == 4
    assert [path for path, _ in requests] == ["/primary", "/primary", "/backup"]
    assert output.read_bytes() == b"good"


@pytest.mark.asyncio
async def test_download_audio_no_valid_mirrors(tmp_path):
    with pytest.raises(NetworkError, match="没有可用的音频镜像"):
        await client.download_audio([], str(tmp_path / "out"))
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_download_audio_error_lists_refused_mirrors(tmp_path):
    output = tmp_path / "a.m4a"
    async with _cdn(web.Response(status=403), web.Response(status=567)) as (url, requests):
        with pytest.raises(NetworkError, match=r"127\.0\.0\.1(?::\d+)?:403.*localhost(?::\d+)?:567") as error:
            await client.download_audio([url + "primary?sig=private", url.replace("127.0.0.1", "localhost") + "backup"], str(output))
    assert "private" not in str(error.value)
    assert len(requests) == 2
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_download_audio_disconnect_preserves_existing_file(tmp_path):
    output = tmp_path / "a.m4a"
    output.write_bytes(b"previous file")
    responses = [web.Response(body=b"partial", headers={"Content-Length": "100"}) for _ in range(3)]
    for response in responses:
        response.force_close()
    with patch("bili_cli.client.asyncio.sleep", new_callable=AsyncMock):
        async with _cdn(*responses) as (url, requests):
            with pytest.raises(NetworkError):
                await client.download_audio(url + "audio", str(output))
    assert len(requests) == 3
    assert list(tmp_path.iterdir()) == [output]
    assert output.read_bytes() == b"previous file"


@pytest.mark.asyncio
async def test_download_audio_retries_transient_http_status(tmp_path):
    output = tmp_path / "a.m4a"
    with patch("bili_cli.client.asyncio.sleep", new_callable=AsyncMock):
        async with _cdn(web.Response(status=503), web.Response(body=b"good")) as (url, requests):
            assert await client.download_audio(url + "audio", str(output)) == 4
    assert len(requests) == 2
    assert output.read_bytes() == b"good"


# ===== CLI command tests =====


def test_audio_invalid_bvid(runner):
    result = runner.invoke(cli, ["audio", "invalid"])
    assert result.exit_code != 0


def test_audio_invalid_segment_range(runner):
    result = runner.invoke(cli, ["audio", "BV1test12345", "--segment", "2"])
    assert result.exit_code != 0


@pytest.mark.asyncio
@pytest.mark.parametrize("split", [False, True])
async def test_audio_cli_downloads_from_backup(runner, mock_video_info, tmp_path, split):
    # A short in-memory PCM recording lets us verify the entire split output.
    recording = io.BytesIO()
    samples = bytes(range(256)) * 1000
    with wave.open(recording, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(samples)
    body = recording.getvalue()
    args = ["--segment", "5"] if split else ["--no-split"]
    async with _cdn(
        web.Response(status=403),
        _partial(body[:4096], f"0-4095/{len(body)}"),
        _partial(body[4096:], f"4096-{len(body) - 1}/{len(body)}"),
    ) as (url, requests):
        data = {"dash": {"video": [], "audio": [{"id": 30216, "baseUrl": url + "main", "backupUrl": [url + "backup"]}]}}
        with (
            patch("bili_cli.commands.audio.get_credential", return_value=None),
            patch("bili_cli.client.get_video_info", new_callable=AsyncMock, return_value=mock_video_info),
            patch("bili_cli.client.video.Video.get_download_url", new_callable=AsyncMock, return_value=data),
        ):
            result = await asyncio.to_thread(runner.invoke, cli, ["audio", "BV1test12345", "-o", str(tmp_path), *args])
    assert result.exit_code == 0, result.output
    assert [path for path, _ in requests] == ["/main", "/backup", "/backup"]
    if split:
        assert "切分完成: 2 段" in result.output
        assert not (tmp_path / "_raw.m4s").exists()
        pcm = bytearray()
        for segment in sorted(tmp_path.glob("seg_*.wav")):
            with wave.open(str(segment), "rb") as wav:
                assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16000)
                pcm.extend(wav.readframes(wav.getnframes()))
        assert pcm == samples
    else:
        assert "音频已保存" in result.output
        assert (tmp_path / "Test Video.m4a").read_bytes() == body


def test_audio_api_error_returns_nonzero(runner):
    with patch("bili_cli.commands.audio.get_credential", return_value=None), \
         patch("bili_cli.client.extract_bvid", return_value="BV1test12345"), \
         patch("bili_cli.client.get_video_info", new_callable=AsyncMock, side_effect=Exception("api down")):
        result = runner.invoke(cli, ["audio", "BV1test12345"])
        assert result.exit_code != 0
        assert "获取视频信息" in result.output


def test_audio_download_error_returns_nonzero(runner, mock_video_info):
    with patch("bili_cli.commands.audio.get_credential", return_value=None), \
         patch("bili_cli.client.extract_bvid", return_value="BV1test12345"), \
         patch("bili_cli.client.get_video_info", new_callable=AsyncMock, return_value=mock_video_info), \
         patch("bili_cli.client.get_audio_urls", new_callable=AsyncMock, return_value=["https://example.com/audio.m4s"]), \
         patch("bili_cli.client.download_audio", new_callable=AsyncMock, side_effect=NetworkError("timeout")):
        result = runner.invoke(cli, ["audio", "BV1test12345", "--no-split"])
        assert result.exit_code != 0
        assert "下载音频" in result.output
