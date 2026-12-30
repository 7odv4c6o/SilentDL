"""Single-command Python entry point for UpPCoder and Altare."""
from __future__ import annotations

import asyncio

from app.entrypoint import main


if __name__ == "__main__":
    asyncio.run(main())
