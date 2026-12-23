"""Mac notifications: behind on drinking, level sensor blocked, battery low."""

import asyncio
import logging
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .diary import Diary
from .monitor import Monitor

log = logging.getLogger("larp")
APP = Path(__file__).parents[2] / "data/LARP bottle.app"  # built by ./larp
FRESH = 15 * 60  # with no sync for this long, we don't know enough to say anything
BLOCKED_FOR = 3600  # how long the sensor must stay blocked
REMIND_EVERY = 90 * 60
AFTER_DRINK = 45 * 60  # no reminder this soon after a drink
LOW, RECHARGED = 20, 25  # battery percent; the gap stops repeats when it hovers around LOW


def hours(info: dict) -> tuple[int, int]:
    """The waking hours, in seconds of the day: the bottle's reminder hours, or 7:00 to 22:00."""
    r = info.get("reminder")
    return (r["start"], r["stop"]) if r and r["state"] and r["stop"] > r["start"] else (7 * 3600, 22 * 3600)


def pace(info: dict, now: float) -> float:
    """The share of the daily goal due by now, spread evenly over the waking hours."""
    (start, stop), t = hours(info), datetime.fromtimestamp(now)
    return min(1, max(0, (t.hour * 3600 + t.minute * 60 - start) / (stop - start)))


class Notices:
    def __init__(self, monitor: Monitor, diary: Diary, show):
        self.monitor, self.diary, self.show = monitor, diary, show
        self.showing: set[asyncio.Task] = set()
        self.rechecked = None  # the blockage we last took a new reading for

    @property
    def on(self) -> bool:
        return self.diary.store.setting("notify", True)

    def due(self, now: float) -> list[str]:
        """What to say now. Remembers it in the database, so a restart doesn't repeat it."""
        m, store = self.monitor, self.diary.store
        if not self.on or not m.bottle_id or not m.synced_at or now - m.synced_at > FRESH:
            return []
        if not 0 < pace(m.info, now) < 1:
            return []
        out, key = [], f"notified:{m.bottle_id}"
        said = store.setting(key, {})
        before = dict(said)

        battery = m.info.get("battery")
        if battery is not None:
            if battery >= RECHARGED or m.info["state"] in ("charging", "charged"):
                said.pop("battery", None)
            elif battery <= LOW and not said.get("battery"):
                said["battery"] = True
                out.append(f"Bottle battery is at {battery}%. Time to charge it.")

        blocked = m.blocked()
        if blocked:
            if blocked["last"] - blocked["since"] >= BLOCKED_FOR:
                if said.get("blocked") != blocked["since"]:
                    said["blocked"] = blocked["since"]
                    out.append("Drinks from the bottle aren’t being counted. Dry the sensor under the lid, then measure again.")
            elif now - blocked["since"] >= BLOCKED_FOR and self.rechecked != blocked["since"]:
                self.rechecked = blocked["since"]  # it may have dried since: look before saying so
                log.info("Level sensor was blocked an hour ago: checking again")
                m.request_measure()
        else:
            s = self.diary.summary(m.bottle_id, m.size(), now)
            behind = round((pace(m.info, now) * s["goal"] - s["today"]) / 50) * 50
            drank = max((e["ts"] for e in self.diary.entries(m.bottle_id, m.size())
                         if e["kind"] == "drink" and e["counted"]), default=0)
            if (behind >= max(200, s["goal"] / 10) and now - drank >= AFTER_DRINK
                    and now - said.get("reminded", 0) >= REMIND_EVERY):
                said["reminded"] = int(now)
                out.append(f"You’re about {behind:,} ml behind for this time of day. Have a glass of water.")

        if said != before:
            store.set_setting(key, said)
        return out

    def say(self, text: str):
        log.info("Notification: %s", text)
        # Not waited for: the first one stays open until the user lets the app show notifications.
        task = asyncio.create_task(self.show(self.diary.store.setting("name") or "LARP bottle", text))
        self.showing.add(task)
        task.add_done_callback(self.showing.discard)

    async def run(self):
        while True:
            await asyncio.sleep(60)
            try:
                for text in self.due(time.time()):
                    self.say(text)
            except Exception as e:
                log.warning("Notifications: %s", str(e) or type(e).__name__)


async def show_on_mac(title: str, text: str):
    """Through our own app, which has the icon and sound, or plainly if ./larp couldn't build it."""
    if not shutil.which("osascript"):
        return log.warning("Notifications only work on macOS")
    with tempfile.NamedTemporaryFile() as errors:
        if APP.exists():
            # Only an app started by `open` may ask for permission. It waits up to 10 minutes for the answer.
            command = ["open", "-g", "-n", "-W", "--stderr", errors.name, str(APP), "--args", "show", title, text]
        else:
            script = ("on run argv", "display notification (item 1 of argv) with title (item 2 of argv)", "end run")
            command = ["osascript", *(x for line in script for x in ("-e", line)), text, title]
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, error = await process.communicate()
        problem = (error + errors.read()).decode(errors="replace").strip()
    if problem or process.returncode:
        log.warning("Couldn’t show a notification: %s", problem or process.returncode)
