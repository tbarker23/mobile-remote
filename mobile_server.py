#!/usr/bin/env python3

import json
from pathlib import Path
import threading
from urllib.parse import urlsplit
from http.server import ThreadingHTTPServer

import server
import registry
import live_tv
import adb_manager

GOOGLE_APPS = dict(server.APPS["living"])
FIRE_APPS = dict(server.APPS["bedroom"])

server.TVS.clear()
server.APPS.clear()

live_tv.configure(server.TVS, server.APPS)


def register_device(device):
    address = device["address"]
    manufacturer = device["manufacturer"].lower()
    model = device["model"].lower()

    is_fire = (
        "amazon" in manufacturer
        or model.startswith("aft")
    )

    server.APPS[address] = dict(
        FIRE_APPS if is_fire else GOOGLE_APPS
    )

    live_tv.LOCKS.setdefault(
        address, threading.RLock()
    )

    live_tv.STATUS_LOCKS.setdefault(
        address, threading.Lock()
    )

    server.TVS[address] = address


class Handler(server.Handler):

    def do_GET(self):

        path = urlsplit(self.path).path

        if path == "/api/devices":
            return self.reply(
                200, registry.list_devices()
            )

        return super().do_GET()

    def do_POST(self):

        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.reply(415, {
                "ok": False,
                "error": "JSON required"
            })

        origin = self.headers.get("Origin")
        host = self.headers.get("Host")

        if origin and urlsplit(origin).netloc != host:
            return self.reply(403, {
                "ok": False,
                "error": "Invalid origin"
            })

        path = urlsplit(self.path).path

        if path not in (
            "/api/scan",
            "/api/pair",
            "/api/kill"
        ):
            return super().do_POST()

        try:
            length = int(
                self.headers.get("Content-Length", "0")
            )

            if not 0 <= length <= 4096:
                raise ValueError("Invalid request size")

            data = json.loads(
                self.rfile.read(length) or b"{}"
            )

            if path == "/api/scan":
                registry.request_scan()

                return self.reply(200, {
                    "ok": True,
                    "message": "Scanning network"
                })

            if path == "/api/pair":
                device = registry.pair(data["tv"])
                register_device(device)

                return self.reply(200, {
                    "ok": True,
                    "device": device
                })

            if path == "/api/kill":
                tv = data.get("tv")

                if tv not in server.TVS:
                    raise ValueError("TV not connected")

                stopped = 0

                for component in set(server.APPS[tv].values()):
                    package = component.split("/", 1)[0]

                    result = adb_manager.run(
                        server.TVS[tv],
                        "shell",
                        "am", "force-stop", package
                    )

                    if result.returncode == 0:
                        stopped += 1

                live_tv.invalidate(tv)

                return self.reply(200, {
                    "ok": True,
                    "message": f"Stopped {stopped} streaming apps"
                })

        except Exception as exc:
            return self.reply(400, {
                "ok": False,
                "error": str(exc)
            })


if __name__ == "__main__":
    registry.start()

    threading.Thread(
        target=server.sleep_worker,
        daemon=True
    ).start()

    print(
        "Mobile Remote listening on port 8768",
        flush=True
    )

    ThreadingHTTPServer(
        ("0.0.0.0", 8768),
        Handler
    ).serve_forever()
