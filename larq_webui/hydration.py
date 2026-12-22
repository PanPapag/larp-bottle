"""Turn raw distance readings (cap to water surface, mm) into volumes and drinks."""

# Volume in ml = polynomial in distance, highest power first; readings at or past
# `max_mm` mean the sensor found no water surface. Curves are the LARQ app's, as
# reported by github.com/albi005/bottle.
PROFILES = {
    680: {"curve": (-1.19e-6, 5.0264e-4, -0.06522747, -0.81937241, 715.15212206), "max_mm": 215},
    1000: {"curve": (-1.1e-6, 5.5211e-4, -0.08516349, -0.2839113, 1026.71212239), "max_mm": 250},
}
BLOCKED_MM = 8  # a full bottle reads about 15; closer means something is on the sensor
# An echo fades with the square of the distance, so signal x distance^2 is comparable at any
# level. On the bottle this was tuned on, real water gave 2.2 million or more and false
# echoes (probably droplets under the cap) 0.46 million or less. Skipping a reading loses
# little: the next good one still shows the full change.
MIN_ECHO = 1_000_000
DRINK_ML = 15   # smaller drops are sensor noise until they add up
REFILL_ML = 100


def trusted(reading: dict) -> bool:
    return reading["kcps"] * reading["distance_mm"] ** 2 >= MIN_ECHO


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
        if v is None or not trusted(r):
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
