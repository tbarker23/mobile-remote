from remote_logging import debug_print
import adb_manager
import re
import time
import subprocess
import threading

APP_NAMES = {
    "youtube": "YouTube",
    "youtube_tv": "YouTube TV",
    "netflix": "Netflix",
    "prime": "Prime Video",
    "disney": "Disney+",
    "hulu": "Hulu",
    "peacock": "Peacock",
    "spotify": "Spotify",
    "apple_tv": "Apple TV"
}

CACHE = {}
LAST_RECONNECT = {}
CACHE_TTL = 20
RECONNECT_INTERVAL = 60

TVS = {}
APPS = {}
LOCKS = {}
STATUS_LOCKS = {}


def configure(tvs, apps):
    global TVS, APPS, LOCKS, STATUS_LOCKS
    TVS = tvs
    APPS = apps
    LOCKS = {tv: threading.RLock() for tv in TVS}
    STATUS_LOCKS = {tv: threading.Lock() for tv in TVS}


def invalidate(tv):
    CACHE.pop(tv, None)


def adb(tv, *args, reconnect=True):
    address = TVS.get(tv)

    if not address:
        raise ValueError("TV not configured")

    with LOCKS.setdefault(tv, threading.RLock()):
        result = adb_manager.run(address, *args)

        if args and args[0] == "shell":
            if "input" in " ".join(args) or "am " in " ".join(args):
                invalidate(tv)

        return result


def checked(result):
    output = result.stdout + "\n" + result.stderr

    if result.returncode or re.search(
        r"error:|permission denial|securityexception|"
        r"unknown command|no shell command implementation",
        output, re.I
    ):
        raise RuntimeError(output.strip() or "ADB command failed")

    return result.stdout


def shell(tv, command):
    result = adb(tv, "shell", command, reconnect=False)
    return result.stdout if result.returncode == 0 else ""


def parse_volume(audio):
    result = {
        "volume": None,
        "volume_index": None,
        "volume_min": None,
        "volume_max": None,
        "muted": None,
        "audio_output": None
    }

    match = re.search(
        r"^\s*-\s*STREAM_MUSIC:\s*\n"
        r"(.*?)(?=^\s*-\s*STREAM_|\Z)",
        audio, re.M | re.S
    )

    if not match:
        return result

    block = match.group(1)

    def field(name):
        m = re.search(
            r"^\s*" + name + r":\s*([^\n]+)",
            block, re.M
        )
        return m.group(1).strip() if m else None

    maximum = field("Max")
    minimum = field("Min")
    current = field("Current")
    devices = field("Devices")
    muted = field("Muted")
    direct = field("streamVolume")

    result["audio_output"] = devices

    if muted:
        result["muted"] = muted.lower() == "true"

    value = None

    # Hisense reports the actual active stream volume.
    if direct and direct.isdigit():
        value = int(direct)

    # Fire TV reports volume by output device.
    if value is None and current and devices:
        levels = {
            name.strip().lower(): int(level)
            for name, level in re.findall(
                r"\(([^)]+)\):\s*(\d+)", current
            )
        }

        active = [
            d.strip().lower()
            for d in devices.split(",")
        ]

        # Prefer external audio outputs over earpiece.
        preferred = [
            "hmdi_earc", "hdmi_earc",
            "hmdi_arc", "hdmi_arc",
            "hdmi", "spdif",
            "bt_a2dp", "bt_a2dp_hp",
            "bt_a2dp_spk",
            "usb_headset", "usb_device",
            "headphone", "headset",
            "speaker", "earpiece", "default"
        ]

        for device in preferred + active:
            if device in active and device in levels:
                value = levels[device]
                break

    if value is None and current and current.isdigit():
        value = int(current)

    if maximum and maximum.isdigit() and value is not None:
        high = int(maximum)
        low = int(minimum) if minimum and minimum.isdigit() else 0

        if high > low:
            result.update({
                "volume_index": value,
                "volume_min": low,
                "volume_max": high,
                "volume": max(
                    0, min(100, round(
                        100 * (value-low)/(high-low)
                    ))
                )
            })

    return result


