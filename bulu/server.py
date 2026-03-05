from __future__ import annotations

import logging

from fastapi import FastAPI

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Yong Agent",
        description="Bridge between social media platforms and Cursor Agent CLI",
    )

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    return app
