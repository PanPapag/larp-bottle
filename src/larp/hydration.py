"""Turn raw distance readings (cap to water surface, mm) into volumes and drinks."""

from collections.abc import Iterable

# Volume in ml = polynomial in distance, highest power first; readings at or past
# `max_mm` mean the sensor found no water surface. Curves are the phone app's, as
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
ON_SENSOR_MM = 30  # weak echoes from nearer than this are something on the sensor
SAME_SPOT_MM = 8  # a strong echo this near to earlier weak ones comes from the same thing
CONFIRM_S = 8  # a second reading this much later can confirm a refill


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


def settle(readings: list[dict], size: int, refilled: Iterable[float] = ()) -> dict:
    """Drinks and refills from time-ordered readings, and the last reading to believe.

    The baseline moves only on a drink or refill, so small sips accumulate. A jump up counts
    only when a later reading agrees: with the lid moving, the sensor can see a strong, close
    reflection that looks just like a full bottle. Until then it is returned as `pending`.

    A droplet on the sensor starts as weak echoes and can grow into strong ones, so a jump up
    to where weak echoes were just seen is `obstructed`, not a refill. A weak echo that would
    be a refill is `unclear`, and ignored like any other.

    The user can say that they did fill the bottle. `refilled` holds, for each time they said
    so, the time of the first reading to accept. Their word lasts until the next reading we
    believe: until then a jump up is not put down to an obstruction, and two weak echoes that
    agree count as the refill. A weak echo never counts as a drink.

    `blocked` is the time of the first and last reading since something has been on the sensor.
    One such reading is common and clears by itself, so it takes two.
    """
    out, base, last, pending, obstructed, unclear, weak = [], None, None, None, None, None, []
    covered = []  # times of the readings since something got on the sensor
    vouches, vouched = sorted(refilled), False
    faint = None  # with the user's word: the weak echo that a second one has to agree with
    for r in readings:
        while vouches and r["ts"] >= vouches[0]:
            vouched = bool(vouches.pop(0))
        v = volume(r["distance_mm"], size)
        if not trusted(r):
            if base is not None and v is not None and v - base > REFILL_ML:
                if not vouched:
                    unclear = unclear or r
                elif faint is None or abs(r["distance_mm"] - faint["distance_mm"]) > SAME_SPOT_MM:
                    faint = r
                elif r["ts"] - faint["ts"] >= CONFIRM_S:
                    out.append({"ts": faint["ts"], "kind": "refill", "ml": round(v - base)})
                    base, last, vouched = v, r, False
                    pending, obstructed, unclear, faint, weak, covered = None, None, None, None, [], []
                    continue
            if r["distance_mm"] < ON_SENSOR_MM:
                weak.append(r["distance_mm"])
                covered.append(r["ts"])
            continue
        if v is None:
            last = r
            covered = covered + [r["ts"]] if r["distance_mm"] < BLOCKED_MM else []
            continue
        if base is None:
            base = v
        elif v - base > REFILL_ML:
            if not vouched and any(abs(r["distance_mm"] - d) <= SAME_SPOT_MM for d in weak):
                obstructed = r
                covered.append(r["ts"])
                continue
            if pending is None:
                pending = r
            if r["ts"] - pending["ts"] < CONFIRM_S:
                continue
            full = max(v, volume(pending["distance_mm"], size))
            out.append({"ts": pending["ts"], "kind": "refill", "ml": round(full - base)})
            base = full
        vouched = False
        pending, obstructed, unclear, faint, weak, covered = None, None, None, None, [], []
        if base - v > DRINK_ML:
            out.append({"ts": r["ts"], "kind": "drink", "ml": round(base - v)})
            base = v
        last = r
    return {"events": out, "last": last, "pending": pending or faint, "obstructed": obstructed,
            "unclear": None if vouched else unclear,
            "blocked": {"since": covered[0], "last": covered[-1]} if len(covered) > 1 else None}


def events(readings: list[dict], size: int, refilled: Iterable[float] = ()) -> list[dict]:
    return settle(readings, size, refilled)["events"]
