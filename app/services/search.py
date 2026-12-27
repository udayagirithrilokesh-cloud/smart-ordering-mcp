"""Restaurant and menu search services. Never expose restaurant descriptions."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import CITY_CANONICAL, get_settings
from app.models import Dish, Restaurant, User
from app.schemas import DishOut, MenuResult, RestaurantSummary, SearchResult
from app.services.errors import ServiceError
from app.services.eta import compute_eta_minutes, is_within_open_hours
from app.services.guardrails import ExtraConstraints, check_dish


def _dish_to_out(d: Dish) -> DishOut:
    return DishOut(
        id=d.id,
        restaurant_id=d.restaurant_id,
        name=d.name,
        veg_type=d.veg_type,  # type: ignore[arg-type]
        jain_friendly=d.jain_friendly,
        spice_level=d.spice_level,
        allergens=list(d.allergens) if isinstance(d.allergens, list) else [],
        price=d.price,
        prep_minutes=d.prep_minutes,
        rating=d.rating,
    )


def _is_effectively_open(rest: Restaurant) -> bool:
    if not rest.is_open:
        return False
    if get_settings().enforce_open_hours:
        return is_within_open_hours(rest.open_hours)
    return True


def _merge_extra(
    base: ExtraConstraints | None,
    veg_only: bool | None,
    jain_only: bool | None,
    veg_type: str | None,
    excluded_allergens: list[str] | None,
    max_eta: int | None,
) -> ExtraConstraints:
    diet = base.diet if base else None
    if jain_only:
        diet = "jain"
    elif veg_only or veg_type == "veg":
        if diet != "jain":
            diet = "veg"
    elif veg_type == "egg" and diet not in ("jain", "veg"):
        diet = "eggetarian"

    allergens = list(base.excluded_allergens) if base else []
    if excluded_allergens:
        allergens.extend(excluded_allergens)

    eff_eta = base.max_eta_minutes if base else None
    if max_eta is not None and max_eta > 0:
        eff_eta = min(eff_eta, max_eta) if eff_eta else max_eta

    return ExtraConstraints(
        diet=diet,
        excluded_allergens=allergens,
        max_budget=base.max_budget if base else None,
        max_eta_minutes=eff_eta,
    )


def search_restaurants(
    db: Session,
    user: User,
    query: str | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    veg_only: bool | None = None,
    veg_type: str | None = None,
    jain_only: bool | None = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    excluded_allergens: list[str] | None = None,
    open_only: bool = False,
    limit: int = 10,
    extra: ExtraConstraints | None = None,
) -> SearchResult:
    target_city = user.city
    note: str | None = None
    if city:
        canonical = CITY_CANONICAL.get(city.strip().lower())
        if not canonical:
            raise ServiceError("INVALID_CITY", f"Unknown city '{city}'.", 422)
        target_city = canonical
        if target_city != user.city:
            note = f"Showing {target_city} restaurants; delivery is limited to your city ({user.city})."

    merged_extra = _merge_extra(extra, veg_only, jain_only, veg_type, excluded_allergens, max_eta)
    limit = max(1, min(limit, 50))

    stmt = select(Restaurant).where(Restaurant.city == target_city)
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(f"%{cuisine.strip()}%"))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)

    restaurants = db.execute(stmt).scalars().all()
    if not restaurants:
        return SearchResult(
            city=target_city,
            total_restaurants=0,
            restaurants=[],
            note=note or "No matching restaurants found for those filters.",
        )

    rest_ids = [r.id for r in restaurants]
    dishes_by_rest: dict[str, list[Dish]] = {rid: [] for rid in rest_ids}
    for d in db.execute(select(Dish).where(Dish.restaurant_id.in_(rest_ids))).scalars().all():
        dishes_by_rest[d.restaurant_id].append(d)

    q = query.strip().lower() if query and query.strip() else None
    summaries: list[RestaurantSummary] = []

    for r in restaurants:
        is_open = _is_effectively_open(r)
        if open_only and not is_open:
            continue

        rest_name_match = bool(q and (q in r.name.lower() or q in r.cuisine.lower()))
        rest_dishes = dishes_by_rest.get(r.id, [])

        safe_dishes: list[Dish] = []
        max_dish_eta = 0
        for d in rest_dishes:
            ok, _ = check_dish(user, d, merged_extra)
            if not ok:
                continue
            if veg_type and d.veg_type != veg_type:
                continue
            if max_price is not None and d.price > max_price:
                continue
            if min_spice is not None and d.spice_level < min_spice:
                continue
            if max_spice is not None and d.spice_level > max_spice:
                continue
            if q and not rest_name_match and q not in d.name.lower():
                continue

            _, dish_eta = compute_eta_minutes(d.prep_minutes, user.lat, user.lng, r.lat, r.lng)
            if merged_extra.max_eta_minutes is not None and dish_eta > merged_extra.max_eta_minutes:
                continue
            safe_dishes.append(d)
            if dish_eta > max_dish_eta:
                max_dish_eta = dish_eta

        if not safe_dishes:
            continue

        min_prep = min(d.prep_minutes for d in safe_dishes)
        dist_km, est_eta = compute_eta_minutes(min_prep, user.lat, user.lng, r.lat, r.lng)
        safe_dishes.sort(key=lambda d: (-d.rating, d.price, d.id))

        summaries.append(RestaurantSummary(
            id=r.id,
            name=r.name,
            city=r.city,
            cuisine=r.cuisine,
            rating=r.rating,
            open_hours=r.open_hours,
            is_open=is_open,
            price_band=r.price_band,
            distance_km=dist_km,
            eta_minutes=est_eta,
            matching_dishes=[_dish_to_out(d) for d in safe_dishes[:6]],
        ))

    # Open restaurants first, then highest rating, then shortest ETA.
    summaries.sort(key=lambda s: (0 if s.is_open else 1, -s.rating, s.eta_minutes, s.id))
    total = len(summaries)
    if total == 0 and note is None:
        note = "No safe dishes match your dietary/allergen and filter criteria."

    return SearchResult(
        city=target_city,
        total_restaurants=total,
        restaurants=summaries[:limit],
        note=note,
    )


def get_menu(
    db: Session,
    user: User,
    restaurant_id: str,
    extra: ExtraConstraints | None = None,
) -> MenuResult:
    rest = db.get(Restaurant, restaurant_id.strip().upper())
    if rest is None:
        raise ServiceError("NOT_FOUND", f"Restaurant '{restaurant_id}' not found.", 404)

    dishes = db.execute(
        select(Dish).where(Dish.restaurant_id == rest.id).order_by(Dish.id)
    ).scalars().all()

    safe_dishes: list[DishOut] = []
    filtered_out = 0
    for d in dishes:
        ok, _ = check_dish(user, d, extra)
        if ok:
            safe_dishes.append(_dish_to_out(d))
        else:
            filtered_out += 1

    max_prep = max((d.prep_minutes for d in safe_dishes), default=20)
    dist_km, eta_min = compute_eta_minutes(max_prep, user.lat, user.lng, rest.lat, rest.lng)
    is_open = _is_effectively_open(rest)

    notes: list[str] = []
    if not is_open:
        notes.append("This restaurant is currently closed and cannot accept orders.")
    if rest.city != user.city:
        notes.append(f"This restaurant is in {rest.city}; delivery is limited to {user.city}.")
    if not safe_dishes:
        notes.append("No dishes on this menu satisfy your current dietary and allergen restrictions.")

    return MenuResult(
        restaurant_id=rest.id,
        restaurant_name=rest.name,
        city=rest.city,
        cuisine=rest.cuisine,
        rating=rest.rating,
        open_hours=rest.open_hours,
        is_open=is_open,
        distance_km=dist_km,
        eta_minutes=eta_min,
        dishes=safe_dishes,
        filtered_out_count=filtered_out,
        note=" ".join(notes) if notes else None,
    )
