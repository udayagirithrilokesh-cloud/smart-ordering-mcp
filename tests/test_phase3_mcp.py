"""Phase 3 tests: real Streamable HTTP MCP client over /mcp using httpx2."""

import json
import os
import socket
import threading
import time

import httpx
import httpx2
import pytest
import uvicorn
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.config import get_settings
from app.db import init_db, reset_engine, session_scope
from app.seed import seed_database

EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def live_server(tmp_path):
    db_path = tmp_path / "mcp_test.db"
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    os.environ["SEED_ON_STARTUP"] = "true"
    os.environ["ALLOWED_HOSTS"] = "localhost,localhost:*,127.0.0.1,127.0.0.1:*"
    os.environ["ALLOWED_ORIGINS"] = "http://localhost,http://127.0.0.1"
    get_settings.cache_clear()
    reset_engine(f"sqlite:///{db_path.as_posix()}")
    init_db()
    with session_scope() as db:
        seed_database(db)

    from app.main import create_app

    port = _free_port()
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    with httpx.Client(trust_env=False) as probe:
        for _ in range(50):
            try:
                r = probe.get(f"{base_url}/health", timeout=1.0)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)
        else:
            server.should_exit = True
            raise RuntimeError("Live test server failed to start")

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        reset_engine("sqlite:///:memory:")


async def test_mcp_requires_bearer_auth(live_server):
    async with httpx.AsyncClient(trust_env=False) as ac:
        r1 = await ac.post(f"{live_server}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r1.status_code == 401
        r2 = await ac.post(
            f"{live_server}/mcp",
            headers={"Authorization": "Bearer invalid_tok"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r2.status_code == 401


async def test_mcp_real_client_lists_8_tools_and_orders(live_server):
    # Create an isolated eval user token
    with httpx.Client(trust_env=False) as hc:
        tok_resp = hc.post(
            f"{live_server}/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 1000},
            timeout=5.0,
        )
    assert tok_resp.status_code == 200
    token = tok_resp.json()["token"]

    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=15.0,
        trust_env=False,
    ) as http_client:
        async with streamable_http_client(f"{live_server}/mcp", http_client=http_client) as (read, write, *_):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_res = await session.list_tools()
                names = {t.name for t in tools_res.tools}
                assert names == EXPECTED_TOOLS, f"Got tools: {names}"

                # Every tool must expose typed inputSchema AND outputSchema
                for t in tools_res.tools:
                    assert t.input_schema, f"Missing input schema on {t.name}"
                    assert t.output_schema, f"Missing output schema on {t.name}"

                # Search returns no description field and respects veg + peanut-free
                sr = await session.call_tool("search_restaurants", {"query": "Dosa", "limit": 5})
                assert not sr.is_error
                sr_data = sr.structured_content
                assert "description" not in json.dumps(sr_data)
                assert sr_data["total_restaurants"] > 0

                # get_menu on R001 filters out nonveg & peanut
                menu = await session.call_tool("get_menu", {"restaurant_id": "R001"})
                assert not menu.is_error
                m_data = menu.structured_content
                assert "description" not in json.dumps(m_data)
                assert all(d["veg_type"] == "veg" and "peanut" not in d["allergens"] for d in m_data["dishes"])

                # add_to_cart D0001 (Mysore Masala Dosa, veg, allergens=[])
                cart = await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
                assert not cart.is_error
                assert cart.structured_content["total"] == 343

                # view_cart matches
                vc = await session.call_tool("view_cart", {})
                assert not vc.is_error and vc.structured_content["item_count"] == 1

                # Fake confirmation fails with ToolError JSON payload
                bad = await session.call_tool("place_order", {"confirmation_id": "cfm_wrong"})
                assert bad.is_error
                err_txt = bad.content[0].text
                assert "INVALID_CONFIRMATION" in err_txt

                # preview -> place -> track -> cancel
                prev = await session.call_tool("preview_order", {})
                assert not prev.is_error
                cid = prev.structured_content["confirmation_id"]

                placed = await session.call_tool("place_order", {"confirmation_id": cid})
                assert not placed.is_error
                oid = placed.structured_content["order_id"]
                assert placed.structured_content["status"] == "PLACED"

                tracked = await session.call_tool("track_order", {"order_id": oid})
                assert not tracked.is_error and tracked.structured_content["order_id"] == oid

                cancelled = await session.call_tool("cancel_order", {"order_id": oid})
                assert not cancelled.is_error and cancelled.structured_content["status"] == "CANCELLED"