def parse_media(media, package, app):
    result = {
        "title": None,
        "channel": None,
        "subtitle": None,
        "playback": None
    }

    if not package:
        return result

    sessions = re.split(
        r"(?m)^\s{4}\S.*\(userId=\d+\)\s*$",
        media
    )

    for session in sessions:
        pkg = re.search(
            r"(?m)^\s*package=(\S+)", session
        )

        if not pkg or pkg.group(1) != package:
            continue

        if not re.search(
            r"(?m)^\s*active=true", session
        ):
            continue

        state = re.search(
            r"state=PlaybackState\s*\{state=(\d+)",
            session
        )

        if state:
            result["playback"] = {
                0: "Idle",
                1: "Stopped",
                2: "Paused",
                3: "Playing",
                4: "Fast forwarding",
                5: "Rewinding",
                6: "Buffering",
                7: "Error",
                8: "Connecting"
            }.get(int(state.group(1)), "Unknown")

        description = re.search(
            r"(?m)^\s*metadata:.*?description=(.+)$",
            session
        )

        if description:
            parts = description.group(1).rsplit(", ", 2)

            parts = [
                None if x.strip() in ("null", "")
                else x.strip()
                for x in parts
            ]

            result["title"] = parts[0]

            if len(parts) > 1:
                if app in ("youtube", "youtube_tv"):
                    result["channel"] = parts[1]
                else:
                    result["subtitle"] = parts[1]

        break

    return result


def collect_status(tv):
    result = {
        "online": False,
        "power": "Unknown",
        "app": None,
        "app_name": None,
        "package": None,
        "volume": None,
        "muted": None,
        "title": None,
        "channel": None,
        "playback": None
    }

    if not TVS.get(tv):
        return result

    try:
        state = adb(tv, "get-state", reconnect=False)

        if state.returncode or state.stdout.strip() != "device":
            return result

        result["online"] = True

        power = shell(tv, "dumpsys power")

        wake = re.search(
            r"mWakefulness=(\w+)", power
        )

        if wake:
            result["power"] = {
                "Awake": "On",
                "Asleep": "Standby",
                "Dozing": "Standby",
                "Dreaming": "On"
            }.get(wake.group(1), "Unknown")

        if result["power"] == "Standby":
            return result

        activity = shell(
            tv,
            "dumpsys activity activities | "
            "grep -E 'mResumedActivity|topResumedActivity'"
        )

        foreground = re.search(
            r"([A-Za-z0-9_.]+)/[A-Za-z0-9_.$]+",
            activity
        )

        if not foreground:
            window = shell(
                tv,
                "dumpsys window | "
                "grep -E 'mCurrentFocus|mFocusedApp'"
            )

            foreground = re.search(
                r"([A-Za-z0-9_.]+)/[A-Za-z0-9_.$]+",
                window
            )

        if foreground:
            package = foreground.group(1)
            result["package"] = package

            for app, component in APPS[tv].items():
                if component.split("/")[0] == package:
                    result["app"] = app
                    result["app_name"] = APP_NAMES.get(app, app)
                    break

            if not result["app_name"]:
                result["app_name"] = (
                    "Home Screen" if "launcher" in package
                    else package
                )

        audio = shell(tv, "dumpsys audio")
        result.update(parse_volume(audio))

        if result["package"]:
            media = shell(tv, "dumpsys media_session")

            result.update(parse_media(
                media,
                result["package"],
                result["app"]
            ))

    except Exception as exc:
        result["error"] = str(exc)

    return result


def live_status(tv):
    cached = CACHE.get(tv)
    now = time.monotonic()

    if cached and now-cached[0] < CACHE_TTL:
        return cached[1]

    if not STATUS_LOCKS[tv].acquire(blocking=False):
        if cached:
            return dict(cached[1], stale=True)

        return {"online": None, "loading": True}

    try:
        data = collect_status(tv)
        CACHE[tv] = (time.monotonic(), data)
        return data

    finally:
        STATUS_LOCKS[tv].release()


# Remember observed volume capabilities per device/output.
VOLUME_CAPABILITIES = {}
VOLUME_STEPS = {}


