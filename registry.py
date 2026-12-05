import threading
import json
from pathlib import Path
STATE = Path.home()/".local/state/mobile-remote/devices.json"
STATE.parent.mkdir(parents=True, exist_ok=True)
try:
    SAVED = json.loads(STATE.read_text())
except (OSError, ValueError):
    SAVED = {}
REGISTER = lambda device: None
UNREGISTER = lambda address: None

def save():
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(SAVED))
    tmp.replace(STATE)

import time
import discovery
import adb_manager

DEVICES = {}
LOCK = threading.RLock()
SCAN_LOCK = threading.Lock()
SCAN_INTERVAL = 300

SCAN_STATUS = {
    "scanning": False,
    "last_scan": None,
    "error": None
}


def scan():
    if not SCAN_LOCK.acquire(blocking=False):
        return

    try:
        with LOCK:
            SCAN_STATUS["scanning"] = True
            SCAN_STATUS["error"] = None

        network = str(discovery.get_network())
        addresses = discovery.discover()

        with LOCK:
            for device in DEVICES.values():
                device["visible"] = False

            for ip in addresses:
                address = f"{ip}:5555"

                device = DEVICES.setdefault(address, {
                    "id": address,
                    "address": address,
                    "name": f"ADB device ({ip})",
                    "manufacturer": "",
                    "model": "",
                    "android": "",
                    "state": "discovered",
                    "network": network
                })

                if device.get("network") != network:
                    UNREGISTER(address)
                    device.update(state="discovered", network=network, name=f"ADB device ({ip})")
                device["visible"] = True
                device["last_seen"] = time.time()

            SCAN_STATUS["last_scan"] = time.time()
            candidates = [dict(d) for d in DEVICES.values() if d["visible"]]
            for d in DEVICES.values():
                if not d["visible"] and d["state"] == "connected":
                    d["state"] = "discovered"
                    UNREGISTER(d["address"])
        for d in candidates:
            if d["state"] == "pairing": continue
            if d["state"] == "connected" and d.get("network") == network: continue
            # Only probe known addresses on the same subnet; avoid unsolicited pairing prompts.
            if not any(x.get("network") == network and x.get("address") == d["address"] for x in SAVED.values()): continue
            try:
                pair(d["address"], automatic=True)
            except Exception:
                pass

    except Exception as exc:
        with LOCK:
            SCAN_STATUS["error"] = str(exc)

    finally:
        with LOCK:
            SCAN_STATUS["scanning"] = False

        SCAN_LOCK.release()


def request_scan():
    threading.Thread(
        target=scan, daemon=True
    ).start()


def list_devices():
    with LOCK:
        return {
            "devices": [
                dict(device)
                for device in DEVICES.values()
                if device["visible"]
            ],
            **SCAN_STATUS
        }


def pair(address, automatic=False):
    with LOCK:
        device = DEVICES.get(address)

        if not device or not device["visible"]:
            raise ValueError("Device not discovered")

        if device["state"] == "pairing":
            raise ValueError("Pairing already in progress")

        device["state"] = "pairing"

    try:
        info = adb_manager.identify(address)

        with LOCK:
            serial = info.get("serial", "")
            identity = serial if serial and serial.lower() not in ("unknown", "null", "none", "0") else device["network"] + "/" + address
            previous = SAVED.get(identity, {})
            if automatic and (not previous or previous.get("address") != address or previous.get("network") != device["network"]):
                raise ValueError("Identity changed; pair manually")
            device.update(info)
            device["identity"] = identity
            device["name"] = (
                info["manufacturer"] + " " + info["model"]
            ).strip()
            device["name"] = previous.get("name") or device["name"]
            device["state"] = "connected"
            SAVED[identity] = {k: device.get(k) for k in ("name", "address", "network", "manufacturer", "model", "serial")}
            save()
            REGISTER(device)
            device.pop("error", None)
            return dict(device)

    except Exception as exc:
        with LOCK:
            device["state"] = "authorization_required"
            device["error"] = str(exc)
        raise


def manage(address, name=None, forget=False):
    with LOCK:
        d = DEVICES.get(address)
        if not d or not d.get("identity"): raise ValueError("Pair device first")
        identity = d["identity"]
        if forget:
            SAVED.pop(identity, None)
            d["state"] = "discovered"
            d.pop("identity", None)
            UNREGISTER(address)
        else:
            if not isinstance(name,str) or not 1 <= len(name.strip()) <= 64: raise ValueError("Invalid name")
            d["name"] = name.strip()
            SAVED[identity]["name"] = d["name"]
        save()

def background_worker():
    while True:
        scan()
        time.sleep(SCAN_INTERVAL)


def start():
    threading.Thread(
        target=background_worker,
        daemon=True
    ).start()
