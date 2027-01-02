from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from bili_cli.commands.video import video
from bili_cli.formatter import console, exit_error


def test_video_displays_literal_title_and_owner():
    info = {"title": "[bold]title[/bold]", "owner": {"name": "[/oops]"}}
    with patch("bili_cli.client.get_video_info", new_callable=AsyncMock, return_value=info):
        result = CliRunner().invoke(video, ["BV1xx411c7mD"])
    assert result.exit_code == 0, result.exception
    assert info["title"] in result.output
    assert "[/oops]" in result.output


def test_error_displays_literal_markup():
    with console.capture() as capture, pytest.raises(SystemExit):
        exit_error("[/oops]")
    assert "[/oops]" in capture.get()
