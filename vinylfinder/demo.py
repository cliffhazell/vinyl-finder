"""Made-up listening history so the app can be tried without any accounts.

The artists are fictional. The data deliberately includes the messy cases the
app has to handle: deluxe/remaster labels, a remix that must stay separate, a
one-week binge, an album played through once, and a compilation.
"""

from __future__ import annotations

import json
import random
import time

from .analysis import store_tracklist
from .db import DB

DAY = 86400


def _ts(year, month, day=1):
    return int(time.mktime((year, month, day, 12, 0, 0, 0, 0, 0)))


def seed(db: DB, now: float | None = None) -> int:
    rnd = random.Random(7)
    now = now or time.time()
    rows = []

    def plays(artist, album, track, n, start, end):
        for _ in range(n):
            rows.append((rnd.randint(start, end), artist, album, track))

    # 1. Loved album, peaked years ago, played from three different editions.
    lantern = ["Low Tide Static", "Glass Weather", "Harbour Lights", "Copper Wire", "The Long Way Round",
               "Undertow", "Paper Moon Motel", "Static Bloom", "Northern Line", "Last Ferry"]
    for i, t in enumerate(lantern):
        plays("The Lantern Hours", "Glass Weather", t, 10 + i % 4, _ts(2017, 3), _ts(2019, 6))
        plays("The Lantern Hours", "Glass Weather (Deluxe Edition)", t, 4, _ts(2018, 1), _ts(2019, 2))
        plays("The Lantern Hours", "Glass Weather [2021 Remaster]", f"{t} - Remastered 2021", 2,
              _ts(2021, 5), _ts(2021, 9))
    plays("The Lantern Hours", "Glass Weather (Deluxe Edition)", "Glass Weather (Demo)", 6, _ts(2018, 1), _ts(2019, 1))
    plays("The Lantern Hours", "Greatest Hits", "Glass Weather", 5, _ts(2019, 1), _ts(2019, 12))

    # 2. Solid album habit, a bit more recent.
    for t in ["Northbound", "Salt Roads", "Kilometre Zero", "Ash & Cedar", "Rivers Run Late", "Quiet Engine",
              "Lighthouse Keeper"]:
        plays("Mira Solano", "Northbound", t, rnd.randint(8, 16), _ts(2019, 2), _ts(2020, 11))

    # 3. One track loved for years (not enough on its own by default); its remix is a different recording.
    plays("Kestrel Union", "Halcyon Static", "Halcyon Static", 70, _ts(2017, 6), _ts(2020, 9))
    plays("Kestrel Union", "Halcyon Static (Remixes)", "Halcyon Static (Night Drive Remix)", 20,
          _ts(2018, 1), _ts(2018, 12))
    plays("Kestrel Union", "Halcyon Static", "Second Sun", 3, _ts(2018, 1), _ts(2019, 1))

    # 4. One-week binge: lots of plays but no sustained interest.
    plays("Ochre Fields", "Summer Static", "Heatwave", 45, _ts(2018, 7, 1), _ts(2018, 7, 7))

    # 5. Played through once.
    for t in ["One", "Two", "Three", "Four", "Five", "Six"]:
        plays("Velvet Antenna", "Numbers", t, 1, _ts(2020, 4), _ts(2020, 4, 2))

    # 6. Current favourite (qualifies but is not "forgotten").
    for t in ["Signal Fires", "Kites", "Tin Roof", "Morning Static", "Lowlands", "Embers"]:
        plays("Paper Comets", "Signal Fires", t, rnd.randint(10, 16), int(now - 300 * DAY), int(now - 5 * DAY))

    # Background noise: lots of artists with a handful of plays.
    for a in range(60):
        for t in range(rnd.randint(1, 6)):
            plays(f"Background Artist {a}", f"Record {a}", f"Song {t}", rnd.randint(1, 4), _ts(2016, 1), int(now))

    # Fix duplicate timestamps for the same artist/track pair.
    seen = set()
    unique = []
    for ts, artist, album, track in rows:
        while (ts, artist, track) in seen:
            ts += 1
        seen.add((ts, artist, track))
        unique.append((ts, artist, album, track))

    db.many("INSERT OR IGNORE INTO scrobbles VALUES (?,?,?,?)", unique)
    db.set("backfill_complete", True)
    # Pretend we already looked up real tracklists.
    for artist_n, album_n, tracks in [
        ("the lantern hours", "glass weather", lantern),
        ("mira solano", "northbound", ["Northbound", "Salt Roads", "Kilometre Zero", "Harbour Wall", "Ash & Cedar",
                                       "Rivers Run Late", "Quiet Engine", "Lighthouse Keeper"]),
        ("paper comets", "signal fires", ["Kites", "Signal Fires", "Tin Roof", "Morning Static", "Lowlands",
                                         "Embers", "Coda"]),
    ]:
        store_tracklist(db, artist_n, album_n, tracks, "demo")
    return len(unique)
