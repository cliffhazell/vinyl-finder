"""Japanese pressing lookup against canned Discogs responses."""

import threading

import httpx
import pytest

from vinylfinder import discogs as dmod
from vinylfinder.discogs import Discogs
from vinylfinder.service import Service


def want(rid, master, title, artist="Band", year=2016, fmt="LP"):
    return {"id": rid, "date_added": f"2024-01-0{rid % 9 + 1}", "notes": "",
            "basic_information": {"id": rid, "master_id": master, "title": title, "year": year,
                                  "artists": [{"name": artist}], "formats": [{"name": "Vinyl", "descriptions": [fmt]}]}}


def transport(calls):
    jp = {
        100: [{"id": 11, "country": "Japan", "format": "LP, Album", "label": "CBS/Sony", "catno": "25AP 1", "released": "1979"},
              {"id": 12, "country": "Japan", "format": "LP, Album, RE", "label": "Sony", "catno": "SIJP 1", "released": "2016"},
              {"id": 13, "country": "Japan", "format": "LP, Promo", "label": "CBS/Sony", "catno": "XX", "released": "1979"},
              {"id": 99, "country": "US", "format": "LP", "label": "x", "released": "1979"}],   # filter ignored -> dropped
        200: [],
        300: [{"id": 31, "country": "Japan", "format": "LP", "label": "L", "catno": "C", "released": "1985"}],
        400: [{"id": 41, "country": "Japan", "format": "LP", "label": "L", "catno": "C", "released": "1990"}],
    }

    def handler(request):
        path, params = request.url.path, dict(request.url.params)
        calls.append((request.method, path, params))
        if path == "/users/me/wants" and request.method == "GET":
            return httpx.Response(200, json={"pagination": {"pages": 1}, "wants": [
                want(1, 100, "Has JP"), want(2, 200, "No JP"), want(3, 300, "Already JP"), want(31, 300, "Already JP"),
                want(4, 400, "Owned JP"), want(5, None, "No master")]})
        if path == "/users/me/collection/folders/0/releases":
            return httpx.Response(200, json={"pagination": {"pages": 1}, "releases": [
                {"basic_information": {"id": 41, "master_id": 400, "title": "Owned JP", "artists": [{"name": "Band"}]}}]})
        if path.startswith("/masters/") and path.endswith("/versions"):
            assert params["country"] == "Japan" and params["format"] == "Vinyl"
            return httpx.Response(200, json={"pagination": {"pages": 1}, "versions": jp[int(path.split("/")[2])]})
        if path.startswith("/marketplace/stats/"):
            rid = int(path.rsplit("/", 1)[1])
            return httpx.Response(200, json={"lowest_price": {"value": {11: 900, 12: 400}.get(rid, 500), "currency": "SEK"},
                                             "num_for_sale": 2})
        if path.startswith("/users/me/wants/") and request.method == "PUT":
            rid = int(path.rsplit("/", 1)[1])
            return httpx.Response(201, json=want(rid, 100, "Has JP"))
        if path.startswith("/users/me/wants/") and request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404, json={})
    return httpx.MockTransport(handler)


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setattr(dmod.time, "sleep", lambda s: None)
    calls = []
    client = httpx.Client(base_url=dmod.BASE, transport=transport(calls))
    s = Service(tmp_path)
    dc = Discogs("tok", "me", client=client)
    monkeypatch.setattr(s, "discogs", lambda: dc)
    s.sync_discogs({"done": 0})
    s.calls = calls
    return s


def scan(svc):
    svc.japan.queue_scan()
    for _ in range(200):
        if not svc.jobs.state["japan"]["running"]:
            return
        threading.Event().wait(0.02)


def test_statuses(svc):
    assert svc.japan.listing()["to_scan"] == 4      # wants with a master
    scan(svc)
    listing = svc.japan.listing()
    status = {g["title"]: g["status"] for g in listing["items"]}
    assert status == {"Has JP": "available", "No JP": "none_exist", "Already JP": "already_wanted",
                      "Owned JP": "own_japanese"}
    assert listing["no_master"] == 1 and listing["to_scan"] == 0
    has = next(g for g in listing["items"] if g["title"] == "Has JP")
    assert [v["release_id"] for v in has["japanese"]] == [11, 12]   # promo and non-Japan dropped
    assert has["suggested"] == 12                                    # cheapest for sale
    assert listing["items"][0]["title"] == "Has JP"                  # available first


def test_add_keeps_existing_want(svc):
    scan(svc)
    r = svc.japan.add(12, [])
    assert r["ok"] and r["removed"] == []
    ids = {row["release_id"] for row in svc.db.q("SELECT release_id FROM discogs_wants")}
    assert {1, 12} <= ids
    assert next(g for g in svc.japan.listing()["items"] if g["master_id"] == 100)["status"] == "already_wanted"


def test_replace_moves_priority(svc):
    scan(svc)
    svc.set_priority(1, True, "max 500 kr")
    r = svc.japan.add(11, [1])
    assert r["removed"] == [1] and r["priority_moved"]
    assert ("DELETE", "/users/me/wants/1") in [(c[0], c[1]) for c in svc.calls]
    assert not svc.db.one("SELECT 1 FROM discogs_wants WHERE release_id=1")
    assert svc.db.one("SELECT note FROM priority WHERE release_id=11")["note"] == "max 500 kr"
