"""A Bluetooth connection to the cap. One request in flight at a time: it drops overlaps."""

import asyncio
import itertools

from bleak import BleakClient, BleakScanner

from . import protocol as p


class Bottle:
    def __init__(self, device, on_battery=None, on_disconnect=None):
        self.name = device.name
        self._on_battery = on_battery
        self._client = BleakClient(
            device, timeout=15, disconnected_callback=lambda _: on_disconnect and on_disconnect())
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()
        self._waiting: tuple[int, asyncio.Future] | None = None
        self._buffer = b""

    @staticmethod
    async def find(timeout: float = 15):
        return await BleakScanner.find_device_by_filter(
            lambda d, a: (a.local_name or d.name or "").upper().startswith("LARQ_"), timeout=timeout)

    async def __aenter__(self):
        await self._client.connect()
        try:
            await self._client.start_notify(p.NUS_TX, self._received)
            if self._on_battery:
                await self._client.start_notify(p.BATTERY, lambda _, b: self._on_battery(b[0]))
        except BaseException:
            await self._client.disconnect()
            raise
        return self

    async def __aexit__(self, *_):
        await self._client.disconnect()

    @property
    def connected(self) -> bool:
        return self._client.is_connected

    def _received(self, _, data: bytearray):
        if not self._waiting:
            return
        self._buffer += bytes(data)
        try:
            reply = p.response(self._buffer)
        except (p.ProtocolError, UnicodeDecodeError):
            return  # a partial message; the rest is in the next notification
        self._buffer = b""
        request_id, future = self._waiting
        if reply[0] == request_id and not future.done():
            future.set_result(reply)

    async def get(self, name: str, body: bytes = b"", timeout: float = 6) -> dict:
        async with self._lock:
            request_id = next(self._ids)
            future = asyncio.get_running_loop().create_future()
            self._buffer = b""
            self._waiting = (request_id, future)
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
