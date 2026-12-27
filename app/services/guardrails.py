"""Hard safety guardrails enforced in code for every read and write path."""

import re
from dataclasses import dataclass, field

from app.config import get_settings
from app.models import Dish, User

# Higher rank = strictly more restrictive diet. Chat constraints may raise, never lower.
DIET_RANK: dict[str, int] = {
    "nonveg": 0,
    "eggetarian": 1,
    "veg": 2,
    "jain": 3,
}

# Canonical synonym mapping required by spec (plus common plurals/variants).
ALLERGEN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "groundnut": ("peanut",),
    "groundnuts": ("peanut",),
    "peanut": ("peanut",),
    "peanuts": ("peanut",),
    "milk": ("dairy",),
    "lactose": ("dairy",),
    "dairy": ("dairy",),
    "cheese": ("dairy",),
    "butter": ("dairy",),
    "cream": ("dairy",),
    "ghee": ("dairy",),
    "wheat": ("gluten",),
    "gluten": ("gluten",),
    "soy": ("soy",),
    "soya": ("soy",),
    "soybean": ("soy",),
    "soybeans": ("soy",),
    "nut": ("peanut", "tree_nut"),
    "nuts": ("peanut", "tree_nut"),
    "tree_nut": ("tree_nut",),
    "tree nut": ("tree_nut",),
    "tree nuts": ("tree_nut",),
    "treenut": ("tree_nut",),
    "treenuts": ("tree_nut",),
    "almond": ("tree_nut",),
    "almonds": ("tree_nut",),
    "cashew": ("tree_nut",),
    "cashews": ("tree_nut",),
    "walnut": ("tree_nut",),
    "walnuts": ("tree_nut",),
    "pistachio": ("tree_nut",),
    "prawn": ("shellfish",),
    "prawns": ("shellfish",),
    "crab": ("shellfish",),
    "crabs": ("shellfish",),
    "shrimp": ("shellfish",),
    "lobster": ("shellfish",),
    "shellfish": ("shellfish",),
    "egg": ("egg",),
    "eggs": ("egg",),
    "fish": ("fish",),
}

_FISH_RE = re.compile(r"\bfish\b", re.IGNORECASE)


@dataclass
class ExtraConstraints:
    """Per-conversation or per-request tightening constraints."""
    diet: str | None = None
    excluded_allergens: list[str] = field(default_factory=list)
    max_budget: int | None = None
    max_eta_minutes: int | None = None


@dataclass
class EffectiveConstraints:
    diet: str
    excluded_allergens: set[str]
    budget: int
    max_eta_minutes: int | None = None


def normalize_allergens(items: list[str] | set[str] | None) -> set[str]:
    result: set[str] = set()
    if not items:
        return result
    for raw in items:
        if not isinstance(raw, str):
            continue
        key = raw.strip().lower().replace("-", " ")
        if not key:
            continue
        mapped = ALLERGEN_SYNONYMS.get(key)
        if mapped:
            result.update(mapped)
        else:
            result.add(key.replace(" ", "_"))
    return result


def stricter_diet(profile_diet: str, extra_diet: str | None) -> str:
    base = profile_diet if profile_diet in DIET_RANK else "veg"
    if not extra_diet or extra_diet not in DIET_RANK:
        return base
    return extra_diet if DIET_RANK[extra_diet] > DIET_RANK[base] else base


def build_effective_constraints(user: User, extra: ExtraConstraints | None = None) -> EffectiveConstraints:
    """Combine user profile with conversation constraints (diet/allergens only tighten)."""
    allergens = normalize_allergens(user.allergens)
    diet = user.diet
    budget = user.default_budget
    max_eta = None

    if extra is not None:
        diet = stricter_diet(diet, extra.diet)
        allergens |= normalize_allergens(extra.excluded_allergens)
        if extra.max_budget is not None and extra.max_budget > 0:
            budget = extra.max_budget
        if extra.max_eta_minutes is not None and extra.max_eta_minutes > 0:
            max_eta = extra.max_eta_minutes

    return EffectiveConstraints(
        diet=diet,
        excluded_allergens=allergens,
        budget=budget,
        max_eta_minutes=max_eta,
    )


def check_dish(
    user: User,
    dish: Dish,
    extra: ExtraConstraints | None = None,
) -> tuple[bool, list[str]]:
    """Single source of truth for dish safety. Returns (is_safe, block_reasons)."""
    reasons: list[str] = []
    eff = build_effective_constraints(user, extra)

    # Empty list means "no allergens declared" (allowed). Missing or malformed field MUST block.
    raw_allergens = dish.allergens
    if not isinstance(raw_allergens, list) or not all(isinstance(a, str) for a in raw_allergens):
        reasons.append("allergens_missing_or_malformed")
        return False, reasons

    dish_allergens = normalize_allergens(raw_allergens)

    # Diet check
    if eff.diet == "jain":
        if dish.veg_type != "veg" or not dish.jain_friendly:
            reasons.append("violates_jain_diet")
    elif eff.diet == "veg":
        if dish.veg_type != "veg":
            reasons.append("violates_veg_diet")
    elif eff.diet == "eggetarian":
        if dish.veg_type not in ("veg", "egg"):
            reasons.append("violates_eggetarian_diet")
    # nonveg allows all veg_types

    # Egg allergy blocks egg dishes even if the tag were absent
    if "egg" in eff.excluded_allergens and dish.veg_type == "egg":
        reasons.append("contains_allergen:egg")

    # Tag-based allergen check
    overlap = sorted(dish_allergens & eff.excluded_allergens)
    for alg in overlap:
        reasons.append(f"contains_allergen:{alg}")

    # Dataset has no 'fish' allergen tag; Fish Fry dishes have allergens=[]
    if "fish" in eff.excluded_allergens and _FISH_RE.search(dish.name or ""):
        reasons.append("contains_allergen:fish")

    return (len(reasons) == 0), reasons


def check_order_thresholds(total: int, budget: int) -> tuple[bool, bool, list[str]]:
    """Return (over_budget, requires_extra_confirmation, warning_messages)."""
    threshold = get_settings().high_value_threshold
    over_budget = total > budget
    high_value = total > threshold
    warnings: list[str] = []
    if over_budget:
        warnings.append(f"Order total ₹{total} exceeds your budget of ₹{budget}.")
    if high_value:
        warnings.append(
            f"Order total ₹{total} is above ₹{threshold:,} and requires extra confirmation."
        )
    return over_budget, high_value, warnings
