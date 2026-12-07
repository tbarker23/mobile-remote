#!/usr/bin/env python3

import gzip
import json
import os
import re
import sqlite3
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET

from datetime import datetime
from pathlib import Path

STATE = Path.home() / ".local/state/mobile-remote/epg"
DB = STATE / "guide.db"
CONFIG = STATE / "config.json"

FEEDS = {
    "national": "https://epgtalk.com/US_lite.xml.gz",
    "local": "https://epgtalk.com/US_local_guide.xml.gz",
}

SPORTS = [
    "ESPN", "ESPN2", "ESPNEWS", "ESPNU",
    "FS1", "FS2", "NFL Network", "NBA TV",
    "Golf Channel", "SEC Network",
    "ACC Network", "Big Ten Network",
]

ENTERTAINMENT = [
    "TNT", "TBS", "USA", "FX", "AMC",
    "Comedy Central", "Disney Channel",
    "Food Network", "HGTV", "Discovery",
    "Bravo", "E!", "National Geographic",
    "History", "Lifetime", "Freeform",
    "Paramount Network", "Syfy", "TCM",
]

NEWS = [
    "CNN", "Fox News", "MSNBC",
    "CNBC", "BBC News", "Fox Business",
]

NATIONAL = SPORTS + ENTERTAINMENT + NEWS
NETWORKS = ["ABC", "CBS", "NBC", "FOX", "PBS"]

DEFAULT_CONFIG = {
    "market": "Denver",
    "hours": 48,
    "feeds": FEEDS,
}


def config():
    result = dict(DEFAULT_CONFIG)

    if CONFIG.exists():
        result.update(json.loads(CONFIG.read_text()))

    return result


def timestamp(value):
    return int(datetime.strptime(
        value.strip(), "%Y%m%d%H%M%S %z"
    ).timestamp())


def elements(path):
    with gzip.open(path, "rb") as source:
        parser = ET.iterparse(
            source, events=("start", "end")
        )

        _, root = next(parser)

        for event, elem in parser:
            if event == "end" and elem.tag in (
                "channel", "programme"
            ):
                yield elem
                root.clear()


def download(url, destination):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "MobileRemote/0.6"}
    )

    with urllib.request.urlopen(
        request, timeout=60
    ) as response:
        with open(destination, "wb") as output:
            total = 0

            while True:
                chunk = response.read(65536)

                if not chunk:
                    break

                total += len(chunk)

                if total > 64 * 1024 * 1024:
                    raise RuntimeError("EPG feed too large")

                output.write(chunk)


def match_channel(names, source, market):
    for name in names:
        name = name.strip()

        if source == "local":
            for network in NETWORKS:
                if name.casefold() == (
                    f"{network} {market}".casefold()
                ):
                    return network, "Local", 1

        else:
            for channel in NATIONAL:
                pattern = (
                    re.escape(channel)
                    + r"(?: East)?(?: HD)?"
                )

                if re.fullmatch(pattern, name, re.I):
                    category = (
                        "Sports" if channel in SPORTS
                        else "News" if channel in NEWS
                        else "Entertainment"
                    )

                    score = 2 if name.endswith(" HD") else 1

                    return channel, category, score

    return None


