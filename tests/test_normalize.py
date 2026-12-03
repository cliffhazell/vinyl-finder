import pytest

from vinylfinder.normalize import album_key, artist_key, is_compilation, track_key


@pytest.mark.parametrize("a,b", [
    ("Song", "Song - 2011 Remaster"),
    ("Song", "Song - Remastered 2009"),
    ("Song", "Song (Remastered)"),
    ("Song", "Song [2015 Remaster]"),
    ("Song", "Song (feat. Someone)"),
    ("Song", "Song - Bonus Track"),
    ("Song", "Song (Deluxe Edition)"),
    ("Café", "Cafe"),
    ("Rock & Roll", "Rock and Roll"),
])
def test_same_recording_merges(a, b):
    assert track_key(a) == track_key(b)


@pytest.mark.parametrize("a,b", [
    ("Song", "Song - Night Drive Remix"),
    ("Song", "Song (Remix)"),
    ("Song", "Song - 2009 Stereo Remix"),
    ("Song", "Song - Remastered 2011 Remix"),
    ("Song", "Song (Live)"),
    ("Song", "Song - Live at Wembley"),
    ("Song", "Song (Demo)"),
    ("Song", "Song (Acoustic Version)"),
    ("Song", "Song - Radio Edit"),
    ("Song", "Song (Single Version)"),
    ("Song", "Song (Alternate Take)"),
    ("Song", "Song (Mono)"),
    ("Song", "Song (Instrumental)"),
])
def test_different_recordings_stay_apart(a, b):
    assert track_key(a) != track_key(b)


def test_album_editions_merge():
    base = album_key("Glass Weather")
    for v in ["Glass Weather (Deluxe Edition)", "Glass Weather [2021 Remaster]", "Glass Weather (Expanded Edition)",
              "Glass Weather (Super Deluxe)", "Glass Weather (20th Anniversary Edition)", "Glass Weather - Remastered"]:
        assert album_key(v) == base, v
    assert album_key("Glass Weather (Live)") != base
    assert album_key("Glass Weather (Remixes)") != base


def test_dash_in_real_title_kept():
    assert track_key("Part 1 - The Beginning") != track_key("Part 1")


def test_artist_discogs_suffixes():
    assert artist_key("Nirvana (2)") == artist_key("Nirvana")
    assert artist_key("Prince*") == artist_key("Prince")


def test_compilations():
    assert is_compilation("Greatest Hits")
    assert is_compilation("The Best Of Somebody")
    assert not is_compilation("Glass Weather")
