"""Japanese pressings of records on the Discogs wantlist.

For each album (master release) on the wantlist, one Discogs request lists its
Japanese vinyl pressings. An album is offered when a Japanese pressing exists
and neither the wantlist nor the collection already holds one. The user can add
it alongside the current want, or replace the current want with it.
"""

from __future__ import annotations

import json
import time

from .discogs import EXCLUDE, version_summary

RESCAN_AFTER = 30 * 86400
PRICES_PER_ALBUM = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS jp_scan (
    master_id INTEGER PRIMARY KEY,
    versions_json TEXT,           -- Japanese vinyl pressings (version summaries)
    fetched_at INTEGER
);
"""


def ensure_schema(db) -> None:
    with db._lock:
        db.conn.executescript(SCHEMA)
        db.conn.commit()


def japanese_versions(dc, master_id: int) -> list[dict]:
    versions = dc._paged(
        f"/masters/{master_id}/versions", "versions", max_pages=3,
        format="Vinyl", country="Japan", sort="released", sort_order="asc",
    )
    out = []
    for v in versions:
        if (v.get("country") or "").lower() != "japan" or EXCLUDE.search(v.get("format") or ""):
            continue
        fmt = (v.get("format") or "") + " " + " ".join(v.get("major_formats") or [])
        if "vinyl" not in fmt.lower() and "lp" not in fmt.lower():
            continue
        out.append(version_summary(v))
    return out


def price_picks(versions: list[dict]) -> list[dict]:
    """Price the earliest pressings (often the sought-after originals) and the newest."""
    by_year = sorted(versions, key=lambda v: v["year"] or 9999)
    half = PRICES_PER_ALBUM // 2
    picks = by_year[:half] + by_year[-half:]
    return list({v["release_id"]: v for v in picks}.values())


class Japan:
    def __init__(self, svc):
        self.svc = svc
        self.db = svc.db
        ensure_schema(self.db)

    # --- scanning -------------------------------------------------------------
    def masters_to_scan(self, force: bool = False) -> list[int]:
        scanned = {r["master_id"]: r["fetched_at"] for r in self.db.q("SELECT master_id, fetched_at FROM jp_scan")}
        now = time.time()
        masters = [r["master_id"] for r in self.db.q(
            "SELECT DISTINCT master_id FROM discogs_wants WHERE master_id IS NOT NULL ORDER BY date_added DESC")]
        return [m for m in masters if force or m not in scanned or now - scanned[m] > RESCAN_AFTER]

    def queue_scan(self, master_ids: list[int] | None = None, force: bool = False) -> dict:
        dc = self.svc.discogs()
        ids = master_ids or self.masters_to_scan(force)

        def worker(master_id, st):
            want = self.db.one("SELECT artist, title FROM discogs_wants WHERE master_id=? LIMIT 1", (master_id,))
            st["message"] = f"{want['artist']} – {want['title']}" if want else f"Master {master_id}"
            versions = japanese_versions(dc, master_id)
            for v in price_picks(versions):
                self.svc.market(dc, v["release_id"])
            self.db.x("INSERT OR REPLACE INTO jp_scan VALUES (?,?,?)",
                      (master_id, json.dumps(versions), int(time.time())))

        return self.svc.jobs.enqueue("japan", ids, worker)

    # --- listing ----------------------------------------------------------------
    def listing(self) -> dict:
        wants = [dict(r) for r in self.db.q("SELECT * FROM discogs_wants ORDER BY date_added DESC")]
        scans = {r["master_id"]: r for r in self.db.q("SELECT * FROM jp_scan")}
        owned = {r["release_id"] for r in self.db.q("SELECT release_id FROM discogs_collection")}
        markets = {r["release_id"]: dict(r) for r in self.db.q("SELECT * FROM market")}
        prio = {r["release_id"] for r in self.db.q("SELECT release_id FROM priority")}

        groups: dict = {}
        no_master = 0
        for w in wants:
            if not w["master_id"]:
                no_master += 1
                continue
            g = groups.setdefault(w["master_id"], {"master_id": w["master_id"], "artist": w["artist"],
                                                   "title": w["title"], "thumb": w["thumb"], "wants": []})
            w["priority"] = w["release_id"] in prio
            g["wants"].append(w)

        items = []
        for master_id, g in groups.items():
            scan = scans.get(master_id)
            if not scan:
                g["status"] = "not_scanned"
                g["japanese"] = []
            else:
                jp = json.loads(scan["versions_json"])
                ids = {v["release_id"] for v in jp}
                for v in jp:
                    m = markets.get(v["release_id"])
                    if m:
                        v.update(lowest=m["lowest"], currency=m["currency"], num_for_sale=m["num_for_sale"],
                                 price_checked=m["fetched_at"])
                    else:
                        v["price_checked"] = None
                g["japanese"] = jp
                g["scanned_at"] = scan["fetched_at"]
                wanted_jp = [w["release_id"] for w in g["wants"] if w["release_id"] in ids]
                if not jp:
                    g["status"] = "none_exist"
                elif ids & owned:
                    g["status"] = "own_japanese"
                elif wanted_jp:
                    g["status"] = "already_wanted"
                else:
                    g["status"] = "available"
                g["suggested"] = suggest(jp)
            for w in g["wants"]:
                w["is_japanese"] = any(w["release_id"] == v["release_id"] for v in g["japanese"])
            items.append(g)

        order = {"available": 0, "not_scanned": 1, "already_wanted": 2, "own_japanese": 3, "none_exist": 4}
        items.sort(key=lambda g: order[g["status"]])
        job = self.svc.jobs.state.get("japan", {})
        return {
            "items": items,
            "no_master": no_master,
            "to_scan": len(self.masters_to_scan()),
            "synced_at": self.db.get("discogs_synced_at"),
            "scanning": bool(job.get("running")),
        }

    # --- acting -----------------------------------------------------------------
    def add(self, release_id: int, replace: list[int]) -> dict:
        """Add a Japanese pressing to the wantlist, optionally removing the wants it replaces.

        If any replaced want was on the priority list, the Japanese pressing takes its place.
        """
        dc = self.svc.discogs()
        resp = dc.add_want(release_id, notes="Japanese pressing (added by Vinyl Finder)")
        if resp:
            self.db.x("INSERT OR REPLACE INTO discogs_wants VALUES (?,?,?,?,?,?,?,?,?,?,?)", self.svc._want_row(resp))
        removed, errors = [], []
        for rid in replace:
            if rid == release_id:
                continue
            try:
                dc.remove_want(rid)
                self.db.x("DELETE FROM discogs_wants WHERE release_id=?", (rid,))
                removed.append(rid)
            except Exception as exc:
                errors.append(f"{rid}: {exc}")
        was_prio = self.db.q(
            f"SELECT note FROM priority WHERE release_id IN ({','.join('?' * len(removed))})", removed) if removed else []
        if was_prio:
            self.db.x(f"DELETE FROM priority WHERE release_id IN ({','.join('?' * len(removed))})", removed)
            self.db.x("INSERT OR REPLACE INTO priority VALUES (?,?,?)",
                      (release_id, int(time.time()), was_prio[0]["note"] or ""))
        return {"ok": not errors, "added": release_id, "removed": removed, "errors": errors,
                "priority_moved": bool(was_prio)}


def suggest(jp: list[dict]) -> int | None:
    """Cheapest Japanese pressing for sale; otherwise the earliest one."""
    for_sale = [v for v in jp if v.get("num_for_sale") and v.get("lowest") is not None]
    if for_sale:
        return min(for_sale, key=lambda v: v["lowest"])["release_id"]
    return jp[0]["release_id"] if jp else None
