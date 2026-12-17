"""Interactive account login with local fakes only."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from bilibili_api.login_v2 import QrCodeLoginChannel, QrCodeLoginEvents
from bilibili_api.utils.network import Credential
from click.testing import CliRunner

from bili_cli import auth, client
from bili_cli.cli import cli
from bili_cli.commands import account
from bili_cli.exceptions import AuthenticationError, NetworkError


@pytest.fixture(autouse=True)
def login_env(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(auth, "CREDENTIAL_FILE", tmp_path / "credential.json")
    monkeypatch.setattr(auth, "_extract_browser_credential", Mock(side_effect=AssertionError("unexpected browser lookup")))
    monkeypatch.setattr(account.webbrowser, "open_new_tab", Mock(return_value=True))
    monkeypatch.setattr(client, "get_self_info", AsyncMock(return_value={"mid": 42, "name": "Test"}))
    sdk = Mock()
    sdk.generate_qrcode = AsyncMock()
    sdk.get_qrcode_terminal.return_value = "QR_IMAGE"
    sdk._QrCodeLogin__qr_link = ""
    sdk.check_state = AsyncMock(return_value=QrCodeLoginEvents.DONE)
    sdk.get_credential.return_value = Credential(sessdata="private-value", dedeuserid="42")
    monkeypatch.setattr(auth, "QrCodeLogin", Mock(return_value=sdk))
    return sdk


@pytest.mark.parametrize("args", [[], ["--qrcode"], ["--qr-channel", "tv"]])
def test_sdk_verified_before_persistence(args, login_env, monkeypatch):
    monkeypatch.setattr(auth.asyncio, "sleep", AsyncMock())
    login_env.check_state.side_effect = [
        QrCodeLoginEvents.SCAN, QrCodeLoginEvents.CONF, QrCodeLoginEvents.CONF, QrCodeLoginEvents.DONE,
    ]
    result = CliRunner().invoke(cli, ["login", *args, "--json"])
    assert result.exit_code == 0, result.output
    auth.QrCodeLogin.assert_called_once_with(platform=QrCodeLoginChannel.TV if "tv" in args else QrCodeLoginChannel.WEB)
    assert "QR_IMAGE" in result.stderr
    assert result.stderr.count("已扫码") == 1
    assert "private-value" not in result.output
    data = json.loads(result.stdout)["data"]
    assert data["user"]["id"] == "42" and data["authenticated"] and data["method"] == "qrcode"
    assert auth._load_saved_credential().dedeuserid == "42"
    if os.name != "nt":
        assert stat.S_IMODE(auth.CREDENTIAL_FILE.stat().st_mode) == 0o600
    account.webbrowser.open_new_tab.assert_not_called()


@pytest.mark.parametrize("cause", ["empty", "wrong_user", "guest", "expired", "sdk_error", "network", "timeout"])
def test_bad_login_never_replaces_a_working_account(cause, login_env):
    auth.CREDENTIAL_FILE.write_text("previous")
    if cause == "empty":
        login_env.get_credential.return_value = Credential()
    elif cause == "wrong_user":
        client.get_self_info.return_value = {"mid": 91}
    elif cause == "guest":
        client.get_self_info.return_value = {"mid": 0}
    elif cause == "expired":
        login_env.check_state.return_value = QrCodeLoginEvents.TIMEOUT
    elif cause == "timeout":
        login_env.check_state.side_effect = asyncio.TimeoutError()
    elif cause == "network":
        client.get_self_info.side_effect = NetworkError("private-value")
    else:
        login_env.check_state.side_effect = ValueError("private-value")
    result = CliRunner().invoke(cli, ["login", "--qrcode", "--yaml"])
    assert result.exit_code == 1, result.output
    assert yaml.safe_load(result.stdout)["error"]["code"] == ("network_error" if cause == "network" else "not_authenticated")
    assert "private-value" not in result.output
    assert auth.CREDENTIAL_FILE.read_text() == "previous"


def test_browser_user_confirms_before_verification(monkeypatch):
    auth.save_credential(Credential(sessdata="old", dedeuserid="99"))
    verified = Mock(return_value=Credential(sessdata="new", dedeuserid="42"))
    monkeypatch.setattr(auth, "_extract_browser_credential", verified)
    monkeypatch.setattr(account.click, "confirm", Mock(return_value=True))
    # CliRunner replaces stdin, so only replace the command module's view of it.
    monkeypatch.setattr(account, "sys", Mock(stdin=Mock(isatty=lambda: True)))
    result = CliRunner().invoke(cli, ["login", "--browser", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["method"] == "browser"
    account.webbrowser.open_new_tab.assert_called_once_with("https://passport.bilibili.com/login")
    account.click.confirm.assert_called_once()
    verified.assert_called_once_with()
    client.get_self_info.assert_awaited_once()
    assert auth._load_saved_credential().dedeuserid == "42"
    auth.QrCodeLogin.assert_not_called()


@pytest.mark.parametrize("opened,code", [(False, "browser_unavailable"), (True, "cancelled")])
def test_cancel_or_browser_unavailable(monkeypatch, opened, code):
    monkeypatch.setattr(account, "sys", Mock(stdin=Mock(isatty=lambda: True)))
    monkeypatch.setattr(account.click, "confirm", Mock(return_value=False))
    account.webbrowser.open_new_tab.return_value = opened
    result = CliRunner().invoke(cli, ["login", "--browser", "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == code
    auth._extract_browser_credential.assert_not_called()
    assert not auth.CREDENTIAL_FILE.exists()


@pytest.mark.parametrize("args", [[], ["--qrcode"], ["--timeout", "3"], ["--qr-channel", "web"]])
def test_browser_no_tty_or_incompatible_flags(args):
    result = CliRunner().invoke(cli, ["login", "--browser", *args, "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "invalid_input"
    account.webbrowser.open_new_tab.assert_not_called()
    auth.QrCodeLogin.assert_not_called()


def test_atomic_failure_preserves_previous(monkeypatch, tmp_path):
    auth.CREDENTIAL_FILE.write_text("previous")
    monkeypatch.setattr(auth.os, "replace", Mock(side_effect=PermissionError))
    result = CliRunner().invoke(cli, ["login", "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "io_error"
    assert auth.CREDENTIAL_FILE.read_text() == "previous"
    assert list(tmp_path.iterdir()) == [auth.CREDENTIAL_FILE]


def test_refresh_ignores_previous_user_until_verified(monkeypatch):
    auth.save_credential(Credential(sessdata="old", dedeuserid="99"))
    monkeypatch.setattr(auth, "_extract_browser_credential", Mock(return_value=Credential(sessdata="new", dedeuserid="42")))
    client.get_self_info.return_value = {"mid": 91}
    with pytest.raises(AuthenticationError):
        auth.verify_browser_login()
    assert auth._load_saved_credential().dedeuserid == "99"


def test_logout_machine_output():
    auth.save_credential(Credential(sessdata="private-value"))
    result = CliRunner().invoke(cli, ["logout", "--json"])
    assert json.loads(result.stdout)["data"] == {"logged_out": True}
    assert not auth.CREDENTIAL_FILE.exists()
    assert auth.get_credential() is None
    assert auth.get_credential(mode="write") is None
    assert auth.get_credential(mode="optional") is None
    assert CliRunner().invoke(cli, ["status", "--json"]).exit_code == 1
    auth._extract_browser_credential.assert_not_called()
    client.get_self_info.return_value = {"mid": 0}
    assert CliRunner().invoke(cli, ["login"]).exit_code == 1
    assert auth.get_credential() is None
    client.get_self_info.return_value = {"mid": 42}
    assert CliRunner().invoke(cli, ["login"]).exit_code == 0
    assert auth.get_credential(mode="optional").dedeuserid == "42"


@pytest.mark.parametrize("command", ["status", "whoami"])
def test_status_rejects_guest(command, monkeypatch):
    monkeypatch.setattr(auth, "get_credential", Mock(return_value=Credential(sessdata="test")))
    client.get_self_info.return_value = {"mid": 0}
    result = CliRunner().invoke(cli, [command, "--json"])
    assert json.loads(result.stdout)["error"]["code"] == "not_authenticated"


@pytest.mark.asyncio
async def test_qr_login_keeps_python_return_type():
    cred = await auth.qr_login()
    assert isinstance(cred, Credential)
    assert cred.dedeuserid == "42"


@pytest.mark.parametrize("channel", ["web", "tv"])
def test_real_sdk_rendering_is_private(monkeypatch, tmp_path, channel):
    """Exercise the installed SDK and QR renderer with a local response."""
    import tempfile
    from pathlib import Path

    from bilibili_api import login_v2

    class LocalAPI:
        def __init__(self, **kwargs):
            pass

        def update_data(self, **kwargs):
            return self

        @property
        async def result(self):
            return {"url": "https://example.com/offline", "qrcode_key": "fake", "auth_code": "fake"}

    async def expire():
        directory = Path(tempfile.gettempdir())
        assert directory.parent == tmp_path and directory.name.startswith("bili-qr-")
        assert (directory / "qrcode.png").is_file()
        if os.name != "nt":
            assert directory.stat().st_mode & 0o077 == 0
        return QrCodeLoginEvents.TIMEOUT

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(login_v2, "Api", LocalAPI)
    monkeypatch.setattr(auth, "QrCodeLogin", login_v2.QrCodeLogin)
    monkeypatch.setattr(login_v2.QrCodeLogin, "check_state", AsyncMock(side_effect=expire))
    result = CliRunner().invoke(cli, ["login", "--qr-channel", channel, "--json"])
    assert result.exit_code == 1, result.output
    assert "已过期" in json.loads(result.stdout)["error"]["message"]
    assert "█" in result.stderr
    assert "https://example.com/offline" not in result.output
    assert tempfile.tempdir == str(tmp_path)
    assert not list(tmp_path.iterdir())


def test_cancel_real_prompt_keeps_yaml_parseable(monkeypatch):
    """Click can write a trailing prompt space to stdout, shifting the first YAML key."""
    monkeypatch.setattr(account, "sys", Mock(stdin=Mock(isatty=lambda: True)))
    monkeypatch.setattr(account.webbrowser, "open_new_tab", Mock(return_value=True))
    result = CliRunner().invoke(cli, ["login", "--browser", "--yaml"], input="n\n")
    assert result.exit_code == 1, result.output
    assert result.stdout == result.stdout.lstrip()
    assert yaml.safe_load(result.stdout)["ok"] is False
    assert "[Y/n]" in result.stderr
