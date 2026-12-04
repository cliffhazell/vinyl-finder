"""Last.fm and Discogs clients against canned API responses (no network)."""

import json

import httpx
import pytest

from vinylfinder import discogs as dmod
from vinylfinder.discogs import Discogs, choose
from vinylfinder.lastfm import LastFM
from vinylfinder.service import Service


def scrobble(ts, artist, album, track):
    return {"artist": {"#text": artist}, "album": {"#text": album}, "name": track, "date": {"uts": str(ts)}}


def lastfm_transport(history):
    def handler(request):
        p = dict(request.url.params)
        if p["method"] == "album.getinfo":
            return httpx.Response(200, json={"album": {"tracks": {"track": [{"name": f"T{i}"} for i in range(9)]}}})
        rows = sorted(history, key=lambda r: -r[0])
        if "to" in p:
            rows = [r for r in rows if r[0] <= int(p["to"])]
        if "from" in p:
            rows = [r for r in rows if r[0] >= int(p["from"])]
        page, limit = int(p["page"]), int(p["limit"])
        chunk = rows[(page - 1) * limit: page * limit]
        tracks = [{"artist": {"#text": "Now"}, "album": {"#text": "X"}, "name": "Playing", "@attr": {"nowplaying": "true"}}]
        tracks += [scrobble(*r) for r in chunk]
        pages = max(1, -(-len(rows) // limit))
        return httpx.Response(200, json={"recenttracks": {"track": tracks, "@attr": {"totalPages": str(pages), "total": str(len(rows))}}})
    return httpx.MockTransport(handler)


def test_lastfm_sync_backfill_and_incremental(tmp_path, monkeypatch):
    history = [(1_500_000_000 + i * 3600, "A", "Alb", f"T{i % 9}") for i in range(450)]
    svc = Service(tmp_path)
    client = httpx.Client(transport=lastfm_transport(history))
    monkeypatch.setattr(svc, "lastfm", lambda: LastFM("k", "u", client=client))
    monkeypatch.setattr("vinylfinder.lastfm.time.sleep", lambda s: None)
    job = {"done": 0, "total": 0}
    svc.sync_lastfm(job)
    assert svc.db.one("SELECT COUNT(*) n FROM scrobbles")["n"] == 450
    assert svc.db.get("backfill_complete")
    history += [(1_600_000_000, "A", "Alb", "T1"), (1_600_000_100, "A", "Alb", "T2")]
    svc.sync_lastfm({"done": 0, "total": 0})
    assert svc.db.one("SELECT COUNT(*) n FROM scrobbles")["n"] == 452
    assert svc.db.one("SELECT track_count FROM album_info")["track_count"] == 9
    assert json.loads(svc.db.one("SELECT names_json FROM album_info")["names_json"])[0] == "T0"


def discogs_transport(calls):
    def handler(request):
        path = request.url.path
        calls.append((request.method, path, dict(request.url.params)))
        assert request.headers["Authorization"] == "Discogs token=tok"
        if path == "/database/search":
            return httpx.Response(200, json={"results": [
                {"id": 99, "title": "Other - Thing"},
                {"id": 10, "title": "Kestrel Union - Halcyon Static", "cover_image": "c.jpg"}]})
        if path == "/masters/10/versions":
            return httpx.Response(200, json={"pagination": {"pages": 1}, "versions": [
                {"id": 1, "format": "LP, Album, RE", "released": "2023", "major_formats": ["Vinyl"]},
                {"id": 2, "format": "LP, Album, RE", "released": "2021", "major_formats": ["Vinyl"]},
                {"id": 3, "format": "2xLP, Album, Ltd, Clear", "released": "2019", "major_formats": ["Vinyl"]},
                {"id": 4, "format": "LP, Album, Promo", "released": "2024", "major_formats": ["Vinyl"]},
                {"id": 5, "format": "CD, Album", "released": "2024", "major_formats": ["CD"]},
            ]})
        if path == "/masters/10":
            return httpx.Response(200, json={"tracklist": [
                {"position": "", "type_": "heading", "title": "Side A"},
                {"position": "A1", "type_": "track", "title": "Halcyon Static"},
                {"position": "A2", "type_": "track", "title": "Second Sun"},
                {"position": "B1", "type_": "track", "title": "Third Moon"}]})
        if path.startswith("/marketplace/stats/"):
            rid = int(path.rsplit("/", 1)[1])
            price = {1: 400, 2: 250, 3: 600}[rid]
            return httpx.Response(200, json={"lowest_price": {"value": price, "currency": "SEK"}, "num_for_sale": 3})
        if request.method == "PUT":
            return httpx.Response(201, json={"id": 2, "basic_information": {"id": 2, "master_id": 10, "title": "Halcyon Static",
                                             "artists": [{"name": "Kestrel Union"}], "formats": [{"name": "Vinyl"}]}})
        return httpx.Response(404, json={})
    return httpx.MockTransport(handler)


@pytest.fixture
def dc(monkeypatch):
    monkeypatch.setattr(dmod.time, "sleep", lambda s: None)
    calls = []
    client = httpx.Client(base_url=dmod.BASE, transport=discogs_transport(calls),
                          headers={"Authorization": "Discogs token=tok"})
    return Discogs("tok", "me", client=client), calls


def test_match_default_and_love(tmp_path, dc):
    client, calls = dc
    svc = Service(tmp_path)
    cand = {"artist": "Kestrel Union", "title": "Halcyon Static", "lookup_title": "Halcyon Static", "love": False,
            "artist_n": "kestrel union", "album_n": "halcyon static"}
    m = svc.match_album(client, cand)
    assert m["master_id"] == 10 and m["vinyl_versions"] == 4  # CD dropped
    assert 4 not in [p["release_id"] for p in m["priced"]]     # promo never priced
    assert m["suggested"] == 2                                 # cheapest of the 3 most recent
    m = svc.match_album(client, {**cand, "love": True})
    assert m["suggested"] == 3                                 # the limited clear pressing
    stats_calls = [c for c in calls if c[1].startswith("/marketplace")]
    assert all(c[2]["curr_abbr"] == "SEK" for c in stats_calls)
    assert len(stats_calls) == 3                               # prices cached on second match
    row = svc.db.one("SELECT * FROM album_info")
    assert row["source"] == "Discogs" and json.loads(row["names_json"]) == ["Halcyon Static", "Second Sun", "Third Moon"]
    assert len([c for c in calls if c[1] == "/masters/10"]) == 1  # not refetched once stored


def test_add_to_wantlist(tmp_path, dc, monkeypatch):
    client, calls = dc
    svc = Service(tmp_path)
    monkeypatch.setattr(svc, "discogs", lambda: client)
    res = svc.add_to_wantlist([{"release_id": 2}])
    assert res == [{"release_id": 2, "ok": True}]
    assert ("PUT", "/users/me/wants/2") in [(c[0], c[1]) for c in calls]
    assert svc.db.one("SELECT title FROM discogs_wants WHERE release_id=2")["title"] == "Halcyon Static"


def test_priority_limit(tmp_path):
    svc = Service(tmp_path)
    svc.save_settings({"priority_max": 2})
    assert svc.set_priority(1, True)["ok"] and svc.set_priority(2, True)["ok"]
    assert not svc.set_priority(3, True)["ok"]
    assert svc.set_priority(1, False)["ok"] and svc.set_priority(3, True)["ok"]


def test_choose_none_for_sale():
    assert choose([{"num_for_sale": 0, "lowest": None, "year": 2020, "special": []}], love=False) is None


def test_queue_adds_to_running_job():
    import threading
    from vinylfinder.service import Jobs
    jobs, gate, seen = Jobs(), threading.Event(), []

    def worker(item, st):
        gate.wait(2)
        seen.append(item)

    first = jobs.enqueue("match", ["a", "b"], worker)
    second = jobs.enqueue("match", ["b", "c"], worker)   # b already queued
    assert first["started"] and not second["started"] and second["added"] == 1
    gate.set()
    for _ in range(100):
        if not jobs.state["match"]["running"]:
            break
        threading.Event().wait(0.02)
    assert seen == ["a", "b", "c"] and jobs.state["match"]["done"] == 3


def test_queue_survives_a_failing_item():
    import threading
    from vinylfinder.service import Jobs
    jobs, seen = Jobs(), []

    def worker(item, st):
        if item == "bad":
            raise RuntimeError("boom")
        seen.append(item)

    jobs.enqueue("m", ["bad", "ok"], worker)
    for _ in range(100):
        if not jobs.state["m"]["running"]:
            break
        threading.Event().wait(0.02)
    assert seen == ["ok"] and jobs.state["m"]["failed"] == 1
