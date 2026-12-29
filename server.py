"""Bluetooth Stream panel: BlueZ control, pairing agent and PCM streaming."""
import base64
import hmac
import ipaddress
import json
import os
import queue
import socket
import struct
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
PROPS = "org.freedesktop.DBus.Properties"
MANAGER = "org.freedesktop.DBus.ObjectManager"
AGENT_PATH = "/bluetoothstream/agent"
PAIR_SECONDS = 180
RETRY_SECONDS = 15
NAME_MAX = 40
CHUNK = 1920  # ~10 ms of 48 kHz stereo s16le
HCI = os.environ.get("ADAPTER") or "hci0"
PASSWORD = os.environ.get("PASSWORD", "")
EXTRA_HOSTS = os.environ.get("ALLOWED_HOSTS", "").lower().replace(",", " ").split()
SETUP_ERROR = "/run/setup-error"  # written by start.sh
HERE = os.path.dirname(os.path.abspath(__file__))

dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SystemBus()


class Rejected(dbus.DBusException):
    _dbus_error_name = "org.bluez.Error.Rejected"


class ApiError(Exception):
    pass


def objects(service, path="/"):
    return dbus.Interface(bus.get_object(service, path), MANAGER).GetManagedObjects(timeout=5)


def set_prop(path, iface, name, value):
    dbus.Interface(bus.get_object(BLUEZ, path), PROPS).Set(iface, name, value, timeout=10)


def block_radio(blocked):
    """Kernel-level switch (rfkill) for our adapter, so "off" means the radio is off."""
    try:
        for entry in os.listdir(f"/sys/class/bluetooth/{HCI}"):
            if entry.startswith("rfkill"):
                # struct rfkill_event: idx, type=2 (Bluetooth), op=2 (change), soft, hard
                with open("/dev/rfkill", "wb", buffering=0) as f:
                    f.write(struct.pack("=IBBBB", int(entry[6:]), 2, 2, int(blocked), 0))
    except OSError as e:
        print("rfkill:", e)


def look_like_headphones():
    """Set device class 0x240418. BlueZ picks 0x440418, which lacks the "Audio"
    service bit; some transmitters (UGREEN BT501) ignore receivers without it."""
    with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI) as s:
        s.bind((int(HCI.removeprefix("hci")),))
        s.send(struct.pack("<BHB", 1, 0x0C24, 3) + bytes([0x18, 0x04, 0x24]))


