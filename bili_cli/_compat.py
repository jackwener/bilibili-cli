"""Compatibility shims for upstream dependencies."""

from __future__ import annotations

from bilibili_api.clients.AioHTTPClient import AioHTTPClient
from bilibili_api.utils.network import register_client


class EnvAwareAioHTTPClient(AioHTTPClient):
    """AioHTTPClient that preserves aiohttp's environment-proxy handling.

    bilibili-api-python defaults ``proxy`` to ``""`` and passes it explicitly
    to every request. In aiohttp an explicit ``proxy=""`` disables the
    ``HTTP(S)_PROXY`` environment lookup even when ``trust_env=True``.
    Normalizing an empty proxy to ``None`` lets aiohttp honor the standard
    proxy variables (and ``NO_PROXY``) like requests/curl do.
    """

    def __init__(
        self,
        proxy: str = "",
        timeout: float = 0,
        verify_ssl: bool = True,
        trust_env: bool = True,
        session=None,
    ):
        super().__init__(
            proxy=proxy or None,
            timeout=timeout,
            verify_ssl=verify_ssl,
            trust_env=trust_env,
            session=session,
        )

    def set_proxy(self, proxy: str = "") -> None:
        super().set_proxy(proxy or None)  # type: ignore[arg-type]


def install_network_compat() -> None:
    """Install the aiohttp proxy compatibility client so env proxies work."""
    register_client("aiohttp", EnvAwareAioHTTPClient)
