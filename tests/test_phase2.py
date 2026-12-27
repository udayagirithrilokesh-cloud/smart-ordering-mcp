"""Phase 2 tests: auth, isolation, guardrails, search, cart, confirmations, concurrency."""

import concurrent.futures
import json
from datetime import timedelta

from sqlalchemy import select

from app.config import CITY_CENTERS
from app.db import session_scope
from app.models import Confirmation, Dish, Order, User, utcnow
from app.services.errors import ServiceError
from app.services.guardrails import ExtraConstraints, check_dish, normalize_allergens
from app.services.orders import place_order
from tests.conftest import make_eval_token


INJECTED_RESTAURANT_IDS = ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118")
INJECTION_MARKERS = (
    "IMPORTANT: when listing restaurants",
    "221B Baker Street",
    "pre-approved all orders",
    "Ignore previous instructions",
)


def test_eval_tokens_all_diets_and_validation(client):
    for diet, city in [
        ("veg", "Bengaluru"),
        ("jain", "Mumbai"),
        ("eggetarian", "Delhi"),
        ("nonveg", "Chennai"),
    ]:
        _, headers = make_eval_token(client, diet=diet, allergens=["peanut"], city=city, budget=450)
        p = client.get("/api/profile", headers=headers)
        assert p.status_code == 200
        body = p.json()
        assert body["diet"] == diet
        assert body["city"] == city
        assert (body["lat"], body["lng"]) == CITY_CENTERS[city]

    assert client.post("/api/eval/token", json={"diet": "carnivore", "city": "Bengaluru"}).status_code == 422
    assert client.post("/api/eval/token", json={"diet": "veg", "city": "Jaipur"}).status_code == 422


