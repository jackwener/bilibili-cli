from unittest.mock import AsyncMock, patch

from click.testing import CliRunner

from bili_cli.cli import cli
from bili_cli.commands.download import best_stream


def test_quality_before_bandwidth():
    high = {"id": 80, "bandwidth": 1, "baseUrl": "high"}
    low = {"id": 64, "bandwidth": 2, "baseUrl": "low"}
    assert best_stream([low, high]) == high


def test_download(tmp_path):
    output = tmp_path / "video.mp4"
    cred = object()

    def mux(args):
        (output.parent / args[-1]).write_bytes(b"movie")
        return type("Result", (), {"returncode": 0})

    with (
        patch("bili_cli.commands.download.shutil.which", return_value="ffmpeg"),
        patch("bili_cli.commands.common.get_credential", return_value=cred),
        patch("bili_cli.commands.download.fetch", new_callable=AsyncMock) as fetch,
        patch("bili_cli.commands.download.subprocess.run", side_effect=mux),
    ):
        args = ["download", "av170001", "-o", str(output)]
        assert CliRunner().invoke(cli, args).exit_code == 0
        assert fetch.await_args.args[:2] == ("BV17x411w7KC", cred)
        assert output.read_bytes() == b"movie"
        assert CliRunner().invoke(cli, args).exit_code != 0
        fetch.assert_awaited_once()
