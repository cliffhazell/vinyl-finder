import time

import pytest

from vinylfinder import analysis
from vinylfinder.config import DEFAULT_SETTINGS
from vinylfinder.db import DB
from vinylfinder.demo import seed


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "t.db")
    seed(d)
    return d


def run(db, **overrides):
    idx = analysis.build_index(db)
    return {c["title"]: c for c in analysis.evaluate(idx, {**DEFAULT_SETTINGS, **overrides}, analysis.load_album_info(db))}


def test_default_rules(db):
    found = run(db)
    assert set(found) == {"Glass Weather", "Northbound", "Signal Fires", "Halcyon Static"}
    gw = found["Glass Weather"]
    assert gw["album_rule"] and gw["forgotten"] and gw["love"]
    assert gw["tracks_qualifying"] == 10 and gw["tracks_total"] == 10  # demo outtake not counted
    assert len(gw["variants"]) == 3
    assert not found["Signal Fires"]["forgotten"]


def test_single_track_needs_a_high_bar(db):
    hs = run(db)["Halcyon Static"]                   # 70 plays >= 60
    assert hs["single_track"] and hs["track_rule"] and not hs["album_rule"]
    assert "Halcyon Static" not in run(db, track_min_plays=71)
    assert "Halcyon Static" not in run(db, track_rule_alone=False)


def test_tracklist_in_album_order_with_unplayed(db):
    nb = run(db)["Northbound"]
    titles = [t["title"] for t in nb["tracklist"]]
    assert titles[:4] == ["Northbound", "Salt Roads", "Kilometre Zero", "Harbour Wall"]
    assert nb["tracklist"][3]["plays"] == 0 and nb["tracks_played"] == 7
    assert nb["tracklist_status"] == "found"
    gw = run(db)["Glass Weather"]
    extra = [t for t in gw["tracklist"] if t["extra"]]
    assert [t["title"] for t in extra] == ["Glass Weather (Demo)"]
    # Merged remaster plays count toward the track
    assert gw["tracklist"][1]["all_time"] > gw["tracklist"][1]["plays"] - 1


def test_tracklist_without_known_list(db):
    hs = run(db)["Halcyon Static"]
    assert hs["tracklist_status"] == "not_checked"
    assert [t["title"] for t in hs["tracklist"]] == ["Halcyon Static", "Second Sun"]


def test_loved_track_boosts_score(db):
    boosted = run(db, track_min_plays=1, track_min_months=1)["Glass Weather"]
    plain = run(db, track_min_plays=1000)["Glass Weather"]
    assert boosted["track_rule"] and plain["score"] < boosted["score"]


def test_binge_and_single_listen_excluded(db):
    found = run(db, track_min_plays=1, track_min_months=2)
    assert "Summer Static" not in found  # 45 plays, but all in one week
    assert "Numbers" not in run(db)


def test_remix_not_merged(db):
    idx = analysis.build_index(db)
    assert "kestrel union||halcyon static remixes" in idx.albums
    detail = analysis.album_detail(idx, "kestrel union||halcyon static", DEFAULT_SETTINGS)
    assert all("Remix" not in t["title"] for t in detail["tracks"])


def test_compilation_plays_go_to_studio_album(db):
    idx = analysis.build_index(db)
    assert "the lantern hours||greatest hits" not in idx.albums


def test_window_excludes_old_plays(db):
    found = run(db, window_start="2025-01-01")
    assert set(found) == {"Signal Fires"}


def test_thresholds_are_live(db):
    assert "Northbound" not in run(db, album_min_track_pct=95)
    assert "Halcyon Static" in run(db, track_min_plays=70)


def test_separate_override(db):
    db.x("INSERT INTO overrides VALUES ('album', 'the lantern hours', 'glass weather 2021 remaster', 'glass weather 2021 remaster')")
    idx = analysis.build_index(db)
    assert len(idx.album_variants["the lantern hours||glass weather"]) == 2


def test_history_bucket_size_follows_span(db):
    found = run(db)
    gw = found["Glass Weather"]["history"]      # first play 2017 -> quarters or years
    assert gw["unit"] in ("quarter", "year")
    assert sum(b[1] for b in gw["bins"]) == found["Glass Weather"]["all_time_plays"]
    sf = found["Signal Fires"]["history"]       # played within the last year -> months
    assert sf["unit"] == "month" and len(sf["bins"]) <= 13
    assert all(b[2] for b in sf["bins"])         # all inside the 10-year window


def test_history_marks_window(db):
    alb = analysis.build_index(db).albums["the lantern hours||glass weather"]
    h = analysis._history(alb, analysis.window_bounds({**DEFAULT_SETTINGS, "window_start": "2019-01-01"})[0], time.time())
    flags = [b[2] for b in h["bins"]]
    assert not flags[0] and flags[-1] and flags == sorted(flags)
