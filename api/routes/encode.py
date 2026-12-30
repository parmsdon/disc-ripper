"""
Encode jobs API: read-only views of encode_jobs and encode_profiles,
plus aggregate stats for the encoder UI header.
"""

from flask import Blueprint, jsonify, request, current_app
from sqlalchemy import select, func, case, or_
from sqlalchemy.orm import selectinload
from common.models import Catalog, EncodeJob, EncodeProfile, JobStatus, Disc, CDTrack, naive_utcnow

# When no status or search filter is active, show all running/queued/error jobs
# plus this many of the most-recently-completed or superseded ones.
_COMPLETED_DEFAULT_LIMIT = 200

encode_bp = Blueprint("encode", __name__)


def _job_to_dict(job: EncodeJob) -> dict:
    disc = job.disc
    track = job.track
    profile = job.profile
    return {
        "id": job.id,
        "disc_id": job.disc_id,
        "disc_temp_name": disc.temp_name if disc else None,
        "disc_type": disc.type.value if disc and disc.type else None,
        "profile_id": job.profile_id,
        "profile_name": profile.name if profile else None,
        "profile_media_type": profile.media_type if profile else None,
        "track_id": job.track_id,
        "track_number": track.track_number if track else None,
        "status": job.status.value,
        "progress_percent": job.progress_percent,
        "progress_stage": job.progress_stage,
        "eta_seconds": job.eta_seconds,
        "input_path": job.source_file,
        "output_path": job.output_path,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "error_message": job.error_message,
    }


@encode_bp.route("/jobs", methods=["GET"])
def get_jobs():
    Session = current_app.config["DB_SESSION"]
    session = Session()

    status_filter = request.args.get("status")
    media_filter = request.args.get("media_type")
    disc_id_str = request.args.get("disc_id")
    limit_str = request.args.get("limit")
    search_term = request.args.get("search", "").strip()
    sort_param = request.args.get("sort", "default")  # "default", "name", "status"

    stmt = (
        select(EncodeJob)
        .join(EncodeProfile, EncodeJob.profile_id == EncodeProfile.id)
        # Eagerly load all three relationships in a single IN batch query each,
        # eliminating the N+1 lazy SELECT per job.
        .options(
            selectinload(EncodeJob.disc),
            selectinload(EncodeJob.profile),
            selectinload(EncodeJob.track),
        )
    )

    if status_filter:
        try:
            stmt = stmt.where(EncodeJob.status == JobStatus(status_filter))
        except ValueError:
            return jsonify({"error": f"Invalid status: {status_filter}"}), 400

    if media_filter:
        stmt = stmt.where(EncodeProfile.media_type == media_filter)

    if disc_id_str:
        try:
            stmt = stmt.where(EncodeJob.disc_id == int(disc_id_str))
        except ValueError:
            return jsonify({"error": "disc_id must be an integer"}), 400

    # Join Disc when needed for search or name sort.
    if search_term or sort_param == "name":
        stmt = stmt.outerjoin(Disc, EncodeJob.disc_id == Disc.id)

    if search_term:
        q = f"%{search_term}%"
        if media_filter == "cd":
            stmt = stmt.outerjoin(CDTrack, EncodeJob.track_id == CDTrack.id)
            stmt = stmt.where(
                or_(
                    Disc.temp_name.ilike(q),
                    Disc.album_title.ilike(q),
                    Disc.album_artist.ilike(q),
                    CDTrack.title.ilike(q),
                )
            )
        else:
            # DVD or unfiltered: search disc name + My Movies title.
            stmt = stmt.outerjoin(Catalog, Disc.catalog_id == Catalog.id)
            stmt = stmt.where(
                or_(
                    Disc.temp_name.ilike(q),
                    Catalog.title.ilike(q),
                )
            )

    # Default view (no status filter, no search, no explicit limit): show all
    # active/error jobs plus the most-recent completed/superseded to bound
    # response size on large queues without hiding anything searchable.
    _active = [JobStatus.running, JobStatus.queued, JobStatus.error]
    _finished = [JobStatus.done, JobStatus.superseded]
    if not status_filter and not search_term and not limit_str:
        # Subquery: IDs of the N most-recently-finished jobs (same media filter).
        cap_sub = select(EncodeJob.id).where(EncodeJob.status.in_(_finished))
        if media_filter:
            cap_sub = cap_sub.join(
                EncodeProfile, EncodeJob.profile_id == EncodeProfile.id
            ).where(EncodeProfile.media_type == media_filter)
        cap_sub = cap_sub.order_by(
            EncodeJob.completed_at.desc().nullslast()
        ).limit(_COMPLETED_DEFAULT_LIMIT).scalar_subquery()

        stmt = stmt.where(
            or_(
                EncodeJob.status.in_(_active),
                EncodeJob.id.in_(cap_sub),
            )
        )

    # Apply sort; ORDER BY before LIMIT.
    if sort_param == "name":
        stmt = stmt.order_by(Disc.temp_name.asc().nullslast())
    elif sort_param == "status":
        stmt = stmt.order_by(
            case(
                (EncodeJob.status == JobStatus.running, 1),
                (EncodeJob.status == JobStatus.queued, 2),
                (EncodeJob.status == JobStatus.error, 3),
                else_=4,
            ),
            EncodeJob.created_at.desc(),
        )
    else:
        # running (started_at ASC) → queued (created_at ASC) → done/error (completed_at DESC)
        stmt = stmt.order_by(
            case(
                (EncodeJob.status == JobStatus.running, 1),
                (EncodeJob.status == JobStatus.queued, 2),
                else_=3,
            ),
            case((EncodeJob.status == JobStatus.running, EncodeJob.started_at)).asc(),
            case((EncodeJob.status == JobStatus.queued, EncodeJob.created_at)).asc(),
            case(
                (EncodeJob.status.notin_([JobStatus.running, JobStatus.queued]), EncodeJob.completed_at)
            ).desc().nullslast(),
        )

    if limit_str:
        try:
            stmt = stmt.limit(int(limit_str))
        except ValueError:
            pass

    jobs = session.scalars(stmt).all()
    return jsonify([_job_to_dict(j) for j in jobs])


