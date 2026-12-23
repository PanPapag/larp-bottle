"""MCP server: lets an agent on this computer read the dashboard, log drinks and run UV cleaning.

Speaks MCP over stdin/stdout, so nothing here may print. It goes through the dashboard's API and
never touches Bluetooth itself: the bottle answers one program at a time. UV light can harm eyes and skin,
so a start needs the user's word that the cap is closed, on top of the dashboard's own cap check.
"""

import argparse
import asyncio
import re
import time
from datetime import date, datetime
from typing import Annotated, Any, Literal

import aiohttp
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
STOP = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
START = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)
UV_MODES = {"standard": "normal", "adventure": "adventure", "maintenance": "quick"}


def local(ts: float | None) -> str | None:
    return ts and datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def water(state: dict) -> dict | None:
    level = state["level"]
    if not level:
        return None
    return {"ml": level["ml"], "bottle_size_ml": state["size"], "measured_at": local(level["ts"]),
            "minutes_ago": max(0, round((state["now"] - level["ts"]) / 60))}


def cycle(state: dict) -> dict | None:
    """The UV cycle under way, whether it was started from here or on the bottle."""
    job = state["purifier"]
    if job and job["mode"] != "stop" and job["phase"] in ("waiting", "running"):
        return {"mode": UV_MODES[job["mode"]], "phase": "starting" if job["phase"] == "waiting" else "running",
                "seconds": round(state["now"] - job["started"]) if job["started"] else None}
    lit = {"uv_normal": "normal", "uv_adventure": "adventure", "uv_maintenance": "quick"}.get(state["info"].get("state"))
    return {"mode": lit, "phase": "running", "seconds": None} if lit and state["linked"] else None


def warnings(state: dict) -> list[str]:
    out, level = [], state["level"] or {}
    if state["status"] == "not_found":
        out.append("The bottle is out of reach, so this is from the last sync.")
    if state["status"] == "error":
        out.append("Bluetooth problem, so this is from the last sync.")
    if level.get("obstructed") or state["sensor_blocked"]:
        out.append("Something is blocking the level sensor: the level is an old one and new drinks are not being "
                   "counted. Dry under the lid, then measure again.")
    elif state["sensor_busy"]:
        out.append("The last measurement was unclear, so the level is an earlier one.")
    if level.get("unclear"):
        out.append("An unclear reading looks like a refill. If the user did refill, they can say so with "
                   "'I refilled it' on the dashboard's Bottle page.")
    if level.get("checking"):
        out.append("A possible refill is waiting for a second reading.")
    if abs(state["info"].get("clock_offset") or 0) > 300:
        out.append("The bottle's clock is wrong, so drink times may be off.")
    fitted = state["diary"]["filter"]
    if fitted and fitted["left"] == 0:
        out.append("The filter is due for replacement.")
    return out


def parse_time(text: str) -> float:
    """HH:MM today, or an ISO date and time. Local time unless it says otherwise."""
    try:
        if re.fullmatch(r"\d{1,2}:\d{2}", text):
            hour, minute = map(int, text.split(":"))
            when = datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
        else:
            if len(text) <= 10:
                raise ValueError
            when = datetime.fromisoformat(text)
        ts = when.timestamp()
    except (ValueError, OverflowError, OSError):
        raise ToolError("Give the time as HH:MM for today, or like 2026-12-22T14:30.")
    if ts > time.time() + 60:
        raise ToolError("That time is in the future.")
    return ts


