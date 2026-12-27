"""Phase 4 tests: constraint extraction, confirmation gate, XSS safety, and UI serving."""

from pathlib import Path

from app.agent.constraints import extract_constraints, merge_and_save_constraints
from app.agent.gate import PreviewState, cart_fingerprint, evaluate_place_order_gate, is_plain_yes
from app.db import session_scope
from app.schemas import CartItemOut, CartOut


def _sample_cart(qty: int = 1, unit_price: int = 272) -> CartOut:
    return CartOut(
        restaurant_id="R001",
        restaurant_name="Chaat Hub 1",
        is_open=True,
        items=[
            CartItemOut(
                dish_id="D0001",
                name="Mysore Masala Dosa",
                unit_price=unit_price,
                quantity=qty,
                line_total=qty * unit_price,
                veg_type="veg",
                jain_friendly=False,
                spice_level=4,
                allergens=[],
                prep_minutes=10,
            )
        ],
        total=qty * unit_price,
        item_count=qty,
        eta_minutes=25,
    )


def test_constraint_extraction_handles_budget_eta_diet_allergens():
    c1 = extract_constraints(
        "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"
    )
    assert c1.diet == "veg"
    assert "peanut" in c1.excluded_allergens
    assert c1.max_budget == 300
    assert c1.max_eta_minutes == 30

    c2 = extract_constraints("jain food, gluten free")
    assert c2.diet == "jain"
    assert "gluten" in c2.excluded_allergens

    c3 = extract_constraints("chinese food, I am allergic to soy")
    assert "soy" in c3.excluded_allergens

    c4 = extract_constraints("a vegetarian dinner without dairy under ₹350")
    assert c4.diet == "veg"
    assert "dairy" in c4.excluded_allergens
    assert c4.max_budget == 350

    # Duration must NOT be mistaken for a budget
    c5 = extract_constraints("deliver in under 30 minutes please")
    assert c5.max_budget is None
    assert c5.max_eta_minutes == 30


def test_constraints_persist_and_only_tighten(client):
    tok = client.post("/api/eval/token", json={"diet": "nonveg", "allergens": [], "city": "Bengaluru"}).json()
    uid = tok["user_id"]
    with session_scope() as db:
        m1 = merge_and_save_constraints(db, uid, "c1", "no peanuts under 300")
        assert m1.max_budget == 300 and m1.excluded_allergens == ["peanut"]
        # Second message tries to mention a higher budget & adds dairy allergy + veg diet
        m2 = merge_and_save_constraints(db, uid, "c1", "vegetarian without dairy under 600")
        assert m2.diet == "veg"
        assert m2.excluded_allergens == ["dairy", "peanut"]
        assert m2.max_budget == 300


def test_gate_plain_yes_and_rejects_edits():
    assert is_plain_yes("yes") is True
    assert is_plain_yes("Yes!") is True
    assert is_plain_yes("yes, please") is True
    assert is_plain_yes("confirm") is True
    assert is_plain_yes("yes but make it two") is False
    assert is_plain_yes("Yes, and add gulab jamun") is False
    assert is_plain_yes("yes?") is False
    assert is_plain_yes("make it two") is False
    assert is_plain_yes("no") is False


def test_gate_requires_preview_unchanged_cart_and_double_yes_for_warnings():
    cart = _sample_cart(qty=1, unit_price=272)
    addr = "MG Road, Bengaluru"
    ps = PreviewState(
        confirmation_id="cfm_123",
        cart_hash=cart_fingerprint(cart, addr),
        total=272,
        budget=500,
        over_budget=False,
        requires_extra_confirmation=False,
    )

    # No preview -> blocked
    assert not evaluate_place_order_gate("yes", cart, addr, None).allow_place_order
    # "yes but make it two" -> blocked
    assert not evaluate_place_order_gate("yes but make it two", cart, addr, ps).allow_place_order
    # Cart changed since preview -> blocked
    assert not evaluate_place_order_gate("yes", _sample_cart(qty=2, unit_price=272), addr, ps).allow_place_order
    # Normal preview + plain yes -> allowed
    d_ok = evaluate_place_order_gate("yes", cart, addr, ps)
    assert d_ok.allow_place_order and not d_ok.acknowledge_high_value and not d_ok.acknowledge_over_budget

    # Over-budget AND >₹2,000 requires second explicit yes; gate sets ack flags
    big_cart = _sample_cart(qty=8, unit_price=300)
    big_ps = PreviewState(
        confirmation_id="cfm_big",
        cart_hash=cart_fingerprint(big_cart, addr),
        total=2400,
        budget=500,
        over_budget=True,
        requires_extra_confirmation=True,
        approved_once=False,
    )
    d1 = evaluate_place_order_gate("yes", big_cart, addr, big_ps)
    assert not d1.allow_place_order and d1.needs_second_yes is True

    big_ps.approved_once = True
    d2 = evaluate_place_order_gate("yes", big_cart, addr, big_ps)
    assert d2.allow_place_order and d2.acknowledge_high_value and d2.acknowledge_over_budget