class Bluetooth:
    """All methods run on the GLib thread."""

    def __init__(self):
        self.pair_until = 0.0
        self.held = set()     # disconnected by hand: do not call these back
        self.calling = set()  # connection attempts in progress
        self.last_error = {}
        self.ready = False    # BlueZ is up and the agent is registered

    @property
    def pairing(self):
        return time.monotonic() < self.pair_until

    def adapter(self):
        if not self.ready:
            raise ApiError(setup_error() or "Bluetooth is starting…")
        path = "/org/bluez/" + HCI
        ifaces = objects(BLUEZ).get(path, {})
        if ADAPTER not in ifaces:
            raise ApiError(f"No Bluetooth adapter found ({HCI}). Plug one in or change ADAPTER in .env.")
        return path, ifaces[ADAPTER]

    def devices(self):
        return {str(i[DEVICE]["Address"]): (p, i[DEVICE])
                for p, i in objects(BLUEZ).items()
                if DEVICE in i and i[DEVICE]["Adapter"] == "/org/bluez/" + HCI}

    def device(self, address):
        try:
            return self.devices()[address]
        except KeyError:
            raise ApiError("Device not found") from None

    def state(self):
        _, a = self.adapter()
        left = max(0, round(self.pair_until - time.monotonic()))
        return {
            "power": bool(a["Powered"]),
            "name": str(a["Alias"]),
            "address": str(a["Address"]),
            "pairing": left,
            "audio": audio.info(),
            "devices": [
                {"address": addr, "name": str(d.get("Alias", addr)),
                 "connected": bool(d["Connected"]), "retry": addr not in self.held}
                for addr, (_, d) in sorted(self.devices().items()) if d["Paired"]
            ],
        }

    def rename(self, name):
        """BlueZ stores the name in the pairings volume, so it survives restarts."""
        name = name.strip()
        if not name or len(name) > NAME_MAX or not name.isprintable():
            raise ApiError(f"Name must be 1 to {NAME_MAX} characters")
        path, _ = self.adapter()
        set_prop(path, ADAPTER, "Alias", name)

    def power(self, on):
        path, _ = self.adapter()
        if not on:
            self.stop_pairing()
            set_prop(path, ADAPTER, "Powered", dbus.Boolean(False))
            block_radio(True)
            return
        block_radio(False)
        for attempt in range(10):  # BlueZ needs a moment to see the unblock
            try:
                set_prop(path, ADAPTER, "Powered", dbus.Boolean(True))
                return look_like_headphones()
            except dbus.DBusException:
                if attempt == 9:
                    raise
                time.sleep(0.3)

    def turn_on(self):
        """Power on and call paired devices: the UGREEN waits to be called."""
        self.held.clear()
        self.power(True)
        self.call_paired()

    def call_paired(self):
        """Call paired devices, unless one is already connected."""
        paired = {a: d for a, (_, d) in self.devices().items() if d["Paired"]}
        if any(d["Connected"] for d in paired.values()):
            return
        for address in paired:
            if address not in self.held:
                self.call(address)

    def retry(self):
        """GLib timer: keep calling while Bluetooth is on and nothing is connected."""
        try:
            if self.ready and self.adapter()[1]["Powered"] and not self.pairing:
                self.call_paired()
        except (ApiError, dbus.DBusException):
            pass  # the panel shows adapter problems
        return True

    def attach(self):
        """GLib timer: finish setup once BlueZ is running."""
        if not bus.name_has_owner(BLUEZ):
            return True
        try:
            manager = dbus.Interface(bus.get_object(BLUEZ, "/org/bluez"), "org.bluez.AgentManager1")
            manager.RegisterAgent(agent, "NoInputNoOutput")
            manager.RequestDefaultAgent(agent)
        except dbus.DBusException as e:
            print("agent:", e)
            return True
        self.ready = True
        try:
            self.power(False)  # always start switched off
        except (ApiError, dbus.DBusException) as e:
            print("adapter:", e)
        return False

    def start_pairing(self):
        path, a = self.adapter()
        if not a["Powered"]:
            self.power(True)
        set_prop(path, ADAPTER, "Pairable", dbus.Boolean(True))
        set_prop(path, ADAPTER, "Discoverable", dbus.Boolean(True))
        look_like_headphones()
        self.pair_until = time.monotonic() + PAIR_SECONDS

    def stop_pairing(self):
        self.pair_until = 0.0
        path, a = self.adapter()
        if a["Powered"]:
            set_prop(path, ADAPTER, "Discoverable", dbus.Boolean(False))
        set_prop(path, ADAPTER, "Pairable", dbus.Boolean(False))

    def on_paired(self, path):
        """The first device to pair wins: trust it and close the window."""
        if self.pairing:
            print("paired", path)
            set_prop(path, DEVICE, "Trusted", dbus.Boolean(True))
            self.stop_pairing()

    def connect(self, address):
        self.device(address)  # unknown address: report it
        self.held.discard(address)
        self.call(address)

    def call(self, address):
        if address in self.calling:
            return
        path, _ = self.device(address)

        def done(error=None):
            self.calling.discard(address)
            error = str(error) if error else None
            if error and error != self.last_error.get(address):  # log changes only
                print("connect failed:", address, error)
            self.last_error[address] = error

        self.calling.add(address)
        # Async: BlueZ can take many seconds, and the agent needs this thread.
        dbus.Interface(bus.get_object(BLUEZ, path), DEVICE).Connect(
            reply_handler=done, error_handler=done, timeout=30)

    def disconnect(self, address):
        path, _ = self.device(address)
        self.held.add(address)
        dbus.Interface(bus.get_object(BLUEZ, path), DEVICE).Disconnect(timeout=10)

    def forget(self, address):
        path, _ = self.device(address)
        adapter, _ = self.adapter()
        dbus.Interface(bus.get_object(BLUEZ, adapter), ADAPTER).RemoveDevice(path, timeout=10)

    def forget_all(self):
        for address in self.devices():
            self.forget(address)


