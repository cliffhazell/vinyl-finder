"""Turn raw scrobbles into vinyl candidates.

Two-step process:
1. build_index(): normalise every scrobble and assign each track to one album.
   The same song played from the original release, the deluxe and a remaster
   is counted once, under the album it was most often played from (studio
   albums win over compilations).
2. evaluate(): apply the user's rule settings to that index. This is cheap,
   so changing settings in the UI is instant.
"""

from __future__ import annotations

import json
import math
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from .db import DB
from .normalize import album_key, artist_key, fold, is_compilation, track_key

SEP = "||"


def make_id(artist_n: str, album_n: str) -> str:
    return f"{artist_n}{SEP}{album_n}"


def split_id(key: str) -> tuple[str, str]:
    artist_n, _, album_n = key.partition(SEP)
    return artist_n, album_n


@dataclass
class Album:
    artist_n: str
    album_n: str
    plays: list = field(default_factory=list)          # (ts, track_n)
    raw_names: Counter = field(default_factory=Counter)  # raw album titles seen
    artist_names: Counter = field(default_factory=Counter)

    @property
    def id(self) -> str:
        return make_id(self.artist_n, self.album_n)

    @property
    def title(self) -> str:
        # Prefer the plainest spelling: most played, then shortest (base edition).
        return min(self.raw_names.items(), key=lambda kv: (-kv[1], len(kv[0])))[0]

    @property
    def lookup_title(self) -> str:
        """Shortest variant, used for API lookups so we get the base edition."""
        return min(self.raw_names, key=len)

    @property
    def artist(self) -> str:
        return self.artist_names.most_common(1)[0][0]


@dataclass
class Index:
    albums: dict
    track_names: dict          # (artist_n, track_n) -> Counter of raw track titles
    track_albums: dict         # (artist_n, track_n) -> Counter of album_n played from
    album_variants: dict       # album id -> Counter of raw album titles
    artist_names: dict         # artist_n -> Counter of raw artist names
    first_ts: int | None
    last_ts: int | None
    total: int
    built_at: float


def load_overrides(db: DB) -> dict:
    return {(r["kind"], r["artist_n"], r["raw_n"]): r["target"] for r in db.q("SELECT * FROM overrides")}


def build_index(db: DB) -> Index:
    overrides = load_overrides(db)
    artist_cache: dict = {}
    track_cache: dict = {}
    album_cache: dict = {}

    def a_key(name):
        if name not in artist_cache:
            artist_cache[name] = artist_key(name)
        return artist_cache[name]

    def t_key(a_n, name):
        ck = (a_n, name)
        if ck not in track_cache:
            track_cache[ck] = overrides.get(("track", a_n, fold(name))) or track_key(name)
        return track_cache[ck]

    def al_key(a_n, name):
        ck = (a_n, name)
        if ck not in album_cache:
            album_cache[ck] = overrides.get(("album", a_n, fold(name))) or album_key(name)
        return album_cache[ck]

    rows = db.q("SELECT ts, artist, album, track FROM scrobbles")
    track_albums: dict = defaultdict(Counter)
    track_names: dict = defaultdict(Counter)
    album_raw: dict = defaultdict(Counter)
    artist_raw: dict = defaultdict(Counter)
    normalised = []
    for ts, artist, album, track in rows:
        a_n = a_key(artist)
        t_n = t_key(a_n, track)
        al_n = al_key(a_n, album) if album else ""
        track_albums[(a_n, t_n)][al_n] += 1
        track_names[(a_n, t_n)][track] += 1
        if al_n:
            album_raw[(a_n, al_n)][album] += 1
        artist_raw[a_n][artist] += 1
        normalised.append((ts, a_n, t_n))

    # Give each song one home album. Studio albums beat compilations, then most plays.
    home: dict = {}
    for (a_n, t_n), counts in track_albums.items():
        options = [(al, n) for al, n in counts.items() if al]
        if not options:
            continue
        al_n, _ = max(options, key=lambda o: (not is_compilation(o[0]), o[1]))
        home[(a_n, t_n)] = al_n

    albums: dict = {}
    for ts, a_n, t_n in normalised:
        al_n = home.get((a_n, t_n))
        if not al_n:
            continue
        key = make_id(a_n, al_n)
        alb = albums.get(key)
        if alb is None:
            alb = albums[key] = Album(a_n, al_n)
            alb.raw_names = album_raw[(a_n, al_n)]
            alb.artist_names = artist_raw[a_n]
        alb.plays.append((ts, t_n))

    stamps = [r[0] for r in normalised]
    return Index(
        albums=albums,
        track_names=dict(track_names),
        track_albums=dict(track_albums),
        album_variants={make_id(*k): v for k, v in album_raw.items()},
        artist_names=dict(artist_raw),
        first_ts=min(stamps) if stamps else None,
        last_ts=max(stamps) if stamps else None,
        total=len(stamps),
        built_at=time.time(),
    )


