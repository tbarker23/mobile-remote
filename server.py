from remote_logging import debug_print
from remote_logging import debug_enabled
#!/usr/bin/env python3
import json, os, subprocess, threading, time
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

TVS = {'living': os.environ.get('TV_ADB', '192.168.0.102:5555'), 'bedroom': os.environ.get('BEDROOM_ADB', '')}
PORT = int(os.environ.get('PORT', '8768'))
ROOT = Path(__file__).resolve().parent
LOCK = threading.Lock()
VOLUME_REQUEST_LOCKS = {}
VOLUME_REQUEST_GUARD = threading.Lock()


def volume_request_lock(address):
    with VOLUME_REQUEST_GUARD:
        return VOLUME_REQUEST_LOCKS.setdefault(
            address, threading.Lock()
        )

KEYS = {'up':19,'down':20,'left':21,'right':22,'ok':23,'back':4,'home':3,'menu':82,'volume_up':24,'volume_down':25,'mute':164,'power':26,'play_pause':85,'rewind':89,'forward':90,'input':178,'settings':176,'channel_up':166,'channel_down':167}
APPS = {
    'living': {
        'youtube': 'com.google.android.youtube.tv/com.google.android.apps.youtube.tv.activity.ShellActivity',
        'youtube_tv': 'com.google.android.youtube.tvunplugged/com.google.android.apps.youtube.tvunplugged.activity.MainActivity',
        'netflix': 'com.netflix.ninja/.MainActivity',
        'prime': 'com.amazon.amazonvideo.livingroom/com.amazon.ignition.IgnitionActivity',
        'disney': 'com.disney.disneyplus/com.bamtechmedia.dominguez.main.MainActivity',
        'hulu': 'com.hulu.livingroomplus/.WKFactivity',
        'peacock': 'com.peacocktv.peacockandroid/com.peacock.peacocktv.GoogleMainActivity',
        'spotify': 'com.spotify.tv.android/com.spotify.app.androidtv.MainActivity',
        'apple_tv': 'com.apple.atve.androidtv.appletv/.MainActivity',
    },
    'bedroom': {
        'youtube': 'com.amazon.firetv.youtube/dev.cobalt.app.MainActivity',
        'youtube_tv': 'com.amazon.firetv.youtube.tv/dev.cobalt.app.MainActivity',
        'netflix': 'com.netflix.ninja/.MainActivity',
        'prime': 'com.amazon.avod/.client.activity.SplashScreenActivity',
        'disney': 'com.disney.disneyplus/com.bamtechmedia.dominguez.main.MainActivity',
        'hulu': 'com.hulu.plus/.SplashActivity',
        'peacock': 'com.peacock.peacockfiretv/com.peacock.peacocktv.AmazonMainActivity',
        'spotify': 'com.spotify.tv.android/.SpotifyTVActivity',
        'apple_tv': 'com.apple.atve.amazon.appletv/.MainActivity',
    },
}


import live_tv

live_tv.configure(TVS, APPS)

def adb(tv, *args):
    return live_tv.adb(tv, *args)



# Persistent, independent TV sleep timers.
SLEEP_LOCK = threading.Lock()
SLEEP_FILE = Path.home() / ".local/state/hisense-remote/sleep.json"
SLEEP_FILE.parent.mkdir(parents=True, exist_ok=True)

try:
    SLEEP_TIMERS = json.loads(SLEEP_FILE.read_text())
except (OSError, ValueError):
    SLEEP_TIMERS = {}

SLEEP_ERRORS = {}

def save_sleep():
    tmp = SLEEP_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(SLEEP_TIMERS))
    tmp.replace(SLEEP_FILE)

def sleep_status(tv):
    with SLEEP_LOCK:
        deadline = SLEEP_TIMERS.get(tv, 0)
        return {
            "ok": True,
            "active": bool(deadline),
            "remaining": max(0, int(deadline - time.time())),
            "error": SLEEP_ERRORS.get(tv)
        }

