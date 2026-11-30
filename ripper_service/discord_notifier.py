"""
Discord status board for the ripper service.

Maintains one message per environment in a Discord channel, edited in-place
via webhook PATCH so there are no notifications to channel members.

Activate by adding to config/<env>.yaml (gitignored):
    discord:
      webhook_url: "https://discord.com/api/webhooks/<id>/<token>"

The message ID is stored in the settings table (key: discord_status_msg_id)
so it survives restarts.  If the message is deleted from Discord it is
automatically recreated on the next update.

Discord failures never affect ripping: all errors are logged as warnings
and swallowed so the main poll loop always continues.
"""

import hashlib
import json
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from sqlalchemy import select

from common.models import Disc, DiscStatus, Drive, JobStatus, RipJob, Setting

logger = logging.getLogger(__name__)

_SETTING_KEY = "discord_status_msg_id"
_THROTTLE_SECS = 30
_HTTP_TIMEOUT = 5

# Module-level throttle state (process-local, reset on restart — acceptable).
_last_sent_at: float = 0.0
_last_body_hash: str = ""  # hash of the message *body* (no timestamp) for change detection


def _get_webhook_url(cfg: dict) -> str | None:
    return cfg.get("discord", {}).get("webhook_url") or None


def _get_setting(session, key: str) -> str | None:
    s = session.get(Setting, key)
    return s.value if s else None


def _set_setting(session, key: str, value: str) -> None:
    s = session.get(Setting, key)
    if s:
        s.value = value
    else:
        session.add(Setting(key=key, value=value))


def _ripping_state_label(session) -> str:
    draining = _get_setting(session, "ripping_draining")
    if draining == "true":
        return "PAUSING"
    enabled = _get_setting(session, "ripping_enabled")
    return "ON" if enabled == "true" else "OFF"


def _drive_line(drive: Drive, disc: Disc | None, rip_job: RipJob | None) -> str:
    dtype = drive.drive_type.value.upper() if drive.drive_type else "?"
    label = drive.label or drive.device_path

    if not drive.media_present or disc is None:
        return f"**{label}** ({dtype}) — Idle"

    title = disc.temp_name or disc.volume_label or f"disc #{disc.id}"
    status = disc.status

    if status == DiscStatus.queued:
        detail = "Queued"
    elif status == DiscStatus.ripping:
        method = disc.rip_method or "dvdbackup"
        if rip_job and rip_job.progress_percent is not None:
            detail = f"Ripping {rip_job.progress_percent}% · {method}"
        else:
            detail = f"Ripping · {method}"
    elif status == DiscStatus.building:
        detail = "Building ISO"
    elif status in (DiscStatus.ripped, DiscStatus.identifying, DiscStatus.encoding, DiscStatus.done):
        if disc.rip_quality == "dirty":
            detail = "Dirty"
        elif disc.rip_quality == "clean":
            detail = "Clean"
        else:
            detail = "Done"
    elif status == DiscStatus.error:
        detail = "Failed"
    elif status == DiscStatus.cancelled:
        detail = "Not ripped"
    elif status == DiscStatus.protected:
        detail = "Protected"
    else:
        detail = status.value

    return f"**{label}** ({dtype}) — *{title}* — {detail}"


def _build_body(session, cfg: dict) -> str:
    """Build the drives section.  Excludes the timestamp so the hash only
    changes when actual rip state changes, not every 30 s on the clock."""
    env = cfg.get("environment", "?")
    state = _ripping_state_label(session)

    lines = [f"ripping:{state}"]

    drives = session.scalars(
        select(Drive)
        .where(Drive.env == env, Drive.active.is_(True))
        .order_by(Drive.id)
    ).all()

    for drive in drives:
        disc = None
        if drive.media_present:
            disc = session.scalars(
                select(Disc)
                .where(Disc.drive_id == drive.id)
                .order_by(Disc.created_at.desc())
                .limit(1)
            ).first()

        rip_job = None
        if disc is not None:
            rip_job = session.scalars(
                select(RipJob)
                .where(RipJob.disc_id == disc.id, RipJob.status == JobStatus.running)
                .limit(1)
            ).first()

        lines.append(_drive_line(drive, disc, rip_job))

    return "\n".join(lines)


def _build_full_message(session, cfg: dict, body: str) -> str:
    env = cfg.get("environment", "?")
    state = _ripping_state_label(session)
    now_str = datetime.now(timezone.utc).strftime("%H:%M UTC")
    header = f"**Disc Ripper [{env}]** — Ripping: **{state}** — updated {now_str}"
    # Drop the first line (ripping:STATE) from body; it's only used for hashing.
    drive_lines = "\n".join(body.split("\n")[1:])
    return header + ("\n" + drive_lines if drive_lines else "")


def _do_request(url: str, method: str, payload: dict) -> tuple[int, dict | None]:
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "discripper/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
            try:
                return resp.status, json.loads(resp.read())
            except Exception:
                return resp.status, None
    except urllib.error.HTTPError as e:
        return e.code, None


def _post_or_patch(session, webhook_url: str, text: str) -> None:
    msg_id = _get_setting(session, _SETTING_KEY)

    if msg_id:
        status, _ = _do_request(
            f"{webhook_url}/messages/{msg_id}",
            "PATCH",
            {"content": text},
        )
        if status in (200, 204):
            return
        if status == 404:
            logger.info("Discord status message deleted; will recreate")
            msg_id = None
        else:
            logger.warning("Discord PATCH returned HTTP %d — skipping", status)
            return

    # POST a new message; ?wait=true makes Discord return the message object
    # including its ID so we can PATCH it in future.
    status, body = _do_request(
        f"{webhook_url}?wait=true",
        "POST",
        {"content": text},
    )
    if status == 200 and body and body.get("id"):
        new_id = str(body["id"])
        _set_setting(session, _SETTING_KEY, new_id)
        session.commit()
        logger.info("Discord status message created (id=%s)", new_id)
    else:
        logger.warning("Discord POST returned HTTP %d — could not create message", status)


def notify_discord(session_factory, cfg: dict) -> None:
    """
    Post or edit the Discord status board.

    Call once per poll loop iteration.  No-op when discord.webhook_url is
    absent.  Never raises.
    """
    global _last_sent_at, _last_body_hash

    webhook_url = _get_webhook_url(cfg)
    if not webhook_url:
        return

    try:
        session = session_factory()
        try:
            body = _build_body(session, cfg)
            body_hash = hashlib.md5(body.encode()).hexdigest()

            if body_hash == _last_body_hash:
                return  # nothing changed

            now = time.monotonic()
            if now - _last_sent_at < _THROTTLE_SECS:
                return  # changed, but within throttle window; next poll will catch it

            text = _build_full_message(session, cfg, body)
            _post_or_patch(session, webhook_url, text)
            _last_sent_at = now
            _last_body_hash = body_hash

        finally:
            session.close()

    except Exception:
        logger.warning("Discord notifier error (non-fatal)", exc_info=True)
