"""Тесты Cloudflare Quick Tunnel (без реального cloudflared и без сети)."""
from __future__ import annotations

import asyncio
import sys
import textwrap
from pathlib import Path

from exity_agent.tunnel import (
    URL_RE,
    CloudflaredTunnel,
    build_cloudflared_command,
    find_cloudflared,
)


def test_url_regex_matches_quick_tunnel_url() -> None:
    assert URL_RE.search("2026 INF https://chess-informed-acid-beth.trycloudflare.com |") is not None
    assert URL_RE.search("https://example.com") is None


def test_build_command_forces_http2() -> None:
    cmd = build_cloudflared_command(r"C:\bin\cloudflared.exe", "http://127.0.0.1:8787")
    assert cmd[0].endswith("cloudflared.exe")
    assert cmd[1:3] == ["tunnel", "--url"]
    assert "http://127.0.0.1:8787" in cmd
    assert "--protocol" in cmd and cmd[cmd.index("--protocol") + 1] == "http2"
    assert "--edge-ip-version" in cmd and cmd[cmd.index("--edge-ip-version") + 1] == "4"
    assert "--no-autoupdate" in cmd


def test_find_cloudflared_prefers_explicit_and_bin(tmp_path: Path, monkeypatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    binary = bin_dir / "cloudflared.exe"
    binary.write_bytes(b"stub")
    assert find_cloudflared(None, roots=[tmp_path]) == str(binary.resolve())
    explicit = tmp_path / "custom.exe"
    explicit.write_bytes(b"stub")
    assert find_cloudflared(str(explicit), roots=[tmp_path]) == str(explicit.resolve())
    # Несуществующий явный путь не мешает найти bin/ или PATH.
    assert find_cloudflared("no-such-cloudflared-xyz", roots=[tmp_path]) == str(binary.resolve())


def _write_fake_cloudflared(tmp_path: Path) -> Path:
    script = tmp_path / "fake_cloudflared.py"
    script.write_text(
        textwrap.dedent(
            """
            import sys, time
            print("INF Requesting new quick Tunnel on trycloudflare.com...", flush=True)
            print("INF |  https://fake-tunnel-123.trycloudflare.com  |", flush=True)
            time.sleep(30)
            """
        ),
        encoding="utf-8",
    )
    return script


class TestCloudflaredTunnel:
    def test_start_finds_url_and_stop_terminates(self, tmp_path: Path) -> None:
        script = _write_fake_cloudflared(tmp_path)

        async def scenario() -> None:
            states: list[tuple[str, str | None]] = []
            tunnel = CloudflaredTunnel(
                "http://127.0.0.1:18787",
                command=[sys.executable, "-u", str(script)],
                log_path=tmp_path / "cloudflared.log",
                on_change=lambda st: states.append((st.state, st.url)),
                startup_timeout=10.0,
                restart_delays=(0.2,),
            )
            await tunnel.start()
            url = await tunnel.wait_ready(timeout=10.0)
            assert url == "https://fake-tunnel-123.trycloudflare.com"
            assert tunnel.status.state == "running"
            assert tunnel.url == url
            log_text = (tmp_path / "cloudflared.log").read_text(encoding="utf-8")
            assert "fake-tunnel-123" in log_text
            await tunnel.stop()
            assert tunnel.status.state == "stopped"
            assert tunnel.url is None
            assert any(state == "running" for state, _ in states)

        asyncio.run(scenario())

    def test_process_exit_before_url_reports_error(self, tmp_path: Path) -> None:
        script = tmp_path / "fake_fail.py"
        script.write_text("import sys; print('no url here', flush=True); sys.exit(3)\n", encoding="utf-8")

        async def scenario() -> None:
            tunnel = CloudflaredTunnel(
                "http://127.0.0.1:18787",
                command=[sys.executable, "-u", str(script)],
                startup_timeout=5.0,
                restart_delays=(0.2,),
            )
            await tunnel.start()
            url = await tunnel.wait_ready(timeout=0.5)
            assert url is None
            assert tunnel.status.state == "error"
            assert "кодом" in (tunnel.status.error or "")
            await tunnel.stop()
            assert tunnel.status.state == "stopped"

        asyncio.run(scenario())

    def test_missing_binary_reports_error(self) -> None:
        async def scenario() -> None:
            tunnel = CloudflaredTunnel("http://127.0.0.1:18787", binary=None)
            assert tunnel.url is None
            await tunnel.start()
            url = await tunnel.wait_ready(timeout=1.0)
            assert url is None
            assert tunnel.status.state == "error"
            assert "cloudflared" in (tunnel.status.error or "")
            await tunnel.stop()

        asyncio.run(scenario())


def test_configure_persists_tunnel_settings(tmp_path: Path) -> None:
    from exity_agent.config import load_config

    cfg = load_config(tmp_path / "agent")
    assert cfg.tunnel_enabled is False
    assert cfg.cloudflared_path == ""
