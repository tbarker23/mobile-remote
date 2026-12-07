from urllib.parse import quote
from remote_logging import debug_status, set_debug
#!/usr/bin/env python3

import json
import os, re, hmac, subprocess, shutil, base64, time
from urllib.parse import parse_qs
from pathlib import Path
import threading
from urllib.parse import urlsplit
from http.server import ThreadingHTTPServer

import server
import registry
import live_tv
import epg
import youtube_tv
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


def unregister(address):
    server.TVS.pop(address, None)
    server.APPS.pop(address, None)
    live_tv.invalidate(address)
    with server.SLEEP_LOCK:
        if server.SLEEP_TIMERS.pop(address, None) is not None: server.save_sleep()

registry.REGISTER = register_device
registry.UNREGISTER = unregister
ADMIN = Path.home()/".local/state/mobile-remote/admin-token"

class Handler(server.Handler):
    def authorized(self):
        try:
            token = ADMIN.read_text().strip()
            return bool(token) and hmac.compare_digest(self.headers.get("X-Admin-Token", ""), token)
        except OSError: return False

    def static(self, name):
        self.path = "/" + name
        return super(server.Handler, self).do_GET()


    def do_GET(self):

        path = urlsplit(self.path).path

        if path == "/channels":
            return self.static("channels.html")
        if path == "/api/admin/channels":
            if not self.authorized(): return self.reply(403,{"error":"Admin token required"})
            try:
                params = parse_qs(urlsplit(self.path).query)
                if params.get("export") == ["1"]:
                    return self.reply(200,{"ok":True,"rows":youtube_tv.export_rows()})
                return self.reply(200,youtube_tv.listing(params.get("market",[epg.config()["market"]])[0]))
            except Exception as exc:
                return self.reply(400,{"ok":False,"error":str(exc)})

        if path == "/guide":
            return self.static("guide.html")

        if path == "/api/epg/status":
            return self.reply(200, epg.status())

        if path == "/api/epg/channels":
            return self.reply(200, {
                "ok": True,
                "channels": epg.channels()
            })

        if path == "/api/epg/programs":
            try:
                params = parse_qs(urlsplit(self.path).query)
                start = int(params.get("start", [int(time.time())])[0])
                hours = int(params.get("hours", [3])[0])
                return self.reply(200, {
                    "ok": True,
                    "programs": epg.programs(start, hours)
                })
            except Exception as exc:
                return self.reply(400, {
                    "ok": False,
                    "error": str(exc)
                })


        if path in ("/settings", "/manifest.webmanifest", "/assets/icon.png"):
            return self.static({"/settings":"settings.html"}.get(path,path.lstrip("/")))
        if path == "/api/admin/health":
            if not self.authorized(): return self.reply(403,{"error":"Admin token required"})
            def cmd(*args):
                try: return subprocess.check_output(args,text=True,timeout=5,stderr=subprocess.STDOUT).strip()
                except Exception: return "Unavailable"
            return self.reply(200,{"ok":True,"wifi":cmd("nmcli","-g","GENERAL.CONNECTION","device","show","wlan0"),"ip":cmd("hostname","-I"),"uptime":cmd("uptime"),"memory":cmd("free","-m"),"disk":cmd("df","-h","/"),"services":cmd("systemctl","is-active","mobile-remote.service","mobile-remote-wifi.service"),"logs":cmd("journalctl","-u","mobile-remote.service","-n","30","--no-pager"),"interval":registry.SCAN_INTERVAL,"debug":debug_status()})
        if path == "/api/apps":
            tv = parse_qs(urlsplit(self.path).query).get("tv",[""])[0]
            if tv not in server.TVS: return self.reply(400,{"error":"TV not connected"})
            result = server.adb(tv,"shell","pm","list","packages","-3")
            return self.reply(200 if not result.returncode else 400,{"packages":[x[8:] for x in result.stdout.splitlines() if x.startswith("package:")],"error":result.stderr})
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
            "/api/rename",
            "/api/admin/channels", "/api/epg/watch", "/api/kill", "/api/text", "/api/launch", "/api/macro", "/api/admin/device", "/api/admin/interval", "/api/admin/action", "/api/admin/debug"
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


            if path == "/api/epg/watch":
                tv = data.get("tv")
                channel = data.get("channel")

                if tv not in server.TVS:
                    raise ValueError("TV not connected")

                if channel not in {c["name"] for c in epg.channels()}:
                    raise ValueError("Unknown channel")

                component = server.APPS.get(tv, {}).get("youtube_tv")

                if not component:
                    raise ValueError("YouTube TV not configured")

                from urllib.parse import quote
                try:
                    video_id = youtube_tv.lookup(channel)
                except ValueError:
                    video_id = None
                def tune(*args):
                    result = server.adb(tv,*args)
                    if result.returncode or "Error:" in (result.stdout or ""):
                        raise RuntimeError(result.stderr or result.stdout or "ADB failed")
                with live_tv.LOCKS[tv]:
                    if video_id:
                        tune("shell","am","start","-a","android.intent.action.VIEW","-d","https://tv.youtube.com/watch/"+video_id,"-n",component)
                    else:
                        query = youtube_tv.AFFILIATES.get(epg.config()["market"],{}).get(channel,channel)
                        tune("shell","am","start","-a","android.intent.action.VIEW","-d","https://tv.youtube.com/search?q="+quote(query),"-p",component.split("/",1)[0])
                        time.sleep(2)
                        tune("shell","input","keyevent","KEYCODE_DPAD_DOWN")
                        time.sleep(.35)
                        tune("shell","input","keyevent","KEYCODE_DPAD_CENTER")
                live_tv.invalidate(tv)

                return self.reply(200, {
                    "ok": True,
                    "channel": channel,
                    "message": "Direct tune sent" if video_id else "Search tune attempted", "mode": "direct" if video_id else "search"
                })

            if path.startswith("/api/admin/"):
                if not self.authorized(): return self.reply(403,{"error":"Admin token required"})
                if path == "/api/admin/channels":
                    action = data.get("action")
                    if action == "sync":
                        import channel_sync
                        return self.reply(200,{"ok":True,**channel_sync.sync()})
                    if action == "import":
                        youtube_tv.import_rows(data.get("rows"))
                    elif action == "test":
                        tv = data.get("tv")
                        component = server.APPS.get(tv,{}).get("youtube_tv")
                        if tv not in server.TVS or not component:
                            raise ValueError("TV not connected or YouTube TV unavailable")
                        video_id = youtube_tv.video_id(data.get("value",""))
                        with live_tv.LOCKS[tv]:
                            result = server.adb(tv,"shell","am","start","-a","android.intent.action.VIEW","-d","https://tv.youtube.com/watch/"+video_id,"-n",component)
                            if result.returncode or "Error:" in (result.stdout or ""):
                                raise RuntimeError(result.stderr or result.stdout or "ADB failed")
                        live_tv.invalidate(tv)
                    else:
                        youtube_tv.save(data)
                    return self.reply(200,{"ok":True})
                if path == "/api/admin/debug":
                    enabled = data.get("enabled")

                    if type(enabled) is not bool:
                        return self.reply(
                            400, {"error": "Invalid debug setting"}
                        )

                    set_debug(enabled)
                    return self.reply(
                        200, {"ok": True, **debug_status()}
                    )

                if path.endswith("/device"):
                    registry.manage(data.get("tv"),data.get("name"),data.get("forget") is True)
                elif path.endswith("/interval"):
                    value = int(data.get("seconds",300))
                    if not 60 <= value <= 3600: raise ValueError("Choose 60–3600 seconds")
                    registry.SCAN_INTERVAL = value
                else:
                    action = data.get("action")
                    if action not in ("restart","reboot","setup"): raise ValueError("Unknown action")
                    raise ValueError("Privileged action not enabled in this preview; use SSH")
                return self.reply(200,{"ok":True})
            if path in ("/api/text","/api/launch","/api/macro"):
                tv = data.get("tv")
                if tv not in server.TVS: raise ValueError("TV not connected")
                if path.endswith("/text"):
                    value = data.get("text","")
                    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9 .,@_!?+:/-]{1,200}",value): raise ValueError("Use basic ASCII text, up to 200 characters")
                    result = server.adb(tv,"shell","input","text",value.replace(" ","%s"))
                elif path.endswith("/launch"):
                    package = data.get("package","")
                    if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+",package): raise ValueError("Invalid package")
                    result = server.adb(tv,"shell","monkey","-p",package,"-c","android.intent.category.LEANBACK_LAUNCHER","1")
                else:
                    keys = data.get("keys",[])
                    if not isinstance(keys,list) or not 1 <= len(keys) <= 12 or any(k not in server.KEYS for k in keys): raise ValueError("Invalid macro")
                    for k in keys:
                        result = server.adb(tv,"shell","input","keyevent",str(server.KEYS[k]))
                        if result.returncode: break
                        time.sleep(.25)
                if result.returncode: raise RuntimeError(result.stderr or "ADB failed")
                return self.reply(200,{"ok":True})
            if path == "/api/rename":
                tv = data.get("tv")
                if tv not in server.TVS:
                    raise ValueError("Connect to the TV first")
                registry.manage(tv, name=data.get("name"))
                return self.reply(200, {"ok": True})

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
        ("127.0.0.1", 8768),
        Handler
    ).serve_forever()
