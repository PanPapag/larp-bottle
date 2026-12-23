import asyncio
import struct
import time
from datetime import datetime, timedelta

import pytest

from larp import hydration, protocol as p
from larp.diary import Diary, streaks
from larp.monitor import Monitor
from larp.store import Store


def field(n, data):
    return p._bytes_field(n, data)


def reply(name, body, rid=1, code=1):
    any_msg = field(1, f"type.googleapis.com/ResponseGet{name}".encode()) + field(2, body)
    return b"\x0d" + struct.pack("<I", rid) + bytes([0x10, code]) + field(3, any_msg)


def tof_item(ts, trigger, mm, kcps):
    return field(1, b"\x08" + p._varint(ts) + bytes([0x10, trigger])
                 + b"\x1d" + struct.pack("<I", mm) + b"\x25" + struct.pack("<I", kcps))


def test_request_bytes():
    assert p.request(1, "CapUiState").hex() == (
        "0d01000000122a0a28747970652e676f6f676c65617069732e636f6d2f"
        "5265717565737447657443617055695374617465")


def test_only_allowlisted_requests():
    for name in ("CapUvConfig", "CapFactoryReset", "CapEnterDfuMode"):
        with pytest.raises(ValueError):
            p.request(1, name)


def test_log_round_trip():
    rid, code, name, body = p.response(reply("CapTofLog", tof_item(1790000100, 4, 120, 650), rid=9))
    assert (rid, code, name) == (9, "SUCCESS", "ResponseGetCapTofLog")
    assert p.parse_tof_log(body) == [{"ts": 1790000100, "trigger": 4, "distance_mm": 120, "kcps": 650}]


def test_partial_reply_is_rejected():
    whole = reply("CapTofLog", tof_item(1790000100, 4, 120, 650))
    for cut in range(8, len(whole)):
        with pytest.raises(p.ProtocolError):
            p.response(whole[:cut])


def test_volume():
    assert hydration.volume(0, 680) is None
    assert hydration.volume(2, 680) is None  # covered sensor, not a full bottle
    assert hydration.volume(215, 680) is None
    assert hydration.volume(16, 680) == 680
    levels = [hydration.volume(d, 680) for d in range(20, 215)]
    assert levels == sorted(levels, reverse=True)


def test_events():
    def r(ts, mm):
        return {"ts": ts, "distance_mm": mm, "kcps": 900}
    evts = hydration.events([r(1, 60), r(2, 62), r(3, 64), r(4, 240), r(5, 120), r(60, 40), r(120, 40)], 680)
    assert [e["kind"] for e in evts] == ["drink", "drink", "refill"]
    v = lambda d: hydration.volume(d, 680)
    assert evts[0]["ts"] == 3  # two small sips add up to one drink
    assert sum(e["ml"] for e in evts[:2]) == pytest.approx(v(60) - v(120), abs=1)


def noon(days_ago=0):
    return int((datetime.now().replace(hour=12, minute=0, second=0) - timedelta(days=days_ago)).timestamp())


def test_diary_combines_bottle_manual_and_corrections():
    store = Store(":memory:")
    diary = Diary(store)
    t = noon()
    store.add("tof", "A", [{"ts": t + n, "trigger": 4, "distance_mm": mm, "kcps": 2000}
                           for n, mm in ((0, 40), (60, 100), (120, 160))])
    first_drink, second = [e for e in diary.entries("A", 680)]
    manual = store.add_drink(t + 90, 250)
    day = datetime.fromtimestamp(t).date()
    assert [e["source"] for e in diary.day("A", 680, day)["entries"]] == ["bottle", "manual", "bottle"]
    assert diary.day("A", 680, day)["total"] == first_drink["ml"] + second["ml"] + 250
    store.set_ignored("A", second["ts"], True)
    assert diary.day("A", 680, day)["total"] == first_drink["ml"] + 250
    store.set_ignored("A", second["ts"], False)
    assert store.remove_drink(manual) and not store.remove_drink(manual)
    assert diary.day("A", 680, day)["total"] == first_drink["ml"] + second["ml"]
    week = diary.day("A", 680, day)["week"]
    assert len(week) == 7 and datetime.fromisoformat(week[0]["date"]).weekday() == 0
    assert diary.export("A", 680).count("\n") == 3


def test_streaks():
    today = datetime.now().date()
    ago = lambda *days: {today - timedelta(days=d): 2000 for d in days}
    assert streaks({}, 2000, today) == {"current": 0, "best": 0}
    assert streaks(ago(1, 2, 5, 6, 7), 2000, today) == {"current": 2, "best": 3}
    assert streaks(ago(0, 1), 2000, today) == {"current": 2, "best": 2}
    assert streaks(ago(2, 3), 2000, today) == {"current": 0, "best": 2}


