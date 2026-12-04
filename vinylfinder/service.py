"""Orchestration: background jobs, caches, and the glue between APIs and DB."""

from __future__ import annotations

import json
import threading
import time
import traceback

from . import analysis
from .config import DATA_DIR, DEFAULT_SETTINGS, Credentials
from .db import DB
from .discogs import Discogs, choose, shortlist, version_summary
from .lastfm import LastFM
from .normalize import album_key, artist_key, fold, track_key

MARKET_TTL = 24 * 3600


class Jobs:
    """Background work, polled by the UI.

    start(): one run per name at a time (syncs).
    enqueue(): a work queue per name; items added while it runs join the queue.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.state: dict = {}

    def snapshot(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self.state, default=str))

    def enqueue(self, name: str, items: list, worker) -> dict:
        """worker(item, state) handles one item. Returns how many were added and queue length."""
        with self._lock:
            st = self.state.get(name)
            if st and st.get("running") and "queue" in st:
                new = [i for i in dict.fromkeys(items) if i not in st["queue"] and i != st.get("current")]
                st["queue"].extend(new)
                st["total"] += len(new)
                return {"added": len(new), "waiting": len(st["queue"]), "started": False}
            todo = list(dict.fromkeys(items))
            st = self.state[name] = {"running": True, "done": 0, "total": len(todo), "queue": todo, "current": None,
                                     "message": "Starting…", "error": None, "failed": 0, "started": time.time()}

        def run():
            while True:
                with self._lock:
                    if not st["queue"]:
                        st.update(running=False, current=None, finished=time.time())
                        return
                    item = st["current"] = st["queue"].pop(0)
                try:
                    worker(item, st)
                except Exception as exc:  # one bad item shouldn't stop the queue
                    traceback.print_exc()
                    st["failed"] += 1
                    st["error"] = str(exc)
                with self._lock:
                    st["done"] += 1

        result = {"added": len(todo), "waiting": len(todo), "started": True}  # before the worker pops
        threading.Thread(target=run, daemon=True).start()
        return result

    def start(self, name: str, fn, *args) -> bool:
        with self._lock:
            if self.state.get(name, {}).get("running"):
                return False
            self.state[name] = {"running": True, "done": 0, "total": 0, "message": "Starting…", "error": None,
                                "started": time.time()}

        def run():
            try:
                fn(self.state[name], *args)
                self.state[name]["message"] = self.state[name].get("message") or "Done"
            except Exception as exc:  # surfaced in the UI
                traceback.print_exc()
                self.state[name]["error"] = str(exc)
            finally:
                self.state[name]["running"] = False
                self.state[name]["finished"] = time.time()

        threading.Thread(target=run, daemon=True).start()
        return True


class Service:
    def __init__(self, data_dir=DATA_DIR):
        self.db = DB(data_dir / "vinyl-finder.db")
        self.creds = Credentials(data_dir / "credentials.json")
        self.jobs = Jobs()
        self._index = None
        self._index_key = None
        self._index_lock = threading.Lock()
        from .japan import Japan

        self.japan = Japan(self)

    # --- settings & clients -------------------------------------------------
    def settings(self) -> dict:
        return {**DEFAULT_SETTINGS, **self.db.get("settings", {})}

    def save_settings(self, updates: dict) -> dict:
        current = self.settings()
        for key, default in DEFAULT_SETTINGS.items():
            if key not in updates:
                continue
            value = updates[key]
            if isinstance(default, bool):
                value = bool(value)
            elif isinstance(default, (int, float)):
                value = type(default)(value)
            else:
                value = str(value or "")
            current[key] = value
        self.db.set("settings", current)
        return current

    def lastfm(self) -> LastFM:
        c = self.creds.load()
        return LastFM(c.get("lastfm_api_key", ""), c.get("lastfm_user", ""))

    def discogs(self) -> Discogs:
        c = self.creds.load()
        return Discogs(c.get("discogs_token", ""), c.get("discogs_user", ""), c.get("currency", "SEK"))

    # --- index ----------------------------------------------------------------
    def index(self) -> analysis.Index:
        key = (
            tuple(self.db.one("SELECT COUNT(*) n, MAX(ts) m FROM scrobbles")),
            self.db.get("overrides_version", 0),
        )
        with self._index_lock:
            if self._index is None or self._index_key != key:
                self._index = analysis.build_index(self.db)
                self._index_key = key
            return self._index

    def bump_overrides(self):
        self.db.set("overrides_version", self.db.get("overrides_version", 0) + 1)

    # --- Last.fm sync -----------------------------------------------------------
    def sync_lastfm(self, job: dict):
        lf = self.lastfm()
        insert = "INSERT OR IGNORE INTO scrobbles(ts, artist, album, track) VALUES (?,?,?,?)"
        newest = self.db.one("SELECT MAX(ts) m FROM scrobbles")["m"]

        # 1) New scrobbles since the last sync.
        if newest:
            page, pages = 1, 1
            while page <= pages:
                rows, pages, total = lf.recent_page(page=page, frm=newest + 1)
                job.update(total=total, message=f"New plays: page {page}/{max(pages, 1)}")
                self.db.many(insert, rows)
                job["done"] += len(rows)
                page += 1

        # 2) Backfill older history, resumable via a cursor.
        if not self.db.get("backfill_complete"):
            cursor = self.db.get("backfill_cursor")
            first = True
            while True:
                rows, pages, total = lf.recent_page(page=1, to=cursor)
                if first:
                    job["total"] = job["done"] + total
                    first = False
                if not rows:
                    self.db.set("backfill_complete", True)
                    break
                self.db.many(insert, rows)
                job["done"] += len(rows)
                cursor = min(r[0] for r in rows) - 1
                self.db.set("backfill_cursor", cursor)
                job["message"] = "History: back to " + time.strftime("%Y-%m-%d", time.gmtime(cursor))
                if pages <= 1:
                    self.db.set("backfill_complete", True)
                    break

        # 3) Real track counts for albums that might pass the album rule.
        self.fetch_tracklists(job, lf)
        job["message"] = f"Synced. {self.db.one('SELECT COUNT(*) n FROM scrobbles')['n']:,} plays stored."

    def fetch_tracklists(self, job: dict, lf: LastFM | None = None):
        lf = lf or self.lastfm()
        idx = self.index()
        info = analysis.load_album_info(self.db)
        # Albums that might pass the album rule, plus every current candidate
        # (so its tracklist can be shown), plus rows saved before track order was kept.
        todo = {a.id: a for a in analysis.albums_needing_tracklists(idx, self.settings(), set(info))}
        for c in analysis.evaluate(idx, self.settings(), info):
            i = info.get(c["id"])
            if i is None or (i["count"] and not i["names"]):
                todo[c["id"]] = idx.albums[c["id"]]
        todo = list(todo.values())
        job.update(done=0, total=len(todo))
        for i, alb in enumerate(todo, 1):
            job["message"] = f"Album tracklists {i}/{len(todo)}: {alb.artist} – {alb.title}"
            names = lf.album_tracks(alb.artist, alb.lookup_title)
            if names is None and alb.lookup_title != alb.title:
                names = lf.album_tracks(alb.artist, alb.title)
            analysis.store_tracklist(self.db, alb.artist_n, alb.album_n, names, "Last.fm")
            job["done"] = i

    # --- Discogs account sync --------------------------------------------------
    def sync_discogs(self, job: dict):
        dc = self.discogs()
        job["message"] = "Reading your collection…"
        coll = []
        for item in dc.collection():
            b = item.get("basic_information", {})
            artist = ", ".join(a.get("name", "") for a in b.get("artists", []))
            coll.append((b.get("id"), b.get("master_id") or None, artist, b.get("title", ""),
                         artist_key(b.get("artists", [{}])[0].get("name", "")), album_key(b.get("title", ""))))
            job["done"] = len(coll)
        self.db.x("DELETE FROM discogs_collection")
        self.db.many("INSERT OR REPLACE INTO discogs_collection VALUES (?,?,?,?,?,?)", coll)

        job["message"] = "Reading your wantlist…"
        wants = []
        for item in dc.wants():
            wants.append(self._want_row(item))
        self.db.x("DELETE FROM discogs_wants")
        self.db.many("INSERT OR REPLACE INTO discogs_wants VALUES (?,?,?,?,?,?,?,?,?,?,?)", wants)
        self.db.x("DELETE FROM priority WHERE release_id NOT IN (SELECT release_id FROM discogs_wants)")
        self.db.set("discogs_synced_at", int(time.time()))
        job["message"] = f"Collection: {len(coll)} releases. Wantlist: {len(wants)} releases."

    @staticmethod
    def _want_row(item: dict):
        b = item.get("basic_information", {})
        artist = ", ".join(a.get("name", "") for a in b.get("artists", []))
        fmt = "; ".join(
            ", ".join([f.get("name", "")] + (f.get("descriptions") or []) + ([f["text"]] if f.get("text") else []))
            for f in b.get("formats", [])
        )
        return (
            b.get("id"), b.get("master_id") or None, artist, b.get("title", ""), b.get("year") or None, fmt,
            b.get("thumb", ""), item.get("date_added", ""), item.get("notes", ""),
            artist_key(b.get("artists", [{}])[0].get("name", "")), album_key(b.get("title", "")),
        )

    def owned_and_wanted(self):
        owned_m = {r["master_id"] for r in self.db.q("SELECT master_id FROM discogs_collection") if r["master_id"]}
        owned_n = {analysis.make_id(r["artist_n"], r["album_n"]) for r in self.db.q("SELECT artist_n, album_n FROM discogs_collection")}
        wanted_m = {r["master_id"] for r in self.db.q("SELECT master_id FROM discogs_wants") if r["master_id"]}
        wanted_n = {analysis.make_id(r["artist_n"], r["album_n"]) for r in self.db.q("SELECT artist_n, album_n FROM discogs_wants")}
        return owned_m, owned_n, wanted_m, wanted_n

    # --- Matching candidates to Discogs ----------------------------------------
    def market(self, dc: Discogs, release_id: int, max_age: int = MARKET_TTL) -> dict:
        row = self.db.one("SELECT * FROM market WHERE release_id=?", (release_id,))
        if row and time.time() - row["fetched_at"] < max_age:
            return {"lowest": row["lowest"], "currency": row["currency"], "num_for_sale": row["num_for_sale"],
                    "price_checked": row["fetched_at"]}
        stats = dc.market_stats(release_id)
        now = int(time.time())
        self.db.x("INSERT OR REPLACE INTO market VALUES (?,?,?,?,?)",
                  (release_id, stats["lowest"], stats["currency"], stats["num_for_sale"], now))
        return {**stats, "price_checked": now}

    def match_album(self, dc: Discogs, cand: dict) -> dict:
        found = dc.find_master(cand["artist"], cand["lookup_title"]) or dc.find_master(cand["artist"], cand["title"])
        if not found:
            return {"status": "not_found"}
        master_id = found.get("master_id") if found["kind"] == "release" else found.get("id")
        if master_id:
            versions = dc.vinyl_versions(master_id)
        else:
            versions = [{"id": found["id"], "title": found.get("title"), "format": ", ".join(found.get("format", [])),
                         "label": ", ".join(found.get("label", [])[:1]), "country": found.get("country"),
                         "released": found.get("year"), "major_formats": ["Vinyl"], "thumb": found.get("thumb")}]
        if master_id:
            self._discogs_tracklist(dc, cand, master_id)
        if not versions:
            return {"status": "no_vinyl", "master_id": master_id, "cover": found.get("cover_image") or found.get("thumb")}
        priced = []
        for v in shortlist(versions, cand["love"]):
            s = version_summary(v)
            s.update(self.market(dc, s["release_id"]))
            priced.append(s)
        pick = choose(priced, cand["love"])
        others = [version_summary(v) for v in versions if v["id"] not in {p["release_id"] for p in priced}]
        return {
            "status": "ok",
            "master_id": master_id,
            "master_url": f"https://www.discogs.com/master/{master_id}" if master_id else None,
            "cover": found.get("cover_image") or found.get("thumb"),
            "vinyl_versions": len(versions),
            "suggested": pick["release_id"] if pick else None,
            "suggest_reason": (
                "special pressing for an album you clearly love" if pick and cand["love"] and pick["special"]
                else "cheapest of the most recent pressings for sale" if pick
                else "no vinyl copies for sale right now"
            ),
            "priced": priced,
            "others": others[:60],
        }

    def _discogs_tracklist(self, dc: Discogs, cand: dict, master_id: int) -> None:
        """Use the Discogs tracklist when Last.fm had none (one extra API call)."""
        row = self.db.one("SELECT names_json FROM album_info WHERE artist_n=? AND album_n=?",
                          (cand["artist_n"], cand["album_n"]))
        if row and row["names_json"]:
            return
        names = dc.master_tracklist(master_id)
        if names:
            analysis.store_tracklist(self.db, cand["artist_n"], cand["album_n"], names, "Discogs")

    def queue_match(self, ids: list[str]) -> dict:
        """Match albums on Discogs one at a time; more can be added while it runs."""
        dc = self.discogs()
        cache: dict = {}

        def worker(album_id, st):
            if album_id not in cache:  # candidates can change between items (new rules, syncs)
                cache.clear()
                cache.update({c["id"]: c for c in self.candidates(include_hidden=True)})
            cand = cache.get(album_id)
            if not cand:
                return
            st["message"] = f"{cand['artist']} – {cand['title']}"
            data = self.match_album(dc, cand)
            self.db.x(
                "INSERT INTO discogs_match(artist_n, album_n, data_json, fetched_at) VALUES (?,?,?,?) "
                "ON CONFLICT(artist_n, album_n) DO UPDATE SET data_json=excluded.data_json, fetched_at=excluded.fetched_at",
                (cand["artist_n"], cand["album_n"], json.dumps(data), int(time.time())),
            )
            st["last_done"] = album_id

        return self.jobs.enqueue("match", ids, worker)

    # --- Candidate list ----------------------------------------------------------
    def candidates(self, include_hidden: bool = False) -> list[dict]:
        idx = self.index()
        results = analysis.evaluate(idx, self.settings(), analysis.load_album_info(self.db))
        dismissed = {analysis.make_id(r["artist_n"], r["album_n"]) for r in self.db.q("SELECT * FROM dismissed")}
        matches = {analysis.make_id(r["artist_n"], r["album_n"]): r for r in self.db.q("SELECT * FROM discogs_match")}
        owned_m, owned_n, wanted_m, wanted_n = self.owned_and_wanted()
        markets = {r["release_id"]: dict(r) for r in self.db.q("SELECT * FROM market")}
        out = []
        for c in results:
            m = matches.get(c["id"])
            data = json.loads(m["data_json"]) if m else None
            master = data.get("master_id") if data else None
            c["discogs"] = data
            c["chosen_release_id"] = (m["chosen_release_id"] if m else None) or (data or {}).get("suggested")
            c["owned"] = c["id"] in owned_n or (master in owned_m if master else False)
            c["wanted"] = c["id"] in wanted_n or (master in wanted_m if master else False)
            c["dismissed"] = c["id"] in dismissed
            if data and data.get("status") == "ok":
                ids = [v["release_id"] for v in data["priced"] + data["others"]]
                c["market"] = {rid: markets[rid] for rid in ids if rid in markets}
            if not include_hidden and (c["owned"] or c["dismissed"]):
                continue
            out.append(c)
        return out

    # --- Wantlist & priority -------------------------------------------------------
    def add_to_wantlist(self, items: list[dict]) -> list[dict]:
        dc = self.discogs()
        results = []
        for it in items:
            rid = int(it["release_id"])
            try:
                resp = dc.add_want(rid, notes=it.get("notes", "Added by Vinyl Finder"))
                if resp:
                    self.db.x("INSERT OR REPLACE INTO discogs_wants VALUES (?,?,?,?,?,?,?,?,?,?,?)", self._want_row(resp))
                results.append({"release_id": rid, "ok": True})
            except Exception as exc:
                results.append({"release_id": rid, "ok": False, "error": str(exc)})
        return results

    def wantlist(self) -> dict:
        rows = [dict(r) for r in self.db.q("SELECT * FROM discogs_wants ORDER BY date_added DESC")]
        prio = {r["release_id"]: dict(r) for r in self.db.q("SELECT * FROM priority")}
        markets = {r["release_id"]: dict(r) for r in self.db.q("SELECT * FROM market")}
        for r in rows:
            r["priority"] = r["release_id"] in prio
            r["priority_note"] = prio.get(r["release_id"], {}).get("note", "")
            r["market"] = markets.get(r["release_id"])
            r["url"] = f"https://www.discogs.com/release/{r['release_id']}"
            r["sell_url"] = f"https://www.discogs.com/sell/release/{r['release_id']}"
            r["history_url"] = f"https://www.discogs.com/sell/history/{r['release_id']}"
        return {"items": rows, "priority_max": self.settings()["priority_max"],
                "synced_at": self.db.get("discogs_synced_at")}

    def set_priority(self, release_id: int, on: bool, note: str = "") -> dict:
        if on:
            count = self.db.one("SELECT COUNT(*) n FROM priority")["n"]
            already = self.db.one("SELECT 1 FROM priority WHERE release_id=?", (release_id,))
            limit = self.settings()["priority_max"]
            if not already and count >= limit:
                return {"ok": False, "error": f"Priority list is full ({limit}). Remove one first."}
            self.db.x("INSERT OR REPLACE INTO priority VALUES (?,?,?)", (release_id, int(time.time()), note))
        else:
            self.db.x("DELETE FROM priority WHERE release_id=?", (release_id,))
        return {"ok": True}

    def queue_market(self, release_ids: list[int]) -> dict:
        dc = self.discogs()

        def worker(rid, st):
            st["message"] = f"Release {rid}"
            self.market(dc, rid, max_age=3600)

        return self.jobs.enqueue("market", release_ids, worker)

    # --- Overrides -----------------------------------------------------------------
    def set_override(self, kind: str, artist_n: str, raw_name: str, target: str | None):
        raw_n = fold(raw_name)
        if target is None:
            self.db.x("DELETE FROM overrides WHERE kind=? AND artist_n=? AND raw_n=?", (kind, artist_n, raw_n))
        else:
            # "separate" -> group under its own unstripped name.
            target = raw_n if target == "__separate__" else target
            self.db.x("INSERT OR REPLACE INTO overrides VALUES (?,?,?,?)", (kind, artist_n, raw_n, target))
        self.bump_overrides()

    def overrides(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM overrides")]

    def status(self) -> dict:
        r = self.db.one("SELECT COUNT(*) n, MIN(ts) a, MAX(ts) b FROM scrobbles")
        fmt = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t)) if t else None
        return {
            "scrobbles": r["n"],
            "first": fmt(r["a"]),
            "last": fmt(r["b"]),
            "history_complete": bool(self.db.get("backfill_complete")),
            "collection": self.db.one("SELECT COUNT(*) n FROM discogs_collection")["n"],
            "wants": self.db.one("SELECT COUNT(*) n FROM discogs_wants")["n"],
            "discogs_synced_at": self.db.get("discogs_synced_at"),
            "credentials": self.creds.public(),
            "jobs": self.jobs.snapshot(),
        }
