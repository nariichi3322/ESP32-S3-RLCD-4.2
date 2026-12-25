import asyncio
import sys
import unittest
from types import SimpleNamespace
from typing import Optional
from unittest.mock import AsyncMock, patch

from companion.codex_display import ble as ble_module
from companion.codex_display.ble import (
    BleCompanion,
    _characteristic_missing,
    _client_options,
    _enable_winrt_service_changed_retry,
)
from companion.codex_display.constants import (CLAUDE_DETAIL_UUID, CLAUDE_STATUS_UUID, STATUS_UUID,
                                               GEMINI_STATUS_UUID, GEMINI_3P_STATUS_UUID)


class FakeClient:
    def __init__(self):
        self.calls = []
        self.is_connected = True

    async def write_gatt_char(self, uuid, value, response):
        self.calls.append((uuid, value, response))


class Services:
    def __init__(self, present):
        self.present = present

    def get_characteristic(self, uuid):
        return object() if self.present else None


async def claude_payload():
    return b"claude"


class BleTests(unittest.IsolatedAsyncioTestCase):
    def test_characteristic_discovery_error_is_retryable(self):
        self.assertTrue(_characteristic_missing(
            RuntimeError("Characteristic 1234 was not found!")))
        self.assertFalse(_characteristic_missing(
            RuntimeError("Codex Display not found")))

    def test_windows_client_leaves_pairing_to_display_only_peripheral(self):
        callback = lambda _: None
        self.assertEqual(_client_options(callback), {
            "timeout": 60,
            "disconnected_callback": callback,
            "winrt": {"use_cached_services": False},
        })

    def test_enables_installed_winrt_service_changed_discovery_retry(self):
        class Backend:
            _retry_on_services_changed = False

        class Client:
            _backend = Backend()

        client = Client()
        self.assertTrue(_enable_winrt_service_changed_retry(client))
        self.assertTrue(client._backend._retry_on_services_changed)

    def test_service_changed_retry_is_safe_for_unknown_backend(self):
        self.assertFalse(_enable_winrt_service_changed_retry(object()))

    async def test_send_uses_only_status_write_with_response(self):
        async def payload():
            return b"status"

        client = FakeClient()
        await BleCompanion(payload)._send(client)
        self.assertEqual(client.calls, [(STATUS_UUID, b"status", True)])

    async def test_initial_send_waits_for_passkey_authentication(self):
        async def payload():
            return b"status"

        client = FakeClient()
        client.write_gatt_char = AsyncMock(side_effect=[
            RuntimeError("Protocol Error 0x05: Insufficient Authentication"),
            None,
        ])
        companion = BleCompanion(payload)
        with patch("companion.codex_display.ble.asyncio.sleep",
                   AsyncMock()) as sleep:
            await companion._send_after_authentication(client)
        self.assertEqual(client.write_gatt_char.await_count, 2)
        sleep.assert_awaited_once()

    async def test_late_codex_payload_waits_for_passkey_on_firmware_without_claude(self):
        changed = asyncio.Event()
        payloads = [None, b"codex", b"codex"]

        async def payload():
            changed.set()
            return payloads.pop(0)

        class Client(FakeClient):
            services = Services(False)

            def __init__(self, *_, **__):
                super().__init__()
                clients.append(self)

            async def connect(self):
                pass

            async def write_gatt_char(self, uuid, value, response):
                await super().write_gatt_char(uuid, value, response)
                if len(self.calls) == 1:
                    raise RuntimeError("Protocol Error 0x05: Insufficient Authentication")
                self.is_connected = False  # end of the test

        clients = []
        with patch.dict("sys.modules", bleak=SimpleNamespace(BleakClient=Client)), \
                patch("companion.codex_display.ble.PAIRING_RETRY_SECONDS", 0):
            await asyncio.wait_for(BleCompanion(
                payload, status_changed=changed, claude_provider=claude_payload,
            ).run_connection(object()), 5)
        self.assertEqual(clients[0].calls, [(STATUS_UUID, b"codex", True)] * 2)

    async def test_initial_send_does_not_hide_non_authentication_errors(self):
        async def payload():
            return b"status"

        client = FakeClient()
        client.write_gatt_char = AsyncMock(
            side_effect=RuntimeError("Characteristic not found"))
        with self.assertRaisesRegex(RuntimeError, "Characteristic not found"):
            await BleCompanion(payload)._send_after_authentication(client)

    async def test_missing_device_uses_bounded_reconnect_backoff(self):
        async def payload():
            return b"status"

        companion = BleCompanion(payload)
        companion.find_device = AsyncMock(return_value=None)
        with patch("companion.codex_display.ble.platform.system", return_value="Windows"), \
             patch("companion.codex_display.ble.asyncio.sleep",
                   AsyncMock(side_effect=asyncio.CancelledError)) as sleep:
            with self.assertRaises(asyncio.CancelledError):
                await companion.run_forever()
        sleep.assert_awaited_once_with(1.0)

    async def test_codex_then_claude_written_when_characteristic_present(self):
        async def payload():
            return b"codex"

        client = FakeClient()
        client.services = Services(True)
        companion = BleCompanion(payload, claude_provider=claude_payload)
        await companion._send_all(client)
        self.assertEqual(client.calls, [(STATUS_UUID, b"codex", True),
                                        (CLAUDE_STATUS_UUID, b"claude", True)])

    async def test_claude_is_skipped_until_its_first_scan_finishes(self):
        async def payload():
            return b"codex"

        client = FakeClient()
        client.services = Services(True)
        await BleCompanion(payload, claude_provider=AsyncMock(return_value=None))._send_all(client)
        self.assertEqual(client.calls, [(STATUS_UUID, b"codex", True)])

    async def test_missing_claude_characteristic_is_skipped_and_logged_once(self):
        async def payload():
            return b"codex"

        client = FakeClient()
        client.services = Services(False)
        companion = BleCompanion(payload, claude_provider=claude_payload)
        with self.assertLogs("companion.codex_display.ble", "INFO") as logs:
            await companion._send_all(client)
            await companion._send_all(client)
        self.assertEqual(client.calls, [(STATUS_UUID, b"codex", True)] * 2)
        self.assertEqual(len(logs.output), 1)

    async def test_claude_only_initial_write_retries_authentication(self):
        client = FakeClient()
        client.services = Services(True)
        client.write_gatt_char = AsyncMock(side_effect=[
            RuntimeError("Protocol Error 0x05: Insufficient Authentication"), None])
        companion = BleCompanion(None, claude_provider=claude_payload)
        with patch("companion.codex_display.ble.asyncio.sleep", AsyncMock()):
            await companion._send_after_authentication(client)
        self.assertEqual(client.write_gatt_char.await_count, 2)
        self.assertEqual(client.write_gatt_char.await_args.args[0], CLAUDE_STATUS_UUID)

    async def test_detail_absent_is_skipped_without_building(self):
        async def codex():
            return b"codex"

        class OlderServices:
            def get_characteristic(self, uuid):
                return None if uuid == CLAUDE_DETAIL_UUID else object()

        client = FakeClient()
        client.services = OlderServices()
        detail = AsyncMock(return_value=b"detail")
        await BleCompanion(codex, claude_provider=claude_payload,
                           claude_detail_provider=detail)._send_all(client)
        self.assertEqual(client.calls, [(STATUS_UUID, b"codex", True),
                                        (CLAUDE_STATUS_UUID, b"claude", True)])
        detail.assert_not_awaited()

    async def test_detail_is_rebuilt_after_existing_writes_each_time(self):
        async def codex():
            return b"codex"

        client = FakeClient()
        client.services = Services(True)
        detail = AsyncMock(side_effect=[b"detail-1", b"detail-2"])
        companion = BleCompanion(codex, claude_provider=claude_payload,
                                 claude_detail_provider=detail)
        await companion._send_all(client)
        await companion._send_all(client)
        self.assertEqual(client.calls, [(STATUS_UUID, b"codex", True),
                                        (CLAUDE_STATUS_UUID, b"claude", True),
                                        (CLAUDE_DETAIL_UUID, b"detail-1", True),
                                        (STATUS_UUID, b"codex", True),
                                        (CLAUDE_STATUS_UUID, b"claude", True),
                                        (CLAUDE_DETAIL_UUID, b"detail-2", True)])

    async def test_detail_build_and_write_errors_do_not_escape_or_expose_error_text(self):
        async def codex():
            return b"codex"

        for failure in ("build", "write"):
            with self.subTest(failure=failure):
                client = FakeClient()
                client.services = Services(True)
                detail = AsyncMock(side_effect=RuntimeError("private response") if failure == "build"
                                   else None, return_value=b"detail")
                if failure == "write":
                    original_write = client.write_gatt_char

                    async def fail_detail(uuid, value, response):
                        if uuid == CLAUDE_DETAIL_UUID:
                            raise RuntimeError("private response")
                        await original_write(uuid, value, response)

                    client.write_gatt_char = fail_detail
                companion = BleCompanion(codex, claude_provider=claude_payload,
                                         claude_detail_provider=detail)
                with self.assertLogs("companion.codex_display.ble", "WARNING") as logs:
                    await companion._send_all(client)
                self.assertEqual(client.calls, [(STATUS_UUID, b"codex", True),
                                                (CLAUDE_STATUS_UUID, b"claude", True)])
                self.assertNotIn("private response", " ".join(logs.output))

    async def test_gemini_optional_writes_and_failures(self):
        client = FakeClient()
        client.services = Services(True)
        provider = AsyncMock(side_effect=[b'one', b'two'])
        await BleCompanion(None, gemini_provider=provider)._send_all(client)
        self.assertEqual(client.calls, [(GEMINI_STATUS_UUID, b'one', True),
                                        (GEMINI_3P_STATUS_UUID, b'two', True)])
        client.calls.clear()
        client.services = Services(False)
        provider.reset_mock()
        await BleCompanion(None, gemini_provider=provider)._send_all(client)
        provider.assert_not_awaited()
        self.assertEqual(client.calls, [])
        client.services = Services(True)
        provider.side_effect = RuntimeError('private')
        with self.assertLogs('companion.codex_display.ble', 'WARNING') as logs:
            await BleCompanion(None, gemini_provider=provider)._send_all(client)
        self.assertNotIn('private', ' '.join(logs.output))


