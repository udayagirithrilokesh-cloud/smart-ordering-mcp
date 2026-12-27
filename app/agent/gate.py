"""Code-enforced confirmation gate for Genie's place_order tool."""

import hashlib
import json
import re
from dataclasses import dataclass

from app.schemas import CartOut

# Only unambiguous short affirmations qualify as a "plain yes".
_PLAIN_YES_RE = re.compile(
    r"^\s*(?:yes|yep|yeah|yup|confirm|confirmed|go ahead|place it|place the order|"
    r"place order|proceed|yes please|yes,\s*please|ok|okay|sure|do it|sounds good)\s*[.!]?\s*$",
    re.IGNORECASE,
)


def is_plain_yes(text: str) -> bool:
    """Reject edits/qualifiers such as 'yes but make it two' or 'yes, add fries'."""
    if not text or "?" in text:
        return False
    return bool(_PLAIN_YES_RE.match(text.strip()))


def cart_fingerprint(cart: CartOut, address: str) -> str:
    canonical = {
        "restaurant_id": cart.restaurant_id,
        "address": address,
        "items": sorted(
            [
                {"dish_id": i.dish_id, "quantity": i.quantity, "unit_price": i.unit_price}
                for i in cart.items
            ],
            key=lambda x: x["dish_id"],
        ),
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass
class PreviewState:
    confirmation_id: str
    cart_hash: str
    total: int
    budget: int
    over_budget: bool
    requires_extra_confirmation: bool
    approved_once: bool = False


@dataclass
class GateDecision:
    allow_place_order: bool
    confirmation_id: str | None = None
    acknowledge_high_value: bool = False
    acknowledge_over_budget: bool = False
    needs_second_yes: bool = False
    reason: str = ""


def evaluate_place_order_gate(
    latest_message: str,
    current_cart: CartOut,
    user_address: str,
    last_preview: PreviewState | None,
) -> GateDecision:
    """Decide in Python whether Genie may even SEE or invoke place_order this turn."""
    if last_preview is None:
        return GateDecision(allow_place_order=False, reason="no_prior_preview")
    if not current_cart.items or not current_cart.restaurant_id:
        return GateDecision(allow_place_order=False, reason="empty_cart")
    if not is_plain_yes(latest_message):
        return GateDecision(allow_place_order=False, reason="not_plain_yes")

    live_hash = cart_fingerprint(current_cart, user_address)
    if live_hash != last_preview.cart_hash:
        return GateDecision(allow_place_order=False, reason="cart_changed_since_preview")

    needs_extra = last_preview.over_budget or last_preview.requires_extra_confirmation
    if needs_extra and not last_preview.approved_once:
        return GateDecision(
            allow_place_order=False,
            confirmation_id=last_preview.confirmation_id,
            needs_second_yes=True,
            reason="extra_confirmation_required",
        )

    # Gate (not the LLM) owns the confirmation_id and acknowledgement flags.
    return GateDecision(
        allow_place_order=True,
        confirmation_id=last_preview.confirmation_id,
        acknowledge_high_value=last_preview.requires_extra_confirmation,
        acknowledge_over_budget=last_preview.over_budget,
        reason="approved",
    )