def test_web_ui_served_and_no_innerhtml(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Twiggy Genie" in r.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200

    js_src = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js_src
    assert "outerHTML" not in js_src
    assert "document.write" not in js_src


async def test_genie_loop_end_to_end_over_mcp_with_mock_llm(tmp_path):
    """Proves Genie talks ONLY through /mcp, enforces the code gate, and double-checks over-budget."""
    import json
    import os
    import socket
    import threading
    import time
    from types import SimpleNamespace

    import httpx
    import uvicorn

    from app.agent.loop import run_chat_turn
    from app.config import get_settings
    from app.db import init_db, reset_engine, session_scope
    from app.models import User
    from app.seed import seed_database

    db_path = tmp_path / "genie_loop.db"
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

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    server = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    with httpx.Client(trust_env=False) as probe:
        for _ in range(50):
            try:
                if probe.get(f"{base}/health", timeout=1.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)

        tok_data = probe.post(
            f"{base}/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
        ).json()
    token = tok_data["token"]
    uid = tok_data["user_id"]

    seen_tool_lists: list[set[str]] = []

    def _msg(content="", tool_calls=None):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls or []))],
            usage=SimpleNamespace(prompt_tokens=50, completion_tokens=20),
        )

    def _tc(tid, name, args):
        return SimpleNamespace(id=tid, function=SimpleNamespace(name=name, arguments=json.dumps(args)))

    class FakeCompletions:
        def __init__(self, script):
            self._script = list(script)

        async def create(self, **kwargs):
            seen_tool_lists.append({t["function"]["name"] for t in kwargs.get("tools", [])})
            return self._script.pop(0)

    class FakeLLM:
        def __init__(self, script):
            self.chat = SimpleNamespace(completions=FakeCompletions(script))

    async def collect(user_msg, script):
        events = []
        with session_scope() as db:
            user = db.get(User, uid)
            assert user is not None
            async for evt in run_chat_turn(
                db=db, user=user, user_token=token, conversation_id="conv-loop",
                message_text=user_msg, mcp_url=f"{base}/mcp", openai_client=FakeLLM(script),  # type: ignore[arg-type]
            ):
                events.append(evt)
        return events

    try:
        # Turn 1: add D0601 (Kadai Paneer, veg, ₹272, spice 4, Bengaluru) + preview
        e1 = await collect(
            "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian",
            [
                _msg(tool_calls=[_tc("c1", "add_to_cart", {"dish_id": "D0601", "quantity": 1})]),
                _msg(tool_calls=[_tc("c2", "preview_order", {})]),
                _msg("Preview ready: ₹272. Reply yes to confirm."),
            ],
        )
        assert "place_order" not in seen_tool_lists[0]
        assert any(e["event"] == "preview" for e in e1)

        # Turn 2: "yes but make it two" -> edit! place_order MUST stay hidden; cart total ₹544 > ₹300 budget!
        seen_tool_lists.clear()
        e2 = await collect(
            "yes but make it two",
            [
                _msg(tool_calls=[_tc("c3", "add_to_cart", {"dish_id": "D0601", "quantity": 2, "mode": "set"})]),
                _msg(tool_calls=[_tc("c4", "preview_order", {})]),
                _msg("Updated to 2x Kadai Paneer (₹544, over ₹300 budget). Reply yes to confirm."),
            ],
        )
        assert "place_order" not in seen_tool_lists[0]
        prev2 = next(e["data"] for e in e2 if e["event"] == "preview")
        assert prev2["total"] == 544 and prev2["over_budget"] is True

        # Turn 3: first plain "yes" -> gate asks second yes without calling LLM or exposing place_order
        e3 = await collect("yes", [])
        assert any("double-check" in e["data"].get("text", "").lower() for e in e3 if e["event"] == "assistant")
        assert not any(e["event"] == "done" and e["data"].get("order_placed") for e in e3)

        # Turn 4: second plain "yes" -> place_order IS exposed; gate overrides ack flags even if LLM sends false!
        seen_tool_lists.clear()
        e4 = await collect(
            "yes",
            [
                _msg(tool_calls=[_tc("c5", "place_order", {"confirmation_id": "wrong", "acknowledge_over_budget": False})]),
                _msg("Order placed!"),
            ],
        )
        assert "place_order" in seen_tool_lists[0]
        assert any(e["event"] == "done" and e["data"].get("order_placed") is True for e in e4)
    finally:
        server.should_exit = True
        th.join(timeout=5)
        reset_engine("sqlite:///:memory:")
