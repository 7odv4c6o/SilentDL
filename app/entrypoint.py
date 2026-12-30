"""Select the main bot or the Altare worker from one Python entry point."""
from __future__ import annotations

import logging

from .bot import main as bot_main
from .config import Settings
from .worker import main as worker_main


async def main() -> None:
    try:
        settings = Settings.from_env()
        settings.validate()
    except ValueError as exc:
        logging.basicConfig(level=logging.INFO)
        logging.critical("configuration error: %s", exc)
        raise SystemExit(1) from exc
    if settings.bot_mode == "worker":
        await worker_main(settings)
    else:
        await bot_main(settings)
