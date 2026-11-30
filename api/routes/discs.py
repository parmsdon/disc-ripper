"""
Discs API.

Phase 1: basic listing/detail/status. Rip/encode job creation and
metadata editing endpoints will be expanded in later phases.
"""

import logging
import os
import threading
import shutil
from pathlib import Path

log = logging.getLogger(__name__)

from flask import Blueprint, jsonify, current_app, request, send_file, abort
from sqlalchemy import and_, case, func, or_, select, update

from common.models import Catalog, CDTrack, Disc, DiscType, DiscStatus, Drive, EncodeJob, JobStatus, RipJob, LookupCandidate, naive_utcnow
from common.disc_paths import rename_iso_at_lock

discs_bp = Blueprint("discs", __name__)

_ACTIVE_JOB_STATUSES = (JobStatus.queued, JobStatus.running)
_LOCK_STATUSES = {DiscStatus.ripped, DiscStatus.encoding, DiscStatus.done}


def _active_rip_job(disc: Disc):
    active_jobs = [j for j in disc.rip_jobs if j.status in _ACTIVE_JOB_STATUSES]
    if not active_jobs:
        return None
    return max(active_jobs, key=lambda j: j.created_at)


def _disc_to_dict(disc: Disc) -> dict:
    active_job = _active_rip_job(disc)
    return {
        "id": disc.id,
        "type": disc.type.value if disc.type else None,
        "status": disc.status.value if disc.status else None,
        "drive_id": disc.drive_id,
        "catalog_id": disc.catalog_id,
        "created_at": disc.created_at.isoformat() if disc.created_at else None,
        "ripped_at": disc.ripped_at.isoformat() if disc.ripped_at else None,
        "raw_path": disc.raw_path,
        "error_message": disc.error_message,
        "disc_fingerprint": disc.disc_fingerprint,
        "volume_label": disc.volume_label,
        "album_title": disc.album_title,
        "album_artist": disc.album_artist,
        "needs_rerip": disc.needs_rerip,
        "temp_name": disc.temp_name,
        "rip_quality": disc.rip_quality,
        "rip_attempt_count": disc.rip_attempt_count,
        "imported": disc.imported if disc.imported is not None else False,
        "imported_filename": disc.imported_filename,
        "catalog_match_source": disc.catalog_match_source,
        "scheduled_start": active_job.scheduled_start.isoformat() if active_job and active_job.scheduled_start else None,
        "progress_percent": active_job.progress_percent if active_job else None,
        "progress_stage": active_job.progress_stage if active_job else None,
        "mb_disc_id": disc.mb_disc_id,
        "mb_toc": disc.mb_toc,
        "mb_lookup_status": disc.mb_lookup_status,
        "mb_medium_position": disc.mb_medium_position,
        "mb_medium_count": disc.mb_medium_count,
        "mb_medium_title": disc.mb_medium_title,
        "mb_release_id": disc.mb_release_id,
        "name_confirmed": disc.name_confirmed if disc.name_confirmed is not None else False,
    }


def _track_to_dict(track: CDTrack) -> dict:
    return {
        "id": track.id,
        "disc_id": track.disc_id,
        "track_number": track.track_number,
        "title": track.title,
        "artist": track.artist,
        "duration_seconds": track.duration_seconds,
        "wav_filename": track.wav_filename,
        "rip_quality": track.rip_quality.value if track.rip_quality else None,
    }


