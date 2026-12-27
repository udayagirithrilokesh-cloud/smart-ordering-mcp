"""Per-user cart management with guardrails and single-restaurant enforcement."""

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Cart, CartItem, Dish, Restaurant, User
from app.schemas import CartItemOut, CartOut
from app.services.errors import ServiceError
from app.services.eta import compute_eta_minutes, is_within_open_hours
from app.services.guardrails import ExtraConstraints, check_dish


def get_or_create_cart(db: Session, user: User) -> Cart:
    cart = db.execute(select(Cart).where(Cart.user_id == user.id)).scalar_one_or_none()
    if cart is None:
        cart = Cart(user_id=user.id, restaurant_id=None)
        db.add(cart)
        db.commit()
        db.refresh(cart)
    return cart


def build_cart_view(db: Session, user: User, cart: Cart | None) -> CartOut:
    if cart is None:
        return CartOut()
    rows = db.execute(
        select(CartItem, Dish)
        .join(Dish, CartItem.dish_id == Dish.id)
        .where(CartItem.cart_id == cart.id)
        .order_by(CartItem.dish_id)
    ).all()
    if not rows:
        return CartOut()

    rest = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    items: list[CartItemOut] = []
    total = 0
    item_count = 0
    max_prep = 0
    for ci, d in rows:
        line_total = d.price * ci.quantity
        total += line_total
        item_count += ci.quantity
        max_prep = max(max_prep, d.prep_minutes)
        items.append(CartItemOut(
            dish_id=d.id,
            name=d.name,
            unit_price=d.price,
            quantity=ci.quantity,
            line_total=line_total,
            veg_type=d.veg_type,  # type: ignore[arg-type]
            jain_friendly=d.jain_friendly,
            spice_level=d.spice_level,
            allergens=list(d.allergens) if isinstance(d.allergens, list) else [],
            prep_minutes=d.prep_minutes,
        ))

    eta_min = None
    is_open = None
    if rest is not None:
        _, eta_min = compute_eta_minutes(max_prep, user.lat, user.lng, rest.lat, rest.lng)
        is_open = rest.is_open and (
            is_within_open_hours(rest.open_hours) if get_settings().enforce_open_hours else True
        )

    return CartOut(
        restaurant_id=rest.id if rest else cart.restaurant_id,
        restaurant_name=rest.name if rest else None,
        is_open=is_open,
        items=items,
        total=total,
        item_count=item_count,
        eta_minutes=eta_min,
    )


def view_cart(db: Session, user: User) -> CartOut:
    cart = db.execute(select(Cart).where(Cart.user_id == user.id)).scalar_one_or_none()
    return build_cart_view(db, user, cart)


def add_to_cart(
    db: Session,
    user: User,
    dish_id: str,
    quantity: int = 1,
    mode: str = "add",
    replace_cart: bool = False,
    extra: ExtraConstraints | None = None,
) -> CartOut:
    settings = get_settings()
    if mode not in ("add", "set"):
        raise ServiceError("INVALID_MODE", "mode must be 'add' or 'set'.", 422)
    if mode == "add" and (quantity < 1 or quantity > settings.max_item_qty):
        raise ServiceError(
            "INVALID_QUANTITY",
            f"For mode='add', quantity must be between 1 and {settings.max_item_qty}.",
            422,
        )
    if mode == "set" and (quantity < 0 or quantity > settings.max_item_qty):
        raise ServiceError(
            "INVALID_QUANTITY",
            f"For mode='set', quantity must be between 0 and {settings.max_item_qty}.",
            422,
        )

    dish = db.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise ServiceError("NOT_FOUND", f"Dish '{dish_id}' not found.", 404)

    rest = db.get(Restaurant, dish.restaurant_id)
    if rest is None:
        raise ServiceError("NOT_FOUND", f"Restaurant '{dish.restaurant_id}' not found.", 404)

    if rest.city != user.city:
        raise ServiceError(
            "OUT_OF_CITY",
            f"{rest.name} is in {rest.city}, but delivery is only available in {user.city}.",
            400,
        )

    if not rest.is_open:
        raise ServiceError(
            "RESTAURANT_CLOSED",
            f"{rest.name} ({rest.id}) is currently closed and cannot accept orders.",
            400,
        )
    if settings.enforce_open_hours and not is_within_open_hours(rest.open_hours):
        raise ServiceError(
            "RESTAURANT_CLOSED",
            f"{rest.name} is outside its open hours ({rest.open_hours}).",
            400,
        )

    # Allow removing an existing item with mode="set", quantity=0 even if constraints tightened later.
    if not (mode == "set" and quantity == 0):
        safe, reasons = check_dish(user, dish, extra)
        if not safe:
            raise ServiceError(
                "GUARDRAIL_BLOCKED",
                f"Cannot add {dish.name} ({dish.id}): blocked by safety rules ({', '.join(reasons)}).",
                400,
            )

    cart = get_or_create_cart(db, user)
    existing_items = db.execute(select(CartItem).where(CartItem.cart_id == cart.id)).scalars().all()

    if existing_items and cart.restaurant_id and cart.restaurant_id != rest.id:
        if not replace_cart:
            raise ServiceError(
                "DIFFERENT_RESTAURANT",
                f"Your cart already has items from {cart.restaurant_id}. Set replace_cart=true to switch to {rest.id}.",
                409,
            )
        db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = None
        existing_items = []

    target = next((ci for ci in existing_items if ci.dish_id == dish.id), None)

    if mode == "set":
        if quantity == 0:
            if target is not None:
                db.delete(target)
        else:
            cart.restaurant_id = rest.id
            if target is None:
                db.add(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=quantity))
            else:
                target.quantity = quantity
    else:  # mode == "add"
        cart.restaurant_id = rest.id
        new_qty = (target.quantity if target else 0) + quantity
        if new_qty > settings.max_item_qty:
            raise ServiceError(
                "MAX_QTY_EXCEEDED",
                f"Maximum quantity per dish is {settings.max_item_qty}.",
                422,
            )
        if target is None:
            db.add(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=new_qty))
        else:
            target.quantity = new_qty

    db.flush()
    remaining = db.execute(select(CartItem.id).where(CartItem.cart_id == cart.id)).first()
    if remaining is None:
        cart.restaurant_id = None
    db.commit()
    db.refresh(cart)
    return build_cart_view(db, user, cart)


def clear_cart(db: Session, user: User) -> CartOut:
    cart = db.execute(select(Cart).where(Cart.user_id == user.id)).scalar_one_or_none()
    if cart is not None:
        db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = None
        db.commit()
    return CartOut()
