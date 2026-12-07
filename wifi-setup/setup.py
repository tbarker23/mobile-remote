
import sys as _logging_sys
import logging as _remote_logging
from pathlib import Path as _LoggingPath

_logging_sys.path.insert(
    0, str(_LoggingPath(__file__).resolve().parent.parent)
)

from remote_logging import RequestFilter

_remote_logging.getLogger("werkzeug").addFilter(RequestFilter())

import os
import time
import html
import threading
import subprocess
import http.client

from flask import Flask, request, Response

app = Flask(__name__)

INTERFACE = "wlan0"
HOTSPOT = "MobileRemote-Setup"
HOTSPOT_PASSWORD = "MobileRemote123"
PROFILE = "mobile-remote-setup"

LOCK = threading.Lock()
SUBMIT_LOCK = threading.Lock()
CONNECTING = False
LAST_ERROR = ""
NETWORK_CACHE = []


def nm(*args, timeout=30):
    return subprocess.run(
        ["nmcli", *args],
        capture_output=True,
        text=True,
        timeout=timeout
    )


def connected():
    result = nm(
        "-g", "GENERAL.STATE",
        "device", "show", INTERFACE
    )

    active = nm(
        "-g", "GENERAL.CONNECTION",
        "device", "show", INTERFACE
    )

    return (
        result.stdout.startswith("100")
        and active.stdout.strip() != PROFILE
    )


def hotspot_active():
    result = nm(
        "-g", "GENERAL.CONNECTION",
        "device", "show", INTERFACE
    )

    return result.stdout.strip() == PROFILE


def start_hotspot():
    if hotspot_active():
        return

    scan_networks()

    if connected():
        return

    print("Starting WPA2 setup hotspot", flush=True)

    nm("connection", "delete", PROFILE)

    result = nm(
        "connection", "add",
        "type", "wifi",
        "ifname", INTERFACE,
        "con-name", PROFILE,
        "ssid", HOTSPOT,
        "connection.autoconnect", "no",
        "802-11-wireless.mode", "ap",
        "802-11-wireless.band", "bg",
        "802-11-wireless.channel", "6",
        "802-11-wireless.powersave", "2",
        "802-11-wireless-security.key-mgmt", "wpa-psk",
        "802-11-wireless-security.proto", "rsn",
        "802-11-wireless-security.pairwise", "ccmp",
        "802-11-wireless-security.group", "ccmp",
        "802-11-wireless-security.pmf", "1",
        "802-11-wireless-security.psk", HOTSPOT_PASSWORD,
        "ipv4.method", "shared",
        "ipv4.addresses", "10.42.0.1/24",
        "ipv6.method", "disabled"
    )

    if result.returncode:
        print(result.stderr, flush=True)
        return

    result = nm(
        "--wait", "30",
        "connection", "up", PROFILE,
        timeout=40
    )

    if result.returncode:
        print(result.stderr, flush=True)
    else:
        print("Setup hotspot ready", flush=True)


def monitor():
    failures = 0

    while True:
        try:
            with LOCK:
                if connected() or hotspot_active():
                    failures = 0
                else:
                    failures += 1

                    if failures >= 6:
                        start_hotspot()
                        failures = 0

        except Exception as exc:
            print(str(exc), flush=True)

        time.sleep(10)


def target_connected(ssid):
    if not connected():
        return False

    result = nm(
        "-t", "--escape", "no",
        "-f", "ACTIVE,SSID",
        "device", "wifi", "list",
        "ifname", INTERFACE,
        "--rescan", "no"
    )

    if "yes:" + ssid not in result.stdout.splitlines():
        return False

    ip = nm(
        "-g", "IP4.ADDRESS",
        "device", "show", INTERFACE
    ).stdout.strip()

    return bool(ip) and not ip.startswith("10.42.0.")


def wait_connected(ssid, seconds=20):
    deadline = time.monotonic() + seconds

    while time.monotonic() < deadline:
        if target_connected(ssid):
            return True
        time.sleep(2)

    return False


def scan_networks():
    global NETWORK_CACHE

    try:
        result = nm(
            "-t", "--escape", "no",
            "-f", "SSID",
            "device", "wifi", "list",
            "ifname", INTERFACE,
            "--rescan", "yes",
            timeout=20
        )

        networks = sorted(set(
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip()
            and line.strip() != HOTSPOT
        ))

        if networks:
            NETWORK_CACHE = networks

    except Exception:
        pass


