"""Account and authentication related commands."""

from __future__ import annotations

import sys
import tempfile
import webbrowser
from contextlib import redirect_stdout

import click
from rich.panel import Panel

from .. import auth, payloads
from ..exceptions import AuthenticationError, NetworkError
from . import common


def _terminal_login(timeout: int, channel: str):
    # The SDK writes qrcode.png and test.png under gettempdir(). Isolate
    # those per CLI invocation, including on timeout or Ctrl-C. Keep the
    # process-wide override out of the asynchronous Python library API.
    previous = tempfile.tempdir
    with tempfile.TemporaryDirectory(prefix="bili-qr-") as private_dir:
        try:
            tempfile.tempdir = private_dir
            return common.run(common.qr_login(timeout=timeout, channel=channel))
        finally:
            tempfile.tempdir = previous


def _open_login_page() -> None:
    if not sys.stdin.isatty():
        common.exit_error("浏览器登录需要交互终端。远程或无界面环境请使用 bili login --qrcode。", code="invalid_input")
    try:
        opened = webbrowser.open_new_tab("https://passport.bilibili.com/login")
    except (OSError, webbrowser.Error):
        opened = False
    if not opened:
        common.exit_error("无法打开系统浏览器，请使用 bili login --qrcode。", code="browser_unavailable")
    # Click writes the last prompt character to stdout even with err=True.
    with redirect_stdout(sys.stderr):
        confirmed = click.confirm("请在 B 站完成登录。现在验证本机浏览器账号并保存到 CLI 吗？", default=True, err=True)
    if not confirmed:
        common.exit_error("已取消登录。", code="cancelled")


@click.command()
@click.option("--qrcode", is_flag=True, help="在终端显示登录二维码（默认）。")
@click.option("--qr-channel", type=click.Choice(["web", "tv"]), help="SDK 扫码渠道（默认 web）。")
@click.option("--timeout", type=click.IntRange(1, 900), help="等待扫码的秒数（默认 180）。")
@click.option("--browser", is_flag=True, help="打开 B 站登录页，回到终端确认后验证浏览器账号。")
@common.structured_output_options
def login(qrcode: bool, qr_channel: str | None, timeout: int | None, browser: bool, as_json: bool, as_yaml: bool):
    """登录 Bilibili，验证账号后保存。"""
    output_format = common.resolve_output_format(as_json=as_json, as_yaml=as_yaml)
    if browser and (qrcode or qr_channel or timeout is not None):
        common.exit_error("--browser 不能与 --qrcode、--qr-channel 或 --timeout 同时使用。", code="invalid_input")
    try:
        if browser:
            _open_login_page()
            info = auth.verify_browser_login()
        else:
            _, info = _terminal_login(timeout or 180, qr_channel or "web")
    except (click.Abort, KeyboardInterrupt):
        common.exit_error("已取消登录。", code="cancelled")
    except AuthenticationError as exc:
        common.exit_error(str(exc), code="not_authenticated")
    except NetworkError as exc:
        common.exit_error(str(exc), code="network_error")
    except OSError:
        common.exit_error("无法保存登录，请检查配置目录权限。", code="io_error")
    except RuntimeError as e:
        common.exit_error(str(e))
    except Exception as e:
        common.exit_error(f"登录失败: {e}")

    data = {"authenticated": True, "method": "browser" if browser else "qrcode", "user": payloads.normalize_user(info)}
    if not common.emit_structured(data, output_format):
        click.echo(f"✅ 已登录 {info.get('name', '')} (UID: {info['mid']})", err=True)


@click.command()
@common.structured_output_options
def logout(as_json: bool, as_yaml: bool):
    """清除 CLI 保存的凭证，保留浏览器登录。"""
    output_format = common.resolve_output_format(as_json=as_json, as_yaml=as_yaml)
    try:
        common.clear_credential()
    except OSError:
        common.exit_error("无法清除登录，请检查配置目录权限。", code="io_error")
    if not common.emit_structured({"logged_out": True}, output_format):
        common.console.print("[green]✅ 已注销，已清除 CLI 保存的凭证。浏览器登录不受影响。[/green]")


