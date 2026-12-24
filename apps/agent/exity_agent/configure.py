"""Настройка сохранённых параметров агента (relay, рабочая папка) из скриптов установки.

Использование:
    python -m exity_agent.configure --relay-ws wss://host/ws --public-url https://host
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlparse

from .config import ConfigError, load_config


def _derive_http(ws_url: str) -> str:
    if ws_url.startswith("wss://"):
        return "https://" + ws_url[len("wss://"):].rstrip("/").removesuffix("/ws")
    if ws_url.startswith("ws://"):
        return "http://" + ws_url[len("ws://"):].rstrip("/").removesuffix("/ws")
    raise ValueError("relay-ws должен начинаться с ws:// или wss://")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="exity-configure", description="Сохранить параметры relay/рабочей папки агента EXITY")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--relay-ws", default=None)
    parser.add_argument("--relay-http", default=None)
    parser.add_argument("--public-url", default=None)
    parser.add_argument("--tunnel-enabled", action="store_true", help="включить публичный туннель Cloudflare (cloudflared)")
    parser.add_argument("--tunnel-disabled", action="store_true", help="выключить публичный туннель Cloudflare")
    parser.add_argument("--cloudflared-path", default=None, help="путь к cloudflared.exe (по умолчанию bin\\cloudflared.exe)")
    parser.add_argument("--workspace-dir", default=None)
    parser.add_argument("--print", action="store_true", help="показать сохранённые параметры (без секретов)")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(Path(args.data_dir) if args.data_dir else None)
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2
    try:
        if args.relay_ws:
            parsed = urlparse(args.relay_ws)
            if parsed.scheme not in ("ws", "wss") or not parsed.netloc:
                raise ValueError("relay-ws должен быть корректным ws:// или wss:// URL")
            cfg.relay_url = args.relay_ws.strip()
            cfg._stored["relay_url"] = cfg.relay_url
            http = args.relay_http or _derive_http(cfg.relay_url)
            cfg.relay_http_url = http.strip().rstrip("/")
            cfg._stored["relay_http_url"] = cfg.relay_http_url
        elif args.relay_http:
            parsed = urlparse(args.relay_http)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError("relay-http должен быть корректным http:// или https:// URL")
            cfg.relay_http_url = args.relay_http.strip().rstrip("/")
            cfg._stored["relay_http_url"] = cfg.relay_http_url
        if args.public_url:
            parsed = urlparse(args.public_url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError("public-url должен быть корректным http:// или https:// URL")
            cfg.public_relay_url = args.public_url.strip().rstrip("/")
            cfg._stored["public_relay_url"] = cfg.public_relay_url
        if args.workspace_dir:
            cfg.workspace_dir = str(Path(args.workspace_dir).expanduser().resolve())
            cfg._stored["workspace_dir"] = cfg.workspace_dir
        if args.tunnel_enabled or args.tunnel_disabled:
            enabled = bool(args.tunnel_enabled) and not args.tunnel_disabled
            cfg.tunnel_enabled = enabled
            cfg._stored["tunnel_enabled"] = enabled
        if args.cloudflared_path is not None:
            cfg.cloudflared_path = args.cloudflared_path.strip()
            cfg._stored["cloudflared_path"] = cfg.cloudflared_path
        cfg.save()
    except (ValueError, ConfigError, OSError) as exc:
        print(f"Не удалось сохранить настройки: {exc}", file=sys.stderr)
        return 1
    if args.print or True:
        print(f"Данные агента:      {cfg.data_dir}")
        print(f"Relay (агент):      {cfg._stored.get('relay_url')}")
        print(f"Relay (HTTP API):   {cfg._stored.get('relay_http_url')}")
        print(f"Relay (для телефона): {cfg._stored.get('public_relay_url')}")
        print(f"Публичный туннель:  {'включён' if cfg._stored.get('tunnel_enabled') else 'выключен'}")
        print(f"cloudflared:        {cfg._stored.get('cloudflared_path') or 'bin\\cloudflared.exe (автопоиск)'}")
        print(f"Рабочая папка AI:   {cfg._stored.get('workspace_dir')}")
        if not cfg._stored.get("tunnel_enabled") and (cfg._stored.get("public_relay_url") or "").startswith("http://"):
            print("Примечание: для установки PWA на телефон (iPhone/Android) и встроенного сканера QR нужен HTTPS — включите туннель (--tunnel-enabled) или self-hosted relay с HTTPS.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
