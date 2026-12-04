# Mobile Remote

A standalone, portable Android TV and Fire TV remote
designed for the Raspberry Pi Zero W.

## Features

- ARMv6-compatible Python ADB implementation
- Automatic local network discovery
- Dynamic TV selection and pairing
- Remote navigation and playback controls
- Streaming application shortcuts
- Live playback and volume information
- Sleep timers
- Automatic Wi-Fi fallback hotspot
- Browser-based Wi-Fi provisioning
- Persistent Wi-Fi profiles
- Automatic systemd startup
- Password-free local remote interface

## URLs

Normal operation:

http://mobileremote.local

Wi-Fi setup:

http://setup.mobileremote

Wi-Fi setup fallback:

http://10.42.0.1

## Architecture

- mobile_server.py: Remote HTTP API
- adb_manager.py: Python ADB connections
- discovery.py: Local network scanning
- registry.py: Discovered device registry
- live_tv.py: TV status and controls
- index.html: Remote frontend
- wifi-setup/setup.py: Wi-Fi provisioning and HTTP routing
- deploy/: System service and network configuration

## Hardware

Developed on Raspberry Pi Zero W Rev 1.1.

Requires a 2.4 GHz Wi-Fi network and compatible
ADB-enabled television devices.

## Security

Designed for trusted local networks.
Do not expose the remote directly to the internet.

ADB keys and saved Wi-Fi credentials must never
be committed to the repository.

The current setup hotspot uses a development password.

## Roadmap

- Persistent TV identities
- Automatic device reconnection
- Custom device names
- Unique setup hotspot credentials
- Automated installation script
- Flashable Raspberry Pi OS image
