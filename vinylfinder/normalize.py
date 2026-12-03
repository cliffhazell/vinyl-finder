"""Name normalisation so the same recording groups together across releases.

Spotify (and therefore Last.fm scrobbles) label the same song differently
depending on which release it was played from: "Song", "Song - 2011 Remaster",
"Song (Deluxe Edition)". Those are merged here.

Different recordings are kept apart on purpose: a remix, live take, demo,
acoustic version, alternate mix or radio edit stays a separate track. The rule
is that a bracketed or " - " suffix is only dropped when it names a release
detail (remaster, deluxe, bonus track...) and does not also name a different
recording (remix, live, mix...).
"""

from __future__ import annotations

import re
import unicodedata

# Suffix words that describe the *release*, not the recording.
_MERGE = re.compile(
    r"\b(remaster(ed)?|re-?master(ed)?|deluxe|super deluxe|expanded|bonus( tracks?)?|"
    r"anniversary|special edition|collector'?s edition|legacy edition|"
    r"bonus track version|reissue|album version|explicit|"
    r"edition|version)\b"
)
# Suffix words that mean a *different recording*. These always win.
_KEEP = re.compile(
    r"\b(re-?mix(es|ed)?|mix|live|demo|acoustic|instrumental|edit|rework|dub|"
    r"session|sessions|unplugged|cover|rehearsal|outtake|alternate|alt|take|"
    r"a ?cappella|acapella|orchestral|piano|stripped|re-?recorded|taylor'?s version|"
    r"mono|stereo|single|karaoke|reprise|extended|vip|bootleg|radio)\b"
)
# "(feat. X)" is added inconsistently by Spotify; it never changes the recording.
_FEAT = re.compile(r"^(feat\.?|ft\.?|featuring)\s")

_BRACKETS = re.compile(r"\s*[\(\[]([^\)\]]*)[\)\]]")
_DASH = re.compile(r"\s+[-–—]\s+")

_COMPILATION = re.compile(
    r"\b(greatest hits|best of|the very best|anthology|the essential|essentials|"
    r"the collection|singles|hits|b-sides|rarities|now that'?s what)\b"
)


def fold(text: str) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower().replace("&", " and ").replace("’", "'")
    text = re.sub(r"[^\w\s']", " ", text)
    text = text.replace("'", "")
    return re.sub(r"\s+", " ", text).strip()


def _droppable(segment: str) -> bool:
    seg = segment.lower().strip()
    if not seg:
        return True
    if _FEAT.match(seg):
        return True
    if _KEEP.search(seg):
        return False
    return bool(_MERGE.search(seg))


def strip_release_tags(name: str) -> str:
    """Remove release-detail suffixes but keep recording-detail ones."""
    name = name or ""
    # Bracketed segments: "(2011 Remaster)", "[Deluxe Edition]", "(Live)"...
    name = _BRACKETS.sub(lambda m: "" if _droppable(m.group(1)) else m.group(0), name)
    # Dash suffixes: "Song - Remastered 2009", "Song - Live at Wembley"
    parts = _DASH.split(name)
    if len(parts) > 1:
        kept = [parts[0]] + [p for p in parts[1:] if not _droppable(p)]
        name = " - ".join(kept)
    return name.strip()


def track_key(title: str) -> str:
    return fold(strip_release_tags(title))


def album_key(title: str) -> str:
    return fold(strip_release_tags(title))


def artist_key(name: str) -> str:
    # Discogs disambiguates artists as "Name (2)" and marks name variations with "*".
    name = re.sub(r"\s*\(\d+\)$", "", name or "").rstrip("*")
    return fold(name)


def is_compilation(album_title: str) -> bool:
    return bool(_COMPILATION.search(fold(album_title)))