def window_bounds(settings: dict, now: float | None = None) -> tuple[int, int]:
    now = now or time.time()
    end = now
    if settings.get("window_end"):
        end = datetime.combine(date.fromisoformat(settings["window_end"]), datetime.max.time(), timezone.utc).timestamp()
    if settings.get("window_start"):
        start = datetime.combine(date.fromisoformat(settings["window_start"]), datetime.min.time(), timezone.utc).timestamp()
    else:
        start = end - float(settings["window_years"]) * 365.25 * 86400
    return int(start), int(end)


def _month(ts: int) -> str:
    return time.strftime("%Y-%m", time.gmtime(ts))


def load_album_info(db: DB) -> dict:
    """album id -> {count, keys, names, source}. A row with count None means we looked and found nothing."""
    info = {}
    for r in db.q("SELECT * FROM album_info"):
        names = json.loads(r["names_json"]) if r["names_json"] else None
        keys = set(json.loads(r["tracks_json"]) or []) if r["tracks_json"] else set()
        info[make_id(r["artist_n"], r["album_n"])] = {
            "count": r["track_count"], "keys": keys, "names": names, "source": r["source"],
        }
    return info


def store_tracklist(db: DB, artist_n: str, album_n: str, names: list | None, source: str) -> None:
    ordered, seen = [], set()
    for n in names or []:
        k = track_key(n)
        if k and k not in seen:
            seen.add(k)
            ordered.append(n)
    db.x(
        "INSERT OR REPLACE INTO album_info(artist_n, album_n, track_count, tracks_json, fetched_at, names_json, source) "
        "VALUES (?,?,?,?,?,?,?)",
        (artist_n, album_n, len(ordered) or None, json.dumps(sorted(seen)), int(time.time()),
         json.dumps(ordered) if ordered else None, source if ordered else None),
    )


def _track_stats(alb: Album, start: int, end: int):
    counts: Counter = Counter()
    months: dict = defaultdict(set)
    album_months = set()
    for ts, t_n in alb.plays:
        if start <= ts <= end:
            counts[t_n] += 1
            m = _month(ts)
            months[t_n].add(m)
            album_months.add(m)
    return counts, months, album_months


def albums_needing_tracklists(index: Index, settings: dict, known: set, now: float | None = None) -> list[Album]:
    """Albums that could pass the album rule but whose real track count is unknown."""
    start, end = window_bounds(settings, now)
    need = max(3, math.ceil(settings["album_min_tracks"] * settings["album_min_track_pct"] / 100))
    out = []
    for alb in index.albums.values():
        if alb.id in known:
            continue
        counts, _, album_months = _track_stats(alb, start, end)
        qualifying = sum(1 for n in counts.values() if n >= settings["album_min_track_plays"])
        if qualifying >= need and len(album_months) >= settings["album_min_months"]:
            out.append(alb)
    return out


