from remote_logging import debug_print
import ipaddress
import subprocess
import xml.etree.ElementTree as ET


def get_network():
    output = subprocess.check_output(
        ["ip", "-o", "-4", "addr", "show", "dev", "wlan0"],
        text=True
    )

    return ipaddress.ip_interface(output.split()[3]).network


def discover():
    network = get_network()

    # Avoid enormous scans on large corporate networks.
    if network.num_addresses > 4096:
        raise RuntimeError(f"Network too large: {network}")

    debug_print(f"Scanning {network}", flush=True)

    result = subprocess.check_output([
        "nmap",
        "-n",
        "-Pn",
        "-sT",
        "-p", "5555",
        "--open",
        "--max-rate", "50",
        "--max-retries", "1",
        "-oX", "-",
        str(network)
    ], text=True, timeout=300)

    root = ET.fromstring(result)
    devices = []

    for host in root.findall("host"):
        port = host.find("./ports/port/state")

        if port is not None and port.get("state") == "open":
            address = host.find("address").get("addr")
            devices.append(address)

    return devices


if __name__ == "__main__":
    for ip in discover():
        print(f"Discovered candidate: {ip}:5555")
