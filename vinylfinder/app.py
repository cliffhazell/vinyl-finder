"""Local web app. Run with `python run.py`, then open http://localhost:8000."""

from __future__ import annotations

from pathlib import Path

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import analysis
from .discogs import DiscogsError
from .lastfm import LastFMError
from .service import Service

STATIC = Path(__file__).parent / "static"


def create_app(service: Service | None = None) -> FastAPI:
    svc = service or Service()
    app = FastAPI(title="Vinyl Finder")
    app.state.svc = svc

    @app.exception_handler(LastFMError)
    @app.exception_handler(DiscogsError)
    def api_error(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # --- setup & settings ---------------------------------------------------
    @app.get("/api/status")
    def status():
        return svc.status()

    @app.post("/api/credentials")
    def save_credentials(body: dict = Body(...)):
        svc.creds.save(body)
        return svc.creds.public()

    @app.get("/api/settings")
    def get_settings():
        return svc.settings()

    @app.post("/api/settings")
    def save_settings(body: dict = Body(...)):
        try:
            return svc.save_settings(body)
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, f"Invalid setting: {exc}")

    # --- jobs ---------------------------------------------------------------------
    def start(name, fn, *args):
        if not svc.jobs.start(name, fn, *args):
            raise HTTPException(409, f"{name} is already running")
        return {"started": name}

    @app.post("/api/sync/lastfm")
    def sync_lastfm():
        svc.lastfm()  # fail fast on missing credentials
        return start("lastfm", svc.sync_lastfm)

    @app.post("/api/sync/tracklists")
    def sync_tracklists():
        svc.lastfm()
        return start("lastfm", svc.fetch_tracklists)

    @app.post("/api/sync/discogs")
    def sync_discogs():
        svc.discogs()
        return start("discogs", svc.sync_discogs)

    @app.post("/api/match")
    def match(body: dict = Body(...)):
        svc.discogs()
        ids = body.get("ids") or []
        if not ids and body.get("top"):
            ids = [c["id"] for c in svc.candidates() if not c["discogs"]][: int(body["top"])]
        return svc.queue_match(ids)

    @app.post("/api/market/refresh")
    def market(body: dict = Body(...)):
        svc.discogs()
        return svc.queue_market([int(r) for r in body.get("release_ids", [])])

    # --- candidates ---------------------------------------------------------------
    @app.get("/api/candidates")
    def candidates(show_hidden: bool = False):
        return {"items": svc.candidates(include_hidden=show_hidden), "settings": svc.settings()}

    @app.get("/api/album")
    def album(id: str):
        detail = analysis.album_detail(svc.index(), id, svc.settings())
        if not detail:
            raise HTTPException(404, "Album not found")
        return detail

    @app.post("/api/dismiss")
    def dismiss(body: dict = Body(...)):
        a_n, al_n = analysis.split_id(body["id"])
        if body.get("undo"):
            svc.db.x("DELETE FROM dismissed WHERE artist_n=? AND album_n=?", (a_n, al_n))
        else:
            svc.db.x("INSERT OR IGNORE INTO dismissed VALUES (?,?)", (a_n, al_n))
        return {"ok": True}

    @app.post("/api/choose")
    def choose(body: dict = Body(...)):
        a_n, al_n = analysis.split_id(body["id"])
        svc.db.x(
            "UPDATE discogs_match SET chosen_release_id=? WHERE artist_n=? AND album_n=?",
            (body.get("release_id"), a_n, al_n),
        )
        return {"ok": True}

    # --- wantlist -------------------------------------------------------------------
    @app.post("/api/wantlist/add")
    def wantlist_add(body: dict = Body(...)):
        return {"results": svc.add_to_wantlist(body.get("items", []))}

    @app.get("/api/wantlist")
    def wantlist():
        return svc.wantlist()

    @app.post("/api/priority")
    def priority(body: dict = Body(...)):
        return svc.set_priority(int(body["release_id"]), bool(body.get("on")), body.get("note", ""))

    # --- Japanese pressings ------------------------------------------------------------
    @app.get("/api/japan")
    def japan():
        return svc.japan.listing()

    @app.post("/api/japan/scan")
    def japan_scan(body: dict = Body(default={})):
        svc.discogs()
        ids = [int(m) for m in body.get("master_ids") or []]
        return svc.japan.queue_scan(ids or None, force=bool(body.get("force")))

    @app.post("/api/japan/add")
    def japan_add(body: dict = Body(...)):
        return svc.japan.add(int(body["release_id"]), [int(r) for r in body.get("replace") or []])

    # --- merges -------------------------------------------------------------------------
    @app.get("/api/merges")
    def merges():
        return {**analysis.merge_report(svc.index()), "overrides": svc.overrides()}

    @app.post("/api/overrides")
    def overrides(body: dict = Body(...)):
        svc.set_override(body["kind"], body["artist_n"], body["raw_name"], body.get("target"))
        return {"ok": True}

    return app
