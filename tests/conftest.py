"""Shared pytest fixtures using an isolated temporary SQLite database."""

import os
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import init_db, reset_engine, session_scope
from app.seed import seed_database


@pytest.fixture()
def client(tmp_path) -> Generator[TestClient, None, None]:
    db_path = tmp_path / "test_twiggy.db"
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    os.environ["SEED_ON_STARTUP"] = "true"
    os.environ["ORDER_STATUS_STEP_SECONDS"] = "15"
    get_settings.cache_clear()
    reset_engine(f"sqlite:///{db_path.as_posix()}")
    init_db()
    with session_scope() as db:
        seed_database(db)

    from app.main import create_app

    app = create_app()
    with TestClient(app) as c:
        yield c

    reset_engine("sqlite:///:memory:")


def make_eval_token(
    client: TestClient,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int = 500,
) -> tuple[str, dict[str, str]]:
    r = client.post("/api/eval/token", json={
        "diet": diet,
        "allergens": allergens or [],
        "city": city,
        "budget": budget,
    })
    assert r.status_code == 200, r.text
    tok = r.json()["token"]
    return tok, {"Authorization": f"Bearer {tok}"}