class FakeBleakClient:
    """Stands in for bleak.BleakClient inside run_connection; writes by 1-based index."""
    fail_writes: set = set()
    disconnect_release: Optional[asyncio.Event] = None
    disconnect_error: Optional[Exception] = None
    last = None

    def __init__(self, device, **kwargs):
        self.is_connected = True
        self.services = Services(True)
        self.writes = 0
        self.closed = False
        FakeBleakClient.last = self

    async def connect(self):
        pass

    async def write_gatt_char(self, uuid, value, response):
        self.writes += 1
        if self.writes in FakeBleakClient.fail_writes:
            raise asyncio.TimeoutError()

    async def disconnect(self):
        if FakeBleakClient.disconnect_release is not None:
            await FakeBleakClient.disconnect_release.wait()
        if FakeBleakClient.disconnect_error is not None:
            raise FakeBleakClient.disconnect_error
        self.closed = True
        self.is_connected = False


class RunConnectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeBleakClient.disconnect_error = None

    async def run_until_error(self, claude=False):
        async def payload():
            return b"status"

        companion = BleCompanion(payload, heartbeat_seconds=0.01,
                                 claude_provider=payload if claude else None)
        # A stub module keeps these tests independent of an installed bleak.
        with patch.dict(sys.modules, {"bleak": SimpleNamespace(BleakClient=FakeBleakClient)}):
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(companion.run_connection(object()), 5)
        return FakeBleakClient.last

    async def test_write_timeouts_keep_link_until_consecutive_limit(self):
        # Write 1 is the initial send; 2-3 time out, 4 succeeds and resets the count.
        FakeBleakClient.fail_writes, FakeBleakClient.disconnect_release = {2, 3, 5, 6, 7}, None
        with self.assertLogs("companion.codex_display.ble", "WARNING") as logs:
            client = await self.run_until_error()
        self.assertEqual(client.writes, 7)
        self.assertEqual(sum("keeping connection" in line for line in logs.output), 4)
        self.assertTrue(client.closed)

    async def test_a_successful_write_between_timeouts_resets_the_count(self):
        # Rounds write Codex then Claude; writes 1-2 are the initial send. Claude times
        # out in three rounds while Codex succeeds (counting rounds would drop the link
        # at write 8); writes 8, 9 and 10 are then three consecutive timeouts.
        FakeBleakClient.fail_writes, FakeBleakClient.disconnect_release = {4, 6, 8, 9, 10}, None
        with self.assertLogs("companion.codex_display.ble", "WARNING") as logs:
            client = await self.run_until_error(claude=True)
        self.assertEqual(client.writes, 10)
        self.assertEqual(sum("keeping connection" in line for line in logs.output), 4)

    async def test_disconnect_timeout_does_not_cancel_session_close(self):
        FakeBleakClient.fail_writes = {2, 3, 4}
        FakeBleakClient.disconnect_release = asyncio.Event()
        with patch("companion.codex_display.ble.DISCONNECT_TIMEOUT_SECONDS", 0.01), \
                self.assertLogs("companion.codex_display.ble", "WARNING") as logs:
            client = await self.run_until_error()
        self.assertTrue(any("BLE disconnect failed: TimeoutError()" in line
                            for line in logs.output))
        self.assertFalse(client.closed)
        self.assertEqual(len(ble_module._late_disconnects), 1)
        FakeBleakClient.disconnect_release.set()
        for _ in range(3):
            await asyncio.sleep(0)
        self.assertTrue(client.closed)
        self.assertEqual(len(ble_module._late_disconnects), 0)

    async def test_disconnect_failure_is_logged_once_whether_early_or_late(self):
        FakeBleakClient.fail_writes, FakeBleakClient.disconnect_release = {2, 3, 4}, None
        FakeBleakClient.disconnect_error = OSError()
        with self.assertLogs("companion.codex_display.ble", "WARNING") as logs:
            await self.run_until_error()
            await asyncio.sleep(0)
        failures = [line for line in logs.output if "disconnect failed" in line]
        self.assertEqual(failures, ["WARNING:companion.codex_display.ble:BLE disconnect failed: OSError()"])

        FakeBleakClient.disconnect_release = asyncio.Event()
        with patch("companion.codex_display.ble.DISCONNECT_TIMEOUT_SECONDS", 0.01), \
                self.assertLogs("companion.codex_display.ble", "WARNING") as logs:
            await self.run_until_error()
            FakeBleakClient.disconnect_release.set()
            for _ in range(3):
                await asyncio.sleep(0)
        self.assertIn("WARNING:companion.codex_display.ble:BLE disconnect failed late: OSError()",
                      logs.output)
