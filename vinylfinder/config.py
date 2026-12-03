"""Credentials (local file, never committed) and tunable rule settings."""

from __future__ import annotations

import json
import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("VINYL_FINDER_DATA", Path(__file__).resolve().parent.parent / "data"))

CREDENTIAL_KEYS = ["lastfm_api_key", "lastfm_user", "discogs_token", "discogs_user", "currency"]
SECRET_KEYS = {"lastfm_api_key", "discogs_token"}

# Every rule threshold is editable in the Settings tab.
DEFAULT_SETTINGS = {
    # Time window that plays must fall inside to count toward the rules.
    "window_years": 10,
    "window_start": "",          # ISO date; overrides window_years when set
    "window_end": "",            # ISO date; empty means today
    # Rule A: one track you clearly loved. By default this only boosts ranking;
    # a single hit is too common to make an album a candidate on its own.
    "track_min_plays": 25,
    "track_min_months": 4,
    "track_rule_alone": False,
    # Rule B (the main gate): you played most of the album, repeatedly, over time.
    "album_min_track_pct": 50,
    "album_min_track_plays": 10,
    "album_min_months": 3,
    "album_min_tracks": 5,
    # "Forgotten" boost: big back then, quiet lately.
    "forgotten_peak_years_ago": 3,
    "forgotten_recent_max": 5,
    # "Clearly love" -> suggest a special pressing.
    "love_track_pct": 80,
    "love_track_plays": 10,
    "love_total_plays": 150,
    # Misc
    "include_compilations": False,
    "priority_max": 5,
}


class Credentials:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict:
        data = {"currency": "SEK"}
        if self.path.exists():
            data.update(json.loads(self.path.read_text()))
        return data

    def save(self, updates: dict) -> dict:
        data = self.load()
        for key in CREDENTIAL_KEYS:
            if key in updates and updates[key] is not None:
                value = str(updates[key]).strip()
                # A blank secret field in the form means "keep the stored one".
                if key in SECRET_KEYS and not value:
                    continue
                data[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2))
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        return data

    def public(self) -> dict:
        data = self.load()
        return {
            "lastfm_user": data.get("lastfm_user", ""),
            "discogs_user": data.get("discogs_user", ""),
            "currency": data.get("currency", "SEK"),
            "has_lastfm_key": bool(data.get("lastfm_api_key")),
            "has_discogs_token": bool(data.get("discogs_token")),
        }
