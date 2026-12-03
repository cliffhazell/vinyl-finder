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
    assert set(found) == {"Glass Weather", "Northbound", "Signal Fires"}
    gw = found["Glass Weather"]
    assert gw["album_rule"] and gw["forgotten"] and gw["love"]
    assert gw["tracks_qualifying"] == 10 and gw["tracks_total"] == 10  # demo outtake not counted
    assert len(gw["variants"]) == 3
    assert not found["Signal Fires"]["forgotten"]


def test_loved_track_alone_is_opt_in(db):
    assert "Halcyon Static" not in run(db)
    hs = run(db, track_rule_alone=True)["Halcyon Static"]
    assert hs["track_rule"] and not hs["album_rule"]


def test_loved_track_boosts_score(db):
    boosted = run(db, track_min_plays=1, track_min_months=1)["Glass Weather"]
    plain = run(db, track_min_plays=1000)["Glass Weather"]
    assert boosted["track_rule"] and plain["score"] < boosted["score"]


def test_binge_and_single_listen_excluded(db):
    found = run(db, track_min_plays=1, track_min_months=2, track_rule_alone=True)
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
    assert "Halcyon Static" not in run(db, track_min_plays=60, track_rule_alone=True)


def test_separate_override(db):
    db.x("INSERT INTO overrides VALUES ('album', 'the lantern hours', 'glass weather 2021 remaster', 'glass weather 2021 remaster')")
    idx = analysis.build_index(db)
    assert len(idx.album_variants["the lantern hours||glass weather"]) == 2