def import_feed(conn, path, source, cfg):
    candidates = {}

    for elem in elements(path):
        if elem.tag != "channel":
            continue

        names = [
            n.text or ""
            for n in elem.findall("display-name")
        ]

        match = match_channel(
            names, source, cfg["market"]
        )

        if not match:
            continue

        name, category, score = match
        channel_id = elem.get("id")

        if not channel_id:
            continue

        if name in candidates:
            if candidates[name]["score"] >= score:
                continue

        candidates[name] = {
            "id": channel_id,
            "name": name,
            "category": category,
            "score": score,
        }

    selected = {
        c["id"]: c
        for c in candidates.values()
    }

    for channel in selected.values():
        conn.execute(
            """
            INSERT INTO channels
            (id, name, category, source)
            VALUES (?, ?, ?, ?)
            """,
            (
                channel["id"],
                channel["name"],
                channel["category"],
                source,
            )
        )

    now = int(time.time())
    end = now + int(cfg["hours"]) * 3600
    count = 0

    for elem in elements(path):
        if elem.tag != "programme":
            continue

        channel_id = elem.get("channel")

        if channel_id not in selected:
            continue

        try:
            start = timestamp(elem.get("start", ""))
            stop = timestamp(elem.get("stop", ""))
        except (ValueError, TypeError):
            continue

        if stop <= now or start >= end or stop <= start:
            continue

        title = elem.findtext("title") or "Unknown"
        description = elem.findtext("desc") or ""
        category = elem.findtext("category") or ""

        conn.execute(
            """
            INSERT OR IGNORE INTO programs
            (channel_id, start, stop, title,
             description, category)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                channel_id,
                start,
                stop,
                title,
                description[:2000],
                category,
            )
        )

        count += 1

    return len(selected), count


def refresh():
    STATE.mkdir(parents=True, exist_ok=True)
    cfg = config()

    with tempfile.TemporaryDirectory(dir=STATE) as tmp:
        tmp = Path(tmp)
        new_db = tmp / "guide.db"

        conn = sqlite3.connect(new_db)

        try:
            conn.executescript("""
                CREATE TABLE channels (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT,
                    source TEXT
                );

                CREATE TABLE programs (
                    channel_id TEXT NOT NULL,
                    start INTEGER NOT NULL,
                    stop INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT,
                    category TEXT,
                    PRIMARY KEY (channel_id, start, title)
                );

                CREATE INDEX programs_time
                ON programs(start, stop);

                CREATE TABLE metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
            """)

            total = 0

            for source, url in cfg["feeds"].items():
                path = tmp / f"{source}.xml.gz"

                download(url, path)

                channels, programs = import_feed(
                    conn, path, source, cfg
                )

                print(
                    f"{source}: {channels} channels, "
                    f"{programs} programs",
                    flush=True
                )

                if not programs:
                    raise RuntimeError(
                        f"No current listings from {source}"
                    )

                total += programs

            if not total:
                raise RuntimeError("Empty guide")

            conn.execute(
                "INSERT INTO metadata VALUES (?, ?)",
                ("updated", str(int(time.time())))
            )

            conn.commit()

        finally:
            conn.close()

        os.replace(new_db, DB)

    print("EPG refresh complete", flush=True)


def query(sql, params=()):
    if not DB.exists():
        return []

    conn = sqlite3.connect(
        DB.as_uri() + "?mode=ro", uri=True
    )

    conn.row_factory = sqlite3.Row

    try:
        return [
            dict(row)
            for row in conn.execute(sql, params)
        ]
    finally:
        conn.close()


def channels():
    return query("""
        SELECT c.*
        FROM channels c
        WHERE EXISTS (
            SELECT 1 FROM programs p
            WHERE p.channel_id = c.id
            AND p.stop > ?
        )
        ORDER BY
            CASE category
                WHEN 'Local' THEN 0
                WHEN 'Sports' THEN 1
                ELSE 2
            END,
            name
    """, (int(time.time()),))


def programs(start=None, hours=3):
    start = int(start or time.time())
    hours = max(1, min(int(hours), 48))
    stop = start + hours * 3600

    return query("""
        SELECT p.*, c.name AS channel
        FROM programs p
        JOIN channels c ON c.id = p.channel_id
        WHERE p.stop > ?
        AND p.start < ?
        ORDER BY c.name, p.start
    """, (start, stop))


def status():
    updated = query(
        "SELECT value FROM metadata WHERE key='updated'"
    )

    return {
        "ready": DB.exists(),
        "market": config()["market"],
        "updated": int(updated[0]["value"]) if updated else None,
        "channels": len(channels()),
        "size": DB.stat().st_size if DB.exists() else 0,
    }


if __name__ == "__main__":
    import sys

    command = sys.argv[1] if len(sys.argv) > 1 else "status"

    if command == "refresh":
        refresh()
    elif command == "channels":
        print(json.dumps(channels(), indent=2))
    elif command == "now":
        print(json.dumps(programs(hours=1), indent=2))
    else:
        print(json.dumps(status(), indent=2))
