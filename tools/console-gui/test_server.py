"""Tests for the console GUI server, using a simulated Pico."""
import threading
import time
import unittest
from unittest import mock

import server


class FakePico:
    """Just enough of serial.Serial to behave like the PiCCANTE console."""
    join_works = True

    def __init__(self, *args, **kwargs):
        self.out, self.lock = b"", threading.Lock()
        self.joining_since = None
        self.unplugged = False
        self.in_waiting = 0
        self.dtr = False

    def write(self, data):
        cmd = data.decode().strip()
        with self.lock:
            self.out += (cmd + "\r").encode()
            if cmd.startswith("wifi connect"):
                self.out += b"Connecting to WiFi network: Home\n"
                self.joining_since = time.monotonic()
            elif cmd.startswith("wifi ap"):
                self.out += b"Starting AP with SSID: Home, Channel: 6\n"
            else:
                self.out += b"reply\n\n"

    def read(self, _size):
        time.sleep(0.01)
        if self.unplugged:
            raise server.serial.SerialException("unplugged")
        with self.lock:
            if self.joining_since is not None:
                self.out += b"."
                if FakePico.join_works and time.monotonic() - self.joining_since > 0.3:
                    self.joining_since = None
                    self.out += b"\nConnected to WiFi network: Home\n"
            data, self.out = self.out, b""
            return data

    def close(self):
        pass


def wait_for(condition, timeout=5):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        time.sleep(0.02)
    return condition()


class SerialLinkTest(unittest.TestCase):
    JOIN = {"action": "join", "ssid": "Home", "password": "s3cret pass"}

    def setUp(self):
        for patch in (mock.patch.object(server.serial, "Serial", FakePico),
                      mock.patch.object(server, "JOIN_TIMEOUT", 1)):
            patch.start()
            self.addCleanup(patch.stop)
        FakePico.join_works = True
        self.link = server.SerialLink("FAKE")
        self.assertTrue(wait_for(lambda: self.link.connected))
        self.events = self.link.subscribe()

    def shown(self):
        out = []
        while not self.events.empty():
            out.append(self.events.get())
        return str(out)

    def test_quiet_command_returns_reply(self):
        self.assertIn("reply", self.link.command("version", quiet=True))
        self.assertNotIn("reply", self.shown())

    def test_join_succeeds_and_hides_password(self):
        self.assertEqual(self.link.wifi(self.JOIN), {"ok": True})
        shown = self.shown()
        self.assertIn("Connected to WiFi network", shown)
        self.assertNotIn("s3cret", shown)

    def test_access_point_hides_password(self):
        req = {"action": "ap", "ssid": "Home", "password": "s3cretpass", "channel": 6}
        self.assertEqual(self.link.wifi(req), {"ok": True})
        self.assertNotIn("s3cret", self.shown())

    def test_failed_join_reports_stuck_until_replugged(self):
        FakePico.join_works = False
        self.assertEqual(self.link.wifi(self.JOIN), {"ok": False, "stuck": True})
        self.assertNotIn("s3cret", self.shown())
        with self.assertRaises(ConnectionError):
            self.link.command("version")
        self.link.ser.unplugged = True
        self.assertTrue(wait_for(lambda: self.link.connected and not self.link.stuck))
        self.assertIn("reply", self.link.command("version", quiet=True))

    def test_late_join_clears_stuck(self):
        FakePico.join_works = False
        self.link.wifi(self.JOIN)
        FakePico.join_works = True
        self.assertTrue(wait_for(lambda: not self.link.stuck))


class WifiCommandTest(unittest.TestCase):
    def test_builds_commands(self):
        self.assertEqual(server.wifi_command({"action": "ap", "ssid": "a", "password": "12345678", "channel": 6}),
                         "wifi ap a 12345678 6")
        self.assertEqual(server.wifi_command({"action": "join", "ssid": "a", "password": "1234 5678"}),
                         "wifi connect a 1234 5678")

    def test_rejects_bad_input(self):
        for bad in ({"ssid": "a b", "password": "12345678"}, {"ssid": "", "password": "12345678"},
                    {"ssid": "a", "password": "short"}, {"ssid": "a", "password": "1234\n5678"},
                    {"ssid": "a", "password": "1234 5678"},
                    {"ssid": "a", "password": "12345678", "channel": 14}):
            with self.subTest(bad), self.assertRaises(ValueError):
                server.wifi_command({"action": "ap", **bad})


if __name__ == "__main__":
    unittest.main()