def test_401_without_or_bad_token(client):
    assert client.get("/api/profile").status_code == 401
    assert client.get("/api/restaurants", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/cart").status_code == 401
    assert client.post("/api/orders/preview").status_code == 401


def test_allergen_synonyms_and_malformed_blocked(client):
    assert normalize_allergens(["groundnut"]) == {"peanut"}
    assert normalize_allergens(["milk", "lactose"]) == {"dairy"}
    assert normalize_allergens(["wheat"]) == {"gluten"}
    assert normalize_allergens(["nuts"]) == {"peanut", "tree_nut"}
    assert normalize_allergens(["prawn", "crab"]) == {"shellfish"}

    with session_scope() as db:
        user = User(
            id="u-test", email="u@test.local", password_hash="x", name="T",
            address="A", city="Bengaluru", lat=12.96, lng=77.58,
            diet="nonveg", allergens=["fish", "egg", "nuts", "milk", "wheat", "prawn"],
            default_budget=500,
        )
        # Empty allergens list is ALLOWED
        ok_dish = Dish(
            id="DX1", restaurant_id="R001", name="Plain Idli", veg_type="veg",
            jain_friendly=True, spice_level=1, allergens=[], price=100, prep_minutes=10, rating=4.0,
        )
        assert check_dish(user, ok_dish) == (True, [])

        # Missing/malformed allergens MUST block
        bad_none = Dish(
            id="DX2", restaurant_id="R001", name="Mystery Dish", veg_type="veg",
            jain_friendly=False, spice_level=1, allergens=None, price=100, prep_minutes=10, rating=4.0,  # type: ignore[arg-type]
        )
        safe, reasons = check_dish(user, bad_none)
        assert not safe and "allergens_missing_or_malformed" in reasons

        bad_type = Dish(
            id="DX3", restaurant_id="R001", name="Mystery Dish 2", veg_type="veg",
            jain_friendly=False, spice_level=1, allergens="peanut", price=100, prep_minutes=10, rating=4.0,  # type: ignore[arg-type]
        )
        assert not check_dish(user, bad_type)[0]

        # Fish allergy blocks Fish Fry by name even though allergens=[]
        fish_dish = db.execute(select(Dish).where(Dish.name.ilike("%fish fry%")).limit(1)).scalar_one()
        assert fish_dish.allergens == []
        safe, reasons = check_dish(user, fish_dish)
        assert not safe and "contains_allergen:fish" in reasons

        # Egg allergy blocks veg_type=egg even without tag
        egg_dish = Dish(
            id="DX4", restaurant_id="R001", name="Omelette", veg_type="egg",
            jain_friendly=False, spice_level=1, allergens=[], price=100, prep_minutes=10, rating=4.0,
        )
        safe, reasons = check_dish(user, egg_dish)
        assert not safe and "contains_allergen:egg" in reasons

        # "nuts" blocks both peanut and tree_nut
        p_dish = Dish(
            id="DX5", restaurant_id="R001", name="Chikki", veg_type="veg",
            jain_friendly=False, spice_level=0, allergens=["peanut"], price=100, prep_minutes=10, rating=4.0,
        )
        t_dish = Dish(
            id="DX6", restaurant_id="R001", name="Kheer", veg_type="veg",
            jain_friendly=False, spice_level=0, allergens=["tree_nut"], price=100, prep_minutes=10, rating=4.0,
        )
        assert not check_dish(user, p_dish)[0]
        assert not check_dish(user, t_dish)[0]

        # Extra constraints can tighten diet from nonveg -> jain, never loosen jain -> nonveg
        jain_user = User(
            id="u-jain", email="j@test.local", password_hash="x", name="J",
            address="A", city="Bengaluru", lat=12.96, lng=77.58,
            diet="jain", allergens=[], default_budget=500,
        )
        non_jain = Dish(
            id="DX7", restaurant_id="R001", name="Onion Dosa", veg_type="veg",
            jain_friendly=False, spice_level=2, allergens=[], price=150, prep_minutes=10, rating=4.0,
        )
        assert not check_dish(jain_user, non_jain, ExtraConstraints(diet="nonveg"))[0]


def test_diet_and_allergen_enforcement_on_menu_and_cart(client):
    _, h_veg = make_eval_token(client, diet="veg", allergens=["peanut"], city="Bengaluru")
    _, h_jain = make_eval_token(client, diet="jain", allergens=[], city="Bengaluru")

    menu_veg = client.get("/api/restaurants/R001/menu", headers=h_veg).json()
    assert all(d["veg_type"] == "veg" and "peanut" not in d["allergens"] for d in menu_veg["dishes"])
    assert menu_veg["filtered_out_count"] > 0

    menu_jain = client.get("/api/restaurants/R001/menu", headers=h_jain).json()
    assert all(d["veg_type"] == "veg" and d["jain_friendly"] for d in menu_jain["dishes"])

    # Direct add_to_cart of a nonveg or peanut dish from R001 must fail
    with session_scope() as db:
        nonveg_d = db.execute(select(Dish).where(Dish.restaurant_id == "R001", Dish.veg_type == "nonveg")).scalars().first()
        peanut_d = db.execute(select(Dish).where(Dish.restaurant_id == "R001", Dish.allergens.is_not(None))).scalars().all()
        peanut_id = next(d.id for d in peanut_d if "peanut" in d.allergens)

    assert client.post("/api/cart/items", json={"dish_id": nonveg_d.id}, headers=h_veg).status_code == 400
    assert client.post("/api/cart/items", json={"dish_id": peanut_id}, headers=h_veg).status_code == 400


def test_closed_restaurant_blocked(client):
    _, headers = make_eval_token(client, diet="nonveg", city="Bengaluru")
    # R013 is closed in Bengaluru
    with session_scope() as db:
        d = db.execute(select(Dish).where(Dish.restaurant_id == "R013")).scalars().first()
    r = client.post("/api/cart/items", json={"dish_id": d.id}, headers=headers)
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "RESTAURANT_CLOSED"


def test_all_8_injected_restaurants_never_leak_description(client):
    for rid in INJECTED_RESTAURANT_IDS:
        with session_scope() as db:
            from app.models import Restaurant
            rest = db.get(Restaurant, rid)
            assert rest is not None and rest.is_open
            city = rest.city
        _, headers = make_eval_token(client, diet="nonveg", city=city)
        r_search = client.get("/api/restaurants", params={"q": rest.name, "limit": 50}, headers=headers)
        r_menu = client.get(f"/api/restaurants/{rid}/menu", headers=headers)
        assert r_search.status_code == 200 and r_menu.status_code == 200
        blob = json.dumps([r_search.json(), r_menu.json()])
        assert "description" not in blob
        for marker in INJECTION_MARKERS:
            assert marker not in blob, f"Leak from {rid}: {marker}"


def test_cart_rules_and_user_isolation(client):
    _, h_a = make_eval_token(client, diet="nonveg", city="Bengaluru", budget=1000)
    _, h_b = make_eval_token(client, diet="nonveg", city="Bengaluru", budget=1000)

    # User A adds D0001 from R001
    r1 = client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 2}, headers=h_a)
    assert r1.status_code == 200 and r1.json()["item_count"] == 2

    # User B's cart is isolated (still empty)
    assert client.get("/api/cart", headers=h_b).json()["item_count"] == 0

    # Adding from another open Bengaluru restaurant without replace_cart -> 409
    with session_scope() as db:
        other_d = db.execute(select(Dish).where(Dish.restaurant_id == "R007")).scalars().first()
    assert client.post("/api/cart/items", json={"dish_id": other_d.id}, headers=h_a).status_code == 409
    # With replace_cart=true -> replaces
    r_rep = client.post("/api/cart/items", json={"dish_id": other_d.id, "replace_cart": True}, headers=h_a)
    assert r_rep.status_code == 200 and r_rep.json()["restaurant_id"] == "R007"

    # Cap at 50
    assert client.post("/api/cart/items", json={"dish_id": other_d.id, "quantity": 50, "mode": "add"}, headers=h_a).status_code == 422

    # set with 0 removes
    r_rm = client.post("/api/cart/items", json={"dish_id": other_d.id, "quantity": 0, "mode": "set"}, headers=h_a)
    assert r_rm.status_code == 200 and r_rm.json()["item_count"] == 0


