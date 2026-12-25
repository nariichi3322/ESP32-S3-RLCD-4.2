import asyncio
import logging
import platform
from collections.abc import Awaitable, Callable
from typing import Any, Optional

from .constants import (CLAUDE_DETAIL_UUID, CLAUDE_STATUS_UUID, DEVICE_NAME, SERVICE_UUID,
                        STATUS_UUID, GEMINI_STATUS_UUID, GEMINI_3P_STATUS_UUID)

logger = logging.getLogger(__name__)

PAIRING_WAIT_SECONDS = 75.0
PAIRING_RETRY_SECONDS = 1.0
FAST_GATT_RETRY_SECONDS = 1.0
FAST_GATT_RETRY_ATTEMPTS = 3
POST_LINK_REFRESH_TIMEOUT_SECONDS = 10.0
MAX_CONSECUTIVE_WRITE_TIMEOUTS = 3
DISCONNECT_TIMEOUT_SECONDS = 5.0


def _characteristic_missing(error: Exception) -> bool:
    message = str(error).lower()
    return "characteristic" in message and "not found" in message


def _log_late_disconnect_error(task: "asyncio.Future[None]") -> None:
    # A disconnect that outlives its wait can still fail while closing the
    # WinRT session; that failure is what leaves Windows holding the link.
    if not task.cancelled() and task.exception() is not None:
        error = task.exception()
        logger.warning("BLE disconnect failed late: %s", str(error) or repr(error))


def _client_options(disconnected_callback: Callable[[Any], None]) -> dict:
    # The ESP32 initiates display-only SMP after connecting. Do not ask
    # Bleak/WinRT to pair first: Bleak 1.x uses a confirm-only ceremony and can
    # fall back to an encrypted-but-unauthenticated bond on Windows.
    return {
        "timeout": 60,
        "disconnected_callback": disconnected_callback,
        # Firmware updates can change characteristic handles while Windows
        # retains the bonded device's old GATT database. Always rediscover the
        # live attribute table instead of accepting that stale cache.
        "winrt": {"use_cached_services": False},
    }


def _enable_winrt_service_changed_retry(client: Any) -> bool:
    """Make Bleak repeat discovery when Windows reports Service Changed.

    Bleak's WinRT backend already contains the required race-safe discovery
    path, but the installed release leaves it disabled.  Keep this guarded so
    a future Bleak release or a non-WinRT test client remains compatible.
    """
    backend = getattr(client, "_backend", None)
    if backend is None or not hasattr(backend, "_retry_on_services_changed"):
        return False
    backend._retry_on_services_changed = True
    return True