class Agent(dbus.service.Object):
    """Says yes without a PIN, but only while the pairing window is open."""

    def check(self, device):
        if not bt.pairing:
            print("rejected", device)
            raise Rejected("pairing is closed")

    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Release(self):
        pass

    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Cancel(self):
        pass

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
    def RequestPinCode(self, device):
        self.check(device)
        return "0000"

    @dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
    def RequestConfirmation(self, device, passkey):
        self.check(device)

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="")
    def RequestAuthorization(self, device):
        self.check(device)

    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def AuthorizeService(self, device, uuid):
        # A new device asks for audio just after pairing closed the window, so
        # accept trusted devices too (only on_paired() makes a device trusted).
        props = dbus.Interface(bus.get_object(BLUEZ, device), PROPS)
        if not props.Get(DEVICE, "Trusted", timeout=5):
            self.check(device)


class Audio:
    """Reads the live Bluetooth PCM once and fans it out to every listener."""

    def __init__(self):
        self.lock = threading.Lock()
        self.listeners = set()
        self.path = None
        self.rate = 0
        self.proc = None
        self.last_data = 0.0

    def info(self):
        with self.lock:
            return {"ready": self.path is not None, "rate": self.rate,
                    "playing": time.monotonic() - self.last_data < 1,
                    "listeners": len(self.listeners)}

    def poll(self):
        """GLib timer: follow PCMs as devices come and go."""
        if not bus.name_has_owner("org.bluealsa"):
            return True
        try:
            found = None
            for path, ifaces in objects("org.bluealsa", "/org/bluealsa").items():
                pcm = ifaces.get("org.bluealsa.PCM1")
                if pcm and pcm["Mode"] == "source" and "A2DP" in str(pcm["Transport"]):
                    found = (str(path), int(pcm.get("Rate", pcm.get("Sampling", 0))),
                             int(pcm["Channels"]), int(pcm["Format"]))
                    break
        except dbus.DBusException as e:
            print("bluealsa:", e.get_dbus_name())
            found = None
        if found and found[2:] != (2, 0x8210):
            print("unsupported audio format", found)
            found = None
        current = (self.path, self.rate) if self.path else None
        if current != (found[:2] if found else None):
            self.close()
            if found:
                self.open(found[0], found[1])
        return True

    def open(self, path, rate):
        print("audio open", path, rate)
        tool = "bluealsactl" if os.path.exists("/usr/bin/bluealsactl") else "bluealsa-cli"
        proc = subprocess.Popen([tool, "open", path], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, bufsize=0)
        with self.lock:
            self.path, self.rate, self.proc = path, rate, proc
        threading.Thread(target=self.pump, args=(proc,), daemon=True).start()

    def close(self):
        with self.lock:
            proc, self.proc, self.path, self.rate = self.proc, None, None, 0
            for q in self.listeners:
                self.push(q, None)
            self.listeners.clear()
        if proc:
            print("audio closed")
            proc.terminate()

    @staticmethod
    def push(q, item):
        while True:
            try:
                return q.put_nowait(item)
            except queue.Full:  # slow listener: drop the oldest audio, not the newest
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass

    def pump(self, proc):
        rest = b""
        while data := proc.stdout.read(CHUNK):
            data = rest + data
            cut = len(data) - len(data) % 4  # keep whole stereo frames
            data, rest = data[:cut], data[cut:]
            if data:
                with self.lock:
                    self.last_data = time.monotonic()
                    for q in self.listeners:
                        self.push(q, data)
        proc.wait()
        with self.lock:
            if self.proc is proc:  # died by itself: let poll() reopen it
                self.proc = self.path = None
                self.rate = 0
                for q in self.listeners:
                    self.push(q, None)
                self.listeners.clear()

    def listen(self):
        with self.lock:
            if not self.path:
                return None, 0
            q = queue.Queue(maxsize=20)
            self.listeners.add(q)
            return q, self.rate

    def leave(self, q):
        with self.lock:
            self.listeners.discard(q)


def known_host(header):
    """Only answer to IP addresses and our own names (blocks DNS rebinding)."""
    host = (header or "").rsplit(":", 1)[0].strip("[]").lower()
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return (host in ("localhost", socket.gethostname().lower(), *EXTRA_HOSTS)
                or host.endswith((".local", ".ts.net")))


def setup_error():
    try:
        with open(SETUP_ERROR) as f:
            return f.read().strip()
    except OSError:
        return ""