@encode_bp.route("/stats", methods=["GET"])
def get_stats():
    Session = current_app.config["DB_SESSION"]
    session = Session()

    rows = session.execute(
        select(
            EncodeProfile.media_type,
            EncodeJob.status,
            func.count(EncodeJob.id).label("n"),
        )
        .join(EncodeProfile, EncodeJob.profile_id == EncodeProfile.id)
        .group_by(EncodeProfile.media_type, EncodeJob.status)
    ).all()

    stats = {
        "dvd": {"queued": 0, "running": 0, "done": 0, "error": 0, "superseded": 0},
        "cd":  {"queued": 0, "running": 0, "done": 0, "error": 0, "superseded": 0},
    }
    for media_type, status, n in rows:
        if media_type in stats and status.value in stats[media_type]:
            stats[media_type][status.value] = n

    return jsonify(stats)


@encode_bp.route("/jobs/<int:job_id>/log", methods=["GET"])
def get_job_log(job_id):
    Session = current_app.config["DB_SESSION"]
    session = Session()
    job = session.get(EncodeJob, job_id)
    if job is None:
        return jsonify({"error": "not found"}), 404
    return jsonify({"id": job_id, "log": job.log or ""})


@encode_bp.route("/jobs/<int:job_id>/retry", methods=["POST"])
def retry_job(job_id):
    """Requeue an errored encode job by resetting it to queued."""
    Session = current_app.config["DB_SESSION"]
    session = Session()
    job = session.get(EncodeJob, job_id)
    if job is None:
        return jsonify({"error": "not found"}), 404
    if job.status not in (JobStatus.error, JobStatus.cancelled):
        return jsonify({"error": f"cannot retry a job with status '{job.status.value}'"}), 400
    job.status = JobStatus.queued
    job.error_message = None
    job.started_at = None
    job.completed_at = None
    job.progress_percent = None
    job.progress_stage = None
    job.eta_seconds = None
    job.source_file = None
    job.output_path = None
    job.log = None
    job.created_at = naive_utcnow()
    session.commit()
    return jsonify(_job_to_dict(job))


