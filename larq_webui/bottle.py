"""A Bluetooth connection to the cap. One request in flight at a time: it drops overlaps."""

import asyncio
import itertools
import random

from bleak import BleakClient, BleakScanner

from . import protocol as p


class Bottle:
    def __init__(self, device, name: str):
        self.name = name
        self._client = BleakClient(device, timeout=15)
        # macOS shares one link between programs, so replies to others arrive here too.
        # A random start keeps our ids apart; _received also checks the message type.
        self._ids = itertools.count(random.randrange(1, 2**31))
        self._lock = asyncio.Lock()
        self._waiting: tuple[int, str, asyncio.Future] | None = None
        self._buffer = b""

    @staticmethod
    async def scan(want: str | None = None, timeout: float = 15) -> dict:
        """Nearby bottles as {name: (device, signal dBm)}. Stops early once `want` is seen."""
        found, seen = {}, asyncio.Event()

        def advert(device, data):
            name = data.local_name or device.name or ""
            if name.upper().startswith("LARQ_"):
                found[name] = (device, data.rssi)
                if name == want:
                    seen.set()

        async with BleakScanner(advert):
            try:
                await asyncio.wait_for(seen.wait(), timeout)
            except TimeoutError:
                pass
        return found

    async def __aenter__(self):
        await self._client.connect()
        try:
            await self._client.start_notify(p.NUS_TX, self._received)
        except BaseException:
            await self._client.disconnect()
            raise
        return self

    async def __aexit__(self, *_):
        await self._client.disconnect()

    def _received(self, _, data: bytearray):
        if not self._waiting:
            return
        self._buffer += bytes(data)
        try:
            reply = p.response(self._buffer)
        except (p.ProtocolError, UnicodeDecodeError):
            return  # a partial message; the rest is in the next notification
        self._buffer = b""
        request_id, name, future = self._waiting
        if reply[0] == request_id and reply[2] in ("", f"ResponseGet{name}") and not future.done():
            future.set_result(reply)

    async def get(self, name: str, body: bytes = b"", timeout: float = 6) -> dict:
        async with self._lock:
            request_id = next(self._ids)
            future = asyncio.get_running_loop().create_future()
            self._buffer = b""
            self._waiting = (request_id, name, future)
            try:
                await self._client.write_gatt_char(
                    p.NUS_RX, p.request(request_id, name, body), response=True)
                _, code, _, fields = await asyncio.wait_for(future, timeout)
            finally:
                self._waiting = None
            if code != "SUCCESS":
                raise p.ProtocolError(f"{name}: {code}")
            return fields

    async def battery(self) -> int:
        return (await self._client.read_gatt_char(p.BATTERY))[0]
