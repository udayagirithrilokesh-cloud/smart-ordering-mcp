"""Deterministic extractor for per-conversation diet, allergen, budget, and ETA constraints."""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ConversationConstraint, utcnow
from app.services.guardrails import ALLERGEN_SYNONYMS, ExtraConstraints, normalize_allergens, stricter_diet

# Multi-word synonyms must be matched before single-word ones.
_SORTED_ALLERGEN_KEYS = sorted(ALLERGEN_SYNONYMS.keys(), key=len, reverse=True)
_ALG_PATTERN = "|".join(re.escape(k) for k in _SORTED_ALLERGEN_KEYS)

_ALLERGEN_REGEXES = [
    re.compile(rf"\b(?:allergic to|allergy to|intolerant to|no|without|avoid|skip|exclude|cannot eat|can'?t eat|don'?t eat|do not eat)\s+(?:any\s+)?(?P<alg>{_ALG_PATTERN})\b", re.IGNORECASE),
    re.compile(rf"\b(?P<alg>{_ALG_PATTERN})[\s-]+free\b", re.IGNORECASE),
]

_JAIN_RE = re.compile(r"\bjain\b", re.IGNORECASE)
_VEG_RE = re.compile(r"\b(?:vegetarian|pure\s+veg|veg\s+only|i\s+am\s+veg|i'?m\s+veg)\b", re.IGNORECASE)
_EGG_DIET_RE = re.compile(r"\beggetarian\b", re.IGNORECASE)

# Match rupee budgets while excluding durations like "under 30 minutes".
_BUDGET_RE = re.compile(
    r"\b(?:under|below|within|max(?:imum)?|budget(?:\s+of|\s+is)?|less\s+than|up\s*to|upto)\s*"
    r"(?:₹|rs\.?|inr)?\s*(\d{2,6})\b(?!\s*(?:min|mins|minute|minutes|hr|hrs|hour|hours|km)\b)",
    re.IGNORECASE,
)
_RUPEE_RE = re.compile(r"(?:₹|rs\.?\s*|inr\s+)(\d{2,6})\b", re.IGNORECASE)

_ETA_RE = re.compile(
    r"\b(?:in|within|under|less\s+than|arrives?\s+in|deliver(?:ed|y)?\s+in|max)\s*"
    r"(\d{1,3})\s*(?:min|mins|minute|minutes)\b",
    re.IGNORECASE,
)


def extract_constraints(text: str) -> ExtraConstraints:
    """Parse explicit tightening constraints from a single user message."""
    if not text:
        return ExtraConstraints()

    diet: str | None = None
    if _JAIN_RE.search(text):
        diet = "jain"
    elif _VEG_RE.search(text):
        diet = "veg"
    elif _EGG_DIET_RE.search(text):
        diet = "eggetarian"

    found_allergens: set[str] = set()
    for rx in _ALLERGEN_REGEXES:
        for m in rx.finditer(text):
            found_allergens |= normalize_allergens([m.group("alg")])

    max_budget: int | None = None
    bm = _BUDGET_RE.search(text)
    if bm:
        val = int(bm.group(1))
        if val >= 20:
            max_budget = val
    elif "under" in text.lower() or "budget" in text.lower():
        rm = _RUPEE_RE.search(text)
        if rm:
            val = int(rm.group(1))
            if val >= 20:
                max_budget = val

    max_eta: int | None = None
    em = _ETA_RE.search(text)
    if em:
        val = int(em.group(1))
        if 5 <= val <= 180:
            max_eta = val

    return ExtraConstraints(
        diet=diet,
        excluded_allergens=sorted(found_allergens),
        max_budget=max_budget,
        max_eta_minutes=max_eta,
    )


def merge_and_save_constraints(
    db: Session,
    user_id: str,
    conversation_id: str,
    message_text: str,
) -> ExtraConstraints:
    """Merge extracted constraints into the conversation row (only tightening, never loosening)."""
    parsed = extract_constraints(message_text)
    row = db.execute(
        select(ConversationConstraint).where(
            ConversationConstraint.user_id == user_id,
            ConversationConstraint.conversation_id == conversation_id,
        )
    ).scalar_one_or_none()

    if row is None:
        row = ConversationConstraint(
            user_id=user_id,
            conversation_id=conversation_id,
            diet=parsed.diet,
            excluded_allergens=list(parsed.excluded_allergens),
            max_budget=parsed.max_budget,
            max_eta_minutes=parsed.max_eta_minutes,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
    else:
        changed = False
        if parsed.diet:
            new_diet = stricter_diet(row.diet or "nonveg", parsed.diet)
            if new_diet != row.diet:
                row.diet = new_diet
                changed = True
        if parsed.excluded_allergens:
            merged_alg = sorted(set(row.excluded_allergens or []) | set(parsed.excluded_allergens))
            if merged_alg != sorted(row.excluded_allergens or []):
                row.excluded_allergens = merged_alg
                changed = True
        if parsed.max_budget is not None:
            new_budget = min(row.max_budget, parsed.max_budget) if row.max_budget else parsed.max_budget
            if new_budget != row.max_budget:
                row.max_budget = new_budget
                changed = True
        if parsed.max_eta_minutes is not None:
            new_eta = min(row.max_eta_minutes, parsed.max_eta_minutes) if row.max_eta_minutes else parsed.max_eta_minutes
            if new_eta != row.max_eta_minutes:
                row.max_eta_minutes = new_eta
                changed = True
        if changed:
            row.updated_at = utcnow()
            db.commit()
            db.refresh(row)

    return ExtraConstraints(
        diet=row.diet,
        excluded_allergens=list(row.excluded_allergens or []),
        max_budget=row.max_budget,
        max_eta_minutes=row.max_eta_minutes,
    )
