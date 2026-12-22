#!/usr/bin/env python3
"""Local web GUI for the PiCCANTE command console.

Holds the PiCCANTE command port (USB interface 0, e.g. COM12) open and serves a page at
http://127.0.0.1:8765 with a live terminal plus controls for the CAN buses and settings.
Reconnects by itself when the Pico restarts (reset, set_num_busses, unplug).

    python server.py                 # find the PiCCANTE command port automatically
    python server.py --port COM12    # or name it
    python server.py --http-port 9000
"""
import argparse
import json
import queue
import re
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import serial
import serial.tools.list_ports

HERE = Path(__file__).resolve().parent
PICCANTE_VID, PICCANTE_PID = 0x2E8A, 0x000A


def find_command_port():
    """The PiCCANTE command/GVRET port is USB interface 0 (location ends in x.0)."""
    ports = [p for p in serial.tools.list_ports.comports()
             if p.vid == PICCANTE_VID and p.pid == PICCANTE_PID]
    for p in ports:
        if (p.location or "").endswith(".0"):
            return p.device
    return ports[0].device if ports else None


JOIN_TIMEOUT = 45                             # the firmware itself gives up after 30 s
JOIN_DONE = re.compile(r"(Connected to|Failed to connect to) WiFi network|Error:|Cancelled")


def wifi_command(req):
    """Build a wifi console line, or raise ValueError with a message for the user."""
    action = req.get("action")
    ssid, password = str(req.get("ssid", "")), str(req.get("password", ""))
    if action not in ("ap", "join"):
        raise ValueError("Unknown Wi-Fi action")
    if not 1 <= len(ssid.encode()) <= 32:
        raise ValueError("The network name must be 1 to 32 characters")
    if not ssid.isprintable() or " " in ssid:
        raise ValueError("PiCCANTE can't use network names that contain spaces")
    if not 8 <= len(password) <= 63 or not all(" " <= c <= "~" for c in password):
        raise ValueError("The password must be 8 to 63 plain characters (WPA2)")
    if action == "join":
        return f"wifi connect {ssid} {password}"
    if " " in password:
        raise ValueError("PiCCANTE can't use access point passwords that contain spaces")
    channel = int(req.get("channel") or 1)
    if not 1 <= channel <= 13:
        raise ValueError("The channel must be 1 to 13")
    return f"wifi ap {ssid} {password} {channel}"


