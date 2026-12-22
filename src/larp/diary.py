"""The drinking record: what the bottle saw, plus drinks added by hand, minus corrections."""

import csv
import io
from datetime import date, datetime, timedelta

from . import hydration
from .store import Store

DEFAULT_GOAL = 2000
# The maker's ratings: replace after this many litres or two months, whichever comes first.
FILTERS = {"essential": {"litres": 94, "days": 60}, "advanced": {"litres": 151, "days": 60}}


def day_of(ts: float) -> date:
    return datetime.fromtimestamp(ts).date()


def streaks(totals: dict[date, int], goal: int, today: date) -> dict:
    """Runs of days that met the goal. Today only extends the current run; it can't break it yet."""
    met = sorted(d for d, ml in totals.items() if ml >= goal)
    best = run = 0
    previous = None
    for d in met:
        run = run + 1 if previous and d - previous == timedelta(days=1) else 1
        best, previous = max(best, run), d
    alive = previous is not None and today - previous <= timedelta(days=1)
    return {"current": run if alive else 0, "best": best}


class Diary:
    def __init__(self, store: Store):
        self.store = store
        self._key, self._entries = None, []

    @property
    def goal(self) -> int:
        return self.store.setting("goal") or DEFAULT_GOAL

    def entries(self, bottle: str | None, size: int) -> list[dict]:
        key = (self.store.version, bottle, size)
        if key != self._key:
            out = [{"id": f"m{d['id']}", "ts": d["ts"], "kind": "drink", "ml": d["ml"],
                    "source": "manual", "counted": True} for d in self.store.drinks()]
            if bottle:
                ignored = self.store.ignored(bottle)
                out += [{"id": f"b{e['ts']}", **e, "source": "bottle", "counted": e["ts"] not in ignored}
                        for e in hydration.events(self.store.rows("tof", bottle), size, self.store.refilled(bottle))]
            self._key, self._entries = key, sorted(out, key=lambda e: e["ts"])
        return self._entries

    def totals(self, bottle, size) -> dict[date, int]:
        out: dict[date, int] = {}
        for e in self.entries(bottle, size):
            if e["kind"] == "drink" and e["counted"]:
                out[day_of(e["ts"])] = out.get(day_of(e["ts"]), 0) + e["ml"]
        return out

    def install_filter(self, bottle: str, kind: str | None, installed: int = 0):
        """Record a new filter for this bottle, or none."""
        self.store.set_setting(f"filter:{bottle}", kind and {"kind": kind, "installed": installed})

    def filter(self, bottle, size, now: float) -> dict | None:
        """The filter in use, and the share of its life left by volume or age, whichever is lower."""
        fitted = self.store.setting(f"filter:{bottle}")
        if not fitted:
            return None
        rating = FILTERS[fitted["kind"]]
        ml = sum(e["ml"] for e in self.entries(bottle, size) if e["kind"] == "drink" and e["counted"]
                 and e["source"] == "bottle" and e["ts"] >= fitted["installed"])
        used = max(ml / 1000 / rating["litres"], (now - fitted["installed"]) / 86400 / rating["days"])
        return {**fitted, **rating, "ml": ml, "left": min(1, max(0, 1 - used))}

    def summary(self, bottle, size, now: float) -> dict:
        totals, today = self.totals(bottle, size), day_of(now)
        return {"version": self.store.version, "goal": self.goal, "goal_set": self.store.setting("goal") is not None,
                "name": self.store.setting("name") or "LARP bottle",
                "filter": self.filter(bottle, size, now), "date": today.isoformat(),
                "today": totals.get(today, 0), "streak": streaks(totals, self.goal, today)}

    def day(self, bottle, size, day: date) -> dict:
        totals = self.totals(bottle, size)
        monday = day - timedelta(days=day.weekday())
        return {"date": day.isoformat(), "total": totals.get(day, 0),
                "entries": [e for e in self.entries(bottle, size) if day_of(e["ts"]) == day],
                "week": self._run(totals, monday, 7)}

    def trend(self, bottle, size, today: date, days: int) -> list[dict]:
        return self._run(self.totals(bottle, size), today - timedelta(days=days - 1), days)

    @staticmethod
    def _run(totals, start: date, days: int) -> list[dict]:
        return [{"date": d.isoformat(), "ml": totals.get(d, 0)}
                for d in (start + timedelta(days=n) for n in range(days))]

    def export(self, bottle, size) -> str:
        out = io.StringIO()
        rows = csv.writer(out)
        rows.writerow(["time", "kind", "ml", "source", "counted"])
        for e in self.entries(bottle, size):
            rows.writerow([datetime.fromtimestamp(e["ts"]).isoformat(" "), e["kind"], e["ml"],
                           e["source"], "yes" if e["counted"] else "no"])
        return out.getvalue()
