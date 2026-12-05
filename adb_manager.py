import threading
import shlex
import re

from pathlib import Path
from subprocess import CompletedProcess

from adb_shell.adb_device import AdbDeviceTcp
from adb_shell.auth.sign_pythonrsa import PythonRSASigner


KEY = Path.home() / ".android" / "adbkey"

SIGNER = PythonRSASigner(
    Path(str(KEY) + ".pub").read_text(),
    KEY.read_text()
)

CONNECTIONS = {}
LOCKS = {}
REGISTRY_LOCK = threading.Lock()


def get_lock(address):
    with REGISTRY_LOCK:
        return LOCKS.setdefault(
            address, threading.RLock()
        )


def disconnect(address):
    with get_lock(address):
        device = CONNECTIONS.pop(address, None)

        if device:
            try:
                device.close()
            except Exception:
                pass


def connect(address, auth_timeout=30):
    with get_lock(address):
        device = CONNECTIONS.get(address)

        if device and device.available:
            return device

        disconnect(address)

        host, port = address.rsplit(":", 1)

        device = AdbDeviceTcp(
            host,
            int(port),
            default_transport_timeout_s=30
        )

        try:
            connected = device.connect(
                rsa_keys=[SIGNER],
                auth_timeout_s=auth_timeout
            )

            if not connected:
                raise RuntimeError("ADB connection failed")

            CONNECTIONS[address] = device
            return device

        except Exception:
            device.close()
            raise


def run(address, *args):
    with get_lock(address):
        try:
            device = connect(address)

            if args == ("get-state",):
                device.shell("echo ready")

                return CompletedProcess(
                    args, 0, "device\n", ""
                )

            if not args or args[0] != "shell":
                raise ValueError("Unsupported ADB command")

            parts = args[1:]

            if len(parts) == 1:
                command = parts[0]
            else:
                command = shlex.join(parts)

            marker = "__MOBILE_REMOTE_EXIT__"

            output = device.shell(
                f"({command}); "
                f"printf '\\n{marker}%s\\n' \"$?\""
            )

            match = re.search(
                rf"\n{marker}(\d+)\s*$",
                output
            )

            if not match:
                raise RuntimeError(
                    "Missing shell exit status"
                )

            return CompletedProcess(
                args,
                int(match.group(1)),
                output[:match.start()],
                ""
            )

        except Exception as exc:
            disconnect(address)

            return CompletedProcess(
                args, 1, "", str(exc)
            )


def identify(address):
    result = run(
        address,
        "shell",
        "getprop ro.product.manufacturer; "
        "getprop ro.product.model; "
        "getprop ro.build.version.release; getprop ro.serialno"
    )

    if result.returncode:
        raise RuntimeError(result.stderr)

    lines = result.stdout.strip().splitlines()

    if len(lines) < 3:
        raise RuntimeError("Incomplete device information")

    return {
        "address": address,
        "manufacturer": lines[0],
        "model": lines[1],
        "android": lines[2], "serial": lines[3] if len(lines)>3 else ""
    }
