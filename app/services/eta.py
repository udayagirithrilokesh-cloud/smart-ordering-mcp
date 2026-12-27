"""Distance and ETA calculations (prep minutes + haversine travel time)."""

import math
from datetime import datetime, timezone

from app.config import get_settings

EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def compute_eta_minutes(
    max_prep_minutes: int,
    user_lat: float,
    user_lng: float,
    rest_lat: float,
    rest_lng: float,
    speed_kmph: float | None = None,
) -> tuple[float, int]:
    """Return (distance_km rounded to 2dp, eta_minutes rounded up)."""
    speed = speed_kmph or get_settings().travel_speed_kmph
    km = haversine_km(user_lat, user_lng, rest_lat, rest_lng)
    travel_min = (km / speed) * 60.0 if speed > 0 else 0.0
    return round(km, 2), math.ceil(max_prep_minutes + travel_min)


def is_within_open_hours(open_hours: str, now: datetime | None = None) -> bool:
    """Check HH:MM-HH:MM window (handles overnight ranges like 18:00-02:00)."""
    try:
        start_s, end_s = open_hours.split("-", 1)
        sh, sm = map(int, start_s.split(":", 1))
        eh, em = map(int, end_s.split(":", 1))
    except ValueError:
        return True
    cur = now or datetime.now(timezone.utc)
    # Dataset cities are all in India (IST = UTC+05:30).
    ist_minutes = ((cur.hour * 60 + cur.minute) + 330) % 1440
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m <= end_m:
        return start_m <= ist_minutes <= end_m
    return ist_minutes >= start_m or ist_minutes <= end_m