def evaluate(index: Index, settings: dict, album_info: dict, now: float | None = None) -> list[dict]:
    now = now or time.time()
    start, end = window_bounds(settings, now)
    this_year = time.gmtime(now).tm_year
    year_ago = now - 365 * 86400
    s = settings
    results = []

    for alb in index.albums.values():
        if not s["include_compilations"] and is_compilation(alb.album_n):
            continue
        counts, months, album_months = _track_stats(alb, start, end)
        window_total = sum(counts.values())
        if window_total < min(s["track_min_plays"], s["album_min_track_plays"] * 3):
            continue

        # Rule A: one track, many plays, spread over months.
        top_track, top_plays = counts.most_common(1)[0]
        track_rule = top_plays >= s["track_min_plays"] and len(months[top_track]) >= s["track_min_months"]

        # Rule B: most of the album, several plays each, over several months.
        info = album_info.get(alb.id) or {}
        known_count, official = info.get("count"), info.get("keys") or set()
        heard = {t for _, t in alb.plays}
        total_tracks = known_count or len(heard)
        estimated = not known_count
        qualifying_tracks = [t for t, n in counts.items() if n >= s["album_min_track_plays"]]
        # With a real tracklist, only official tracks count (not demos/bonus cuts),
        # unless the titles barely line up, which means Last.fm's list is a different edition.
        if official and len(heard & official) * 2 >= len(heard):
            qualifying_tracks = [t for t in qualifying_tracks if t in official]
        qualifying = len(qualifying_tracks)
        coverage = min(1.0, qualifying / total_tracks) if total_tracks else 0.0
        album_rule = (
            total_tracks >= s["album_min_tracks"]
            and coverage * 100 >= s["album_min_track_pct"]
            and len(album_months) >= s["album_min_months"]
        )
        if not (album_rule or (track_rule and s["track_rule_alone"])):
            continue
        tracklist = _tracklist(index, alb, counts, info, official if official and len(heard & official) * 2 >= len(heard) else set())

        # All-time shape of the listening: when did it peak, is it quiet now?
        years = Counter(time.gmtime(ts).tm_year for ts, _ in alb.plays)
        peak_year = max(years.items(), key=lambda kv: (kv[1], kv[0]))[0]
        last_ts = max(ts for ts, _ in alb.plays)
        recent = sum(1 for ts, _ in alb.plays if ts >= year_ago)
        forgotten = peak_year <= this_year - s["forgotten_peak_years_ago"] and recent <= s["forgotten_recent_max"]

        loved_tracks = sum(1 for t in qualifying_tracks if counts[t] >= s["love_track_plays"])
        love = (
            total_tracks >= s["album_min_tracks"] and loved_tracks / total_tracks * 100 >= s["love_track_pct"]
        ) or window_total >= s["love_total_plays"]

        reasons = []
        if album_rule:
            reasons.append(
                f"{qualifying}/{total_tracks}{'?' if estimated else ''} tracks played "
                f"{s['album_min_track_plays']}+ times, across {len(album_months)} months"
            )
        if track_rule:
            name = index.track_names[(alb.artist_n, top_track)].most_common(1)[0][0]
            reasons.append(f"“{name}” played {top_plays} times across {len(months[top_track])} months")
        if forgotten:
            quiet = "no plays" if recent == 0 else f"only {recent} play{'s' if recent != 1 else ''}"
            reasons.append(f"peaked in {peak_year}, {quiet} in the last year")

        score = (
            coverage * 50
            + min(window_total, 300) / 300 * 30
            + min(top_plays, 100) / 100 * 10
            + (10 if track_rule else 0)
            + (20 if forgotten else 0)
        )
        results.append(
            {
                "id": alb.id,
                "artist_n": alb.artist_n,
                "album_n": alb.album_n,
                "artist": alb.artist,
                "title": alb.title,
                "lookup_title": alb.lookup_title,
                "variants": sorted(alb.raw_names),
                "window_plays": window_total,
                "all_time_plays": len(alb.plays),
                "tracks_total": total_tracks,
                "tracks_estimated": estimated,
                "tracklist_status": "found" if known_count else ("not_found" if alb.id in album_info else "not_checked"),
                "tracklist": tracklist,
                "history": _history(alb, start, now),
                "tracks_played": sum(1 for t in tracklist if t["plays"] and not t["extra"]),
                "single_track": track_rule and not album_rule,
                "tracks_qualifying": qualifying,
                "coverage": round(coverage * 100),
                "months": len(album_months),
                "top_track_plays": top_plays,
                "peak_year": peak_year,
                "last_played": time.strftime("%Y-%m-%d", time.gmtime(last_ts)),
                "recent_plays": recent,
                "track_rule": track_rule,
                "album_rule": album_rule,
                "forgotten": forgotten,
                "love": love,
                "reasons": reasons,
                "score": round(score, 1),
            }
        )
    results.sort(key=lambda r: -r["score"])
    return results


