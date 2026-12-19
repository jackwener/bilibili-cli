"""Regression tests for #44: honour HTTP(S)_PROXY / NO_PROXY.

All network access is stubbed: either ``ClientSession._request`` (to see the
``proxy`` argument bilibili-api hands to aiohttp) or ``BaseConnector.connect``
(to see the proxy aiohttp resolved from the environment). No socket is opened.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import aiohttp
import pytest
from bilibili_api.utils.network import request_settings
from click.testing import CliRunner
from yarl import URL

from bili_cli import client
from bili_cli.cli import cli

ENV_PROXY = "http://127.0.0.1:18944"
SEARCH_ARGS = ["search", "Python", "--type", "video", "-n", "2", "--json"]
_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy")


class _Stop(Exception):
    """Raised by the network stubs so nothing leaves the process."""


@pytest.fixture(autouse=True)
def _isolated_proxy_state(monkeypatch):
    for name in _PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    saved = request_settings.get_proxy()
    request_settings.set("proxy", "")  # bilibili-api's own default
    yield
    request_settings.set("proxy", saved)


@pytest.fixture
def requested_proxies(monkeypatch):
    """Record the ``proxy`` kwarg every aiohttp request receives."""
    seen: list[object] = []

    async def fake_request(self, method, url, **kwargs):
        seen.append(kwargs.get("proxy", "<omitted>"))
        raise _Stop

    monkeypatch.setattr(aiohttp.ClientSession, "_request", fake_request)
    return seen


@pytest.fixture
def connected_proxies(monkeypatch):
    """Record the proxy aiohttp resolved for each connection attempt."""
    seen: list[URL | None] = []

    async def fake_connect(self, req, traces, timeout):
        seen.append(req.proxy)
        raise _Stop

    monkeypatch.setattr(aiohttp.BaseConnector, "connect", fake_connect)
    return seen


def _run_search() -> None:
    with patch("bili_cli.commands.common.get_credential", return_value=None):
        CliRunner().invoke(cli, SEARCH_ARGS)


def test_no_explicit_proxy_passes_none_to_aiohttp(requested_proxies):
    _run_search()

    assert requested_proxies, "bili search did not reach aiohttp"
    assert all(proxy is None for proxy in requested_proxies)


def test_explicit_proxy_is_passed_through_unchanged(requested_proxies, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", ENV_PROXY)
    request_settings.set_proxy("http://explicit.example:3128")

    _run_search()

    assert requested_proxies
    assert all(proxy == "http://explicit.example:3128" for proxy in requested_proxies)


def test_https_proxy_env_is_honoured(connected_proxies, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", ENV_PROXY)

    _run_search()

    assert connected_proxies
    assert all(proxy == URL(ENV_PROXY) for proxy in connected_proxies)


def test_no_proxy_env_is_honoured(connected_proxies, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", ENV_PROXY)
    monkeypatch.setenv("NO_PROXY", ".bilibili.com")

    _run_search()

    assert connected_proxies
    assert all(proxy is None for proxy in connected_proxies)


def test_audio_download_honours_https_proxy_env(connected_proxies, monkeypatch, tmp_path):
    monkeypatch.setenv("HTTPS_PROXY", ENV_PROXY)

    with pytest.raises(_Stop):
        asyncio.run(client.download_audio("https://upos-sz-mirror.bilivideo.com/a.m4s", str(tmp_path / "a.m4a")))

    assert connected_proxies == [URL(ENV_PROXY)]
