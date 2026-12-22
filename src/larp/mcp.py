"""MCP server: lets an agent on this computer read the dashboard and log drinks.

Speaks MCP over stdin/stdout, so nothing here may print. It goes through the dashboard's API and
never touches Bluetooth itself: the bottle answers one program at a time. Starting UV is left out
on purpose, because the light can harm eyes and skin if the cap is open.
"""

import argparse
import asyncio
import re
import time
from datetime import date, datetime
from typing import Annotated, Any

import aiohttp
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
STOP = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
UV_MODES = {"standard": "normal", "adventure": "adventure", "maintenance": "quick"}


def local(ts: float | None) -> str | None:
    return ts and datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def water(state: dict) -> dict | None:
    level = state["level"]
    if not level:
        return None
    return {"ml": level["ml"], "bottle_size_ml": state["size"], "measured_at": local(level["ts"]),
            "minutes_ago": max(0, round((state["now"] - level["ts"]) / 60))}


def warnings(state: dict) -> list[str]:
    out, level = [], state["level"] or {}
    if state["status"] == "not_found":
        out.append("The bottle is out of reach, so this is from the last sync.")
    if state["status"] == "error":
        out.append("Bluetooth problem, so this is from the last sync.")
    if level.get("obstructed"):
        out.append("Something is blocking the level sensor: the level is an old one and new drinks are not being "
                   "counted. Dry under the lid, then measure again.")
    elif state["sensor_busy"]:
        out.append("The last measurement was unclear, so the level is an earlier one.")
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
        "volumes are estimates. Pass on any warnings. UV cleaning can be stopped here but not started."))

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
            "connected_live": s["linked"], "last_sync": local(s["synced_at"]),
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
        clear = fresh and not s["sensor_busy"] and not level.get("obstructed") and not level.get("checking")
        result = {"measured": clear, "water_left": water(s), "warnings": warnings(s)}
        if not clear:
            result["note"] = "No new clear reading, so water_left is an earlier one."
            if s["cap"] and not s["cap"]["closed"]:
                result["note"] += " The cap is open: close it and try again."
        return result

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
