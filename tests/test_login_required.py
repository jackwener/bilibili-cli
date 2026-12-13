"""Tests for login-required messaging and credential-preservation fixes."""

from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from bili_cli import auth, client
from bili_cli.cli import cli
from bili_cli.exceptions import AuthenticationError


@pytest.fixture
def runner():
    return CliRunner()


# ----- client: explicit login requirement -----


@pytest.mark.asyncio
async def test_get_video_subtitle_requires_login():
    with pytest.raises(AuthenticationError, match="需要登录才能获取字幕"):
        await client.get_video_subtitle("BV1test12345", credential=None)


# ----- CLI: friendly message when not logged in -----


def test_video_subtitle_without_login_prints_message(runner, tmp_path):
    mock_info = {"title": "T", "duration": 10, "stat": {}, "owner": {}}
    with patch("bili_cli.commands.common.get_credential", return_value=None), \
         patch("bili_cli.client.get_video_info", new_callable=AsyncMock, return_value=mock_info):
        result = runner.invoke(cli, ["video", "BV1test12345", "-s"])
    assert result.exit_code == 0
    assert "需要登录才能获取字幕" in result.output


def test_video_subtitle_without_login_structured_warning(runner):
    mock_info = {"title": "T", "duration": 10, "stat": {}, "owner": {}}
    with patch("bili_cli.commands.common.get_credential", return_value=None), \
         patch("bili_cli.client.get_video_info", new_callable=AsyncMock, return_value=mock_info):
        result = runner.invoke(cli, ["video", "BV1test12345", "-s", "--yaml"])
    assert "code: login_required" in result.output
    assert "需要登录才能获取字幕" in result.output


# ----- auth: never delete credential on indeterminate validation -----


def _make_cred_file(tmp_path):
    cred_file = tmp_path / "credential.json"
    cred_file.write_text(
        '{"sessdata": "s%2C1%2C2", "bili_jct": "j", "dedeuserid": "1", "saved_at": 9999999999}'
    )
    return cred_file


def test_optional_mode_never_validates(tmp_path):
    cred_file = _make_cred_file(tmp_path)
    with patch("bili_cli.auth.CREDENTIAL_FILE", cred_file), \
         patch("bili_cli.auth._validate_credential", side_effect=AssertionError("must not validate")):
        cred = auth.get_credential("optional")
    assert cred is not None
    assert cred_file.exists()  # 未被误删


def test_indeterminate_validation_keeps_credential(tmp_path):
    cred_file = _make_cred_file(tmp_path)
    with patch("bili_cli.auth.CREDENTIAL_FILE", cred_file):
        cred = auth._load_saved_credential()
        with patch("bilibili_api.user.get_self_info", new_callable=AsyncMock) as mock_info:
            from bilibili_api.exceptions import ResponseCodeException

            mock_info.side_effect = ResponseCodeException(-412, "risk control")
            assert auth._validate_credential(cred) is None

            mock_info.side_effect = RuntimeError("unexpected")
            assert auth._validate_credential(cred) is None
    assert cred_file.exists()  # 不确定 → 不删


def test_definitive_auth_failure_is_invalid(tmp_path):
    cred_file = _make_cred_file(tmp_path)
    with patch("bili_cli.auth.CREDENTIAL_FILE", cred_file):
        cred = auth._load_saved_credential()
        with patch("bilibili_api.user.get_self_info", new_callable=AsyncMock) as mock_info:
            from bilibili_api.exceptions import ResponseCodeException

            mock_info.side_effect = ResponseCodeException(-101, "账号未登录")
            assert auth._validate_credential(cred) is False