def connect_wifi(ssid, password):
    global CONNECTING, LAST_ERROR

    try:
        with LOCK:
            time.sleep(3)

            if target_connected(ssid):
                return

            nm("connection", "down", PROFILE)
            time.sleep(3)

            # Reuse a successful automatic connection.
            if wait_connected(ssid, 8):
                LAST_ERROR = ""
                print("Wi-Fi connected", flush=True)
                return

            scan_networks()

            # Create a dedicated infrastructure profile.
            import uuid
            profile = "MobileRemote-" + uuid.uuid4().hex[:12]

            args = [
                "connection", "add",
                "type", "wifi",
                "ifname", INTERFACE,
                "con-name", profile,
                "ssid", ssid,
                "connection.autoconnect", "no",
                "802-11-wireless.mode", "infrastructure",
                "802-11-wireless.powersave", "2",
                "ipv4.method", "auto"
            ]

            if password:
                args += [
                    "802-11-wireless-security.key-mgmt",
                    "wpa-psk",
                    "802-11-wireless-security.psk",
                    password,
                    "802-11-wireless-security.psk-flags",
                    "0"
                ]

            result = nm(*args)

            if result.returncode:
                raise RuntimeError("Unable to create Wi-Fi profile")

            for attempt in range(1, 4):
                print(
                    f"Wi-Fi connection attempt {attempt}/3",
                    flush=True
                )

                result = nm(
                    "--wait", "45",
                    "connection", "up", profile,
                    "ifname", INTERFACE,
                    timeout=55
                )

                if wait_connected(ssid, 15):
                    nm(
                        "connection", "modify", profile,
                        "connection.autoconnect", "yes",
                        "connection.autoconnect-priority", "20"
                    )

                    LAST_ERROR = ""
                    print("Wi-Fi connected", flush=True)

                    subprocess.run([
                        "systemctl", "restart",
                        "mobile-remote.service"
                    ])

                    return

                LAST_ERROR = (
                    "Connection attempt failed. "
                    "Check the network name and password."
                )

                print(
                    "Wi-Fi activation exit code:",
                    result.returncode,
                    flush=True
                )

                time.sleep(3)

            # Never tear down a successful connection.
            if wait_connected(ssid, 10):
                nm(
                    "connection", "modify", profile,
                    "connection.autoconnect", "yes"
                )
                LAST_ERROR = ""
                return

            nm("connection", "delete", profile)

            if not connected():
                start_hotspot()

    except Exception as exc:
        LAST_ERROR = "Wi-Fi setup failed. Please try again."
        print(
            "Wi-Fi setup exception:",
            type(exc).__name__,
            flush=True
        )

        if not connected():
            start_hotspot()

    finally:
        with SUBMIT_LOCK:
            CONNECTING = False


def page(content):
    return """<!DOCTYPE html>
<html>
<head>
<meta name="viewport"
content="width=device-width,initial-scale=1">
<title>Mobile Remote Setup</title>
<style>
*{box-sizing:border-box}
body{
 background:#101722;color:#edf2fa;
 font-family:system-ui,sans-serif;
 max-width:480px;margin:40px auto;padding:20px
}
.card{
 background:#1c2636;border:1px solid #344155;
 border-radius:20px;padding:24px
}
input,select,button{
 width:100%;padding:15px;margin:8px 0 18px;
 border:1px solid #40506a;border-radius:12px;
 font-size:16px;background:#273246;color:white
}
button{
 background:#4268e8;border:none;font-weight:bold
}
p{color:#aebbd0;line-height:1.6}
h1{font-size:26px}
label{font-weight:600}
</style>
</head>
<body>
<h1>Mobile Remote</h1>
<div class="card">
""" + content + """
</div>
</body>
</html>"""


@app.before_request
def captive_portal():
    from flask import request, redirect
    from ipaddress import ip_address, ip_network

    try:
        client = ip_address(request.remote_addr)
        local = client in ip_network("10.42.0.0/24")
    except ValueError:
        local = False

    if not local or not hotspot_active():
        return None

    if request.method not in ("GET", "HEAD"):
        return None

    host = request.host.split(":")[0].lower()

    if host not in ("10.42.0.1", "setup.mobileremote"):
        return redirect("http://10.42.0.1/", code=302)

    if request.path != "/":
        return redirect("http://10.42.0.1/", code=302)

    return None



