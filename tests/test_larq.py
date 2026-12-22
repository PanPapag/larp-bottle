import asyncio
import struct
import time

import pytest

from larq_webui import hydration, protocol as p
from larq_webui.server import Monitor
from larq_webui.store import Store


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


def test_only_reads_allowed():
    for name in ("CapUvActivate", "CapFactoryReset", "CapEnterDfuMode"):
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
        return {"ts": ts, "distance_mm": mm}
    evts = hydration.events([r(1, 60), r(2, 62), r(3, 64), r(4, 240), r(5, 120), r(6, 40)], 680)
    assert [e["kind"] for e in evts] == ["drink", "drink", "refill"]
    v = lambda d: hydration.volume(d, 680)
    assert evts[0]["ts"] == 3  # two small sips add up to one drink
    assert sum(e["ml"] for e in evts[:2]) == pytest.approx(v(60) - v(120), abs=1)


def test_daily_covers_week_ending_today():
    now = time.time()
    days = hydration.daily([{"ts": now, "kind": "drink", "ml": 200},
                            {"ts": now, "kind": "refill", "ml": 500}], now)
    assert len(days) == 7 and days[-1]["ml"] == 200 and sum(d["ml"] for d in days) == 200


def test_pull_pages_through_log_and_resumes():
    log = [{"ts": t, "trigger": 4, "distance_mm": 100, "kcps": 400} for t in range(1, 13)]

    class FakeBottle:
        name = "LARQ_test"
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
        assert [r["ts"] for r in m.store.rows("tof", "LARQ_test")] == [*range(1, 13), 20]
    asyncio.run(go())


def test_never_connects_to_an_unchosen_bottle(monkeypatch):
    from larq_webui import server
    connected = []

    class Fake:
        def __init__(self, device, name):
            connected.append(name)
            raise RuntimeError("stop here")

        @staticmethod
        async def scan(want=None, timeout=0):
            return {"LARQ_a": (object(), -80), "LARQ_b": (object(), -40)}
    monkeypatch.setattr(server, "Bottle", Fake)

    async def go():
        m = Monitor(Store(":memory:"), 60, None)
        await m.sync(None)
        assert m.status == "choose" and not connected
        assert [f["name"] for f in m.snapshot()["found"]] == ["LARQ_b", "LARQ_a"]
        m.choose("LARQ_missing")
        await m.sync("LARQ_missing")
        assert m.status == "not_found" and not connected
        m.choose("LARQ_b")
        with pytest.raises(RuntimeError):
            await m.sync("LARQ_b")
        assert connected == ["LARQ_b"] and m.store.chosen() == "LARQ_b"
    asyncio.run(go())


def test_measurement_survives_busy_sensor(monkeypatch):
    from larq_webui import server
    outcomes = [p.ProtocolError("CapTofState: FAIL"), {1: [bytes.fromhex("0d1e00000015a4010000")]}]

    class Fake:
        name = "LARQ_a"

        def __init__(self, *_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def battery(self): return 60

        @staticmethod
        async def scan(want=None, timeout=0): return {"LARQ_a": (object(), -40)}

        async def get(self, name, body=b"", timeout=6):
            if name == "CapTofState":
                result = outcomes.pop(0)
                if isinstance(result, Exception):
                    raise result
                return result
            return {}
    monkeypatch.setattr(server, "Bottle", Fake)

    async def go():
        m = Monitor(Store(":memory:"), 60, None)
        m.choose("LARQ_a")
        m.request_measure()
        await m.sync("LARQ_a")
        assert m.status == "ok" and m.snapshot()["measuring"] and m.sensor_busy
        await m.sync("LARQ_a")
        assert not m.snapshot()["measuring"] and not m.sensor_busy
        assert m.snapshot()["level"]["distance_mm"] == 30
    asyncio.run(go())


def test_replies_meant_for_other_programs_are_ignored():
    from larq_webui.bottle import Bottle

    async def go():
        b = Bottle("00000000-0000-0000-0000-000000000000", "LARQ_a")
        future = asyncio.get_running_loop().create_future()
        b._waiting = (7, "CapTofState", future)
        settings = field(1, bytes.fromhex("08021550460000"))
        b._received(None, bytearray(reply("CapHydroReminderSettings", settings, rid=7)))
        b._received(None, bytearray(reply("CapTofState", b"", rid=8)))
        assert not future.done()
        b._received(None, bytearray(reply("CapTofState", b"", rid=7)))
        assert future.result()[2] == "ResponseGetCapTofState"
    asyncio.run(go())
