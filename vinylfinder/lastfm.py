"""Last.fm API client: scrobble history and album tracklists."""

from __future__ import annotations

import time

import httpx

API = "https://ws.audioscrobbler.com/2.0/"
USER_AGENT = "VinylFinder/0.1 (personal desktop tool)"
RETRYABLE_ERRORS = {8, 11, 16, 29}  # operation failed, offline, temporary, rate limit


class LastFMError(RuntimeError):
    pass


class LastFM:
    def __init__(self, api_key: str, user: str, client: httpx.Client | None = None):
        if not api_key or not user:
            raise LastFMError("Last.fm API key and username are needed (Setup tab).")
        self.api_key = api_key
        self.user = user
        self.client = client or httpx.Client(timeout=30, headers={"User-Agent": USER_AGENT})
        self._last = 0.0

    def _get(self, **params) -> dict:
        params.update(api_key=self.api_key, format="json")
        delay = 1.0
        for attempt in range(6):
            wait = 0.22 - (time.monotonic() - self._last)  # stay under ~5 req/s
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                resp = self.client.get(API, params=params)
            except httpx.HTTPError as exc:
                if attempt == 5:
                    raise LastFMError(f"Network error talking to Last.fm: {exc}") from exc
                time.sleep(delay)
                delay *= 2
                continue
            try:
                data = resp.json()
            except ValueError:
                data = {}
            err = data.get("error")
            if resp.status_code >= 500 or err in RETRYABLE_ERRORS:
                if attempt == 5:
                    raise LastFMError(data.get("message") or f"Last.fm HTTP {resp.status_code}")
                time.sleep(delay)
                delay *= 2
                continue
            if err:
                raise LastFMError(f"Last.fm error {err}: {data.get('message')}")
            resp.raise_for_status()
            return data
        raise LastFMError("Last.fm did not respond")

    def recent_page(self, page: int = 1, frm: int | None = None, to: int | None = None):
        """One page (200) of scrobbles, newest first. Returns (rows, total_pages, total)."""
        params = dict(method="user.getrecenttracks", user=self.user, limit=200, page=page)
        if frm is not None:
            params["from"] = frm
        if to is not None:
            params["to"] = to
        data = self._get(**params)["recenttracks"]
        tracks = data.get("track", [])
        if isinstance(tracks, dict):
            tracks = [tracks]
        rows = []
        for t in tracks:
            if t.get("@attr", {}).get("nowplaying") or "date" not in t:
                continue
            rows.append(
                (
                    int(t["date"]["uts"]),
                    t["artist"].get("#text", ""),
                    t["album"].get("#text", ""),
                    t.get("name", ""),
                )
            )
        attr = data.get("@attr", {})
        return rows, int(attr.get("totalPages", 0) or 0), int(attr.get("total", 0) or 0)

    def album_tracks(self, artist: str, album: str) -> list[str] | None:
        try:
            data = self._get(method="album.getinfo", artist=artist, album=album, autocorrect=1)
        except LastFMError as exc:
            if "error 6" in str(exc):  # album not found
                return None
            raise
        tracks = data.get("album", {}).get("tracks", {}) or {}
        tracks = tracks.get("track", []) if isinstance(tracks, dict) else []
        if isinstance(tracks, dict):
            tracks = [tracks]
        names = [t.get("name", "") for t in tracks if t.get("name")]
        return names or None
