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
            if name.upper().startswith("LARQ_"):  # the name the bottle itself broadcasts
                found[name] = (device, data.rssi)
                if name == want:
                    seen.set()

        async with BleakScanner(advert):
            try:
                await asyncio.wait_for(seen.wait(), timeout)
            except TimeoutError:
                pass
        return found

    # macOS can leave any of these calls waiting forever when the bottle goes away or the
    # computer sleeps, so every one has a time limit.
    async def __aenter__(self):
        try:
            await asyncio.wait_for(self._client.connect(), 20)
            await asyncio.wait_for(self._client.start_notify(p.NUS_TX, self._received), 10)
        except BaseException:
            await self._close()
            raise
        return self

    async def __aexit__(self, *_):
        await self._close()

    async def _close(self):
        try:
            await asyncio.wait_for(self._client.disconnect(), 5)
        except Exception:
            pass  # already gone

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
                async with asyncio.timeout(timeout):
                    await self._client.write_gatt_char(
                        p.NUS_RX, p.request(request_id, name, body), response=True)
                    _, code, _, fields = await future
            finally:
                self._waiting = None
            if code != "SUCCESS":
                raise p.ProtocolError(f"{name}: {code}")
            return fields

    async def battery(self) -> int:
        return (await asyncio.wait_for(self._client.read_gatt_char(p.BATTERY), 6))[0]