def on_glib(fn, *args):
    """Run fn on the GLib thread and wait for its result."""
    done = queue.Queue()

    def run():
        try:
            done.put((True, fn(*args)))
        except Exception as e:  # handed back to the caller below
            done.put((False, e))
        return False

    GLib.idle_add(run)
    ok, value = done.get(timeout=30)
    if not ok:
        raise value
    return value


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body, kind="application/json", auth=False):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        if auth:
            self.send_header("WWW-Authenticate", 'Basic realm="Bluetooth Stream (any user name)"')
        self.end_headers()
        self.wfile.write(body)

    def guarded(self, fn, *args):
        try:
            return self.reply(200, on_glib(fn, *args) or {"ok": True})
        except ApiError as e:
            self.reply(409, {"error": str(e)})
        except dbus.DBusException as e:
            self.reply(502, {"error": e.get_dbus_message() or e.get_dbus_name()})
        except queue.Empty:
            self.reply(504, {"error": "Bluetooth did not answer"})

    def allowed(self):
        if not known_host(self.headers.get("Host")):
            self.reply(403, {"error": "Unknown host name. Add it to ALLOWED_HOSTS in .env."})
            return False
        if not PASSWORD:
            return True
        try:
            sent = base64.b64decode(self.headers.get("Authorization", "").removeprefix("Basic "))
        except ValueError:
            sent = b""
        if hmac.compare_digest(sent.partition(b":")[2], PASSWORD.encode()):
            return True
        time.sleep(1)  # slows down guessing
        self.reply(401, {"error": "Password needed"}, auth=True)
        return False

    def do_GET(self):
        if self.path == "/health":
            return self.reply(200, {"ok": True})
        if not self.allowed():
            return
        if self.path == "/":
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self.reply(200, f.read(), "text/html; charset=utf-8")
        if self.path == "/api/state":
            return self.guarded(bt.state)
        if self.path == "/stream":
            return self.stream()
        self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if not self.allowed():
            return
        # Other websites cannot set this header, so they cannot press buttons here.
        if self.headers.get("X-Bluetooth-Stream") != "1":
            return self.reply(403, {"error": "Missing X-Bluetooth-Stream header"})
        try:
            size = min(int(self.headers.get("Content-Length") or 0), 4096)
            body = json.loads(self.rfile.read(size) or b"{}")
            address = str(body.get("address", ""))
            name = str(body.get("name", ""))
        except (ValueError, AttributeError):
            return self.reply(400, {"error": "Bad request"})
        actions = {
            "/api/on": (bt.turn_on,), "/api/off": (bt.power, False),
            "/api/name": (bt.rename, name),
            "/api/pair": (bt.start_pairing,), "/api/pair-stop": (bt.stop_pairing,),
            "/api/connect": (bt.connect, address), "/api/disconnect": (bt.disconnect, address),
            "/api/forget": (bt.forget, address), "/api/forget-all": (bt.forget_all,),
        }
        if self.path not in actions:
            return self.reply(404, {"error": "Not found"})
        self.guarded(*actions[self.path])

    def stream(self):
        q, rate = audio.listen()
        if q is None:
            return self.reply(503, {"error": "No device connected"})
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Rate", str(rate))
            self.end_headers()
            while True:
                try:
                    data = q.get(timeout=5)
                except queue.Empty:
                    data = bytes(CHUNK)  # silence, so a closed listener is noticed
                if data is None:
                    break
                self.wfile.write(data)
        except OSError:
            pass
        finally:
            audio.leave(q)


def on_props(iface, changed, _invalidated, path=None):
    if iface == DEVICE and changed.get("Paired"):
        bt.on_paired(path)


bt = Bluetooth()
audio = Audio()
agent = Agent(bus, AGENT_PATH)


def main():
    bus.add_signal_receiver(on_props, "PropertiesChanged", PROPS, BLUEZ, path_keyword="path")
    GLib.timeout_add(500, bt.attach)
    GLib.timeout_add(1000, audio.poll)
    GLib.timeout_add_seconds(RETRY_SECONDS, bt.retry)
    addr = (os.environ.get("BIND") or "0.0.0.0", int(os.environ.get("PORT") or 8095))
    ThreadingHTTPServer.daemon_threads = True
    threading.Thread(target=ThreadingHTTPServer(addr, Handler).serve_forever, daemon=True).start()
    print("panel on %s:%d" % addr, "" if PASSWORD else "(no password: anyone who can reach it can use it)")
    GLib.MainLoop().run()


main()