class SerialLink:
    """Owns the serial port: a reader thread fans output out to browser streams."""

    def __init__(self, port=None):
        self.fixed_port = port
        self.port_name = None
        self.ser = None
        self.lock = threading.Lock()          # one command at a time
        self.subscribers = set()
        self.sub_lock = threading.Lock()
        self.capture = None                   # list collecting output for a quiet command
        self.last_rx = 0.0
        self.stuck = False                    # console blocked by a failed Wi-Fi join
        self.tail = ""
        threading.Thread(target=self._run, daemon=True).start()

    # ---- browser streams -------------------------------------------------------------
    def subscribe(self):
        q = queue.Queue(maxsize=1000)
        with self.sub_lock:
            self.subscribers.add(q)
        return q

    def unsubscribe(self, q):
        with self.sub_lock:
            self.subscribers.discard(q)

    def publish(self, kind, data):
        with self.sub_lock:
            for q in list(self.subscribers):
                try:
                    q.put_nowait((kind, data))
                except queue.Full:
                    pass

    # ---- connection ------------------------------------------------------------------
    @property
    def connected(self):
        return self.ser is not None

    def _run(self):
        while True:
            if self.ser is None:
                name = self.fixed_port or find_command_port()
                if name:
                    try:
                        s = serial.Serial(name, 115200, timeout=0.05, write_timeout=2)
                        s.dtr = True
                        self.stuck, self.tail = False, ""
                        self.ser, self.port_name = s, name
                        self.publish("status", self.state())
                    except serial.SerialException:
                        pass
                if self.ser is None:
                    time.sleep(1)
                    continue
            ser = self.ser
            if ser is None:                   # dropped by a failed write
                continue
            try:
                data = ser.read(ser.in_waiting or 1)
            except (serial.SerialException, OSError, TypeError, AttributeError):
                self._drop()
                continue
            if data:
                text = data.decode("utf-8", errors="replace")
                self.last_rx = time.monotonic()
                cap = self.capture
                if self.stuck:                # endless progress dots until it joins or restarts
                    self.tail = (self.tail + text)[-400:]
                    if JOIN_DONE.search(self.tail):
                        self.stuck = False
                        self.publish("status", self.state())
                elif cap is not None:
                    cap.append(text)
                else:
                    self.publish("data", text)

    def _drop(self):
        ser, self.ser = self.ser, None
        if ser is None:
            return
        try:
            ser.close()
        except Exception:
            pass
        self.publish("status", self.state())

    def state(self):
        return {"connected": self.connected, "port": self.port_name, "stuck": self.stuck}

    # ---- commands --------------------------------------------------------------------
    def command(self, cmd, quiet=False, idle=0.35, limit=3.0, until=None):
        """Send one console line. quiet=True collects the reply instead of streaming it."""
        with self.lock:
            if self.ser is None:
                raise ConnectionError("PiCCANTE is not connected")
            if self.stuck:
                raise ConnectionError("The Pico is still trying to join Wi-Fi. Unplug it and plug it back in")
            buf = [] if quiet else None
            self.capture = buf
            start = time.monotonic()
            self.last_rx = 0.0
            try:
                self.ser.write((cmd + "\r\n").encode())
            except (serial.SerialException, OSError):
                self.capture = None
                self._drop()
                raise ConnectionError("PiCCANTE disconnected")
            # wait until the reply goes quiet (or the device drops off USB)
            while time.monotonic() - start < limit and self.ser is not None:
                time.sleep(0.03)
                if until is not None:
                    if until.search("".join(buf)[-400:]):
                        time.sleep(0.2)
                        break
                    continue
                if self.last_rx and time.monotonic() - self.last_rx > idle:
                    break
            else:
                if until is not None and self.ser is not None:
                    self.stuck, self.tail = True, ""
                    self.publish("status", self.state())
            self.capture = None
            return "".join(buf) if buf is not None else ""

    def wifi(self, req):
        """Start the access point or join a network without showing the password anywhere."""
        cmd = wifi_command(req)
        password = str(req["password"])
        join = req["action"] == "join"
        if req.get("stop_first"):             # the firmware doesn't shut its AP down cleanly itself
            self.command("wifi disable")
        self.publish("sent", cmd.replace(" " + password, " ********", 1) + "\n")
        if join:
            out = self.command(cmd, quiet=True, limit=JOIN_TIMEOUT, until=JOIN_DONE)
        else:
            out = self.command(cmd, quiet=True, idle=1.0, limit=8)
        out = out.replace("\r", "\n")
        if out.startswith(cmd):               # console echo
            out = out[len(cmd):]
        out = re.sub(r"\n?\.[.\n]*", "\n", out.replace(password, "********")) if join else \
            out.replace(password, "********")
        self.publish("data", out.strip("\n") + "\n\n")
        if self.stuck:
            return {"ok": False, "stuck": True}
        if self.ser is None:
            raise ConnectionError("PiCCANTE disconnected")
        ok = ("Connected to WiFi network" if join else "Starting AP") in out
        return {"ok": ok}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False               # on Windows, reuse would let two copies share the port


class Handler(BaseHTTPRequestHandler):
    link: SerialLink = None
    allowed_hosts = set()

    def log_message(self, *args):
        pass

    def _origin_ok(self):
        # Only answer this page: blocks other websites from driving the device via localhost.
        if self.headers.get("Host") not in self.allowed_hosts:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin.split("://", 1)[-1] in self.allowed_hosts

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._origin_ok():
            return self._json(403, {"error": "forbidden"})
        if self.path in ("/", "/index.html"):
            body = (HERE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/state":
            self._json(200, self.link.state())
        elif self.path == "/api/events":
            self._events()
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._origin_ok():
            return self._json(403, {"error": "forbidden"})
        if self.path not in ("/api/cmd", "/api/wifi"):
            return self._json(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length", 0))
            req = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/wifi":
                try:
                    wifi_command(req)
                except (ValueError, TypeError) as e:
                    return self._json(400, {"error": str(e)})
                return self._json(200, self.link.wifi(req))
            cmd = str(req.get("cmd", "")).replace("\r", "").replace("\n", "")[:200]
            out = self.link.command(cmd, quiet=bool(req.get("quiet")))
            self._json(200, {"output": out})
        except ConnectionError as e:
            self._json(503, {"error": str(e)})
        except (ValueError, json.JSONDecodeError):
            self._json(400, {"error": "bad request"})

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        q = self.link.subscribe()
        try:
            self._send_event("status", self.link.state())
            while True:
                try:
                    kind, data = q.get(timeout=15)
                    self._send_event(kind, data)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.link.unsubscribe(q)

    def _send_event(self, kind, data):
        self.wfile.write(f"event: {kind}\ndata: {json.dumps(data)}\n\n".encode())
        self.wfile.flush()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", help="serial port of the PiCCANTE command console (default: auto)")
    ap.add_argument("--http-port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    Handler.allowed_hosts = {f"127.0.0.1:{args.http_port}", f"localhost:{args.http_port}"}
    url = f"http://127.0.0.1:{args.http_port}/"
    try:
        srv = Server(("127.0.0.1", args.http_port), Handler)
    except OSError:
        print(f"Port {args.http_port} is in use; the console may already be running. Opening {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return
    Handler.link = SerialLink(args.port)
    print(f"PiCCANTE console GUI on {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, (url,)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
