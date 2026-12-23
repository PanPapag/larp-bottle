"""Keeps in touch with the bottle: periodic syncs, or a held connection in live mode."""

import asyncio
import logging
import time
from collections import deque

from . import hydration, protocol as p
from .bottle import Bottle
from .store import Store

log = logging.getLogger("larp")
# The bottle advertises in bursts that can be 10-20 s apart, so searches need to be patient.
SEARCH = 30
UV_EXPIRES = 45  # seconds after the click when an undelivered UV request is dropped
TILT_EVERY = 5  # the bottle takes 2 s per tilt reading and answers nothing else meanwhile
MEASURE_TRIES = 5  # syncs to keep trying a requested measurement for
PAGE = 5  # log entries per request; replies must fit in one ~180 byte message


class Monitor:
    """Connects briefly, reads, and lets go, so the phone app can still use the bottle.

    Only ever connects to the bottle the user chose: there may be others in the room.
    """

    def __init__(self, store: Store, interval: int, size: int | None):
        self.store, self.interval, self.forced_size = store, interval, size
        self.wake = asyncio.Event()
        self.linked = False  # live mode has a working connection right now
        self.following = store.setting("live", False)  # live mode: stay connected and watch the cap
        self.found: dict[str, tuple[int, float]] = {}  # name: signal, last seen
        self._reset(store.chosen())

    def _reset(self, bottle: str | None):
        self.bottle_id = bottle
        self.status, self.error = "starting", None
        self.info: dict = {}
        self.synced_at: float | None = None
        self.live: dict | None = None
        self._settled = (None, None)
        self.checked_refill = 0  # the possible refill we last asked a second reading for
        self.measure = 0  # tries left for a requested measurement
        self.sensor_busy = False
        self.cap: dict | None = None
        self.motion: dict | None = None
        self.cap_log: deque = deque(maxlen=20)
        self.due = 0.0  # when live mode next reads everything
        self.uv: dict | None = None  # the UV cycle asked for from the page

    def choose(self, bottle: str | None):
        self.store.choose(bottle)
        self._reset(bottle)
        log.info("Bottle chosen: %s", bottle or "none")
        self.wake.set()

    def _set_linked(self, on: bool):
        if on != self.linked:
            log.info("Live connection %s", "up" if on else "down")
        self.linked = on

    def request_measure(self):
        self.measure = MEASURE_TRIES
        self.due = 0
        self.wake.set()

    def set_following(self, on: bool):
        self.following = on
        self.store.set_setting("live", on)
        log.info("Live mode %s", "on" if on else "off")
        self.wake.set()

    def request_uv(self, mode: str) -> bool:
        """Queue a UV cycle, or stop the one in progress. False if one is already active."""
        if self.uv and self.uv["phase"] in ("waiting", "running"):
            if mode != "stop":
                return False
            self.uv["stop"] = True
            return True
        self.uv = {"mode": mode, "phase": "waiting", "asked": time.time(), "started": None,
                   "message": None, "stop": False}
        self.wake.set()
        return True

    async def purify(self, target: str, job: dict):
        """Find the bottle, then deliver one UV request."""
        try:
            left = UV_EXPIRES - (time.time() - job["asked"])
            found = await Bottle.scan(target, max(1, left))
            if target not in found:
                job.update(phase="failed", message="Bottle not found, so nothing was started. Tap it to wake it, then try again.")
                return
            async with Bottle(found[target][0], target) as b:
                await self.run_uv(b, target, job)
        except Exception as e:
            log.warning("UV: could not connect: %s", str(e) or type(e).__name__)
            if job["phase"] == "waiting":
                job.update(phase="failed", message="Couldn’t connect, so nothing was started. Try again.")

    async def run_uv(self, b: Bottle, target: str, job: dict):
        """Send one UV request and follow it until the bottle says it is over.

        A start is sent at most once and never retried: by then the cap may be off.
        """
        def end(phase, message):
            job.update(phase=phase, message=message)

        try:
            if job["mode"] == "stop":
                await b.get("CapUvActivate", p.uv_activate("stop"))
                return end("ended", "Stop sent.")
            if job["stop"] or target != self.bottle_id:
                return end("ended", "Cancelled before it started.")
            if time.time() - job["asked"] > UV_EXPIRES + 15:  # connecting takes a while too
                return end("failed", "The bottle was busy for too long, so nothing was started. Try again.")
            await self.check_cap(b)
            if self.cap and not self.cap["closed"]:
                return end("failed", "The cap is open, so nothing was started. Close it and try again.")
            try:
                await b.get("CapUvActivate", p.uv_activate(job["mode"]))
            except p.ProtocolError:
                return end("failed", "The bottle refused. Check that the cap is closed and the battery isn’t low.")
            job.update(phase="running", started=time.time())
            seen, quiet = False, 0
            while quiet < 3:  # the light ring can briefly show something else
                if job["stop"]:
                    await b.get("CapUvActivate", p.uv_activate("stop"))
                    return end("ended", f"Stopped after {time.time() - job['started']:.0f} s.")
                state = p.parse_ui_state(await b.get("CapUiState"))
                if state in ("uv_interlock", "fault"):
                    return end("failed", "The bottle blocked the UV light. Close the cap and try again."
                               if state == "uv_interlock" else "The bottle reported a fault.")
                self.info["state"] = state
                active = state in ("uv_maintenance", "uv_normal", "uv_adventure")
                seen, quiet = seen or active, 0 if active else quiet + 1
                await self.check_cap(b)
                if self.cap and not self.cap["closed"]:
                    await b.get("CapUvActivate", p.uv_activate("stop"))
                    return end("failed", "The cap was opened, so the cycle was stopped.")
                await asyncio.sleep(1)
            if not seen:
                return end("failed", "The bottle accepted the request but never reported a UV cycle.")
            end("ended", f"Finished after about {time.time() - job['started'] - quiet:.0f} s.")
        except Exception as e:
            log.warning("UV: %s", str(e) or type(e).__name__)
            end("failed", "Lost the connection. The cycle may still be running on the bottle."
                if job["phase"] == "running" else "Couldn’t confirm with the bottle. Check its light before trying again.")
        finally:
            log.info("UV %s: %s", job["mode"], job["message"])

    async def check_cap(self, b: Bottle) -> bool:
        """Read the cap sensors. True if the cap just changed."""
        try:
            closed = p.parse_hall(await b.get("CapHallEffectSensorState"))
            touch = {k: p.parse_touch(await b.get(n)) for k, n in
                     (("bottle", "CapBottleSensorState"), ("sip", "CapSipSensorState"))}
        except p.ProtocolError:
            return False  # the cap refuses reads now and then
        now, old = time.time(), self.cap
        changed = old is not None and old["closed"] != closed
        self.cap = {"closed": closed, "seen": now, **touch,
                    "since": now if changed or not old else old["since"]}
        if changed:
            self.cap_log.append({"ts": now, "closed": closed})
            log.info("Cap %s (bottle sensor %s, sip sensor %s)", "closed" if closed else "opened",
                     touch["bottle"]["value"], touch["sip"]["value"])
        return changed

    async def check_motion(self, b: Bottle):
        try:
            tilt = p.parse_tilt(await b.get("CapAccelerometerState"))
        except p.ProtocolError:
            return
        old, now = self.motion, time.time()
        shift = max(abs(tilt[k] - old[k]) for k in "xyz") if old else 0
        self.motion = {**tilt, "seen": now, "moving": shift > 0.08}

    async def check_state(self, b: Bottle):
        try:
            state = p.parse_ui_state(await b.get("CapUiState"))
        except p.ProtocolError:
            return
        if state != self.info.get("state"):
            log.info("Bottle is now: %s", state.replace("_", " "))
        self.info["state"] = state

    async def follow(self, target: str):
        """Live mode: hold the connection until it drops or live mode is turned off."""
        self.status = "searching"
        found = await Bottle.scan(target, SEARCH)
        if target not in found:
            self.status, self.error = "not_found", None
            return
        self.status = "syncing"
        async with Bottle(found[target][0], target) as b:
            self.due, pulls, tilt_at = 0, [], 0
            last = self.cap_log[-1] if self.cap_log else None
            while self.following and target == self.bottle_id:
                if self.uv and self.uv["phase"] == "waiting":
                    await self.run_uv(b, target, self.uv)
                    self.due = 0
                if time.time() >= self.due:
                    self.due = float("inf")  # a click during the read sets it back to 0
                    await self.read_all(b, target)
                    self.due = min(self.due, time.time() + (10 if self.measure else self.interval))
                await self.check_cap(b)
                await self.check_state(b)
                if time.time() >= tilt_at:
                    await self.check_motion(b)
                    moving = self.motion and self.motion["moving"]
                    tilt_at = time.time() + (0 if moving else TILT_EVERY)
                self._set_linked(True)
                if self.cap_log and self.cap_log[-1] is not last:
                    last = self.cap_log[-1]
                    # The bottle logs a level shortly after the cap moves; collect it.
                    pulls = [time.time() + 3, time.time() + 12]
                if pulls and time.time() >= pulls[0]:
                    pulls.pop(0)
                    await self.pull(b, "tof", "CapTofLog", p.parse_tof_log)
                    self.synced_at = time.time()
                await asyncio.sleep(0.1)
        self._set_linked(False)

    async def run(self):
        while True:
            self.wake.clear()
            target = self.bottle_id
            if target and self.uv and self.uv["phase"] == "waiting":
                job = self.uv
                try:
                    await asyncio.wait_for(self.purify(target, job), 330)
                except TimeoutError:
                    job.update(phase="failed", message="Gave up waiting for the cycle to end.")
            try:
                if target and self.following:
                    await self.follow(target)
                else:
                    await asyncio.wait_for(self.sync(target), 90)
            except Exception as e:
                if target != self.bottle_id:
                    continue
                self._set_linked(False)
                self.measure = max(0, self.measure - 1)
                self.status = "error"
                self.error = str(e) or type(e).__name__
                log.warning("Connection problem: %s", self.error)
            try:
                # Retry sooner when the bottle was asleep or out of range.
                await asyncio.wait_for(
                    self.wake.wait(), self.pause())
            except TimeoutError:
                pass

    def pause(self) -> int:
        if self.status == "choose":
            return 1
        if self.status == "ok":
            return 10 if self.measure else self.interval
        return 3 if self.following else min(30, self.interval)

    async def sync(self, target: str | None):
        self.status = "searching"
        found = await Bottle.scan(target, SEARCH if target else 6)
        if target != self.bottle_id:
            return  # the user switched bottles meanwhile
        if target is None:
            # Bottles advertise in bursts, so keep listing one for a while after it goes quiet.
            now = time.time()
            self.found = {n: v for n, v in self.found.items() if now - v[1] < 120}
            self.found |= {name: (rssi, now) for name, (_, rssi) in found.items()}
            self.status, self.error = "choose", None
            return
        if target not in found:
            self.status, self.error = "not_found", None
            return
        self.status = "syncing"
        async with Bottle(found[target][0], target) as b:
            await self.read_all(b, target)

    async def read_all(self, b: Bottle, target: str):
        info = {"battery": await b.battery(),
                "state": p.parse_ui_state(await b.get("CapUiState"))}
        clock_ms = p.first(p.inner(await b.get("CapTimeSettings")), 1)
        info["clock_offset"] = round(clock_ms / 1000 - time.time())
        info["reported_size"] = p.first(p.inner(await b.get("CapTofSettings")), 5)
        info["reminder"] = p.parse_window(await b.get("CapHydroReminderSettings"))
        info["quiet"] = p.parse_window(await b.get("CapDoNotDisturbSettings"))
        await self.check_cap(b)
        live = None
        tries = self.measure
        if tries and self.cap and not self.cap["closed"]:
            log.info("Not measuring: the lid is open")
        elif tries:
            try:
                live = {"ts": int(time.time()), **p.parse_tof(await b.get("CapTofState", timeout=12))}
                if not hydration.trusted(live):
                    log.info("Unclear level reading ignored: %s mm, signal %s", live["distance_mm"], live["kcps"])
                    live = None
                await self.check_cap(b)
                if live and not self.cap["closed"]:
                    log.info("Level reading ignored: the lid was opened during it")
                    live = None
            except p.ProtocolError:
                log.info("Level sensor busy (bottle is %s)", info["state"])  # it refuses during a UV cycle
        await self.pull(b, "tof", "CapTofLog", p.parse_tof_log)
        await self.pull(b, "uv", "CapActivationLog", p.parse_activation_log)
        if target != self.bottle_id:
            return
        self.info = info
        if tries:
            self.sensor_busy = live is None
            self.measure = tries - 1 if live is None else 0
        self.live = live or self.live
        self.synced_at, self.status, self.error = time.time(), "ok", None
        pending = self.settled()["pending"]
        if pending and pending["ts"] != self.checked_refill:
            self.checked_refill = pending["ts"]
            self.measure = max(self.measure, 3)
            log.info("Possible refill: checking with a second reading")
        self.store.add_battery(target, info["battery"])
        log.debug("Synced: battery %s%%, %s", info["battery"], info["state"])

    async def pull(self, b: Bottle, table: str, name: str, parse):
        after = self.store.latest(table, b.name)
        while True:
            rows = parse(await b.get(name, p.log_query(after, PAGE)))
            self.store.add(table, b.name, rows)
            newest = max((r["ts"] for r in rows), default=after)
            if len(rows) < PAGE or newest <= after:
                return
            after = newest

    def size(self) -> int:
        reported = self.info.get("reported_size")
        return self.forced_size or (reported if reported in hydration.PROFILES else 680)

    def settled(self) -> dict:
        key = (self.store.version, self.bottle_id, self.size(), self.live and self.live["ts"])
        if key != self._settled[0]:
            rows = self.store.rows("tof", self.bottle_id) if self.bottle_id else []
            # A direct measurement also reaches the bottle's log, a few seconds apart; use it once.
            if self.live and (not rows or self.live["ts"] > rows[-1]["ts"] + 6):
                rows.append(self.live)
            self._settled = (key, hydration.settle(rows, self.size(), self.store.refilled(self.bottle_id)))
        return self._settled[1]

    def blocked(self) -> dict | None:
        """Since when something has been on the level sensor, so drinks aren't being counted."""
        return self.settled()["blocked"]

    def confirm_refill(self) -> bool:
        """The user says the jump we doubted, as an obstruction or a weak echo, was a refill."""
        s = self.settled()
        doubted = [x["ts"] for x in (s["unclear"], s["obstructed"]) if x]
        if doubted:
            self.store.add_refilled(self.bottle_id, min(doubted))
            log.info("Refill confirmed by hand")
        return bool(doubted)

    def level(self) -> dict | None:
        """The newest water level, from the bottle's log or a direct measurement."""
        last = self.settled()["last"]
        if not last:
            return None
        ml = hydration.volume(last["distance_mm"], self.size())
        return {"ts": last["ts"], "ml": None if ml is None else round(ml),
                "checking": self.settled()["pending"] is not None,
                "obstructed": self.settled()["obstructed"] is not None,
                "unclear": self.settled()["unclear"] is not None,
                "blocked": last["distance_mm"] < hydration.BLOCKED_MM,
                "distance_mm": last["distance_mm"], "kcps": last["kcps"]}

    def snapshot(self) -> dict:
        now = time.time()
        return {
            "now": now, "status": self.status, "error": self.error, "synced_at": self.synced_at,
            "found": [{"name": n, "signal": r} for n, (r, _) in
                      sorted(self.found.items(), key=lambda x: -x[1][0])],
            "bottle": self.bottle_id, "size": self.size(), "info": self.info, "level": self.level(), "sensor_blocked": self.blocked(),
            "measuring": bool(self.measure), "sensor_busy": self.sensor_busy, "purifier": self.uv,
            "following": self.following, "linked": self.linked,
            "cap": self.cap, "motion": self.motion, "cap_log": list(self.cap_log),
            "uv": self.store.rows("uv", self.bottle_id, int(now - 7 * 86400)) if self.bottle_id else [],
        }