def sleep_worker():
    while True:
        with SLEEP_LOCK:
            for tv, deadline in list(SLEEP_TIMERS.items()):
                if time.time() < deadline:
                    continue
                try:
                    if time.time() - deadline > 300:
                        raise RuntimeError("Sleep timer expired while server was offline")
                    if not TVS.get(tv):
                        raise RuntimeError("TV not configured")
                    result = adb(tv, "shell", "input", "keyevent", "223")
                    if result.returncode:
                        raise RuntimeError(result.stderr.strip() or "TV offline")
                    SLEEP_ERRORS.pop(tv, None)
                    print(f"Sleep timer completed: {tv}", flush=True)
                except Exception as exc:
                    SLEEP_ERRORS[tv] = str(exc)
                    print(f"Sleep timer failed: {tv}: {exc}", flush=True)
                finally:
                    SLEEP_TIMERS.pop(tv, None)
                    save_sleep()
        time.sleep(1)

class Handler(SimpleHTTPRequestHandler):

    def log_request(self, code="-", size="-"):
        try:
            error = int(code) >= 400
        except (TypeError, ValueError):
            error = True

        if error or debug_enabled():
            super().log_request(code, size)

    def __init__(self,*a,**kw): super().__init__(*a,directory=str(ROOT),**kw)
    def do_POST(self):

        if self.path in (
            "/api/volume",
            "/api/navigation",
            "/api/power/off-all"
        ):
            try:
                length = int(self.headers.get("Content-Length", "0"))

                if not 0 < length <= 4096:
                    raise ValueError("Invalid request size")

                data = json.loads(self.rfile.read(length))
                tv = data.get("tv", "living")

                if tv not in TVS or not TVS[tv]:
                    raise ValueError("TV not configured")

                if self.path == "/api/volume":
                    volume_lock = volume_request_lock(TVS[tv])

                    if not volume_lock.acquire(blocking=False):
                        return self.reply(429, {
                            "ok": False,
                            "message": "Volume adjustment already in progress"
                        })

                    try:
                        actual = live_tv.set_volume(
                            tv, data.get("volume")
                        )

                        return self.reply(200, {
                            "ok": True,
                            "message": "Volume command completed",
                            **actual
                        })
                    finally:
                        volume_lock.release()

                if self.path == "/api/navigation":
                    live_tv.navigate(
                        tv,
                        data.get("key"),
                        data.get("count", 1)
                    )

                    return self.reply(200, {"ok": True})

                results = live_tv.power_off_all()

                success = all(
                    value == "Sleep command sent"
                    for value in results.values()
                )

                return self.reply(200, {
                    "ok": success,
                    "message": "Sleep commands sent",
                    "results": results,
                    "error": None if success else str(results)
                })

            except Exception as exc:
                return self.reply(400, {
                    "ok": False,
                    "error": str(exc)
                })

        try:
            n=int(self.headers.get('Content-Length','0'))
            if n>2048: raise ValueError('Request too large')
            data=json.loads(self.rfile.read(n) or b'{}')
            tv=data.get('tv','living')
            if tv not in TVS or not TVS[tv]: raise ValueError('TV not configured')
            if self.path in ('/api/sleep/start', '/api/sleep/cancel'):
                with SLEEP_LOCK:
                    SLEEP_ERRORS.pop(tv, None)
                    if self.path.endswith('/start'):
                        minutes = data.get("minutes", 60)

                        if type(minutes) is not int or minutes not in (
                            15, 30, 45, 60, 90, 120, 180, 240
                        ):
                            raise ValueError("Invalid sleep duration")

                        SLEEP_TIMERS[tv] = time.time() + minutes * 60
                        message = f"Sleep timer set for {minutes} minutes"
                    else:
                        SLEEP_TIMERS.pop(tv, None)
                        message = "Sleep timer cancelled"
                    save_sleep()
                return self.reply(200, {'ok':True,'message':message})
            elif self.path=='/api/key':
                key=data.get('key')
                if key not in KEYS: raise ValueError('Unknown key')
                result=adb(tv,'shell','input','keyevent',str(KEYS[key]))
            elif self.path == '/api/app':
                app = data.get('app')
                component = APPS.get(tv, {}).get(app)

                if not component:
                    raise ValueError(f'Unknown app: {app}')

                
                category = 'android.intent.category.LEANBACK_LAUNCHER'

                if app == 'prime':
                    packages = adb(
                        tv, 'shell', 'pm', 'list', 'packages'
                    ).stdout.splitlines()

                    if 'package:com.amazon.firebat' in packages:
                        component = 'com.amazon.firebat/com.amazon.pyrocore.IgnitionActivity'

                    elif 'package:com.amazon.avod' in packages:
                        component = 'com.amazon.avod/.client.activity.SplashScreenActivity'
                        category = 'android.intent.category.LAUNCHER'

                    elif 'package:com.amazon.amazonvideo.livingroom' in packages:
                        component = 'com.amazon.amazonvideo.livingroom/com.amazon.ignition.IgnitionActivity'

                result = adb(
                    tv, 'shell', 'am', 'start', '-W',
                    '-a', 'android.intent.action.MAIN',
                    '-c', category,
                    '-n', component
                )

                output = result.stdout + '\n' + result.stderr

                if result.returncode or any(
                    error in output.lower()
                    for error in (
                        'error:',
                        'exception',
                        'permission denial',
                        'status: timeout',
                        'unable to resolve'
                    )
                ):
                    raise RuntimeError(
                        f'Failed to launch {app} on {tv}: {output.strip()}'
                    )

                debug_print(f'Launched {app} on {tv}: {component}', flush=True)

                return self.reply(200, {
                    'ok': True,
                    'message': f'Launched {app} on {tv}'
                })
            elif self.path=='/api/kill':
                if tv=='living':
                    import urllib.request
                    url=os.environ.get('KILL_URL','http://127.0.0.1:8767/kill')
                    with urllib.request.urlopen(url,timeout=30) as response:
                        msg=response.read(1000).decode(errors='replace')
                    return self.reply(200,{'ok':True,'message':msg})
                # Fire TV: only stop user-installed launchable apps, never system packages.
                packages=adb(tv,'shell','pm','list','packages','-3')
                if packages.returncode: raise RuntimeError(packages.stderr.strip() or 'Cannot list apps')
                stopped=0
                for line in packages.stdout.splitlines():
                    if not line.startswith('package:'): continue
                    pkg=line.split(':',1)[1].strip()
                    if pkg and pkg not in ('com.amazon.tv.launcher',):
                        result=adb(tv,'shell','am','force-stop',pkg)
                        if result.returncode==0: stopped+=1
                return self.reply(200,{'ok':True,'message':f'Stopped {stopped} third-party apps'})
            else:
                return self.reply(404,{'ok':False,'error':'Not found'})
            if result.returncode: raise RuntimeError(result.stderr.strip() or result.stdout.strip() or 'ADB failed')
            return self.reply(200,{'ok':True})
        except Exception as exc:
            return self.reply(400,{'ok':False,'error':str(exc)})
    def do_GET(self):

        from urllib.parse import urlsplit, parse_qs
        import re

        parsed = urlsplit(self.path)

        if parsed.path == "/api/live":
            tv = parse_qs(parsed.query).get("tv", ["living"])[0]

            if tv not in TVS:
                return self.reply(400, {
                    "ok": False,
                    "error": "Unknown TV"
                })

            return self.reply(200, {
                "ok": True,
                **live_tv.live_status(tv)
            })

        if not parsed.path.startswith("/api/"):
            if parsed.path not in ("/", "/index.html") and not re.fullmatch(
                r"/assets/[A-Za-z0-9_-]+\.svg", parsed.path
            ):
                return self.reply(404, {
                    "ok": False,
                    "error": "Not found"
                })

        if self.path.startswith('/api/sleep/status'):
            from urllib.parse import urlsplit, parse_qs
            tv = parse_qs(urlsplit(self.path).query).get('tv',['living'])[0]
            if not TVS.get(tv):
                return self.reply(400, {'ok':False,'error':'TV not configured'})
            return self.reply(200, sleep_status(tv))

        if self.path.startswith('/api/status'):
            from urllib.parse import urlsplit, parse_qs
            tv=parse_qs(urlsplit(self.path).query).get('tv',['living'])[0]
            if tv not in TVS or not TVS[tv]: return self.reply(200,{'online':False,'configured':False})
            try:
                p=adb(tv,'get-state')
                return self.reply(200,{'online':p.returncode==0 and p.stdout.strip()=='device'})
            except Exception: return self.reply(200,{'online':False})
        return super().do_GET()
    def reply(self,status,data):
        raw=json.dumps(data).encode()
        self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)

if __name__=='__main__':
    print(f'Multi-TV remote listening on :{PORT} -> {TVS}',flush=True)
    threading.Thread(target=sleep_worker, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0',PORT),Handler).serve_forever()