def test_settings_and_logs_are_saved(tmp_path):
    store = Store(tmp_path / "x.db")
    store.set_setting("goal", 2500)
    store.add_log(1.0, "INFO", "hello")
    store.add_log(2.0, "DEBUG", "routine")
    again = Store(tmp_path / "x.db")
    assert Diary(again).goal == 2500
    assert [r["message"] for r in again.logs()] == ["hello"]
    assert [r["message"] for r in again.logs(routine=True)] == ["routine", "hello"]
    assert again.logs(before=1) == []


def test_web_api():
    from aiohttp.test_utils import TestClient, TestServer
    from larp.server import make_app

    async def go():
        m = Monitor(Store(":memory:"), 60, None)

        async def idle(): await asyncio.Event().wait()
        m.run = idle
        app = make_app(m, 0)
        async with TestClient(TestServer(app)) as c:
            app._state["port"] = c.port
            assert (await c.post("/api/drinks", json={"ml": 300})).status == 201
            state = await (await c.get("/api/state")).json()
            assert state["diary"]["today"] == 300
            day = await (await c.get("/api/day", params={"date": state["diary"]["date"]})).json()
            assert day["total"] == 300 and day["entries"][0]["source"] == "manual"
            for bad in ({"ml": 5}, {"ml": "300"}, {"ml": True}, {"ml": 300, "ts": time.time() + 9999}, [1]):
                assert (await c.post("/api/drinks", json=bad)).status == 400
            assert (await c.delete("/api/drinks/" + day["entries"][0]["id"][1:])).status == 200
            assert (await c.delete("/api/drinks/99")).status == 404
            assert (await c.post("/api/settings", json={"goal": 2500, "name": " Mine "})).status == 200
            assert (await c.post("/api/settings", json={"goal": 1})).status == 400
            summary = (await (await c.get("/api/state")).json())["diary"]
            assert summary["goal"] == 2500 and summary["name"] == "Mine" and summary["today"] == 0
            assert len(await (await c.get("/api/trend")).json()) == 30
            for path in ("/", "/api/logs?before=x", "/api/export.csv", "/static/app.js"):
                assert (await c.get(path)).status == 200
            for path in ("/api/day?date=x", "/api/day?date=0001-01-01"):
                assert (await c.get(path)).status == 400
            assert (await c.post("/api/uv", json={"mode": ["stop"]})).status == 400
            assert (await c.post("/api/choose", json={"bottle": "LARP_x"})).status == 400
            assert (await c.post("/api/measure", headers={"Origin": "http://evil.com"})).status == 403
            assert (await c.get("/api/state", headers={"Host": "evil.com"})).status == 403
    asyncio.run(go())


def test_pull_pages_through_log_and_resumes():
    log = [{"ts": t, "trigger": 4, "distance_mm": 100, "kcps": 400} for t in range(1, 13)]

    class FakeBottle:
        name = "LARP_test"
        calls = 0

        async def get(self, name, body):
            self.calls += 1
            after = p.first(p.decode(p.first(p.decode(body), 1)), 1)
            page = [r for r in log if r["ts"] > after][:5]
            return p.decode(b"".join(tof_item(*r.values()) for r in page))

    async def go():
        m, b = Monitor(Store(":memory:"), 60, None), FakeBottle()
        await m.pull(b, "tof", "CapTofLog", p.parse_tof_log)
        assert b.calls == 3
        log.append({"ts": 20, "trigger": 4, "distance_mm": 150, "kcps": 400})
        await m.pull(b, "tof", "CapTofLog", p.parse_tof_log)
        assert b.calls == 4
        assert [r["ts"] for r in m.store.rows("tof", "LARP_test")] == [*range(1, 13), 20]
    asyncio.run(go())


def test_never_connects_to_an_unchosen_bottle(monkeypatch):
    from larp import monitor as server
    connected = []

    class Fake:
        def __init__(self, device, name):
            connected.append(name)
            raise RuntimeError("stop here")

        @staticmethod
        async def scan(want=None, timeout=0):
            return {"LARP_a": (object(), -80), "LARP_b": (object(), -40)}
    monkeypatch.setattr(server, "Bottle", Fake)

    async def go():
        m = Monitor(Store(":memory:"), 60, None)
        await m.sync(None)
        assert m.status == "choose" and not connected
        assert [f["name"] for f in m.snapshot()["found"]] == ["LARP_b", "LARP_a"]
        m.choose("LARP_missing")
        await m.sync("LARP_missing")
        assert m.status == "not_found" and not connected
        m.choose("LARP_b")
        with pytest.raises(RuntimeError):
            await m.sync("LARP_b")
        assert connected == ["LARP_b"] and m.store.chosen() == "LARP_b"
    asyncio.run(go())


