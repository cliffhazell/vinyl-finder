"""Discogs API client and pressing suggestions.

Discogs' public API gives the current lowest price and number of copies for
sale per release. It does NOT expose sales history; the UI links to each
release's sales-history page on discogs.com instead.
"""

from __future__ import annotations

import re
import time

import httpx

from .normalize import album_key, artist_key

BASE = "https://api.discogs.com"
USER_AGENT = "VinylFinder/0.1 +https://github.com/"

# Words in a Discogs format string that mark a pressing as special.
SPECIAL_PATTERNS = {
    "limited": r"\b(ltd|limited)\b",
    "numbered": r"\b(num|numbered)\b",
    "coloured": r"\b(colou?red|col|clear|splatter|marbled|transparent|translucent|red|blue|green|white|yellow|orange|purple|pink|gold|silver)\b",
    "deluxe": r"\b(dlx|deluxe|super deluxe)\b",
    "anniversary": r"\banniversary\b",
    "box set": r"\bbox\b",
    "half-speed": r"\bhalf[- ]speed\b",
    "45 RPM": r"\b45 rpm\b",
    "audiophile": r"\b(180|200) ?g(ram)?\b|\baudiophile\b|\bmofi\b|\bmobile fidelity\b|\bone-step\b",
    "picture disc": r"\bpic(ture)?( disc)?\b",
}
# Never suggest these.
EXCLUDE = re.compile(r"\b(unofficial|promo|test pressing|tp|white label|bootleg)\b", re.I)


class DiscogsError(RuntimeError):
    pass


class Discogs:
    def __init__(self, token: str, user: str, currency: str = "SEK", client: httpx.Client | None = None):
        if not token or not user:
            raise DiscogsError("Discogs token and username are needed (Setup tab).")
        self.user = user
        self.currency = currency or "SEK"
        self.client = client or httpx.Client(
            base_url=BASE,
            timeout=30,
            headers={"User-Agent": USER_AGENT, "Authorization": f"Discogs token={token}"},
        )
        self._last = 0.0

    def _req(self, method: str, path: str, **kw) -> dict:
        for attempt in range(5):
            wait = 1.05 - (time.monotonic() - self._last)  # 60 requests / minute
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                resp = self.client.request(method, path, **kw)
            except httpx.HTTPError as exc:
                if attempt == 4:
                    raise DiscogsError(f"Network error talking to Discogs: {exc}") from exc
                time.sleep(2 ** attempt)
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                time.sleep(10 * (attempt + 1))
                continue
            if resp.status_code == 404:
                return {}
            if resp.status_code >= 400:
                try:
                    msg = resp.json().get("message")
                except ValueError:
                    msg = resp.text[:200]
                raise DiscogsError(f"Discogs HTTP {resp.status_code}: {msg}")
            return resp.json() if resp.content else {}
        raise DiscogsError("Discogs kept refusing (rate limited); try again in a minute.")

    def _paged(self, path: str, key: str, per_page: int = 100, max_pages: int = 100, **params):
        page = 1
        while page <= max_pages:
            data = self._req("GET", path, params={**params, "page": page, "per_page": per_page})
            yield from data.get(key, [])
            pages = data.get("pagination", {}).get("pages", 1)
            if page >= pages:
                break
            page += 1

    # --- account -----------------------------------------------------------
    def collection(self):
        return self._paged(f"/users/{self.user}/collection/folders/0/releases", "releases")

    def wants(self):
        return self._paged(f"/users/{self.user}/wants", "wants")

    def add_want(self, release_id: int, notes: str = "") -> dict:
        params = {"notes": notes} if notes else None
        return self._req("PUT", f"/users/{self.user}/wants/{release_id}", params=params)

    def remove_want(self, release_id: int) -> dict:
        return self._req("DELETE", f"/users/{self.user}/wants/{release_id}")

    # --- catalogue ---------------------------------------------------------
    def find_master(self, artist: str, title: str) -> dict | None:
        want_a, want_t = artist_key(artist), album_key(title)
        for kind in ("master", "release"):
            params = {"type": kind, "artist": artist, "release_title": title, "per_page": 10}
            if kind == "release":
                params["format"] = "Vinyl"
            results = self._req("GET", "/database/search", params=params).get("results", [])
            if not results:
                continue
            # Search titles look like "Artist - Album".
            def match(r):
                a, _, t = r.get("title", "").partition(" - ")
                return (album_key(t) == want_t) * 2 + (artist_key(a) == want_a)

            best = max(results, key=match)
            return {"kind": kind, **best}
        return None

    def vinyl_versions(self, master_id: int) -> list[dict]:
        versions = list(
            self._paged(
                f"/masters/{master_id}/versions",
                "versions",
                max_pages=3,
                format="Vinyl",
                sort="released",
                sort_order="desc",
            )
        )
        return [v for v in versions if is_vinyl(v)]

    def master_tracklist(self, master_id: int) -> list[str]:
        data = self._req("GET", f"/masters/{master_id}")
        return [t["title"] for t in data.get("tracklist", []) if t.get("type_", "track") in ("track", "index") and t.get("title")]

    def release(self, release_id: int) -> dict:
        return self._req("GET", f"/releases/{release_id}", params={"curr_abbr": self.currency})

    def market_stats(self, release_id: int) -> dict:
        data = self._req("GET", f"/marketplace/stats/{release_id}", params={"curr_abbr": self.currency})
        lowest = data.get("lowest_price") or {}
        return {
            "lowest": lowest.get("value"),
            "currency": lowest.get("currency", self.currency),
            "num_for_sale": data.get("num_for_sale") or 0,
        }


