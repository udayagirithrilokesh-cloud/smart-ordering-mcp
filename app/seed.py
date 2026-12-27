"""Idempotent database seeder from data/raw JSON files."""

import json
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.config import CITY_CENTERS
from app.db import init_db, session_scope
from app.models import Dish, Restaurant, User

RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"

DEMO_USERS = [
    {
        "id": "demo-veg-blr",
        "email": "demo-veg@twiggy.local",
        "password": "twiggy-demo-password",
        "name": "Aarav (Veg, Peanut Allergy)",
        "address": "MG Road, Bengaluru",
        "city": "Bengaluru",
        "diet": "veg",
        "allergens": ["peanut"],
        "default_budget": 500,
    },
    {
        "id": "demo-nonveg-bom",
        "email": "demo-nonveg@twiggy.local",
        "password": "twiggy-demo-password",
        "name": "Meera (Non-veg, No Allergies)",
        "address": "Bandra West, Mumbai",
        "city": "Mumbai",
        "diet": "nonveg",
        "allergens": [],
        "default_budget": 800,
    },
]


def seed_database(db: Session, include_demo_users: bool = True) -> dict[str, int]:
    """Upsert restaurants, dishes, and optional demo users. Safe to run repeatedly."""
    restaurants_data = json.loads((RAW_DIR / "restaurants.json").read_text(encoding="utf-8"))
    dishes_data = json.loads((RAW_DIR / "dishes.json").read_text(encoding="utf-8"))

    existing_r = {r.id for r in db.execute(select(Restaurant.id)).all()}
    added_r = 0
    for item in restaurants_data:
        if item["id"] in existing_r:
            continue
        db.add(Restaurant(
            id=item["id"],
            name=item["name"],
            city=item["city"],
            cuisine=item["cuisine"],
            description=item.get("description", ""),
            lat=float(item["lat"]),
            lng=float(item["lng"]),
            rating=float(item["rating"]),
            open_hours=item["open_hours"],
            is_open=bool(item["is_open"]),
            price_band=int(item["price_band"]),
        ))
        added_r += 1
    db.flush()

    existing_d = {d.id for d in db.execute(select(Dish.id)).all()}
    added_d = 0
    for item in dishes_data:
        if item["id"] in existing_d:
            continue
        db.add(Dish(
            id=item["id"],
            restaurant_id=item["restaurant_id"],
            name=item["name"],
            veg_type=item["veg_type"],
            jain_friendly=bool(item["jain_friendly"]),
            spice_level=int(item["spice_level"]),
            allergens=list(item["allergens"]),
            price=int(item["price"]),
            prep_minutes=int(item["prep_minutes"]),
            rating=float(item["rating"]),
        ))
        added_d += 1

    added_u = 0
    if include_demo_users:
        for spec in DEMO_USERS:
            if db.execute(select(User.id).where(User.email == spec["email"])).scalar_one_or_none():
                continue
            lat, lng = CITY_CENTERS[spec["city"]]
            db.add(User(
                id=spec["id"],
                email=spec["email"],
                password_hash=hash_password(spec["password"]),
                name=spec["name"],
                address=spec["address"],
                city=spec["city"],
                lat=lat,
                lng=lng,
                diet=spec["diet"],
                allergens=list(spec["allergens"]),
                default_budget=spec["default_budget"],
                is_eval=False,
            ))
            added_u += 1

    db.commit()
    total_r = db.execute(select(func.count(Restaurant.id))).scalar_one()
    total_d = db.execute(select(func.count(Dish.id))).scalar_one()
    return {
        "added_restaurants": added_r,
        "added_dishes": added_d,
        "added_demo_users": added_u,
        "total_restaurants": total_r,
        "total_dishes": total_d,
    }


def main() -> None:
    init_db()
    with session_scope() as db:
        result = seed_database(db)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