def test_measurement_survives_busy_sensor(monkeypatch):
    from larp import monitor as server
    outcomes = [p.ProtocolError("CapTofState: FAIL"), {1: [bytes.fromhex("0d1e0000001588130000")]}]

    lid = {"closed": True}

    class Fake:
        name = "LARP_a"

        def __init__(self, *_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def battery(self): return 60

        @staticmethod
        async def scan(want=None, timeout=0): return {"LARP_a": (object(), -40)}

        async def get(self, name, body=b"", timeout=6):
            if name == "CapTofState":
                result = outcomes.pop(0)
                if isinstance(result, Exception):
                    raise result
                return result
            if name == "CapHallEffectSensorState":
                return {1: [b"\x10\x01" if lid["closed"] else b""]}
            return {}
    monkeypatch.setattr(server, "Bottle", Fake)

    async def go():
        m = Monitor(Store(":memory:"), 60, None)
        m.choose("LARP_a")
        m.request_measure()
        await m.sync("LARP_a")
        assert m.status == "ok" and m.snapshot()["measuring"] and m.sensor_busy
        await m.sync("LARP_a")
        assert not m.snapshot()["measuring"] and not m.sensor_busy
        assert m.snapshot()["level"]["distance_mm"] == 30
        lid["closed"] = False
        m.request_measure()
        await m.sync("LARP_a")  # outcomes is empty, so measuring here would fail
        assert m.status == "ok" and m.snapshot()["measuring"]
    asyncio.run(go())


def test_replies_meant_for_other_programs_are_ignored():
    from larp.bottle import Bottle

    async def go():
        b = Bottle("00000000-0000-0000-0000-000000000000", "LARP_a")
        future = asyncio.get_running_loop().create_future()
        b._waiting = (7, "CapTofState", future)
        settings = field(1, bytes.fromhex("08021550460000"))
        b._received(None, bytearray(reply("CapHydroReminderSettings", settings, rid=7)))
        b._received(None, bytearray(reply("CapTofState", b"", rid=8)))
        assert not future.done()
        b._received(None, bytearray(reply("CapTofState", b"", rid=7)))
        assert future.result()[2] == "ResponseGetCapTofState"
    asyncio.run(go())


def uv_bottle(states, sent, refuse=False, nearby=True, halls=None):
    """A pretend bottle that reports `states` in turn, repeating the last."""
    class Fake:
        def __init__(self, *_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass

        @staticmethod
        async def scan(want=None, timeout=0): return {"LARP_a": (object(), -40)} if nearby else {}

        async def get(self, name, body=b"", timeout=6):
            if name == "CapUvActivate":
                sent.append(p.UV_MODES[body[1]])
                if refuse:
                    raise p.ProtocolError("FAIL")
                return {}
            if name == "CapHallEffectSensorState":
                return {1: [b"\x10\x01" if halls is None or (halls.pop(0) if len(halls) > 1 else halls[0]) else b""]}
            if name != "CapUiState":
                return {}
            state = states.pop(0) if len(states) > 1 else states[0]
            return {1: [p.UI_STATES.index(state)]}
    return Fake


@pytest.mark.parametrize("states, options, age, sent, phase", [
    (["idle", "uv_normal", "hydration_reminder", "uv_normal", "idle"], {}, 0, ["standard"], "ended"),
    (["uv_interlock"], {}, 0, ["standard"], "failed"),
    (["idle"], {}, 0, ["standard"], "failed"),
    (["idle"], {"refuse": True}, 0, ["standard"], "failed"),
    (["idle"], {"nearby": False}, 0, [], "failed"),
    (["idle"], {}, 60, [], "failed"),
    (["uv_normal"], {"halls": [False]}, 0, [], "failed"),  # cap open: never starts
    (["uv_normal"], {"halls": [True, True, False]}, 0, ["standard", "stop"], "failed"),  # opened midway
])
def test_purify(monkeypatch, states, options, age, sent, phase):
    from larp import monitor as server
    actual, sleep = [], asyncio.sleep
    monkeypatch.setattr(server, "Bottle", uv_bottle(states, actual, **options))
    monkeypatch.setattr(server.asyncio, "sleep", lambda _: sleep(0))

    async def go():
        m = Monitor(Store(":memory:"), 60, None)
        m.choose("LARP_a")
        assert m.request_uv("standard") and not m.request_uv("adventure")
        m.uv["asked"] -= age
        await m.purify("LARP_a", m.uv)
        assert actual == sent and m.uv["phase"] == phase and m.uv["message"]
    asyncio.run(go())


def test_purify_can_be_stopped_or_cancelled(monkeypatch):
    from larp import monitor as server
    sent = []
    monkeypatch.setattr(server, "Bottle", uv_bottle(["uv_adventure"], sent))

    async def go():
        m = Monitor(Store(":memory:"), 60, None)
        m.choose("LARP_a")
        m.request_uv("adventure")
        m.request_uv("stop")
        await m.purify("LARP_a", m.uv)
        assert sent == []  # cancelled before it was sent
        m.request_uv("adventure")
        task = asyncio.create_task(m.purify("LARP_a", m.uv))
        await asyncio.sleep(0.05)
        assert m.uv["phase"] == "running"
        m.request_uv("stop")
        await task
        assert sent == ["adventure", "stop"] and m.uv["phase"] == "ended"
    asyncio.run(go())


def test_cap_changes_are_tracked():
    class Fake:
        hall = True

        async def get(self, name, body=b"", timeout=6):
            if name == "CapHallEffectSensorState":
                return {1: [b"\x10\x01" if self.hall else b""]}
            return {1: [b"\x08\x03\x10\x01"]}

    async def go():
        m, b = Monitor(Store(":memory:"), 60, None), Fake()
        assert not await m.check_cap(b) and m.cap["closed"]
        assert m.cap["sip"] == {"value": -2, "on": True}
        b.hall = False
        assert await m.check_cap(b) and not m.cap["closed"]
        assert not await m.check_cap(b)
        b.hall = True
        assert await m.check_cap(b)
        assert [e["closed"] for e in m.cap_log] == [False, True]
    asyncio.run(go())


def test_live_mode_collects_the_level_after_the_cap_closes(monkeypatch):
    from larp import monitor as server
    clock, sleep = [1_800_000_000.0], asyncio.sleep
    halls = [True, True, False, False, True]

    async def tick(seconds):
        clock[0] += 1
        await sleep(0)
    monkeypatch.setattr(server.time, "time", lambda: clock[0])
    monkeypatch.setattr(server.asyncio, "sleep", tick)

    class Fake:
        name = "LARP_a"
        def __init__(self, *_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def battery(self): return 60

        @staticmethod
        async def scan(want=None, timeout=0): return {"LARP_a": (object(), -40)}

        async def get(self, name, body=b"", timeout=6):
            if name == "CapHallEffectSensorState":
                hall = halls.pop(0) if len(halls) > 1 else halls[0]
                return {1: [b"\x10\x01" if hall else b""]}
            if name == "CapTofLog" and len(m.cap_log) == 2:
                m.set_following(False)
                return p.decode(tof_item(1_799_999_999, 2, 100, 500))
            return {}
    monkeypatch.setattr(server, "Bottle", Fake)
    m = Monitor(Store(":memory:"), 9999, None)

    async def go():
        m.choose("LARP_a")
        m.set_following(True)
        await asyncio.wait_for(m.follow("LARP_a"), 5)
        assert [e["closed"] for e in m.cap_log] == [False, True]
        assert m.snapshot()["level"]["distance_mm"] == 100
    asyncio.run(go())


def test_a_vanished_bottle_times_out_instead_of_hanging():
    from larp.bottle import Bottle

    class Gone:
        async def write_gatt_char(self, *_, **__): await asyncio.Event().wait()

    async def go():
        b = Bottle("00000000-0000-0000-0000-000000000000", "LARP_a")
        b._client = Gone()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(b.get("CapUiState", timeout=0.05), 2)
        assert b._waiting is None and not b._lock.locked()
    start = time.time()
    asyncio.run(go())
    assert time.time() - start < 1


@pytest.mark.parametrize("xyz, angle", [
    ((0, 0, 0.7), 0), ((1, 0, 0), 90), ((0, -0.7, 0.7), 45), ((0, 0, -1), 180), ((0, 0, 0), None)])
def test_tilt(xyz, angle):
    vector = b"".join(bytes([n << 3 | 5]) + struct.pack("<f", v) for n, v in enumerate(xyz, 1))
    assert p.parse_tilt({1: [vector]})["angle"] == angle


def test_echo_must_be_strong_enough_for_its_distance():
    """Real readings. 21 mm at signal 1040 looked like a 162 ml refill."""
    real = [(212, 422), (24, 4672), (45, 1240), (51, 846), (63, 741), (66, 776)]
    false = [(15, 139), (18, 190), (21, 1040), (40, 195), (53, 45), (18, 8)]
    assert all(hydration.trusted({"distance_mm": d, "kcps": k}) for d, k in real)
    assert not any(hydration.trusted({"distance_mm": d, "kcps": k}) for d, k in false)


def test_weak_echoes_near_the_sensor_are_ignored():
    """Real readings: 15 mm at signal 139 looked like a 168 ml refill."""
    readings = [{"ts": n * 60, "distance_mm": mm, "kcps": kcps} for n, (mm, kcps) in enumerate(
        [(212, 422), (53, 45), (24, 5312), (18, 8), (45, 1240), (64, 909), (15, 139), (66, 776)])]
    assert [e["kind"] for e in hydration.events(readings, 680)] == ["refill", "drink", "drink"]
    m = Monitor(Store(":memory:"), 60, None)
    m.choose("A")
    m.store.add("tof", "A", [{**r, "trigger": 0} for r in readings[:-1]])
    assert m.level()["distance_mm"] == 64


def test_filter_life_is_the_lower_of_volume_and_age():
    store = Store(":memory:")
    diary, now = Diary(store), noon() + 86400
    assert diary.filter("A", 680, now) is None
    diary.install_filter("A", "essential", noon())
    store.add("tof", "A", [{"ts": noon() + n, "trigger": 4, "distance_mm": mm, "kcps": 9000} for n, mm in ((-9, 20), (-5, 60), (60, 160))])
    store.add_drink(noon() + 90, 500)  # not from the bottle, so not through its filter
    first, second = [e for e in diary.entries("A", 680) if e["source"] == "bottle"]
    fitted = diary.filter("A", 680, now)
    assert fitted["ml"] == second["ml"]
    assert fitted["left"] == pytest.approx(1 - 1 / 60)
    assert diary.filter("A", 680, now + 90 * 86400)["left"] == 0
    assert diary.filter("B", 680, now) is None
    diary.install_filter("A", None)
    assert diary.filter("A", 680, now) is None


def test_refill_needs_a_second_reading():
    """Real case: opening the lid gave 23 mm at signal 4736, which looked like a 156 ml refill."""
    def at(ts, mm): return {"ts": ts, "distance_mm": mm, "kcps": round(3e6 / mm ** 2)}
    lid = [at(0, 63), at(100, 23)]
    s = hydration.settle(lid, 680)
    assert s["events"] == [] and s["last"]["ts"] == 0 and s["pending"]["ts"] == 100
    s = hydration.settle([*lid, at(103, 23)], 680)  # too soon to count as a second look
    assert s["events"] == []
    s = hydration.settle([*lid, at(200, 64)], 680)  # back to the old level: no refill, no drink
    assert s["events"] == [] and s["last"]["ts"] == 200 and s["pending"] is None
    s = hydration.settle([*lid, at(200, 24)], 680)
    assert [(e["ts"], e["kind"]) for e in s["events"]] == [(100, "refill")]
    s = hydration.settle([*lid, at(200, 30)], 680)  # drank some before the second reading
    assert [e["kind"] for e in s["events"]] == ["refill", "drink"]


def test_growing_droplet_is_not_a_refill():
    """Real readings: something 15-23 mm away whose echo grew from weak to strong."""
    seen = [(64, 909), (15, 139), (18, 190), (21, 1040), (20, 1001), (23, 4736), (9, 4157), (18, 11376), (18, 11376)]
    rows = [{"ts": n * 60, "distance_mm": mm, "kcps": k, "trigger": 0} for n, (mm, k) in enumerate(seen)]
    s = hydration.settle(rows, 680)
    assert s["events"] == [] and s["last"]["ts"] == 0 and s["obstructed"]["ts"] == 480
    dry = hydration.settle([*rows, {"ts": 600, "distance_mm": 66, "kcps": 776}], 680)
    assert dry["events"] == [] and dry["obstructed"] is None and dry["last"]["ts"] == 600

    m = Monitor(Store(":memory:"), 60, None)
    m.choose("A")
    m.store.add("tof", "A", rows)
    assert m.level()["obstructed"] and m.level()["distance_mm"] == 64
    assert m.confirm_refill()  # the user really did fill it
    m.store.add("tof", "A", [{"ts": 600, "distance_mm": 18, "kcps": 11376, "trigger": 0}])
    assert [e["kind"] for e in Diary(m.store).entries("A", 680)] == ["refill"]
    assert not m.level()["obstructed"] and not m.confirm_refill()


def with_mcp(check, wait=0.3, **attrs):
    """Run `check(client, monitor)` with the MCP server talking to a real dashboard, minus the bottle."""
    from aiohttp.test_utils import TestServer
    from mcp import Client
    from larp.mcp import make_mcp
    from larp.server import make_app

    async def go():
        m = Monitor(Store(":memory:"), 60, None)
        m.choose("LARQ_secret")

        async def idle(): await asyncio.Event().wait()
        m.run = idle
        for k, v in attrs.items():
            setattr(m, k, v)
        app = make_app(m, 0)
        async with TestServer(app) as server:
            app._state["port"] = server.port
            async with Client(make_mcp(f"http://127.0.0.1:{server.port}", wait, 0.01), raise_exceptions=True) as c:
                await check(c, m)
    asyncio.run(go())


def reading(ts, mm, kcps=None):
    return {"ts": int(ts), "trigger": 0, "distance_mm": mm, "kcps": kcps or round(3e6 / mm ** 2)}


def test_mcp_reads_and_logs_drinks():
    async def check(c, m):
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert set(tools) == {"get_status", "get_day", "get_trend", "get_logs", "add_drink", "measure_level", "start_uv", "stop_uv"}
        assert {n for n, t in tools.items() if t.annotations.read_only_hint} == {"get_status", "get_day", "get_trend", "get_logs"}
        assert not tools["stop_uv"].input_schema.get("properties")  # nothing to pass a UV mode through

        async def ask(name, **args):
            r = await c.call_tool(name, args)
            return r.structured_content if not r.is_error else r.content[0].text

        now = time.time()
        m.store.add("tof", "LARQ_secret", [reading(now - 120, 60), reading(now - 60, 100)])
        m.store.add_log(now, "INFO", "Bottle chosen: LARQ_secret")
        bottle_ml = (await ask("get_status"))["today"]["drunk_ml"]
        added = await ask("add_drink", ml=300)
        assert added["today_ml"] == bottle_ml + 300
        for bad in ({"ml": 5}, {"ml": 5000}, {"ml": 300, "at": "2099-01-01T10:00"}, {"ml": 300, "at": "25:00"},
                    {"ml": 300, "at": "soon"}, {"ml": 300, "at": "2026-01-01"}):
            assert isinstance(await ask("add_drink", **bad), str), bad
        assert len(m.store.drinks()) == 1
        status = await ask("get_status")
        assert status["water_left"]["ml"] and status["warnings"] == [] and status["filter"] is None
        day = await ask("get_day")
        assert day["drunk_ml"] == added["today_ml"]
        assert "added by hand" in [e["source"] for e in day["entries"]]
        assert (await ask("get_day", day="2020-01-01"))["entries"] == []
        assert isinstance(await ask("get_day", day="yesterday"), str)
        assert [d["drunk_ml"] for d in (await ask("get_trend", days=2))["days"]][1] == added["today_ml"]
        logs = await ask("get_logs")
        assert "LARQ_" not in str(logs) + str(status) + str(day) and "(bottle ID)" in str(logs)
        m.choose(None)
        assert "No bottle" in await ask("get_status")
    with_mcp(check)


@pytest.mark.parametrize("outcome, measured, says", [
    ("clear", True, ""), ("unclear", False, "unclear"), ("blocked", False, "blocking"), ("open", False, "cap is open"),
    ("timeout", None, "No reading")])
def test_mcp_measures(outcome, measured, says):
    async def check(c, m):
        now = time.time()
        m.store.add("tof", "LARQ_secret", [reading(now - 600, 64)] + ([reading(now - 500, 18, 190)] if outcome == "blocked" else []))
        ask = m.request_measure

        def answer():
            ask()
            if outcome == "timeout":
                return
            m.measure = 0
            m.sensor_busy = outcome in ("unclear", "open")
            if outcome == "clear":
                m.store.add("tof", "LARQ_secret", [reading(now, 66)])
            if outcome == "blocked":
                m.store.add("tof", "LARQ_secret", [reading(now, 18, 11376)])
            if outcome == "open":
                m.cap = {"closed": False, "seen": now}
        m.request_measure = answer
        r = await c.call_tool("measure_level", {})
        if measured is None:
            assert r.is_error and says in r.content[0].text
        else:
            assert r.structured_content["measured"] is measured and says in str(r.structured_content)
            assert r.structured_content["water_left"]["minutes_ago"] == (0 if measured else 10)
    with_mcp(check)


def test_mcp_stops_uv():
    async def check(c, m):
        sent = []

        def request(mode, phase="ended"):
            sent.append(mode)
            m.uv = {"mode": mode, "phase": phase, "message": "Stop sent."}
            return True
        m.request_uv = request
        assert (await c.call_tool("stop_uv", {})).structured_content["stopped"]
        await c.call_tool("stop_uv", {"mode": "standard"})  # an invented argument changes nothing
        assert set(sent) == {"stop"}
        m.request_uv = lambda mode: request(mode, "failed")
        r = await c.call_tool("stop_uv", {})
        assert r.is_error and "Not confirmed" in r.content[0].text
    with_mcp(check)


def test_mcp_starts_uv_only_with_the_cap_confirmed():
    async def check(c, m):
        sent, phase = [], "running"
        real = m.request_uv

        def request(mode):
            sent.append(mode)
            done = real(mode)
            if mode != "stop":
                m.uv.update(phase=phase, started=time.time() if phase == "running" else None,
                            message="The cap is open, so nothing was started." if phase == "failed" else None)
            return done
        m.request_uv = request

        async def start(mode="normal", sure=True):
            r = await c.call_tool("start_uv", {"mode": mode, "user_confirmed_cap_closed": sure})
            return r.structured_content if not r.is_error else r.content[0].text

        assert (await c.call_tool("start_uv", {"mode": "normal"})).is_error  # the confirmation can't be left out
        assert "Ask the user" in await start(sure=False)
        assert "Input should be" in await start("stop")
        assert sent == []
        for mode, wire in (("normal", "standard"), ("adventure", "adventure"), ("quick", "maintenance")):
            m.uv = None
            assert (await start(mode))["started"] and sent.pop() == wire
        status = (await c.call_tool("get_status", {})).structured_content
        assert status["uv_now"]["mode"] == "quick" and status["uv_now"]["phase"] == "running"
        assert "already" in await start() and sent == []
        m.uv, phase = None, "failed"
        assert "cap is open" in await start()
        m.uv, phase = None, "waiting"
        sent.clear()
        assert "cancelled" in await start()
        assert sent == ["standard", "stop"] and m.uv["stop"]  # it can't fire later
    with_mcp(check)


def test_mcp_says_when_the_dashboard_is_off():
    from mcp import Client
    from larp.mcp import make_mcp

    async def go():
        async with Client(make_mcp("http://127.0.0.1:9"), raise_exceptions=True) as c:
            r = await c.call_tool("get_status", {})
            assert r.is_error and "./larp start" in r.content[0].text
    asyncio.run(go())


def test_sensor_counts_as_blocked_after_two_covered_readings():
    settle = lambda *r: hydration.settle([reading(*x) for x in r], 680)["blocked"]
    clear, weak = (0, 120), lambda ts: (ts, 20, 900)
    assert settle(clear, weak(10)) is None
    assert settle(clear, weak(10), weak(30), weak(50)) == {"since": 10, "last": 50}
    assert settle(clear, weak(10), weak(30), (60, 121)) is None
    assert settle(clear, weak(10), (30, 19, 11000)) == {"since": 10, "last": 30}


def notices(at_hour=14, **info):
    """A dashboard that synced a minute ago, at this hour today, with 1,000 ml due by 14:30."""
    from larp.notices import Notices
    store = Store(":memory:")
    store.choose("LARQ_test")
    m = Monitor(store, 60, None)
    now = datetime.now().replace(hour=at_hour, minute=30, second=0, microsecond=0).timestamp()
    m.info, m.synced_at = {"battery": 80, "state": "idle", **info}, now - 60
    return Notices(m, Diary(store), None), m, store, now


def test_reminder_when_behind():
    n, m, store, now = notices()
    said = n.due(now)
    assert len(said) == 1 and "1,000 ml behind" in said[0]
    m.synced_at = now + 5400
    assert n.due(now + 60) == [] and len(n.due(now + 5400)) == 1  # at most every 90 minutes


@pytest.mark.parametrize("why", ["night", "stale", "off", "on pace", "just drank", "no bottle"])
def test_no_reminder(why):
    n, m, store, now = notices(at_hour=23 if why == "night" else 14)
    if why == "stale": m.synced_at = now - 3600
    if why == "off": store.set_setting("notify", False)
    if why == "on pace": store.add_drink(int(now) - 7200, 900)
    if why == "just drank": store.add_drink(int(now) - 600, 100)
    if why == "no bottle": m.bottle_id = None
    assert n.due(now) == []


def test_low_battery_is_said_once_per_charge():
    n, m, store, now = notices(battery=20)
    store.add_drink(int(now) - 7200, 2000)
    assert "20%" in n.due(now)[0]
    for battery, state, says in ((19, "idle", 0), (21, "idle", 0), (18, "idle", 0), (18, "charging", 0),
                                 (60, "idle", 0), (20, "charging", 0), (20, "idle", 1)):
        m.info |= {"battery": battery, "state": state}
        assert len(n.due(now)) == says, (battery, state)


def test_blocked_sensor_is_checked_again_then_said_once():
    n, m, store, now = notices()
    now = int(now)
    add = lambda ts, mm, kcps: store.add("tof", "LARQ_test", [{"ts": ts, "trigger": 0, "distance_mm": mm, "kcps": kcps}])
    add(now - 9000, 120, 700)
    add(now - 4000, 20, 900)
    add(now - 3980, 20, 900)
    assert n.due(now) == [] and m.measure  # no reminder either: the total can't be trusted
    m.measure = 0
    assert n.due(now) == [] and not m.measure
    add(now, 20, 900)
    assert "aren’t being counted" in n.due(now)[0]
    assert n.due(now + 60) == []
    add(now + 100, 120, 700)
    assert m.blocked() is None and "behind" in n.due(now + 120)[0]


def test_notification_setting():
    from aiohttp.test_utils import TestClient, TestServer
    from larp.server import make_app
    shown = []

    async def go():
        m = Monitor(Store(":memory:"), 60, None)

        async def idle(): await asyncio.Event().wait()
        async def show(title, text): shown.append((title, text))
        m.run = idle
        app = make_app(m, 0, show)
        async with TestClient(TestServer(app)) as c:
            app._state["port"] = c.port
            assert (await (await c.get("/api/state")).json())["notify"] is True
            assert (await c.post("/api/settings", json={"notify": "no"})).status == 400
            for on in (False, True):
                assert (await c.post("/api/settings", json={"notify": on})).status == 200
                assert (await (await c.get("/api/state")).json())["notify"] is on
    asyncio.run(go())
    assert shown == [("LARP bottle", "Notifications are on.")]


def test_vouching_for_a_refill_covers_only_that_jump():
    """Real case: one "I refilled it" switched the droplet check off for every later reading."""
    seen = [(64, 909), (15, 139), (18, 190), (21, 1040), (20, 1001), (23, 4736), (9, 4157), (18, 11376), (18, 11376), (18, 11376)]
    day = [reading(n * 60, mm, k) for n, (mm, k) in enumerate(seen)]
    drunk = [reading(3600, 150), reading(3700, 150)]
    again = [reading(86400 + r["ts"], r["distance_mm"], r["kcps"]) for r in day[1:]]  # this time it is a droplet
    s = hydration.settle([*day, *drunk, *again], 680, [480])
    assert [(e["ts"], e["kind"]) for e in s["events"]] == [(480, "refill"), (3600, "drink")]
    assert s["obstructed"]["ts"] == 86400 + 540 and s["last"]["ts"] == 3700

    m = Monitor(Store(":memory:"), 60, None)
    m.choose("A")
    m.store.set_setting("refilled:A", 480)  # as saved before there could be several
    m.store.add("tof", "A", [*day, *drunk, *again])
    assert m.confirm_refill() and m.store.refilled("A") == [480, 86400 + 60]  # the first one still holds
    assert [(e["ts"], e["kind"]) for e in Diary(m.store).entries("A", 680)] == [
        (480, "refill"), (3600, "drink"), (86400 + 60, "refill")]


def test_weak_echoes_count_as_a_refill_on_the_users_word():
    """Real readings: after a refill every echo was about 40 times too weak, for over an hour."""
    faint = [(1000, 41, 33), (2400, 41, 32), (2414, 43, 35), (3100, 48, 28), (3114, 47, 29)]
    rows = [reading(0, 190, 248), *(reading(*x) for x in faint)]
    v = lambda mm: hydration.volume(mm, 680)
    s = hydration.settle(rows, 680)
    assert s["events"] == [] and s["last"]["ts"] == 0 and s["unclear"]["ts"] == 1000 and not s["pending"]
    s = hydration.settle(rows[:2], 680, [1000])  # one weak echo is not enough
    assert s["events"] == [] and s["pending"]["ts"] == 1000 and s["unclear"] is None
    s = hydration.settle([*rows[:2], reading(1005, 41, 33), reading(1100, 101, 33)], 680, [1000])
    assert s["events"] == [] and s["pending"]["ts"] == 1100  # too soon, then somewhere else
    s = hydration.settle(rows, 680, [1000])
    assert s["events"] == [{"ts": 1000, "kind": "refill", "ml": round(v(41) - v(190))}]
    assert s["last"]["ts"] == 2400 and s["unclear"] is None and not s["pending"]  # the sip at 3100 waits
    s = hydration.settle([*rows, reading(4000, 49), reading(5000, 30, 5), reading(5100, 30, 5)], 680, [1000])
    assert s["events"][1:] == [{"ts": 4000, "kind": "drink", "ml": round(v(41) - v(49))}]
    assert s["unclear"] is None  # and the user's word is used up
    s = hydration.settle([*rows[:2], reading(1500, 189)], 680, [1000])
    assert s["events"] == [] and s["last"]["ts"] == 1500 and not s["pending"]  # a clear reading says otherwise

    from larp.mcp import warnings
    m = Monitor(Store(":memory:"), 60, None)
    m.choose("A")
    m.store.add("tof", "A", rows)
    assert m.level()["unclear"] and m.level()["ml"] == round(v(190))
    assert "I refilled it" in " ".join(warnings(m.snapshot() | {"diary": {"filter": None}}))
    assert m.confirm_refill() and not m.confirm_refill()
    assert [e["kind"] for e in Diary(m.store).entries("A", 680)] == ["refill"]
    assert m.level()["ml"] == round(v(41)) and not m.level()["unclear"] and not m.level()["checking"]