def is_vinyl(v: dict) -> bool:
    fmt = (v.get("format") or "") + " " + " ".join(v.get("major_formats") or [])
    return bool(re.search(r"vinyl|\blp\b|\d+\"", fmt, re.I))


def special_tags(fmt: str) -> list[str]:
    fmt = (fmt or "").lower()
    return [name for name, pat in SPECIAL_PATTERNS.items() if re.search(pat, fmt)]


def year_of(v: dict) -> int:
    m = re.match(r"(\d{4})", str(v.get("released") or v.get("year") or ""))
    return int(m.group(1)) if m else 0


def shortlist(versions: list[dict], love: bool, limit: int = 8) -> list[dict]:
    """Which versions to fetch prices for (each price is one API call)."""
    usable = [v for v in versions if not EXCLUDE.search(v.get("format") or "")]
    by_recent = sorted(usable, key=year_of, reverse=True)
    picks = by_recent[: (5 if love else limit)]
    if love:
        specials = sorted(
            (v for v in usable if special_tags(v.get("format"))),
            key=lambda v: (len(special_tags(v.get("format"))), year_of(v)),
            reverse=True,
        )
        for v in specials:
            if len(picks) >= limit:
                break
            if v not in picks:
                picks.append(v)
    return picks


def choose(priced: list[dict], love: bool) -> dict | None:
    """Pick the suggestion from versions that have price info.

    Default: among the three most recent pressings for sale, the cheapest.
    Loved albums: the most special pressing for sale, cheapest on a tie.
    """
    available = [p for p in priced if p.get("num_for_sale") and p.get("lowest") is not None]
    if not available:
        return None
    if love:
        specials = [p for p in available if p["special"]]
        if specials:
            return max(specials, key=lambda p: (len(p["special"]), -p["lowest"]))
    recent = sorted(available, key=lambda p: p["year"], reverse=True)[:3]
    return min(recent, key=lambda p: p["lowest"])


def version_summary(v: dict) -> dict:
    rid = v["id"]
    return {
        "release_id": rid,
        "title": v.get("title"),
        "format": v.get("format") or "",
        "label": v.get("label") or "",
        "catno": v.get("catno") or "",
        "country": v.get("country") or "",
        "year": year_of(v),
        "thumb": v.get("thumb") or "",
        "special": special_tags(v.get("format")),
        "url": f"https://www.discogs.com/release/{rid}",
        "sell_url": f"https://www.discogs.com/sell/release/{rid}",
        "history_url": f"https://www.discogs.com/sell/history/{rid}",
    }