def set_volume(tv, percent):
    if type(percent) is not int or not 0 <= percent <= 100:
        raise ValueError("Invalid volume")

    with LOCKS[tv]:

        def read_volume():
            return parse_volume(checked(
                adb(tv, "shell", "dumpsys", "audio")
            ))

        try:
            current = read_volume()

            if current["volume_index"] is None:
                raise RuntimeError("Current volume unavailable")

            low = current["volume_min"]
            high = current["volume_max"]
            target = round(low + percent * (high-low)/100)

            output = str(
                current.get("audio_output") or ""
            ).lower()

            arc = "arc" in output or "hdmi" in output
            profile = (tv, output)

            mode = VOLUME_CAPABILITIES.get(profile)

            if arc:
                mode = "keyevent"

            if current["volume_index"] == target:
                return current

            # Native absolute volume for compatible outputs.
            if mode != "keyevent":
                try:
                    checked(adb(
                        tv, "shell", "cmd", "media_session",
                        "volume", "--stream", "3",
                        "--set", str(target)
                    ))

                    time.sleep(1)
                    current = read_volume()

                    if current["volume_index"] is None:
                        raise RuntimeError("Volume unavailable")

                    if abs(current["volume_index"] - target) <= 1:
                        VOLUME_CAPABILITIES[profile] = "absolute"
                        debug_print(
                            f"Volume {tv}: native absolute "
                            f"{current['volume_index']}",
                            flush=True
                        )
                        return current

                except Exception as exc:
                    print(
                        f"Volume {tv}: native unavailable: {exc}",
                        flush=True
                    )
                    current = read_volume()

                VOLUME_CAPABILITIES[profile] = "keyevent"

            # ARC/CEC and incompatible absolute-volume devices.
            step = 2 if arc else VOLUME_STEPS.get(profile, 1)
            deadline = time.monotonic() + 8
            remaining = 5 if arc else 12
            previous_direction = None

            debug_print(
                f"Volume {tv}: output={output}, "
                f"mode=keyevent, target={target}",
                flush=True
            )

            for attempt in range(1 if arc else 4):
                if time.monotonic() >= deadline or remaining <= 0:
                    break

                actual = current["volume_index"]

                if actual is None:
                    break

                difference = target - actual

                if abs(difference) <= max(1, step/2):
                    break

                direction = 1 if difference > 0 else -1

                if (previous_direction is not None
                        and direction != previous_direction):
                    break

                previous_direction = direction
                key = "24" if direction > 0 else "25"

                count = min(
                    5 if arc else 4, remaining,
                    max(1, round(abs(difference)/step))
                )

                # Batch ARC key events into one Android process.
                if arc:
                    command = "input keyevent " + " ".join(
                        [key] * count
                    )
                else:
                    command = "; ".join(
                        "input keyevent " + key
                        for _ in range(count)
                    )

                checked(adb(tv, "shell", command))
                remaining -= count

                time.sleep(0.5)
                updated = read_volume()

                new_index = updated["volume_index"]

                if new_index is None:
                    break

                current = updated
                movement = new_index - actual

                if movement == 0 or movement * direction < 0:
                    break

                step = max(1, abs(movement)/count)
                VOLUME_STEPS[profile] = step

                debug_print(
                    f"Volume {tv}: {actual} -> {new_index}, "
                    f"target={target}, keys={count}, step={step}",
                    flush=True
                )

            return current

        finally:
            invalidate(tv)



def navigate(tv, key, count):
    keys = {
        "up": 19,
        "down": 20,
        "left": 21,
        "right": 22,
        "ok": 23
    }

    if key not in keys:
        raise ValueError("Invalid navigation key")

    if type(count) is not int or not 1 <= count <= 5:
        raise ValueError("Invalid repeat count")

    checked(adb(
        tv, "shell", "input", "keyevent",
        *([str(keys[key])]*count)
    ))


def power_off_all():
    results = {}

    def turn_off(tv):
        try:
            checked(adb(
                tv, "shell", "input",
                "keyevent", "223"
            ))

            results[tv] = "Sleep command sent"

        except Exception as exc:
            results[tv] = str(exc)

        finally:
            invalidate(tv)

    workers = [
        threading.Thread(target=turn_off, args=(tv,))
        for tv in TVS
    ]

    for worker in workers:
        worker.start()

    for worker in workers:
        worker.join()

    return results