class BleCompanion:
    """Windows-only, one-way status client; no command characteristic exists."""

    def __init__(self, snapshot_provider: Optional[Callable[[], Awaitable[bytes]]],
                 request_refresh: Optional[Callable[[], Awaitable[None]]] = None,
                 device_name: str = DEVICE_NAME, heartbeat_seconds: float = 15.0,
                 status_changed: Optional[asyncio.Event] = None,
                 initial_snapshot_provider: Optional[
                     Callable[[], Awaitable[bytes]]] = None,
                 claude_provider: Optional[Callable[[], Awaitable[bytes]]] = None,
                 claude_detail_provider: Optional[Callable[[], Awaitable[bytes]]] = None,
                 gemini_provider: Optional[Callable[[int], Awaitable[bytes]]] = None) -> None:
        # snapshot_provider None = Claude-only mode (Codex unavailable).
        self.gemini_provider = gemini_provider
        self.gemini_available = False
        self._gemini_skip_logged = False
        self._gemini_error_logged = None
        self.claude_provider = claude_provider
        self.claude_detail_provider = claude_detail_provider
        self._claude_detail_error_logged: Optional[str] = None
        self.snapshot_provider = snapshot_provider
        self.initial_snapshot_provider = (initial_snapshot_provider or
                                          snapshot_provider)
        self.request_refresh = request_refresh
        self.device_name = device_name
        self.heartbeat_seconds = heartbeat_seconds
        self.status_changed = status_changed
        self.connected_event = asyncio.Event()
        self._claude_skip_logged = False
        self._write_timeouts = 0

    async def find_device(self):
        from bleak import BleakScanner
        return await BleakScanner.find_device_by_filter(
            lambda device, advertisement: (
                (device.name or "") == self.device_name or
                SERVICE_UUID.lower() in [uuid.lower() for uuid in advertisement.service_uuids]
            ), timeout=10.0, service_uuids=[SERVICE_UUID])

    async def run_connection(self, device) -> None:
        from bleak import BleakClient
        disconnected = asyncio.Event()

        def on_disconnect(_: Any) -> None:
            self.connected_event.clear()
            disconnected.set()

        self._claude_skip_logged = False
        self._write_timeouts = 0
        client = BleakClient(device, **_client_options(on_disconnect))
        _enable_winrt_service_changed_retry(client)
        try:
            await client.connect()
            if self.gemini_provider is not None:
                try:
                    services = getattr(client, "services", None)
                    self.gemini_available = bool(
                        services and services.get_characteristic(GEMINI_STATUS_UUID))
                except Exception as error:
                    logger.warning("Gemini discovery failed (%s)", type(error).__name__)
            await self._send_after_authentication(client)
            self.connected_event.set()
            logger.info("Codex Display LINKED")
            if self.request_refresh is not None:
                try:
                    await asyncio.wait_for(self.request_refresh(),
                                           POST_LINK_REFRESH_TIMEOUT_SECONDS)
                    await self._send_all(client)
                except asyncio.TimeoutError:
                    if self._write_timeouts >= MAX_CONSECUTIVE_WRITE_TIMEOUTS:
                        raise
                    logger.warning("Post-link Codex refresh timed out; keeping BLE connected")
                except Exception:
                    logger.exception("Post-link Codex refresh failed; keeping cached BLE data")
            while client.is_connected and not disconnected.is_set():
                if self.status_changed is None:
                    try:
                        await asyncio.wait_for(disconnected.wait(), self.heartbeat_seconds)
                        break
                    except asyncio.TimeoutError:
                        pass
                else:
                    changed = asyncio.create_task(self.status_changed.wait())
                    lost = asyncio.create_task(disconnected.wait())
                    done, pending = await asyncio.wait(
                        [changed, lost], timeout=self.heartbeat_seconds,
                        return_when=asyncio.FIRST_COMPLETED)
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    if lost in done:
                        break
                    self.status_changed.clear()
                try:
                    await self._send_all(client)
                except asyncio.TimeoutError:
                    # A busy host can miss the 10 s write deadline while the link
                    # is still up; tearing it down then only loses a healthy link.
                    if (self._write_timeouts >= MAX_CONSECUTIVE_WRITE_TIMEOUTS or
                            not client.is_connected):
                        raise
                    logger.warning("BLE write timed out (%d/%d); keeping connection",
                                   self._write_timeouts, MAX_CONSECUTIVE_WRITE_TIMEOUTS)
        finally:
            self.connected_event.clear()
            self.gemini_available = False
            if client.is_connected:
                # Shielded: a timeout must not cancel Bleak's disconnect before it
                # closes the WinRT GATT session, or Windows keeps the link and the
                # display never advertises again until this process exits.
                disconnecting = asyncio.ensure_future(client.disconnect())
                try:
                    await asyncio.wait_for(asyncio.shield(disconnecting),
                                           DISCONNECT_TIMEOUT_SECONDS)
                except Exception as error:
                    logger.warning("BLE disconnect failed: %s", str(error) or repr(error))
                finally:
                    if not disconnecting.done():
                        disconnecting.add_done_callback(_log_late_disconnect_error)

    async def _send(self, client: Any,
                    provider: Optional[Callable[[], Awaitable[bytes]]] = None) -> None:
        snapshot_provider = provider or self.snapshot_provider
        await self._write(client, STATUS_UUID, await snapshot_provider())

    async def _write(self, client: Any, uuid: str, payload: bytes) -> None:
        """Write with response; count consecutive timeouts across all characteristics.

        Claude detail and Gemini writes swallow their own errors, so their timeouts
        only count toward the limit; the link drops on a Codex or Claude status
        timeout once the count reaches it.
        """
        try:
            await asyncio.wait_for(client.write_gatt_char(uuid, payload, response=True), 10)
        except asyncio.TimeoutError:
            self._write_timeouts += 1
            raise
        self._write_timeouts = 0

    async def _send_claude(self, client: Any) -> None:
        if self.claude_provider is None:
            return
        services = getattr(client, "services", None)
        if services is None or services.get_characteristic(CLAUDE_STATUS_UUID) is None:
            # Older firmware has no Claude characteristic; keep the Codex link alone.
            if not self._claude_skip_logged:
                logger.info("Display firmware has no Claude characteristic; skipping Claude status")
                self._claude_skip_logged = True
            return
        try:
            payload = await self.claude_provider()
        except Exception:
            # Bad local Claude data must never tear down the shared Codex link.
            logger.exception("Claude snapshot failed; skipping Claude status")
            return
        await self._write(client, CLAUDE_STATUS_UUID, payload)

    async def _send_claude_detail(self, client: Any) -> None:
        if self.claude_detail_provider is None:
            return
        try:
            services = getattr(client, "services", None)
            if services is None or services.get_characteristic(CLAUDE_DETAIL_UUID) is None:
                return
            payload = await self.claude_detail_provider()
            await self._write(client, CLAUDE_DETAIL_UUID, payload)
        except Exception as error:
            # Heartbeats retry every few seconds; log each failure kind once.
            if type(error).__name__ != self._claude_detail_error_logged:
                logger.warning("Claude detail send failed (%s)", type(error).__name__)
                self._claude_detail_error_logged = type(error).__name__
            return
        self._claude_detail_error_logged = None

    async def _send_gemini(self, client: Any) -> None:
        if self.gemini_provider is None:
            return
        try:
            services = getattr(client, "services", None)
            if services is None or services.get_characteristic(GEMINI_STATUS_UUID) is None:
                if not self._gemini_skip_logged:
                    logger.info("Display firmware has no Gemini characteristic; skipping Gemini status")
                    self._gemini_skip_logged = True
                return
        except Exception as error:
            if type(error).__name__ != self._gemini_error_logged:
                logger.warning("Gemini send failed (%s)", type(error).__name__)
                self._gemini_error_logged = type(error).__name__
            return
        for index, uuid in enumerate((GEMINI_STATUS_UUID, GEMINI_3P_STATUS_UUID)):
            try:
                if services.get_characteristic(uuid) is None:
                    continue
                payload = await self.gemini_provider(index)
                await self._write(client, uuid, payload)
            except Exception as error:
                if type(error).__name__ != self._gemini_error_logged:
                    logger.warning("Gemini send failed (%s)", type(error).__name__)
                    self._gemini_error_logged = type(error).__name__

    async def _send_all(self, client: Any, initial: bool = False) -> None:
        if self.snapshot_provider is not None:
            await self._send(client, self.initial_snapshot_provider if initial else None)
        await self._send_claude(client)
        await self._send_claude_detail(client)
        await self._send_gemini(client)

    async def _send_after_authentication(self, client: Any) -> None:
        """Keep the BLE link alive while Windows completes passkey pairing."""
        deadline = asyncio.get_running_loop().time() + PAIRING_WAIT_SECONDS
        waiting_logged = False
        while True:
            try:
                await self._send_all(client, initial=True)
                return
            except Exception as error:
                message = str(error).lower()
                authentication_pending = (
                    "insufficient authentication" in message or
                    "protocol error 0x05" in message)
                remaining = deadline - asyncio.get_running_loop().time()
                if (not authentication_pending or not client.is_connected or
                        remaining <= 0):
                    raise
                if not waiting_logged:
                    logger.info(
                        "Waiting for Bluetooth passkey authentication...")
                    waiting_logged = True
                await asyncio.sleep(min(PAIRING_RETRY_SECONDS, remaining))

    async def run_forever(self) -> None:
        if platform.system() != "Windows":
            raise RuntimeError("Codex Usage companion supports Windows only")
        backoff = 1.0
        while True:
            device_found = False
            try:
                logger.info("Scanning for %s...", self.device_name)
                device = await self.find_device()
                if device is None:
                    raise RuntimeError("Codex Display not found")
                device_found = True
                backoff = 1.0
                for attempt in range(FAST_GATT_RETRY_ATTEMPTS):
                    try:
                        await self.run_connection(device)
                        break
                    except Exception as error:
                        if (not _characteristic_missing(error) or
                                attempt + 1 >= FAST_GATT_RETRY_ATTEMPTS):
                            raise
                        logger.info("GATT status characteristic unavailable; fast retry %d/%d",
                                    attempt + 2, FAST_GATT_RETRY_ATTEMPTS)
                        await asyncio.sleep(FAST_GATT_RETRY_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.connected_event.clear()
                # TimeoutError() has an empty message; repr keeps its type in the log.
                logger.warning("BLE connection interrupted: %s", str(error) or repr(error))
            await asyncio.sleep(backoff)
            if not device_found:
                backoff = min(backoff * 2.0, 60.0)