@click.command()
@common.structured_output_options
def status(as_json: bool, as_yaml: bool):
    """检查登录状态。"""
    output_format = common.resolve_output_format(as_json=as_json, as_yaml=as_yaml)
    cred = common.get_credential(mode="read")
    if not cred:
        payload = common.error_payload("not_authenticated", "未登录。使用 bili login 登录。")
        if common.emit_structured(payload, output_format):
            raise SystemExit(1) from None
        common.print_login_required("未登录。使用 [bold]bili login[/bold] 登录。")
        sys.exit(1)

    from .. import client

    try:
        info = common.run(client.get_self_info(cred))
    except Exception as exc:
        payload = common.error_payload("api_error", f"检查登录状态失败: {exc}")
        if common.emit_structured(payload, output_format):
            raise SystemExit(1) from None
        common.exit_error(f"检查登录状态失败: {exc}")

    if not auth.matches_account(info, cred):
        common.exit_error("无法确认登录账号，请运行 bili login。", code="not_authenticated")
    payload = common.success_payload(
        {
            "authenticated": True,
            "user": payloads.normalize_user(info),
        }
    )
    def render() -> None:
        name = info.get("name", "unknown")
        uid = info.get("mid", "unknown")
        common.console.print(f"[green]✅ 已登录：[bold]{name}[/bold]  (UID: {uid})[/green]")

    if common.emit_or_print(payload, output_format, render):
        return


@click.command()
@common.structured_output_options
def whoami(as_json: bool, as_yaml: bool):
    """查看当前登录用户的详细信息。"""
    from .. import client

    output_format = common.resolve_output_format(as_json=as_json, as_yaml=as_yaml)

    cred = common.get_credential(mode="read")
    if not cred:
        payload = common.error_payload("not_authenticated", "未登录。使用 bili login 登录。")
        if common.emit_structured(payload, output_format):
            raise SystemExit(1) from None
        common.print_login_required("未登录。使用 [bold]bili login[/bold] 登录。")
        sys.exit(1)

    try:
        info = common.run(client.get_self_info(cred))
        if not auth.matches_account(info, cred):
            common.exit_error("无法确认登录账号，请运行 bili login。", code="not_authenticated")
        uid = info.get("mid", "unknown")
        relation = common.run(client.get_user_relation_info(uid, credential=cred))
    except Exception as exc:
        payload = common.error_payload("api_error", f"获取用户信息失败: {exc}")
        if common.emit_structured(payload, output_format):
            raise SystemExit(1) from None
        common.exit_error(f"获取用户信息失败: {exc}")

    payload = common.success_payload(
        {"user": payloads.normalize_user(info), "relation": payloads.normalize_relation(relation)}
    )

    def render() -> None:
        name = info.get("name", "unknown")
        level = info.get("level", "?")
        coins = info.get("coins", 0)
        follower = relation.get("follower", 0)
        following = relation.get("following", 0)

        vip = info.get("vip", {})
        vip_label = ""
        if vip.get("status") == 1:
            vip_type = "大会员" if vip.get("type") == 2 else "小会员"
            vip_label = f"  |  🏅 {vip_type}"

        sign = info.get("sign", "").strip()

        lines = [
            f"👤 [bold]{name}[/bold]  (UID: {uid})",
            f"⭐ Level {level}  |  🪙 硬币 {coins}{vip_label}",
            f"👥 粉丝 {common.format_count(follower)}  |  🔔 关注 {common.format_count(following)}",
        ]
        if sign:
            lines.append(f"📝 {sign}")

        common.console.print(Panel(
            "\n".join(lines),
            title="个人信息",
            border_style="green",
        ))

    if common.emit_or_print(payload, output_format, render):
        return
