"""Syncs with the bottle in the background and serves the dashboard on localhost."""

import argparse
import asyncio
import logging
import time
from datetime import date, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiohttp import web

from . import hydration, protocol as p
from .diary import FILTERS, Diary
from .monitor import Monitor
from .notices import Notices, pace, show_on_mac
from .store import DatabaseLog, Store

log = logging.getLogger("larp")
ROOT = Path(__file__).parent


@web.middleware
async def local_only(request: web.Request, handler):
    """Refuse other sites reaching us through DNS rebinding or cross-site posts."""
    allowed = {f"{h}:{request.app['port']}" for h in ("127.0.0.1", "localhost")}
    origin = request.headers.get("Origin")
    if request.host not in allowed or (origin and origin.removeprefix("http://") not in allowed):
        raise web.HTTPForbidden()
    response = await handler(request)
    response.headers["Cache-Control"] = "no-cache"  # so an updated page shows up on reload
    return response


def whole(value, low: int, high: int) -> int:
    if type(value) not in (int, float) or not low <= value <= high:
        raise web.HTTPBadRequest(text=f"expected a number from {low} to {high}")
    return round(value)


async def body(request: web.Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise web.HTTPBadRequest()
    return data


def make_app(monitor: Monitor, port: int, show=None) -> web.Application:
    """`show` displays a notification, given a title and a text. Without it there are none."""
    app = web.Application(middlewares=[local_only])
    app["port"] = port
    store, diary = monitor.store, Diary(monitor.store)
    notices = Notices(monitor, diary, show) if show else None
    routes = web.RouteTableDef()
    ok = lambda status=200: web.json_response({"ok": True}, status=status)
    which = lambda: (monitor.bottle_id, monitor.size())

    @routes.get("/")
    async def index(_):
        return web.FileResponse(ROOT / "static" / "index.html")

    @routes.get("/api/state")
    async def state(_):
        now = time.time()
        return web.json_response(monitor.snapshot() | {
            "diary": diary.summary(*which(), now), "due": pace(monitor.info, now), "notify": store.setting("notify", True)})

    @routes.get("/api/day")
    async def day(request):
        try:
            wanted = date.fromisoformat(request.query["date"])
            wanted - timedelta(days=7), wanted + timedelta(days=7)
        except (KeyError, ValueError, OverflowError):
            raise web.HTTPBadRequest()
        return web.json_response(diary.day(*which(), wanted))

    @routes.get("/api/trend")
    async def trend(_):
        return web.json_response(diary.trend(*which(), date.today(), 30))

    @routes.get("/api/logs")
    async def logs(request):
        before = request.query.get("before", "")
        return web.json_response(store.logs(int(before) if before.isdecimal() and len(before) < 18 else None,
                                            request.query.get("routine") == "1"))

    @routes.get("/api/export.csv")
    async def export(_):
        return web.Response(text=diary.export(*which()), content_type="text/csv", headers={
            "Content-Disposition": 'attachment; filename="larp-drinks.csv"'})

    @routes.post("/api/drinks")
    async def add_drink(request):
        data, now = await body(request), time.time()
        ml = whole(data.get("ml"), 10, 3000)
        ts = whole(data.get("ts", now), 0, int(now) + 60)
        store.add_drink(ts, ml)
        log.info("Drink added by hand: %s ml", ml)
        return ok(201)

    @routes.delete(r"/api/drinks/{id:\d{1,15}}")
    async def remove_drink(request):
        if not store.remove_drink(int(request.match_info["id"])):
            raise web.HTTPNotFound()
        log.info("Hand-added drink removed")
        return ok()

    @routes.post("/api/count")
    async def count(request):
        """Leave a bottle reading out of the total (poured out, say), or put it back."""
        data = await body(request)
        ts = whole(data.get("ts"), 0, 2**40)
        if not monitor.bottle_id:
            raise web.HTTPBadRequest()
        store.set_ignored(monitor.bottle_id, ts, data.get("counted") is False)
        log.info("Drink %s", "left out of the total" if data.get("counted") is False else "counted again")
        return ok()

    @routes.post("/api/settings")
    async def settings(request):
        data = await body(request)
        if "goal" in data:
            store.set_setting("goal", whole(data["goal"], 250, 6000))
        if "name" in data:
            if not isinstance(data["name"], str):
                raise web.HTTPBadRequest()
            store.set_setting("name", data["name"].strip()[:40])
        if "notify" in data:
            if not isinstance(data["notify"], bool):
                raise web.HTTPBadRequest()
            store.set_setting("notify", data["notify"])
            log.info("Notifications %s", "on" if data["notify"] else "off")
            if data["notify"] and notices:
                await notices.say("Notifications are on.")  # shows whether macOS lets them through
        return ok()

    @routes.post("/api/filter")
    async def fit_filter(request):
        """Record a new filter, or that there is none. Nothing is sent to the bottle."""
        data = await body(request)
        kind = data.get("kind")
        if not monitor.bottle_id or "kind" not in data or (kind is not None and kind not in list(FILTERS)):
            raise web.HTTPBadRequest()
        now = int(time.time())
        diary.install_filter(monitor.bottle_id, kind, whole(data.get("installed", now), 0, now + 60) if kind else 0)
        log.info("Filter: %s", f"{kind} installed" if kind else "removed")
        return ok()

    @routes.post("/api/measure")
    async def measure(_):
        monitor.request_measure()
        return ok(202)

    @routes.post("/api/refilled")
    async def refilled(_):
        if not monitor.confirm_refill():
            raise web.HTTPConflict()
        return ok()

    @routes.post("/api/live")
    async def live(request):
        monitor.set_following((await body(request)).get("on") is True)
        return ok()

    @routes.post("/api/uv")
    async def uv_cycle(request):
        mode = (await body(request)).get("mode")
        if mode not in list(p.UV_MODES.values()) or not monitor.bottle_id:
            raise web.HTTPBadRequest()
        if not monitor.request_uv(mode):
            raise web.HTTPConflict()
        return ok(202)

    @routes.post("/api/choose")
    async def choose(request):
        data = await body(request)
        bottle = data.get("bottle")
        if "bottle" not in data or (bottle is not None and bottle not in list(monitor.found)):
            raise web.HTTPBadRequest()
        monitor.choose(bottle)
        return ok()

    async def background(_):
        tasks = [asyncio.create_task(x.run()) for x in (monitor, notices) if x]
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        log.info("Server stopped")

    app.add_routes(routes)
    app.router.add_static("/static", ROOT / "static")
    app.cleanup_ctx.append(background)
    return app


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8737)
    ap.add_argument("--interval", type=int, default=120, help="seconds between syncs")
    ap.add_argument("--size", type=int, choices=sorted(hydration.PROFILES), help="override the bottle size in ml")
    ap.add_argument("--data", type=Path, default=ROOT.parents[1] / "data", help="folder for the database and log file")
    args = ap.parse_args()
    store = Store(args.data / "larp.db")
    line = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    outputs = [logging.StreamHandler(), RotatingFileHandler(args.data / "server.log", maxBytes=2_000_000, backupCount=3)]
    for handler in outputs:
        handler.setFormatter(line)
        logging.getLogger().addHandler(handler)
    log.setLevel(logging.DEBUG)
    log.addHandler(DatabaseLog(store))
    monitor = Monitor(store, max(15, args.interval), args.size)
    log.info("Server started: http://localhost:%s", args.port)
    web.run_app(make_app(monitor, args.port, show_on_mac), host="127.0.0.1", port=args.port, print=None)


if __name__ == "__main__":
    main()