@discs_bp.route("/identification-queue", methods=["GET"])
def identification_queue():
    Session = current_app.config["DB_SESSION"]
    session = Session()

    # Only exclude discs still mid-rip or cancelled (not ripped at all).
    # Failed/protected discs are included — they can be matched pre-emptively.
    _excluded = [DiscStatus.queued, DiscStatus.ripping, DiscStatus.building, DiscStatus.cancelled]
    discs = session.scalars(
        select(Disc)
        .where(
            Disc.status.notin_(_excluded),
            or_(
                Disc.name_confirmed == False,  # noqa: E712 — needs naming step
                and_(Disc.type == DiscType.dvd, Disc.catalog_id.is_(None)),
                and_(Disc.type == DiscType.cd,  Disc.album_title.is_(None)),
            ),
        )
        .order_by(Disc.created_at.asc())
    ).all()

    result = []
    for disc in discs:
        candidate_count = session.scalar(
            select(func.count()).select_from(LookupCandidate)
            .where(LookupCandidate.disc_id == disc.id)
        )
        result.append({
            "id": disc.id,
            "type": disc.type.value,
            "status": disc.status.value,
            "temp_name": disc.temp_name,
            "volume_label": disc.volume_label,
            "name_confirmed": disc.name_confirmed if disc.name_confirmed is not None else False,
            "catalog_id": disc.catalog_id,
            "album_title": disc.album_title,
            "disc_fingerprint": disc.disc_fingerprint,
            "created_at": disc.created_at.isoformat() if disc.created_at else None,
            "ripped_at": disc.ripped_at.isoformat() if disc.ripped_at else None,
            "mb_lookup_status": disc.mb_lookup_status if disc.type == DiscType.cd else None,
            "mb_medium_position": disc.mb_medium_position,
            "mb_medium_count": disc.mb_medium_count,
            "mb_medium_title": disc.mb_medium_title,
            "mb_release_id": disc.mb_release_id,
            "candidate_count": candidate_count or 0,
            "rip_quality": disc.rip_quality,
            "rip_attempt_count": disc.rip_attempt_count,
        })
    return jsonify(result)