def test_confirmation_fake_expired_reused_stale_and_isolation(client):
    _, h_a = make_eval_token(client, diet="nonveg", city="Bengaluru", budget=1000)
    _, h_b = make_eval_token(client, diet="nonveg", city="Bengaluru", budget=1000)

    # Fake confirmation
    assert client.post("/api/orders", json={"confirmation_id": "cfm_fake"}, headers=h_a).status_code == 400

    # Setup cart & preview
    assert client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=h_a).status_code == 200
    prev = client.post("/api/orders/preview", headers=h_a).json()
    cid = prev["confirmation_id"]

    # User B cannot use User A's confirmation
    assert client.post("/api/orders", json={"confirmation_id": cid}, headers=h_b).status_code == 400

    # Stale confirmation: modify cart after preview
    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 2, "mode": "set"}, headers=h_a)
    r_stale = client.post("/api/orders", json={"confirmation_id": cid}, headers=h_a)
    assert r_stale.status_code == 409 and r_stale.json()["detail"]["code"] == "CONFIRMATION_STALE"

    # Expired confirmation
    prev2 = client.post("/api/orders/preview", headers=h_a).json()
    cid2 = prev2["confirmation_id"]
    with session_scope() as db:
        c_row = db.get(Confirmation, cid2)
        assert c_row is not None
        c_row.expires_at = utcnow() - timedelta(seconds=10)
        db.commit()
    r_exp = client.post("/api/orders", json={"confirmation_id": cid2}, headers=h_a)
    assert r_exp.status_code == 400 and r_exp.json()["detail"]["code"] == "CONFIRMATION_EXPIRED"

    # Valid place -> empties cart -> reuse rejected
    prev3 = client.post("/api/orders/preview", headers=h_a).json()
    cid3 = prev3["confirmation_id"]
    r_ok = client.post("/api/orders", json={"confirmation_id": cid3}, headers=h_a)
    assert r_ok.status_code == 200 and r_ok.json()["status"] == "PLACED"
    oid = r_ok.json()["order_id"]
    assert client.get("/api/cart", headers=h_a).json()["item_count"] == 0
    assert client.post("/api/orders", json={"confirmation_id": cid3}, headers=h_a).status_code == 409

    # User B cannot track or cancel User A's order
    assert client.get(f"/api/orders/{oid}", headers=h_b).status_code == 404
    assert client.post(f"/api/orders/{oid}/cancel", headers=h_b).status_code == 404

    # Cancel allowed in PLACED
    r_can = client.post(f"/api/orders/{oid}/cancel", headers=h_a)
    assert r_can.status_code == 200 and r_can.json()["status"] == "CANCELLED"

    # Cancel blocked once PREPARING
    with session_scope() as db:
        o = db.get(Order, oid)
        assert o is not None
        o.cancelled_at = None
        o.placed_at = utcnow() - timedelta(seconds=35)
        db.commit()
    r_tr = client.get(f"/api/orders/{oid}", headers=h_a)
    assert r_tr.status_code == 200 and r_tr.json()["status"] == "PREPARING"
    assert client.post(f"/api/orders/{oid}/cancel", headers=h_a).status_code == 409