def _collect_dependent_jobs(session, disc_id: int, root_profile_id: int) -> list:
    """
    Return all EncodeJob rows on disc_id that transitively depend on root_profile_id.
    Traverses the encode_profiles dependency graph (small table) in Python.
    """
    profiles = session.scalars(select(EncodeProfile)).all()
    # Build profile_id → [child profile_ids that directly depend on it]
    children: dict[int, list[int]] = {}
    for p in profiles:
        if p.depends_on_profile_id is not None:
            children.setdefault(p.depends_on_profile_id, []).append(p.id)

    dep_profile_ids: set[int] = set()
    frontier = [root_profile_id]
    while frontier:
        pid = frontier.pop()
        for child_pid in children.get(pid, []):
            if child_pid not in dep_profile_ids:
                dep_profile_ids.add(child_pid)
                frontier.append(child_pid)

    if not dep_profile_ids:
        return []

    return list(session.scalars(
        select(EncodeJob)
        .options(selectinload(EncodeJob.profile))
        .where(
            EncodeJob.disc_id == disc_id,
            EncodeJob.profile_id.in_(dep_profile_ids),
        )
    ).all())


@encode_bp.route("/jobs/<int:job_id>/dependents", methods=["GET"])
def get_job_dependents(job_id):
    """List encode jobs that would also be deleted if this job is deleted."""
    Session = current_app.config["DB_SESSION"]
    session = Session()
    job = session.get(EncodeJob, job_id)
    if job is None:
        return jsonify({"error": "not found"}), 404
    deps = _collect_dependent_jobs(session, job.disc_id, job.profile_id)
    return jsonify([
        {
            "id": d.id,
            "profile_name": d.profile.name if d.profile else None,
            "status": d.status.value,
        }
        for d in deps
    ])


@encode_bp.route("/jobs/<int:job_id>", methods=["DELETE"])
def delete_job(job_id):
    """Delete an encode job (error/cancelled/superseded only), cascading to dependents."""
    Session = current_app.config["DB_SESSION"]
    session = Session()
    job = session.get(EncodeJob, job_id)
    if job is None:
        return jsonify({"error": "not found"}), 404
    if job.status in (JobStatus.running, JobStatus.queued):
        return jsonify({"error": "cannot delete a running or queued job"}), 400

    deps = _collect_dependent_jobs(session, job.disc_id, job.profile_id)

    running_deps = [d for d in deps if d.status == JobStatus.running]
    if running_deps:
        names = ", ".join(
            d.profile.name if d.profile else f"job #{d.id}" for d in running_deps
        )
        return jsonify({"error": f"Cannot delete: {names} is running"}), 409

    also_deleted = [d.id for d in deps]
    for dep in deps:
        session.delete(dep)
    session.delete(job)
    session.commit()
    return jsonify({"deleted": job_id, "also_deleted": also_deleted})


@encode_bp.route("/profiles", methods=["GET"])
def get_profiles():
    Session = current_app.config["DB_SESSION"]
    session = Session()

    profiles = session.scalars(
        select(EncodeProfile).order_by(EncodeProfile.display_order)
    ).all()

    return jsonify([
        {
            "id": p.id,
            "name": p.name,
            "media_type": p.media_type,
            "tool": p.tool,
            "output_folder": p.output_folder,
            "enabled": p.enabled,
            "display_order": p.display_order,
            "depends_on_profile_id": p.depends_on_profile_id,
        }
        for p in profiles
    ])