def _history(alb: Album, window_start: int, now: float) -> dict:
    """Plays over time, from the album's first play until now.

    Bucket size follows how long it has been in your history: months for up to
    3 years, quarters for up to 8 years, years beyond that.
    """
    first = time.gmtime(min(ts for ts, _ in alb.plays))
    last = time.gmtime(now)
    span = (last.tm_year - first.tm_year) * 12 + last.tm_mon - first.tm_mon + 1
    unit = "month" if span <= 36 else "quarter" if span <= 96 else "year"

    def key(t):
        if unit == "month":
            return (t.tm_year, t.tm_mon)
        if unit == "quarter":
            return (t.tm_year, (t.tm_mon - 1) // 3 + 1)
        return (t.tm_year, 1)

    def step(k):
        y, p = k
        per_year = {"month": 12, "quarter": 4, "year": 1}[unit]
        return (y + 1, 1) if p >= per_year else (y, p + 1)

    def label(k):
        y, p = k
        return {"month": f"{y}-{p:02d}", "quarter": f"{y} Q{p}", "year": str(y)}[unit]

    counts = Counter(key(time.gmtime(ts)) for ts, _ in alb.plays)
    win_key = key(time.gmtime(max(window_start, 0)))
    bins, k, end = [], key(first), key(last)
    while k <= end:
        bins.append([label(k), counts.get(k, 0), k >= win_key])
        k = step(k)
    return {"unit": unit, "bins": bins}


def _tracklist(index: Index, alb: Album, counts: Counter, info: dict, official: set) -> list[dict]:
    """The album's tracks in order with plays in the window; unplayed tracks included.

    Without a known tracklist, played tracks are listed by plays. Played tracks that
    are not on the official tracklist (bonus cuts, demos) come last, marked extra.
    """
    all_time = Counter(t for _, t in alb.plays)

    def row(key, title, extra=False):
        return {"title": title, "plays": counts.get(key, 0), "all_time": all_time.get(key, 0), "extra": extra}

    def played_title(key):
        return index.track_names[(alb.artist_n, key)].most_common(1)[0][0]

    rows, seen = [], set()
    names = info.get("names") if official else None
    if names:
        for n in names:
            k = track_key(n)
            if k in seen:
                continue
            seen.add(k)
            rows.append(row(k, played_title(k) if k in all_time else n))
    for k, _ in all_time.most_common():
        if k not in seen and not (official and k in official):
            rows.append(row(k, played_title(k), extra=bool(names)))
    if not names:
        rows.sort(key=lambda r: -r["plays"])
    return rows


def album_detail(index: Index, album_id: str, settings: dict, now: float | None = None) -> dict | None:
    alb = index.albums.get(album_id)
    if not alb:
        return None
    start, end = window_bounds(settings, now)
    counts, months, _ = _track_stats(alb, start, end)
    all_time = Counter(t for _, t in alb.plays)
    tracks = []
    for t_n, n in all_time.most_common():
        names = index.track_names[(alb.artist_n, t_n)]
        tracks.append(
            {
                "title": names.most_common(1)[0][0],
                "variants": sorted(names),
                "window_plays": counts.get(t_n, 0),
                "months": len(months.get(t_n, ())),
                "all_time_plays": n,
            }
        )
    return {"id": alb.id, "artist": alb.artist, "title": alb.title, "variants": sorted(alb.raw_names), "tracks": tracks}


def merge_report(index: Index, limit: int = 300) -> dict:
    """Everything that was grouped together, so the user can check it."""
    albums = []
    for key, variants in index.album_variants.items():
        if len(variants) > 1:
            a_n, al_n = split_id(key)
            albums.append(
                {
                    "artist_n": a_n,
                    "album_n": al_n,
                    "artist": index.artist_names[a_n].most_common(1)[0][0],
                    "variants": [{"name": n, "plays": c, "raw_n": fold(n)} for n, c in variants.most_common()],
                    "plays": sum(variants.values()),
                }
            )
    albums.sort(key=lambda a: -a["plays"])
    tracks = []
    for (a_n, t_n), variants in index.track_names.items():
        if len(variants) > 1:
            tracks.append(
                {
                    "artist_n": a_n,
                    "artist": index.artist_names[a_n].most_common(1)[0][0],
                    "track_n": t_n,
                    "variants": [{"name": n, "plays": c, "raw_n": fold(n)} for n, c in variants.most_common()],
                    "plays": sum(variants.values()),
                }
            )
    tracks.sort(key=lambda t: -t["plays"])
    return {"albums": albums[:limit], "tracks": tracks[:limit]}
