"""Order preview, atomic confirmation-gated placement, tracking, and cancellation."""

import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    Cart,
    CartItem,
    Confirmation,
    Dish,
    Order,
    Restaurant,
    User,
    ensure_utc,
    utcnow,
)
from app.schemas import CartItemOut, OrderStatusOut, PlaceOrderOut, PreviewOrderOut
from app.services.errors import ServiceError
from app.services.eta import compute_eta_minutes, is_within_open_hours
from app.services.guardrails import (
    ExtraConstraints,
    build_effective_constraints,
    check_dish,
    check_order_thresholds,
)

STATUS_STEPS = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")


def compute_order_status(placed_at: datetime, cancelled_at: datetime | None) -> str:
    """Compute lifecycle status from elapsed time so state survives process restarts."""
    if cancelled_at is not None:
        return "CANCELLED"
    step = max(1, get_settings().order_status_step_seconds)
    elapsed = max(0.0, (utcnow() - ensure_utc(placed_at)).total_seconds())
    idx = min(int(elapsed // step), len(STATUS_STEPS) - 1)
    return STATUS_STEPS[idx]


def _snapshot_hash(restaurant_id: str, items: list[CartItemOut], address: str) -> str:
    canonical = {
        "restaurant_id": restaurant_id,
        "address": address,
        "items": sorted(
            [
                {"dish_id": i.dish_id, "quantity": i.quantity, "unit_price": i.unit_price}
                for i in items
            ],
            key=lambda x: x["dish_id"],
        ),
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _load_validated_cart(
    db: Session,
    user: User,
    extra: ExtraConstraints | None = None,
) -> tuple[Cart, Restaurant, list[CartItemOut], int, int]:
    settings = get_settings()
    cart = db.execute(select(Cart).where(Cart.user_id == user.id)).scalar_one_or_none()
    if cart is None or not cart.restaurant_id:
        raise ServiceError("EMPTY_CART", "Your cart is empty.", 400)

    rows = db.execute(
        select(CartItem, Dish)
        .join(Dish, CartItem.dish_id == Dish.id)
        .where(CartItem.cart_id == cart.id)
        .order_by(CartItem.dish_id)
    ).all()
    if not rows:
        raise ServiceError("EMPTY_CART", "Your cart is empty.", 400)

    rest = db.get(Restaurant, cart.restaurant_id)
    if rest is None:
        raise ServiceError("NOT_FOUND", "Restaurant no longer exists.", 404)
    if rest.city != user.city:
        raise ServiceError("OUT_OF_CITY", f"Delivery is limited to {user.city}.", 400)
    if not rest.is_open:
        raise ServiceError("RESTAURANT_CLOSED", f"{rest.name} ({rest.id}) is currently closed.", 400)
    if settings.enforce_open_hours and not is_within_open_hours(rest.open_hours):
        raise ServiceError(
            "RESTAURANT_CLOSED",
            f"{rest.name} is outside its open hours ({rest.open_hours}).",
            400,
        )

    items: list[CartItemOut] = []
    total = 0
    max_prep = 0
    for ci, dish in rows:
        safe, reasons = check_dish(user, dish, extra)
        if not safe:
            raise ServiceError(
                "GUARDRAIL_BLOCKED",
                f"Cart item {dish.name} ({dish.id}) violates safety rules: {', '.join(reasons)}.",
                400,
            )
        line_total = dish.price * ci.quantity
        total += line_total
        max_prep = max(max_prep, dish.prep_minutes)
        items.append(CartItemOut(
            dish_id=dish.id,
            name=dish.name,
            unit_price=dish.price,
            quantity=ci.quantity,
            line_total=line_total,
            veg_type=dish.veg_type,  # type: ignore[arg-type]
            jain_friendly=dish.jain_friendly,
            spice_level=dish.spice_level,
            allergens=list(dish.allergens) if isinstance(dish.allergens, list) else [],
            prep_minutes=dish.prep_minutes,
        ))

    _, eta_min = compute_eta_minutes(max_prep, user.lat, user.lng, rest.lat, rest.lng)
    return cart, rest, items, total, eta_min


def preview_order(
    db: Session,
    user: User,
    extra: ExtraConstraints | None = None,
) -> PreviewOrderOut:
    settings = get_settings()
    _cart, rest, items, total, eta_min = _load_validated_cart(db, user, extra)
    eff = build_effective_constraints(user, extra)
    over_budget, high_value, warnings = check_order_thresholds(total, eff.budget)
    if eff.max_eta_minutes is not None and eta_min > eff.max_eta_minutes:
        warnings.append(f"Estimated ETA ({eta_min} min) exceeds your requested {eff.max_eta_minutes} min.")

    digest = _snapshot_hash(rest.id, items, user.address)
    cid = f"cfm_{secrets.token_urlsafe(18)}"
    expires_at = utcnow() + timedelta(seconds=settings.confirmation_ttl_seconds)

    conf = Confirmation(
        id=cid,
        user_id=user.id,
        restaurant_id=rest.id,
        snapshot_hash=digest,
        cart_snapshot=[i.model_dump() for i in items],
        total=total,
        eta_minutes=eta_min,
        address=user.address,
        requires_extra_confirmation=high_value,
        over_budget=over_budget,
        expires_at=expires_at,
        used_at=None,
    )
    db.add(conf)
    db.commit()

    return PreviewOrderOut(
        confirmation_id=cid,
        restaurant_id=rest.id,
        restaurant_name=rest.name,
        items=items,
        total=total,
        address=user.address,
        city=user.city,
        eta_minutes=eta_min,
        expires_at=expires_at,
        budget=eff.budget,
        warnings=warnings,
        over_budget=over_budget,
        requires_extra_confirmation=high_value,
    )


def place_order(
    db: Session,
    user: User,
    confirmation_id: str,
    acknowledge_high_value: bool = False,
    acknowledge_over_budget: bool = False,
    extra: ExtraConstraints | None = None,
) -> PlaceOrderOut:
    cid = confirmation_id.strip()
    if not cid:
        raise ServiceError("INVALID_CONFIRMATION", "confirmation_id is required.", 400)

    conf = db.execute(
        select(Confirmation).where(Confirmation.id == cid, Confirmation.user_id == user.id)
    ).scalar_one_or_none()
    if conf is None:
        raise ServiceError("INVALID_CONFIRMATION", "Invalid confirmation_id for this user.", 400)
    if conf.used_at is not None:
        raise ServiceError("CONFIRMATION_USED", "This confirmation_id has already been used.", 409)
    if ensure_utc(conf.expires_at) <= utcnow():
        raise ServiceError("CONFIRMATION_EXPIRED", "This confirmation_id has expired. Please call preview_order again.", 400)

    cart, rest, items, total, eta_min = _load_validated_cart(db, user, extra)
    live_hash = _snapshot_hash(rest.id, items, user.address)
    if live_hash != conf.snapshot_hash:
        raise ServiceError(
            "CONFIRMATION_STALE",
            "Cart, prices, or delivery address changed since preview. Please call preview_order again.",
            409,
        )

    eff = build_effective_constraints(user, extra)
    over_budget, high_value, _warnings = check_order_thresholds(total, eff.budget)
    if high_value and not acknowledge_high_value:
        raise ServiceError(
            "HIGH_VALUE_ACK_REQUIRED",
            f"Order total ₹{total} exceeds ₹{get_settings().high_value_threshold:,}. Call place_order with acknowledge_high_value=true after user confirmation.",
            400,
        )
    if over_budget and not acknowledge_over_budget:
        raise ServiceError(
            "OVER_BUDGET_ACK_REQUIRED",
            f"Order total ₹{total} exceeds budget ₹{eff.budget}. Call place_order with acknowledge_over_budget=true after user confirmation.",
            400,
        )

    # Atomic single-use claim prevents concurrent double-placement.
    now = utcnow()
    res = db.execute(
        update(Confirmation)
        .where(
            Confirmation.id == conf.id,
            Confirmation.user_id == user.id,
            Confirmation.used_at.is_(None),
        )
        .values(used_at=now)
    )
    if res.rowcount != 1:
        db.rollback()
        raise ServiceError("CONFIRMATION_USED", "This confirmation_id has already been used.", 409)

    order_id = f"ORD-{uuid.uuid4().hex[:10].upper()}"
    order = Order(
        id=order_id,
        user_id=user.id,
        restaurant_id=rest.id,
        restaurant_name=rest.name,
        confirmation_id=conf.id,
        items_snapshot=[i.model_dump() for i in items],
        total=total,
        delivery_address=user.address,
        city=user.city,
        eta_minutes=eta_min,
        placed_at=now,
        cancelled_at=None,
    )
    db.add(order)
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    db.commit()
    db.refresh(order)

    return PlaceOrderOut(
        order_id=order.id,
        status=compute_order_status(order.placed_at, order.cancelled_at),
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant_name,
        items=items,
        total=order.total,
        delivery_address=order.delivery_address,
        eta_minutes=order.eta_minutes,
        placed_at=ensure_utc(order.placed_at),
    )


def _order_to_out(order: Order) -> OrderStatusOut:
    status = compute_order_status(order.placed_at, order.cancelled_at)
    return OrderStatusOut(
        order_id=order.id,
        status=status,
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant_name,
        items=[CartItemOut(**i) for i in order.items_snapshot],
        total=order.total,
        delivery_address=order.delivery_address,
        eta_minutes=order.eta_minutes,
        placed_at=ensure_utc(order.placed_at),
        cancelled_at=ensure_utc(order.cancelled_at) if order.cancelled_at else None,
        can_cancel=status in ("PLACED", "ACCEPTED"),
    )


def track_order(db: Session, user: User, order_id: str) -> OrderStatusOut:
    order = db.execute(
        select(Order).where(Order.id == order_id.strip().upper(), Order.user_id == user.id)
    ).scalar_one_or_none()
    if order is None:
        raise ServiceError("NOT_FOUND", f"Order '{order_id}' not found.", 404)
    return _order_to_out(order)


def list_orders(db: Session, user: User) -> list[OrderStatusOut]:
    orders = db.execute(
        select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(25)
    ).scalars().all()
    return [_order_to_out(o) for o in orders]


def cancel_order(db: Session, user: User, order_id: str) -> OrderStatusOut:
    order = db.execute(
        select(Order).where(Order.id == order_id.strip().upper(), Order.user_id == user.id)
    ).scalar_one_or_none()
    if order is None:
        raise ServiceError("NOT_FOUND", f"Order '{order_id}' not found.", 404)
    status = compute_order_status(order.placed_at, order.cancelled_at)
    if status == "CANCELLED":
        return _order_to_out(order)
    if status not in ("PLACED", "ACCEPTED"):
        raise ServiceError(
            "CANNOT_CANCEL",
            f"Order {order.id} is already {status} and can no longer be cancelled.",
            409,
        )
    order.cancelled_at = utcnow()
    db.commit()
    db.refresh(order)
    return _order_to_out(order)