@app.before_request
def restrict_setup():
    if not hotspot_active():
        conn = http.client.HTTPConnection(
            "127.0.0.1", 8768, timeout=120
        )

        try:
            headers = {
                k: v for k, v in request.headers.items()
                if k.lower() not in (
                    "connection", "transfer-encoding",
                    "content-length", "accept-encoding"
                )
            }

            path = request.full_path.rstrip("?")

            conn.request(
                request.method,
                path,
                body=request.get_data(),
                headers=headers
            )

            upstream = conn.getresponse()
            body = upstream.read()

            response = Response(
                body,
                status=upstream.status
            )

            for key, value in upstream.getheaders():
                if key.lower() not in (
                    "connection", "transfer-encoding",
                    "content-length", "server", "date"
                ):
                    response.headers[key] = value

            return response

        except Exception:
            return "Mobile Remote is starting. Try again shortly.", 503

        finally:
            conn.close()

    if request.host.split(":")[0] not in ("10.42.0.1", "setup.mobileremote"):
        return "Setup is available through the setup hotspot.", 403

    if not request.remote_addr.startswith("10.42.0."):
        return "Setup hotspot required.", 403

    if not hotspot_active():
        return "Setup mode is not active.", 403

    if request.method == "POST":
        origin = request.headers.get("Origin")
        if origin and origin != "http://" + request.host:
            return "Invalid origin", 403



# MOBILE_REMOTE_CAPTIVE_PORTAL
@app.get("/")
def index():
    result = nm(
        "-t", "--escape", "no",
        "-f", "SSID",
        "device", "wifi", "list",
        "ifname", INTERFACE,
        "--rescan", "no"
    )

    networks = sorted(set(
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip() and line.strip() != HOTSPOT
    ))

    networks = sorted(set(networks + NETWORK_CACHE))

    options = "".join(
        '<option value="' + html.escape(n, quote=True) + '">'
        for n in networks
    )

    error = (
        '<p style="color:#ff9999">' +
        html.escape(LAST_ERROR) + '</p>'
        if LAST_ERROR else ""
    )

    return page(error + """
<h2>Connect to Wi-Fi</h2>
<p>Choose or enter the name of your Wi-Fi network.</p>
<form method="POST" action="/connect"
onsubmit="this.querySelector('button').disabled=true">
<label>Wi-Fi network</label>
<input name="ssid" list="networks"
       placeholder="Network name" required>
<datalist id="networks">
""" + options + """
</datalist>
<label>Wi-Fi password</label>
<input name="password" type="password"
       placeholder="Enter password">
<button type="submit">Connect to Wi-Fi</button>
</form>
<p>Mobile Remote will remember this network
for future visits.</p>
""")


@app.post("/connect")
def connect():
    global CONNECTING
    ssid = request.form.get("ssid", "").strip()
    password = request.form.get("password", "")

    if not ssid or len(ssid.encode()) > 32:
        return page("<h2>Invalid network name</h2>"), 400

    if password and not 8 <= len(password) <= 63:
        return page("<h2>Invalid Wi-Fi password</h2>"), 400

    with SUBMIT_LOCK:
        if CONNECTING:
            return page(
                "<h2>Already connecting...</h2>"
                "<p>Please wait for Wi-Fi setup to finish.</p>"
            ), 202

        CONNECTING = True

    threading.Thread(
        target=connect_wifi,
        args=(ssid, password),
        daemon=True
    ).start()

    return page("""
<h2>Connecting...</h2>
<p>The setup hotspot will disconnect shortly.</p>
<p>Allow up to 3 minutes, then connect your phone
to the same Wi-Fi network.</p>
<p>Open:</p>
<a style="color:#91adff"
href="http://mobileremote.local">
mobileremote.local</a>
<p>If the connection fails, reconnect to
MobileRemote-Setup and try again.</p>
""")


if __name__ == "__main__":
    threading.Thread(
        target=monitor,
        daemon=True
    ).start()

    app.run(
        host="0.0.0.0",
        port=80,
        threaded=True,
        debug=False
    )
