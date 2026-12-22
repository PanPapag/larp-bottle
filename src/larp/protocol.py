"""Wire format of the LARP cap: bare protobuf messages over the Nordic UART Service.

Request  { fixed32 id = 1; Any body = 2 }
Response { fixed32 id = 1; enum code = 2; Any body = 3 }

The cap also accepts factory reset, calibration and firmware-update commands. READS and
COMMANDS are the allowlists that keep this app from ever sending one.
"""

import math
import struct

NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # we write here
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # the cap notifies here
BATTERY = "00002a19-0000-1000-8000-00805f9b34fb"

READS = frozenset({
    "CapUiState", "CapTimeSettings", "CapTofState", "CapTofSettings", "CapTofLog",
    "CapActivationLog", "CapHydroReminderSettings", "CapDoNotDisturbSettings",
    "CapLowBatterySettings", "CapHallEffectSensorState", "CapBottleSensorState", "CapSipSensorState",
    "CapAccelerometerState",
})
COMMANDS = frozenset({"CapUvActivate"})
CODES = {0: "FAIL", 1: "SUCCESS", 2: "NOT_SUPPORTED"}
UI_STATES = [
    "on", "fault", "uv_maintenance", "uv_normal", "uv_adventure", "paired",
    "hydration_reminder", "battery_low", "charging", "charged", "uv_interlock",
    "calibration", "measuring", "turning_off", "factory_reset", "idle", "locked", "qc",
]
UV_MODES = {0: "maintenance", 1: "standard", 2: "adventure", 3: "stop"}


class ProtocolError(Exception):
    pass


def _varint(n: int) -> bytes:
    out = bytearray()
    while n > 0x7F:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _bytes_field(number: int, data: bytes) -> bytes:
    return _varint(number << 3 | 2) + _varint(len(data)) + data


def _read_varint(data: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if i >= len(data) or shift > 63:
            raise ProtocolError("bad varint")
        byte = data[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, i
        shift += 7


def decode(data: bytes) -> dict[int, list]:
    """Decode one message into {field number: [values]}. fixed32 stays an unsigned int."""
    fields: dict[int, list] = {}
    i = 0
    while i < len(data):
        tag, i = _read_varint(data, i)
        wire = tag & 7
        if wire == 0:
            value, i = _read_varint(data, i)
        elif wire in (1, 5, 2):
            if wire == 2:
                size, i = _read_varint(data, i)
            else:
                size = 8 if wire == 1 else 4
            value = data[i:i + size]
            if len(value) != size:
                raise ProtocolError("truncated field")
            i += size
            if wire != 2:
                value = int.from_bytes(value, "little")
        else:
            raise ProtocolError(f"unsupported wire type {wire}")
        fields.setdefault(tag >> 3, []).append(value)
    return fields


def first(fields: dict, number: int, default=0):
    return fields.get(number, [default])[0]


def as_float(raw: int) -> float:
    return struct.unpack("<f", struct.pack("<I", raw))[0]


def request(request_id: int, name: str, body: bytes = b"") -> bytes:
    if name in READS:
        verb = "Get"
    elif name in COMMANDS:
        verb = "Set"
    else:
        raise ValueError(f"{name} is not an allowed request")
    any_msg = _bytes_field(1, f"type.googleapis.com/Request{verb}{name}".encode())
    if body:
        any_msg += _bytes_field(2, body)
    return b"\x0d" + struct.pack("<I", request_id) + _bytes_field(2, any_msg)


def log_query(after: int, limit: int) -> bytes:
    """Entries with timestamp > after, oldest first."""
    query = (b"\x08" + _varint(after) if after else b"") + b"\x15" + struct.pack("<I", limit)
    return _bytes_field(1, query)


def uv_activate(mode: str) -> bytes:
    number = next(n for n, name in UV_MODES.items() if name == mode)
    return b"\x08" + _varint(number)


def response(data: bytes) -> tuple[int, str, str, dict]:
    """Return (request id, code, message name, body fields)."""
    msg = decode(data)
    any_msg = decode(first(msg, 3, b""))
    name = first(any_msg, 1, b"").decode().rpartition("/")[2]
    code = first(msg, 2)
    return first(msg, 1), CODES.get(code, str(code)), name, decode(first(any_msg, 2, b""))


def inner(body: dict) -> dict:
    """Most replies wrap their payload in a single field 1 message."""
    return decode(first(body, 1, b""))


def parse_ui_state(body: dict) -> str:
    n = first(body, 1)
    return UI_STATES[n] if n < len(UI_STATES) else f"unknown_{n}"


def parse_tof(body: dict) -> dict:
    f = inner(body)
    return {"distance_mm": first(f, 1), "kcps": first(f, 2)}


def parse_tof_log(body: dict) -> list[dict]:
    return [{"ts": first(f, 1), "trigger": first(f, 2), "distance_mm": first(f, 3),
             "kcps": first(f, 4)} for f in map(decode, body.get(1, []))]


def parse_activation_log(body: dict) -> list[dict]:
    return [{"ts": first(f, 1), "mode": UV_MODES.get(first(f, 2), str(first(f, 2))),
             "battery": first(f, 3)} for f in map(decode, body.get(1, []))]


def parse_hall(body: dict) -> bool:
    """The magnetic sensor: True while the magnet is close."""
    return bool(first(inner(body), 2))


def parse_tilt(body: dict) -> dict:
    """Acceleration in g, and the angle from upright: 0 standing, 90 lying, 180 upside down."""
    f = inner(body)
    x, y, z = (as_float(first(f, n)) for n in (1, 2, 3))
    size = math.sqrt(x * x + y * y + z * z)
    angle = math.degrees(math.acos(max(-1.0, min(1.0, z / size)))) if size > 0.2 else None
    return {"x": round(x, 2), "y": round(y, 2), "z": round(z, 2),
            "angle": None if angle is None else round(angle)}


def parse_touch(body: dict) -> dict:
    """The capacitive bottle and sip sensors; value is zigzag encoded."""
    f = inner(body)
    raw = first(f, 1)
    return {"value": raw >> 1 ^ -(raw & 1), "on": bool(first(f, 2))}


def parse_window(body: dict) -> dict:
    """Reminder and do-not-disturb settings share this layout."""
    f = inner(body)
    return {"state": first(f, 1), "start": first(f, 2), "stop": first(f, 3), "every": first(f, 4)}