def make_mcp(url: str, wait: float = 60, every: float = 1) -> MCPServer:
    """The tools, talking to the dashboard at `url`. Slow tools wait `wait` seconds at most."""
    mcp = MCPServer("LARP bottle", instructions=(
        "A smart water bottle that counts what its owner drinks from it. Amounts are ml, times are local, and "
        "volumes are estimates. Pass on any warnings. UV light can harm eyes and skin: start it only when the user "
        "asks, and only after they say the cap is on and closed."))

    async def call(method: str, path: str, **options) -> Any:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
                async with http.request(method, url + path, **options) as r:
                    if r.status >= 400:
                        raise ToolError(f"The dashboard refused: {(await r.text())[:200]}")
                    return await r.json()
        except (aiohttp.ClientError, TimeoutError):
            raise ToolError("The dashboard isn't running or isn't answering. Start it with ./larp start in the project folder.")

    async def ready() -> dict:
        state = await call("GET", "/api/state")
        if not state["bottle"]:
            raise ToolError(f"No bottle has been chosen yet. Choose it at {url}")
        return state

    async def until(done) -> dict | None:
        """Poll the state until `done(state)`, or None when time runs out."""
        end = time.monotonic() + wait
        while time.monotonic() < end:
            state = await call("GET", "/api/state")
            if done(state):
                return state
            await asyncio.sleep(every)
        return None

    @mcp.tool(title="Bottle status", annotations=READ)
    async def get_status() -> dict[str, Any]:
        """Water left, today's total against the goal, streak, battery, cap, filter, last UV clean and any warnings."""
        s = await ready()
        diary, info, cap, fitted = s["diary"], s["info"], s["cap"], s["diary"]["filter"]
        cleans = [u for u in s["uv"] if u["mode"] in UV_MODES]
        return {
            "bottle": diary["name"], "warnings": warnings(s),
            "today": {"date": diary["date"], "drunk_ml": diary["today"], "goal_ml": diary["goal"],
                      "left_to_goal_ml": max(0, diary["goal"] - diary["today"])},
            "streak_days": diary["streak"], "water_left": water(s),
            "battery_percent": info.get("battery"), "bottle_state": info.get("state"),
            "cap": cap and {"closed": cap["closed"], "checked_at": local(cap["seen"])},
            "filter": fitted and {"type": fitted["kind"], "life_left_percent": int(fitted["left"] * 100),
                                  "filtered_litres": round(fitted["ml"] / 1000, 1),
                                  "installed_at": local(fitted["installed"])},
            "last_uv_clean": {"at": local(cleans[-1]["ts"]), "mode": UV_MODES[cleans[-1]["mode"]]} if cleans else None,
            "uv_now": cycle(s), "connected_live": s["linked"], "last_sync": local(s["synced_at"]),
        }

    @mcp.tool(title="Drinks on one day", annotations=READ)
    async def get_day(day: Annotated[date | None, Field(description="YYYY-MM-DD. Leave out for today.")] = None) -> dict[str, Any]:
        """Every drink and refill on one day, with times and the day's total."""
        s = await ready()
        d = await call("GET", "/api/day", params={"date": day.isoformat() if day else s["diary"]["date"]})
        return {"date": d["date"], "drunk_ml": d["total"], "goal_ml": s["diary"]["goal"], "warnings": warnings(s),
                "entries": [{"at": local(e["ts"]), "kind": e["kind"], "ml": e["ml"],
                             "source": "added by hand" if e["source"] == "manual" else "bottle",
                             "counted": e["kind"] == "drink" and e["counted"]} for e in d["entries"]]}

    @mcp.tool(title="Daily totals", annotations=READ)
    async def get_trend(days: Annotated[int, Field(ge=1, le=30, description="How many days, ending today.")] = 30) -> dict[str, Any]:
        """Total drunk per day. A 0 can also mean the bottle wasn't in use yet."""
        s = await ready()
        totals = (await call("GET", "/api/trend"))[-days:]
        return {"goal_ml": s["diary"]["goal"], "days": [{"date": d["date"], "drunk_ml": d["ml"]} for d in totals]}

    @mcp.tool(title="Recent events", annotations=READ)
    async def get_logs(limit: Annotated[int, Field(ge=1, le=200, description="How many, newest first.")] = 50) -> dict[str, Any]:
        """What the dashboard and the bottle have been doing: connections, cap, UV, measurements and problems."""
        rows = (await call("GET", "/api/logs"))[:limit]
        return {"events": [{"at": local(r["ts"]), "level": r["level"].lower(),
                            "message": re.sub(r"LARQ_\w+", "(bottle ID)", r["message"])} for r in rows]}

    @mcp.tool(title="Log a drink", annotations=WRITE)
    async def add_drink(
        ml: Annotated[int, Field(ge=10, le=3000, description="Amount in ml.")],
        at: Annotated[str | None, Field(description="HH:MM for today, or like 2026-12-22T14:30. Leave out for now.")] = None,
    ) -> dict[str, Any]:
        """Log a drink that was NOT from the smart bottle, such as a coffee or a glass of water.

        The bottle counts its own drinks, so logging those here would count them twice. Ask if it isn't
        clear. Mistakes can only be deleted by the user, on the dashboard's Home page.
        """
        ts = time.time() if at is None else parse_time(at)
        await call("POST", "/api/drinks", json={"ml": ml, "ts": ts})
        diary = (await call("GET", "/api/state"))["diary"]
        return {"added_ml": ml, "at": local(ts), "today_ml": diary["today"], "goal_ml": diary["goal"]}

    @mcp.tool(title="Measure the water level", annotations=WRITE)
    async def measure_level() -> dict[str, Any]:
        """Ask the bottle for a fresh water level. Takes up to a minute. It must be upright with the cap closed."""
        before = await ready()
        await call("POST", "/api/measure")
        s = await until(lambda s: not s["measuring"])
        if not s:
            raise ToolError("No reading within the time limit. The bottle may be asleep or out of range: tap it to wake it, then try again.")
        level = s["level"] or {}
        fresh = level.get("ts", 0) > ((before["level"] or {}).get("ts") or 0)
        clear = fresh and not s["sensor_busy"] and not s["sensor_blocked"] and not level.get("obstructed") and not level.get("checking")
        result = {"measured": clear, "water_left": water(s), "warnings": warnings(s)}
        if not clear:
            result["note"] = "No new clear reading, so water_left is an earlier one."
            if s["cap"] and not s["cap"]["closed"]:
                result["note"] += " The cap is open: close it and try again."
        return result

    @mcp.tool(title="Start UV cleaning", annotations=START)
    async def start_uv(
        mode: Annotated[Literal["normal", "adventure", "quick"], Field(description=(
            "normal: tap water, about 1 min. adventure: clear water you trust less, about 3 min. quick: short upkeep cycle."))],
        user_confirmed_cap_closed: Annotated[bool, Field(description=(
            "True only if the user has said, for this cycle, that the cap is on and closed. Never assume it: ask."))],
    ) -> dict[str, Any]:
        """Switch on the UV light to clean the bottle and its water.

        UV-C light harms eyes and skin, so only do this when the user asks for it. The cap must stay on and
        closed until it ends. No mode makes murky water safe. Returns once the light is on; get_status shows
        when it is over, and stop_uv ends it early.
        """
        if not user_confirmed_cap_closed:
            raise ToolError("Nothing was started. Ask the user to put the cap on, close it, and say so.")
        s = await ready()
        if cycle(s):
            raise ToolError("A UV cycle is already under way, so nothing new was started.")
        await call("POST", "/api/uv", json={"mode": next(k for k, v in UV_MODES.items() if v == mode)})
        try:
            s = await until(lambda s: s["purifier"] and s["purifier"]["phase"] != "waiting")
        except BaseException:  # lost sight of it, or the user gave up: don't let it start later
            await asyncio.shield(call("POST", "/api/uv", json={"mode": "stop"}))
            raise
        if not s:
            await call("POST", "/api/uv", json={"mode": "stop"})
            raise ToolError("The bottle didn't confirm in time, so the start was cancelled. Keep the cap closed and check its light.")
        if s["purifier"]["phase"] != "running":
            raise ToolError(f"UV is not running: {s['purifier']['message']}")
        return {"started": True, "mode": mode, "reminder": "Keep the cap on and closed until it finishes."}

    @mcp.tool(title="Stop UV cleaning", annotations=STOP)
    async def stop_uv() -> dict[str, Any]:
        """Turn the bottle's UV light off. Safe to call at any time."""
        await ready()
        await call("POST", "/api/uv", json={"mode": "stop"})
        s = await until(lambda s: s["purifier"] and s["purifier"]["phase"] in ("ended", "failed"))
        if not s or s["purifier"]["phase"] == "failed":
            why = s["purifier"]["message"] if s else "The bottle didn't confirm in time."
            raise ToolError(f"Not confirmed as stopped: {why} Keep the cap closed until its light is off.")
        return {"stopped": True, "message": s["purifier"]["message"]}

    return mcp


def main():
    ap = argparse.ArgumentParser(description="MCP server for the LARP bottle dashboard")
    ap.add_argument("--port", type=int, default=8737, help="the dashboard's port")
    make_mcp(f"http://127.0.0.1:{ap.parse_args().port}").run("stdio")


if __name__ == "__main__":
    main()
