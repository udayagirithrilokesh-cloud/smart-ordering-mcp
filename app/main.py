"""FastAPI entrypoint for Twiggy Genie."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select

from app.api import auth as auth_api
from app.api import chat as chat_api
from app.api import commerce as commerce_api
from app.api import eval as eval_api
from app.config import get_settings
from app.db import init_db, session_scope
from app.mcp_server import build_mcp_server
from app.models import Dish, Restaurant
from app.seed import seed_database

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app() -> FastAPI:
    # Build MCP server & Streamable HTTP app BEFORE entering lifespan so session_manager exists.
    mcp_server, mcp_asgi_app = build_mcp_server()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        settings = get_settings()
        init_db()
        if settings.seed_on_startup:
            with session_scope() as db:
                r_count = db.execute(select(func.count(Restaurant.id))).scalar_one()
                d_count = db.execute(select(func.count(Dish.id))).scalar_one()
                if r_count < 120 or d_count < 3000:
                    seed_database(db)
        async with mcp_server.session_manager.run():
            yield

    app = FastAPI(title="Twiggy Genie", version="0.1.0", lifespan=lifespan)

    @app.get("/health", tags=["meta"])
    def health() -> dict:
        with session_scope() as db:
            restaurants = db.execute(select(func.count(Restaurant.id))).scalar_one()
            dishes = db.execute(select(func.count(Dish.id))).scalar_one()
        return {"status": "ok", "restaurants": restaurants, "dishes": dishes}

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    app.include_router(auth_api.router)
    app.include_router(commerce_api.router)
    app.include_router(eval_api.router)
    app.include_router(chat_api.router)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # Mount authenticated MCP server at "/" LAST so the endpoint is exactly /mcp with no redirect.
    app.mount("/", mcp_asgi_app)
    return app


app = create_app()
