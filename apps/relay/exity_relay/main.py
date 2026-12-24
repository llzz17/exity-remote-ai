"""Console entry point: ``exity-relay`` / ``python -m exity_relay``."""

from __future__ import annotations

import logging
import os

import uvicorn

from .app import create_app
from .config import RelaySettings

WS_MAX_SIZE_BYTES = 4 * 1024 * 1024


_LOG_LEVELS = {
    "CRITICAL": logging.CRITICAL,
    "ERROR": logging.ERROR,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "INFO": logging.INFO,
    "DEBUG": logging.DEBUG,
}


def _log_level() -> int:
    name = (os.environ.get("EXITY_RELAY_LOG_LEVEL") or "INFO").strip().upper()
    return _LOG_LEVELS.get(name, logging.INFO)


def main() -> None:
    """Run the relay with uvicorn using environment configuration (protocol §8)."""
    settings = RelaySettings.from_env()
    logging.basicConfig(
        level=_log_level(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    app = create_app(settings)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        ws_max_size=WS_MAX_SIZE_BYTES,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
