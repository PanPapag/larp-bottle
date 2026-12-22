"""Turn raw distance readings (cap to water surface, mm) into volumes and drinks."""

from datetime import datetime, timedelta

# Volume in ml = polynomial in distance, highest power first; readings at or past
# `max_mm` mean the sensor found no water surface. Curves are the LARQ app's, as
# reported by github.com/albi005/bottle.
PROFILES = {
    680: {"curve": (-1.19e-6, 5.0264e-4, -0.06522747, -0.81937241, 715.15212206), "max_mm": 215},
    1000: {"curve": (-1.1e-6, 5.5211e-4, -0.08516349, -0.2839113, 1026.71212239), "max_mm": 250},
}
BLOCKED_MM = 8  # a full bottle reads about 15; closer means something is on the sensor
DRINK_ML = 15   # smaller drops are sensor noise until they add up
REFILL_ML = 100


def volume(distance_mm: int, size: int) -> float | None:
    """Millilitres left, or None when the sensor could not see the water."""
    profile = PROFILES[size]
    if not BLOCKED_MM <= distance_mm < profile["max_mm"]:
        return None
    v = 0.0
    for c in profile["curve"]:
        v = v * distance_mm + c
    return min(max(v, 0.0), float(size))


def events(readings: list[dict], size: int) -> list[dict]:
    """Drinks and refills from time-ordered readings.

    The baseline moves only on a drink or refill, so small sips accumulate.
    """
    out, base = [], None
    for r in readings:
        v = volume(r["distance_mm"], size)
        if v is None:
            continue
        if base is None:
            base = v
        elif v - base > REFILL_ML:
            out.append({"ts": r["ts"], "kind": "refill", "ml": round(v - base)})
            base = v
        elif base - v > DRINK_ML:
            out.append({"ts": r["ts"], "kind": "drink", "ml": round(base - v)})
            base = v
    return out


def daily(evts: list[dict], now: float, days: int = 7) -> list[dict]:
    """Total drunk per local calendar day, oldest first, ending today."""
    today = datetime.fromtimestamp(now).date()
    totals = {today - timedelta(days=n): 0 for n in reversed(range(days))}
    for e in evts:
        day = datetime.fromtimestamp(e["ts"]).date()
        if e["kind"] == "drink" and day in totals:
            totals[day] += e["ml"]
    return [{"day": d.isoformat(), "ml": ml} for d, ml in totals.items()]
