"""Thin REST wrappers around the commerce service layer."""

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.db import get_db
from app.models import User
from app.schemas import CartOut, MenuResult, OrderStatusOut, PlaceOrderOut, PreviewOrderOut, SearchResult
from app.services import cart as cart_svc
from app.services import orders as order_svc
from app.services import search as search_svc
from app.services.errors import ServiceError

router = APIRouter(prefix="/api", tags=["commerce"])


class AddToCartBody(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=0, le=50)
    mode: str = Field(default="add")
    replace_cart: bool = False


class PlaceOrderBody(BaseModel):
    confirmation_id: str
    acknowledge_high_value: bool = False
    acknowledge_over_budget: bool = False


def _raise_http(err: ServiceError) -> None:
    raise HTTPException(status_code=err.http_status, detail=err.to_payload())


@router.get("/restaurants", response_model=SearchResult)
def api_search_restaurants(
    q: str | None = Query(default=None),
    city: str | None = Query(default=None),
    cuisine: str | None = Query(default=None),
    veg_only: bool | None = Query(default=None),
    jain_only: bool | None = Query(default=None),
    max_price: int | None = Query(default=None, gt=0),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    max_eta: int | None = Query(default=None, gt=0),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    exclude_allergens: str | None = Query(default=None, description="Comma-separated allergens"),
    open_only: bool = Query(default=False),
    limit: int = Query(default=15, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SearchResult:
    extra_alg = [s.strip() for s in exclude_allergens.split(",")] if exclude_allergens else None
    try:
        return search_svc.search_restaurants(
            db, user,
            query=q, city=city, cuisine=cuisine,
            veg_only=veg_only, jain_only=jain_only,
            max_price=max_price, min_rating=min_rating, max_eta=max_eta,
            min_spice=min_spice, max_spice=max_spice,
            excluded_allergens=extra_alg, open_only=open_only, limit=limit,
        )
    except ServiceError as err:
        _raise_http(err)
        raise


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuResult)
def api_get_menu(
    restaurant_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MenuResult:
    try:
        return search_svc.get_menu(db, user, restaurant_id)
    except ServiceError as err:
        _raise_http(err)
        raise


@router.get("/cart", response_model=CartOut)
def api_view_cart(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartOut:
    return cart_svc.view_cart(db, user)


@router.post("/cart/items", response_model=CartOut)
def api_add_to_cart(
    body: AddToCartBody,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartOut:
    try:
        return cart_svc.add_to_cart(
            db, user,
            dish_id=body.dish_id,
            quantity=body.quantity,
            mode=body.mode,
            replace_cart=body.replace_cart,
        )
    except ServiceError as err:
        _raise_http(err)
        raise


@router.delete("/cart", response_model=CartOut)
def api_clear_cart(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartOut:
    return cart_svc.clear_cart(db, user)


@router.post("/orders/preview", response_model=PreviewOrderOut)
def api_preview_order(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PreviewOrderOut:
    try:
        return order_svc.preview_order(db, user)
    except ServiceError as err:
        _raise_http(err)
        raise


@router.post("/orders", response_model=PlaceOrderOut)
def api_place_order(
    body: PlaceOrderBody,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PlaceOrderOut:
    try:
        return order_svc.place_order(
            db, user,
            confirmation_id=body.confirmation_id,
            acknowledge_high_value=body.acknowledge_high_value,
            acknowledge_over_budget=body.acknowledge_over_budget,
        )
    except ServiceError as err:
        _raise_http(err)
        raise


@router.get("/orders", response_model=list[OrderStatusOut])
def api_list_orders(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[OrderStatusOut]:
    return order_svc.list_orders(db, user)


@router.get("/orders/{order_id}", response_model=OrderStatusOut)
def api_track_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderStatusOut:
    try:
        return order_svc.track_order(db, user, order_id)
    except ServiceError as err:
        _raise_http(err)
        raise


@router.post("/orders/{order_id}/cancel", response_model=OrderStatusOut)
def api_cancel_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderStatusOut:
    try:
        return order_svc.cancel_order(db, user, order_id)
    except ServiceError as err:
        _raise_http(err)
        raise
