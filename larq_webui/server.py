"""Syncs with the bottle in the background and serves the dashboard on localhost."""

import argparse
import asyncio
import logging
import time
from pathlib import Path

from aiohttp import web

from . import hydration, protocol as p
from .bottle import Bottle
from .store import Store

log = logging.getLogger("larq")
ROOT = Path(__file__).parent
PAGE = 5  # log entries per request; replies must fit in one ~180 byte message


class Monitor:
    """Connects briefly, reads, and lets go, so the phone app can still use the bottle."""

    def __init__(self, store: Store, interval: int, size: int | None):
        self.store, self.interval, self.forced_size = store, interval, size
        self.bottle_id = store.last_bottle()
        self.status, self.error = "starting", None
        self.info: dict = {}
        self.synced_at: float | None = None
        self.live: dict | None = None
        self.measure = False
        self.wake = asyncio.Event()

    def request_measure(self):
        self.measure = True
        self.wake.set()

    async def run(self):
        while True:
            self.wake.clear()
            measure, self.measure = self.measure, False
            try:
                await asyncio.wait_for(self.sync(measure), 90)
            except Exception as e:
                self.status = "error"
                self.error = str(e) or type(e).__name__
                log.warning("sync failed: %s", self.error)
            try:
                # Retry sooner when the bottle was asleep or out of range.
                await asyncio.wait_for(
                    self.wake.wait(), self.interval if self.status == "ok" else min(30, self.interval))
            except TimeoutError:
                pass

    async def sync(self, measure: bool):
        self.status = "searching"
        device = await Bottle.find()
        if not device:
            self.status, self.error = "not_found", None
            return
        self.status = "syncing"
        async with Bottle(device) as b:
            info = {"battery": await b.battery(),
                    "state": p.parse_ui_state(await b.get("CapUiState"))}
            clock_ms = p.first(p.inner(await b.get("CapTimeSettings")), 1)
            info["clock_offset"] = round(clock_ms / 1000 - time.time())
            info["reported_size"] = p.first(p.inner(await b.get("CapTofSettings")), 5)
            info["reminder"] = p.parse_window(await b.get("CapHydroReminderSettings"))
            info["quiet"] = p.parse_window(await b.get("CapDoNotDisturbSettings"))
            live = None
            if measure:
                live = {"ts": int(time.time()), **p.parse_tof(await b.get("CapTofState", timeout=12))}
            await self.pull(b, "tof", "CapTofLog", p.parse_tof_log)
            await self.pull(b, "uv", "CapActivationLog", p.parse_activation_log)
        self.bottle_id, self.info = b.name, info
        self.live = live or self.live
        self.synced_at, self.status, self.error = time.time(), "ok", None
        log.info("synced: battery %s%%, %s", info["battery"], info["state"])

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

    def snapshot(self) -> dict:
        now, size = time.time(), self.size()
        tof = self.store.rows("tof", self.bottle_id) if self.bottle_id else []
        uv = self.store.rows("uv", self.bottle_id, int(now - 7 * 86400)) if self.bottle_id else []
        evts = hydration.events(tof, size)
        last = max([r for r in (tof[-1] if tof else None, self.live) if r],
                   key=lambda r: r["ts"], default=None)
        level = None
        if last:
            ml = hydration.volume(last["distance_mm"], size)
            level = {"ts": last["ts"], "ml": None if ml is None else round(ml),
                     "distance_mm": last["distance_mm"], "kcps": last["kcps"]}
        history = [{"ts": r["ts"], "ml": round(v)} for r in tof
                   if r["ts"] >= now - 2 * 86400
                   and (v := hydration.volume(r["distance_mm"], size)) is not None]
        return {
            "now": now, "status": self.status, "error": self.error, "synced_at": self.synced_at,
            "measuring": self.measure, "bottle": self.bottle_id, "size": size, "info": self.info,
            "level": level, "history": history, "daily": hydration.daily(evts, now),
            "events": evts[-60:], "uv": uv,
        }


@web.middleware
async def local_only(request: web.Request, handler):
    """Refuse other sites reaching us through DNS rebinding or cross-site posts."""
    allowed = {f"{h}:{request.app['port']}" for h in ("127.0.0.1", "localhost")}
    origin = request.headers.get("Origin")
    if request.host not in allowed or (origin and origin.removeprefix("http://") not in allowed):
        raise web.HTTPForbidden()
    return await handler(request)


def make_app(monitor: Monitor, port: int) -> web.Application:
    app = web.Application(middlewares=[local_only])
    app["port"] = port

    async def index(_):
        return web.FileResponse(ROOT / "static" / "index.html")

    async def state(_):
        return web.json_response(monitor.snapshot())

    async def measure(_):
        monitor.request_measure()
        return web.json_response({"ok": True}, status=202)

    async def background(_):
        task = asyncio.create_task(monitor.run())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    app.router.add_get("/", index)
    app.router.add_get("/api/state", state)
    app.router.add_post("/api/measure", measure)
    app.router.add_static("/static", ROOT / "static")
    app.cleanup_ctx.append(background)
    return app


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8737)
    ap.add_argument("--interval", type=int, default=120, help="seconds between syncs")
    ap.add_argument("--size", type=int, choices=sorted(hydration.PROFILES), help="override the bottle size in ml")
    ap.add_argument("--db", type=Path, default=ROOT.parent / "data" / "larq.db")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    monitor = Monitor(Store(args.db), max(15, args.interval), args.size)
    print(f"LARQ dashboard: http://localhost:{args.port}")
    web.run_app(make_app(monitor, args.port), host="127.0.0.1", port=args.port, print=None)


if __name__ == "__main__":
    main()