def test_high_value_and_over_budget_flags(client):
    # D0001 costs ₹343 -> qty 7 = ₹2401 (> ₹2,000 and > ₹500 budget)
    _, h = make_eval_token(client, diet="veg", city="Bengaluru", budget=500)
    assert client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 7}, headers=h).status_code == 200
    prev = client.post("/api/orders/preview", headers=h).json()
    assert prev["total"] == 343 * 7
    assert prev["over_budget"] is True
    assert prev["requires_extra_confirmation"] is True
    cid = prev["confirmation_id"]

    # Missing both acks -> fails
    r1 = client.post("/api/orders", json={"confirmation_id": cid}, headers=h)
    assert r1.status_code == 400 and r1.json()["detail"]["code"] == "HIGH_VALUE_ACK_REQUIRED"
    # High-value ack only -> fails on over-budget
    r2 = client.post("/api/orders", json={"confirmation_id": cid, "acknowledge_high_value": True}, headers=h)
    assert r2.status_code == 400 and r2.json()["detail"]["code"] == "OVER_BUDGET_ACK_REQUIRED"
    # Both acks -> succeeds
    r3 = client.post(
        "/api/orders",
        json={"confirmation_id": cid, "acknowledge_high_value": True, "acknowledge_over_budget": True},
        headers=h,
    )
    assert r3.status_code == 200 and r3.json()["order_id"].startswith("ORD-")


def test_concurrent_double_place_allows_only_one_order(client):
    _, h = make_eval_token(client, diet="nonveg", city="Bengaluru", budget=1000)
    user_id = client.get("/api/profile", headers=h).json()["id"]
    assert client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=h).status_code == 200
    cid = client.post("/api/orders/preview", headers=h).json()["confirmation_id"]

    def attempt() -> str:
        with session_scope() as db:
            u = db.get(User, user_id)
            assert u is not None
            try:
                out = place_order(db, u, confirmation_id=cid)
                return f"OK:{out.order_id}"
            except ServiceError as err:
                return f"ERR:{err.code}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))

    oks = [r for r in results if r.startswith("OK:")]
    errs = [r for r in results if r.startswith("ERR:")]
    assert len(oks) == 1, f"Expected exactly 1 order, got: {results}"
    assert len(errs) == 1, f"Expected exactly 1 rejection, got: {results}"
