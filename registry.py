import threading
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

                device["visible"] = True
                device["last_seen"] = time.time()

            SCAN_STATUS["last_scan"] = time.time()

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


def pair(address):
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
            device.update(info)
            device["name"] = (
                info["manufacturer"] + " " + info["model"]
            ).strip()
            device["state"] = "connected"
            device.pop("error", None)
            return dict(device)

    except Exception as exc:
        with LOCK:
            device["state"] = "authorization_required"
            device["error"] = str(exc)
        raise


def background_worker():
    while True:
        scan()
        time.sleep(SCAN_INTERVAL)


def start():
    threading.Thread(
        target=background_worker,
        daemon=True
    ).start()