@discs_bp.route("/<int:disc_id>/identify-dvd", methods=["PATCH"])
def identify_dvd(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404
    if disc.type != DiscType.dvd:
        return jsonify({"error": "Not a DVD"}), 400

    body = request.get_json(silent=True) or {}
    catalog_id = body.get("catalog_id")
    if catalog_id is None:
        return jsonify({"error": "Missing field: catalog_id"}), 400

    catalog = session.get(Catalog, catalog_id)
    if catalog is None:
        return jsonify({"error": "Catalog entry not found"}), 404

    already_matched = session.scalar(
        select(Disc.id).where(
            Disc.catalog_id == catalog_id,
            Disc.id != disc_id,
        ).limit(1)
    )
    if already_matched is not None:
        return jsonify({"error": "This catalog entry is already matched to another disc"}), 409

    disc.catalog_id = catalog_id
    disc.catalog_match_source = "manual"
    session.commit()

    return jsonify({
        "id": disc.id,
        "type": disc.type.value,
        "status": disc.status.value,
        "temp_name": disc.temp_name,
        "catalog_id": disc.catalog_id,
        "catalog_title": catalog.title,
    })


@discs_bp.route("/<int:disc_id>/identify-cd", methods=["PATCH"])
def identify_cd(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404
    if disc.type != DiscType.cd:
        return jsonify({"error": "Not a CD"}), 400

    body = request.get_json(silent=True) or {}
    album_title = body.get("album_title")
    if not album_title:
        return jsonify({"error": "Missing field: album_title"}), 400

    disc.album_title = album_title
    disc.album_artist = body.get("album_artist") or None
    disc.mb_release_id = body.get("mb_release_id") or None
    if "temp_name" in body:
        disc.temp_name = body["temp_name"] or None

    for track_data in body.get("tracks", []):
        track_id = track_data.get("id")
        if track_id is None:
            continue
        track = session.get(CDTrack, track_id)
        if track is not None and track.disc_id == disc_id:
            track.title = track_data.get("title") or None
            track.artist = track_data.get("artist") or None

    selected_candidate_id = body.get("selected_candidate_id")
    if selected_candidate_id is not None:
        for candidate in disc.lookup_candidates:
            candidate.selected = (candidate.id == selected_candidate_id)
        # For Discogs candidates, sync medium_position/count onto the disc record
        # so multi-disc suffix logic works correctly on re-open.
        selected = next(
            (c for c in disc.lookup_candidates if c.id == selected_candidate_id), None
        )
        if selected and selected.source == "discogs":
            cdata = selected.candidate_data or {}
            disc.mb_medium_position = cdata.get("medium_position")
            disc.mb_medium_count = cdata.get("medium_count")

    session.commit()

    # Kick off a background cover download. Uses force=True so re-identification
    # replaces any previously cached cover. Wrapped in try/except so a cover
    # error never rolls back the identification that was already committed.
    try:
        _disc_id = disc.id
        _cfg = current_app.config["DISCRIPPER_CFG"]
        _covers_dir = Path(_cfg["storage"]["datastore_root"]) / "cd_store" / "covers"

        def _dl_cover(did, mbid, cdir):
            from common.cd_tagger import fetch_cover
            from common import cover_tracker
            cover_tracker.add(did, cdir)
            try:
                fetch_cover(did, mbid, cdir, force=True)
            finally:
                cover_tracker.remove(did, cdir)

        def _dl_discogs_cover(did, iurl, cdir):
            from common.cd_tagger import fetch_cover_from_url
            from common import cover_tracker
            cover_tracker.add(did, cdir)
            try:
                fetch_cover_from_url(did, iurl, cdir, force=True)
            finally:
                cover_tracker.remove(did, cdir)

        cover_candidate_id = body.get("cover_candidate_id")
        _cover_cand = None
        if cover_candidate_id is not None:
            _cover_cand = next(
                (c for c in disc.lookup_candidates if c.id == cover_candidate_id), None
            )

        if _cover_cand is not None:
            # Explicit cover lock — use the specified candidate regardless of text source.
            # mb_release_id lives in candidate_data, not as a model column.
            _cover_mbid = (_cover_cand.candidate_data or {}).get("mb_release_id")
            if _cover_cand.source == "musicbrainz" and _cover_mbid:
                threading.Thread(
                    target=_dl_cover,
                    args=(_disc_id, _cover_mbid, _covers_dir),
                    daemon=True,
                ).start()
            elif _cover_cand.source == "discogs":
                _image_url = (_cover_cand.candidate_data or {}).get("image_url")
                if _image_url:
                    threading.Thread(
                        target=_dl_discogs_cover,
                        args=(_disc_id, _image_url, _covers_dir),
                        daemon=True,
                    ).start()
        elif disc.mb_release_id:
            threading.Thread(
                target=_dl_cover,
                args=(_disc_id, disc.mb_release_id, _covers_dir),
                daemon=True,
            ).start()
        elif selected_candidate_id is not None:
            # Discogs candidate — download the full-size image stored in candidate_data.
            _selected = next(
                (c for c in disc.lookup_candidates if c.id == selected_candidate_id), None
            )
            _image_url = (_selected.candidate_data or {}).get("image_url") if _selected else None
            if _image_url:
                threading.Thread(
                    target=_dl_discogs_cover,
                    args=(_disc_id, _image_url, _covers_dir),
                    daemon=True,
                ).start()
    except Exception:
        log.exception("Cover download setup failed for disc %s — identification saved", disc_id)

    return jsonify({"status": "ok"})


@discs_bp.route("/", methods=["GET"])
def list_discs():
    Session = current_app.config["DB_SESSION"]
    session = Session()

    query = select(Disc)

    disc_type = request.args.get("type")
    if disc_type in ("cd", "dvd"):
        query = query.where(Disc.type == DiscType(disc_type))

    status = request.args.get("status")
    if status:
        try:
            query = query.where(Disc.status == DiscStatus(status))
        except ValueError:
            return jsonify({"error": f"Invalid status '{status}'"}), 400

    discs = session.scalars(query.order_by(Disc.created_at.desc())).all()
    return jsonify([_disc_to_dict(d) for d in discs])


@discs_bp.route("/<int:disc_id>", methods=["GET"])
def get_disc(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404

    data = _disc_to_dict(disc)
    if disc.type == DiscType.cd:
        data["tracks"] = [_track_to_dict(t) for t in sorted(disc.tracks, key=lambda t: t.track_number)]

    return jsonify(data)


@discs_bp.route("/check-temp-name", methods=["GET"])
def check_temp_name():
    name = request.args.get("name", "").strip()
    disc_id = request.args.get("disc_id", type=int)
    disc_type = request.args.get("type", "")

    if disc_type != "dvd" or not name:
        return jsonify({"available": True})

    Session = current_app.config["DB_SESSION"]
    session = Session()

    q = select(Disc).where(
        Disc.type == DiscType.dvd,
        func.lower(Disc.temp_name) == func.lower(name),
    )
    if disc_id:
        q = q.where(Disc.id != disc_id)

    conflict = session.scalar(q)
    if conflict:
        return jsonify({
            "available": False,
            "conflict_disc_id": conflict.id,
            "conflict_temp_name": conflict.temp_name,
        })
    return jsonify({"available": True})


@discs_bp.route("/<int:disc_id>/temp-name", methods=["PATCH"])
def update_temp_name(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404

    body = request.get_json(silent=True) or {}
    if "temp_name" not in body:
        return jsonify({"error": "Missing field: temp_name"}), 400

    new_name = body["temp_name"] or None

    if disc.type == DiscType.dvd and new_name:
        conflict = session.scalar(
            select(Disc).where(
                Disc.type == DiscType.dvd,
                Disc.id != disc_id,
                func.lower(Disc.temp_name) == func.lower(new_name),
            )
        )
        if conflict:
            return jsonify({"error": "This working title is already used by another DVD - please choose a unique name"}), 409

    disc.temp_name = new_name
    disc.name_confirmed = bool(new_name)
    if disc.temp_name and disc.status == DiscStatus.identifying:
        disc.status = DiscStatus.ripped
    session.commit()

    # Rename ISO at lock time (name confirmed + rip completed).
    if disc.name_confirmed and disc.status in _LOCK_STATUSES and disc.type == DiscType.dvd:
        cfg = current_app.config.get("DISCRIPPER_CFG") or {}
        datastore_root = cfg.get("storage", {}).get("datastore_root", "")
        rename_iso_at_lock(disc.id, disc.temp_name, disc.raw_path, datastore_root)

    return jsonify(_disc_to_dict(disc))


@discs_bp.route("/<int:disc_id>/unconfirm", methods=["PATCH"])
def unconfirm_name(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()
    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404
    disc.name_confirmed = False
    session.commit()
    return jsonify({"name_confirmed": False})


@discs_bp.route("/<int:disc_id>/candidates", methods=["GET"])
def get_disc_candidates(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404

    result = []
    for candidate in sorted(disc.lookup_candidates, key=lambda c: c.id):
        data = candidate.candidate_data or {}
        result.append({
            "id": candidate.id,
            "source": candidate.source,
            "selected": candidate.selected,
            "mb_release_id": data.get("mb_release_id"),
            "discogs_release_id": data.get("discogs_release_id"),
            "title": data.get("title"),
            "artist": data.get("artist"),
            "year": data.get("year"),
            "medium_position": data.get("medium_position"),
            "medium_count": data.get("medium_count"),
            "medium_title": data.get("medium_title"),
            "track_count": data.get("track_count"),
            "tracks": data.get("tracks", []),
            "image_url": data.get("image_url"),
        })
    return jsonify(result)


@discs_bp.route("/cd-catalogue", methods=["GET"])
def cd_catalogue():
    Session = current_app.config["DB_SESSION"]
    session = Session()

    filter_param = request.args.get("filter", "all")
    search = request.args.get("search", "").strip()

    cfg = current_app.config["DISCRIPPER_CFG"]
    covers_dir = Path(cfg["storage"]["datastore_root"]) / "cd_store" / "covers"
    cover_ids: set[int] = set()
    if covers_dir.exists():
        for f in covers_dir.iterdir():
            if f.suffix == ".jpg" and f.stem.isdigit():
                cover_ids.add(int(f.stem))

    # Pre-fetch track counts and candidate counts in two GROUP BY queries
    # to avoid N+1 queries when building the response.
    track_rows = session.execute(
        select(
            CDTrack.disc_id,
            func.count().label("total"),
            func.count(CDTrack.title).label("titled"),
        ).group_by(CDTrack.disc_id)
    ).all()
    track_counts = {r.disc_id: (r.total, r.titled) for r in track_rows}

    cand_rows = session.execute(
        select(LookupCandidate.disc_id, func.count().label("cnt"))
        .group_by(LookupCandidate.disc_id)
    ).all()
    cand_counts = {r.disc_id: r.cnt for r in cand_rows}

    q = select(Disc).where(Disc.type == DiscType.cd)

    if filter_param == "identified":
        q = q.where(Disc.album_title.isnot(None))
    elif filter_param == "unidentified":
        q = q.where(Disc.album_title.is_(None))
    elif filter_param == "no_mb_match":
        q = q.where(Disc.mb_lookup_status == "not_found")
    elif filter_param == "mb_pending_error":
        q = q.where(Disc.mb_lookup_status.in_(["pending", "error"]))
    elif filter_param == "no_artwork":
        q = q.where(Disc.album_title.isnot(None))

    dirty = request.args.get("dirty", "").strip().lower() == "true"
    if dirty:
        q = q.where(Disc.rip_quality == "dirty")

    if search:
        q = q.where(
            Disc.temp_name.ilike(f"%{search}%")
            | Disc.disc_fingerprint.ilike(f"%{search}%")
            | Disc.album_title.ilike(f"%{search}%")
        )

    # Identified discs first (sorted by album_title), then unidentified (by temp_name).
    order_group = case((Disc.album_title.isnot(None), 0), else_=1)
    q = q.order_by(order_group, func.lower(Disc.album_title), func.lower(Disc.temp_name))

    discs = session.scalars(q).all()
    result = []
    for disc in discs:
        has_cover = disc.id in cover_ids
        if filter_param == "no_artwork" and has_cover:
            continue
        total, titled = track_counts.get(disc.id, (0, 0))
        result.append({
            "disc_id": disc.id,
            "disc_fingerprint": disc.disc_fingerprint,
            "disc_temp_name": disc.temp_name,
            "disc_ripped_at": disc.ripped_at.isoformat() if disc.ripped_at else None,
            "disc_rip_quality": disc.rip_quality,
            "disc_rip_attempt_count": disc.rip_attempt_count or 1,
            "album_title": disc.album_title,
            "album_artist": disc.album_artist,
            "track_count": total,
            "titled_tracks": titled,
            "mb_lookup_status": disc.mb_lookup_status,
            "mb_candidate_count": cand_counts.get(disc.id, 0),
            "identified": disc.album_title is not None,
            "has_cover": has_cover,
        })
    return jsonify(result)


@discs_bp.route("/<int:disc_id>/cover", methods=["GET"])
def get_cover(disc_id):
    cfg = current_app.config["DISCRIPPER_CFG"]
    cover_path = Path(cfg["storage"]["datastore_root"]) / "cd_store" / "covers" / f"{disc_id}.jpg"
    if not cover_path.exists():
        abort(404)
    return send_file(str(cover_path), mimetype="image/jpeg")


@discs_bp.route("/<int:disc_id>/retry-lookup", methods=["POST"])
def retry_lookup(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404
    if disc.type != DiscType.cd:
        return jsonify({"error": "Not a CD"}), 400
    if disc.mb_lookup_status != "error":
        return jsonify({"error": "MB lookup is not in error state"}), 400
    if not disc.mb_disc_id:
        return jsonify({"error": "No MB disc ID stored — cannot retry without reinserting the disc"}), 400

    disc.mb_lookup_status = "pending"
    session.commit()
    return jsonify({"ok": True})


@discs_bp.route("/<int:disc_id>/search-discogs", methods=["POST"])
def search_discogs_for_disc(disc_id):
    cfg = current_app.config.get("DISCRIPPER_CFG") or {}
    token = cfg.get("discogs", {}).get("token")
    if not token:
        return jsonify({"error": "Discogs not configured"}), 400

    Session = current_app.config["DB_SESSION"]
    session = Session()

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404
    if disc.type != DiscType.cd:
        return jsonify({"error": "Not a CD"}), 400
    if disc.mb_lookup_status != "not_found":
        return jsonify({"error": "MB lookup did not return not_found"}), 400

    title = disc.temp_name or disc.volume_label
    if not title:
        return jsonify({"error": "No working title to search with"}), 400

    from ripper_service.discogs_lookup import (
        get_release, normalize_discogs_release, normalize_discogs_single, search_discogs,
    )

    # Remove stale Discogs candidates before re-searching.
    for c in [c for c in disc.lookup_candidates if c.source == "discogs"]:
        session.delete(c)

    results = search_discogs(title, token)
    new_candidates_data = []
    for r in results[:5]:
        release = get_release(r.get("id"), token)
        if release is None:
            continue
        multi = normalize_discogs_release(release, 1)
        if multi:
            new_candidates_data.extend(multi)
        else:
            single = normalize_discogs_single(release)
            if single:
                new_candidates_data.append(single)

    for data in new_candidates_data:
        session.add(LookupCandidate(disc_id=disc_id, source="discogs", selected=False, candidate_data=data))

    if new_candidates_data:
        disc.mb_lookup_status = "found"

    session.commit()

    result = []
    for candidate in sorted(disc.lookup_candidates, key=lambda c: c.id):
        data = candidate.candidate_data or {}
        result.append({
            "id": candidate.id,
            "source": candidate.source,
            "selected": candidate.selected,
            "mb_release_id": data.get("mb_release_id"),
            "discogs_release_id": data.get("discogs_release_id"),
            "title": data.get("title"),
            "artist": data.get("artist"),
            "year": data.get("year"),
            "medium_position": data.get("medium_position"),
            "medium_count": data.get("medium_count"),
            "medium_title": data.get("medium_title"),
            "track_count": data.get("track_count"),
            "tracks": data.get("tracks", []),
            "image_url": data.get("image_url"),
        })
    return jsonify(result)


@discs_bp.route("/<int:disc_id>/cancel-rip", methods=["POST"])
def cancel_rip(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404

    if disc.status not in (DiscStatus.ripping, DiscStatus.building):
        return jsonify({"error": "Disc is not currently ripping or building"}), 400

    has_usable_iso = disc.rip_quality in ("clean", "dirty") and disc.raw_path
    disc.status = DiscStatus.ripped if has_usable_iso else DiscStatus.cancelled
    disc.error_message = None

    active_job = next(
        (j for j in disc.rip_jobs if j.status in (JobStatus.queued, JobStatus.running)),
        None,
    )
    if active_job is not None:
        active_job.status = JobStatus.cancelled
        active_job.outcome = "cancelled"
        active_job.error_message = "Cancelled by user"

    if disc.drive_id is not None:
        drive = session.get(Drive, disc.drive_id)
        if drive is not None:
            drive.pending_action = "eject"
            drive.pending_action_requested_at = naive_utcnow()

    session.commit()
    return jsonify({"status": "ok"})


def _dir_size_bytes(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


@discs_bp.route("/<int:disc_id>/delete-preview", methods=["GET"])
def delete_preview(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()
    cfg = current_app.config.get("DISCRIPPER_CFG") or {}
    datastore_root = Path(cfg.get("storage", {}).get("datastore_root", "")) if cfg else Path("")

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404

    blocking_rip = any(j.status == JobStatus.running for j in disc.rip_jobs)
    queued_rip_count = sum(1 for j in disc.rip_jobs if j.status == JobStatus.queued)
    blocking_encode = any(j.status == JobStatus.running for j in disc.encode_jobs)

    # Raw folder
    raw_folder_mb = None
    has_raw_folder = False
    raw_folder_is_empty = False
    if disc.raw_path and datastore_root != Path(""):
        raw_dir = datastore_root / disc.raw_path
        if raw_dir.is_dir():
            has_raw_folder = True
            try:
                size = _dir_size_bytes(raw_dir)
                raw_folder_mb = round(size / 1_048_576, 1)
                raw_folder_is_empty = (size == 0)
            except OSError:
                raw_folder_mb = None

    # Encode outputs that exist on disk
    encode_outputs = [j.output_path for j in disc.encode_jobs if j.output_path]
    existing_outputs = [p for p in encode_outputs if os.path.exists(p)]
    encode_output_mb = round(
        sum(os.path.getsize(p) for p in existing_outputs) / 1_048_576, 1
    ) if existing_outputs else 0.0

    # Cover file (CD only)
    has_cover = False
    if disc.type == DiscType.cd and datastore_root != Path(""):
        has_cover = (datastore_root / "cd_store" / "covers" / f"{disc_id}.jpg").exists()

    disc_name = disc.temp_name or disc.volume_label or f"Disc #{disc_id}"

    return jsonify({
        "disc_id": disc_id,
        "disc_name": disc_name,
        "disc_type": disc.type.value if disc.type else None,
        "imported": disc.imported,
        "imported_filename": disc.imported_filename,
        "blocking_rip": blocking_rip,
        "queued_rip_count": queued_rip_count,
        "blocking_encode": blocking_encode,
        "has_raw_folder": has_raw_folder,
        "raw_folder_mb": raw_folder_mb,
        "raw_folder_is_empty": raw_folder_is_empty,
        "encode_output_count": len(existing_outputs),
        "encode_output_mb": encode_output_mb,
        "has_cover": has_cover,
        "rip_job_count": len(disc.rip_jobs),
        "encode_job_count": len(disc.encode_jobs),
        "cd_track_count": len(disc.tracks),
        "lookup_candidate_count": len(disc.lookup_candidates),
        "legacy_option": disc.imported_filename if disc.imported and disc.imported_filename else None,
    })


@discs_bp.route("/<int:disc_id>", methods=["DELETE"])
def delete_disc(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()
    cfg = current_app.config.get("DISCRIPPER_CFG") or {}
    datastore_root = Path(cfg.get("storage", {}).get("datastore_root", "")) if cfg else Path("")
    move_to_legacy = request.args.get("move_to_legacy", "").lower() in ("1", "true")

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404

    if any(j.status == JobStatus.running for j in disc.rip_jobs):
        return jsonify({"error": "Disc is currently ripping; cancel the rip first"}), 409

    # Cancel any queued (not-yet-started) rip jobs so they don't linger after the disc is gone.
    for job in disc.rip_jobs:
        if job.status == JobStatus.queued:
            job.status = JobStatus.cancelled
            job.outcome = "cancelled"
            job.error_message = "Disc deleted"

    if any(j.status == JobStatus.running for j in disc.encode_jobs):
        return jsonify({"error": "An encode is in progress; wait for it to finish first"}), 409

    # Snapshot file paths before rows are deleted
    disc_type = disc.type
    raw_path = disc.raw_path
    imported = disc.imported
    imported_filename = disc.imported_filename
    encode_output_paths = [j.output_path for j in disc.encode_jobs if j.output_path]

    # Delete disc row.
    # rip_jobs.disc_id FK uses ondelete="SET NULL" — rip history is kept, disc_id becomes
    # NULL, so Drive Health counts are unaffected by disc deletes.
    # rip_log_events FK also uses ondelete="SET NULL".
    # encode_jobs, tracks, lookup_candidates are removed by cascade.
    session.delete(disc)
    session.commit()

    # ── File cleanup ─────────────────────────────────────────────────────────
    moved_to_legacy = False
    if datastore_root != Path(""):
        if disc_type == DiscType.dvd:
            if raw_path:
                raw_dir = datastore_root / raw_path
                if move_to_legacy and imported and imported_filename:
                    legacy_dir = datastore_root / "dvd_store" / "legacy"
                    legacy_dir.mkdir(parents=True, exist_ok=True)
                    isos = list(raw_dir.glob("*.iso")) if raw_dir.is_dir() else []
                    if isos:
                        shutil.move(str(isos[0]), str(legacy_dir / imported_filename))
                        moved_to_legacy = True
                if raw_dir.is_dir():
                    shutil.rmtree(raw_dir, ignore_errors=True)

            # Also remove the conventional raw dir even when raw_path was never
            # set (failed rip that created dvd_store/raw/<disc_id>/ but exited
            # before persisting the path).
            conventional_raw = datastore_root / "dvd_store" / "raw" / str(disc_id)
            if conventional_raw.is_dir():
                shutil.rmtree(conventional_raw, ignore_errors=True)

            # DVD encode outputs are individual files; remove each and prune
            # empty parent directories.
            for op in encode_output_paths:
                p = Path(op)
                try:
                    p.unlink(missing_ok=True)
                    p.parent.rmdir()   # no-op unless directory is now empty
                except OSError:
                    pass

        elif disc_type == DiscType.cd:
            cd_store = datastore_root / "cd_store"
            if cd_store.exists():
                for store_subdir in cd_store.iterdir():
                    if store_subdir.is_dir():
                        disc_dir = store_subdir / str(disc_id)
                        if disc_dir.is_dir():
                            shutil.rmtree(disc_dir, ignore_errors=True)
            # Cover file
            (datastore_root / "cd_store" / "covers" / f"{disc_id}.jpg").unlink(missing_ok=True)

    return jsonify({"status": "ok", "moved_to_legacy": moved_to_legacy})


@discs_bp.route("/<int:disc_id>/eject", methods=["POST"])
def eject_disc(disc_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()

    disc = session.get(Disc, disc_id)
    if disc is None:
        return jsonify({"error": "Disc not found"}), 404

    if disc.drive_id is None:
        return jsonify({"error": "Disc has no associated drive"}), 400

    drive = session.get(Drive, disc.drive_id)

    # Eject must run on the ripper machine where the drive is physically
    # attached - queue it via pending_action for the ripper service to pick
    # up on its next poll.
    drive.pending_action = "eject"
    drive.pending_action_requested_at = naive_utcnow()
    session.commit()

    return jsonify({"status": "requested"})
