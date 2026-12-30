"""Module entry point: python -m app.main"""
from __future__ import annotations

import asyncio

from .entrypoint import main


if __name__ == "__main__":
    asyncio.run(main())
