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

The HTTP call runs in a daemon thread so the main poll loop is never
blocked by Discord latency or timeouts.

Discord failures never affect ripping: all errors are logged as warnings
and swallowed so the main poll loop always continues.
"""

import hashlib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from common.models import Disc, DiscStatus, Drive, JobStatus, RipJob, Setting
from ripper_service.disc_status_text import discord_rip_status, rip_method_label

logger = logging.getLogger(__name__)

_SETTING_KEY = "discord_status_msg_id"
_THROTTLE_SECS = 30
_HTTP_TIMEOUT = 3  # short enough that a stalled request finishes well inside the poll interval
_MAX_LINE = 38     # iPhone Discord code-block width

_LONDON_TZ = ZoneInfo("Europe/London")

# Module-level throttle state (process-local, reset on restart — acceptable).
_last_sent_at: float = 0.0
_last_body_hash: str = ""  # hash of message body (no timestamp) for change detection
_send_thread: threading.Thread | None = None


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


def _abridged_step(stage: str | None) -> str:
    """'Copying Title, part 1/5' → 'Copying 1/5', 'Track 7/12' → 'Track 7/12'."""
    if not stage:
        return ""
    first = stage.split()[0]
    m = re.search(r"\d+/\d+", stage)
    return f"{first} {m.group()}" if m else first


def _drive_lines(
    drive: Drive, disc: Disc | None, rip_job: RipJob | None, drive_num: int
) -> list[str]:
    """Return one line (idle) or two lines (active disc) for the status board."""
    n = str(drive_num)

    if not drive.media_present or disc is None:
        # Idle: "Drv<N>       : idle"
        # 7 spaces keeps ":" at the same column as the active prefix (" (DVD) : " = 9 chars).
        return [f"Drv{n}       : idle"]

    dtype = disc.type.value.upper() if disc.type else "??"
    if dtype == "CD":
        prefix = f"Drv{n} (CD)  : "
    elif dtype == "DVD":
        prefix = f"Drv{n} (DVD) : "
    else:
        prefix = f"Drv{n} ({dtype[:3]:3}) : "

    prefix_len = len(prefix)
    indent = " " * prefix_len
    max_c = _MAX_LINE - prefix_len

    # --- Line 1: tool, abridged step, percent ---
    tool = ""
    step = ""
    pct_str = ""

    if disc.status == DiscStatus.ripping:
        tool = rip_method_label(disc)
        stage = rip_job.progress_stage if rip_job else None
        pct = rip_job.progress_percent if rip_job else None
        step = _abridged_step(stage)
        if pct is not None:
            pct_str = f"{pct}%"
    elif disc.status == DiscStatus.building:
        tool = rip_method_label(disc)
        pct = rip_job.progress_percent if rip_job else None
        if pct is not None:
            pct_str = f"{pct}%"
    elif disc.status not in (
        DiscStatus.queued, DiscStatus.error, DiscStatus.cancelled, DiscStatus.protected
    ):
        tool = rip_method_label(disc)

    parts = [x for x in [tool, step, pct_str] if x]
    content1 = " ".join(parts)
    if len(content1) > max_c:
        # Drop step to recover space; then hard-truncate as last resort.
        no_step = " ".join(x for x in [tool, pct_str] if x)
        content1 = no_step if len(no_step) <= max_c else no_step[:max_c - 1] + "…"

    line1 = prefix + content1

    # --- Line 2: status + working title ---
    status = discord_rip_status(disc)
    title = disc.temp_name or disc.volume_label or ""
    max_title = max_c - len(status) - 2  # 2 for the double-space separator
    if max_title > 1 and title:
        if len(title) > max_title:
            title = title[:max_title - 1] + "…"
        line2 = indent + status + "  " + title
    else:
        line2 = indent + status

    return [line1, line2]


def _build_body(session, cfg: dict) -> str:
    """Build the drives section.

    The first line is "ripping:<STATE>" — used both for change-detection
    hashing and by _build_full_message (which runs off the main thread and
    has no session) to reconstruct the header without an extra DB query.
    """
    env = cfg.get("environment", "?")
    state = _ripping_state_label(session)

    lines = [f"ripping:{state}"]

    drives = session.scalars(
        select(Drive)
        .where(Drive.env == env, Drive.active.is_(True))
        .order_by(Drive.id)
    ).all()

    for i, drive in enumerate(drives, 1):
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

        lines.extend(_drive_lines(drive, disc, rip_job, i))

    return "\n".join(lines)


def _build_full_message(body: str, cfg: dict) -> str:
    """Format the final Discord message as a code block.
    No DB access — state is extracted from the first line of *body*."""
    state_line = body.split("\n", 1)[0]
    state = state_line.split(":", 1)[1] if ":" in state_line else "?"
    state_label = {"ON": "On", "OFF": "Off", "PAUSING": "Pausing"}.get(state, state.title())
    now_str = datetime.now(_LONDON_TZ).strftime("%H:%M")

    header = f"Disc ripper : {state_label}\nUpdated     : {now_str}"
    drive_section = "\n".join(body.split("\n")[1:])
    content = f"{header}\n\n{drive_section}" if drive_section else header
    return f"```\n{content}\n```"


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


def _do_post_or_patch(webhook_url: str, text: str, known_msg_id: str | None) -> str | None:
    """PATCH the existing message or POST a new one.
    Returns the new message ID if a fresh message was created, else None."""
    if known_msg_id:
        status, _ = _do_request(
            f"{webhook_url}/messages/{known_msg_id}",
            "PATCH",
            {"content": text},
        )
        if status in (200, 204):
            return None  # success, no new ID to store
        if status == 404:
            logger.info("Discord status message deleted; will recreate")
        else:
            logger.warning("Discord PATCH returned HTTP %d — skipping", status)
            return None

    # POST a new message; ?wait=true returns the message object so we get its ID.
    status, body = _do_request(
        f"{webhook_url}?wait=true",
        "POST",
        {"content": text},
    )
    if status == 200 and body and body.get("id"):
        return str(body["id"])
    logger.warning("Discord POST returned HTTP %d — could not create message", status)
    return None


def _send_in_background(
    session_factory, webhook_url: str, text: str, known_msg_id: str | None
) -> None:
    """Runs in a daemon thread.  All network I/O is isolated here so the
    main poll loop is never blocked."""
    try:
        new_msg_id = _do_post_or_patch(webhook_url, text, known_msg_id)
        if new_msg_id:
            session = session_factory()
            try:
                _set_setting(session, _SETTING_KEY, new_msg_id)
                session.commit()
                logger.info("Discord status message created (id=%s)", new_msg_id)
            finally:
                session.close()
    except Exception:
        logger.warning("Discord send thread error (non-fatal)", exc_info=True)


def notify_discord(session_factory, cfg: dict) -> None:
    """
    Post or edit the Discord status board.

    Call once per poll loop iteration.  No-op when discord.webhook_url is
    absent.  Never raises.  Network I/O runs in a daemon thread so the
    caller is never blocked.
    """
    global _last_sent_at, _last_body_hash, _send_thread

    webhook_url = _get_webhook_url(cfg)
    if not webhook_url:
        return

    try:
        # All DB reads happen synchronously in the main thread (fast).
        session = session_factory()
        try:
            body = _build_body(session, cfg)
            known_msg_id = _get_setting(session, _SETTING_KEY)
        finally:
            session.close()

        body_hash = hashlib.md5(body.encode()).hexdigest()
        if body_hash == _last_body_hash:
            return  # nothing changed

        now = time.monotonic()
        if now - _last_sent_at < _THROTTLE_SECS:
            return  # changed but within throttle window; next poll will catch it

        if _send_thread and _send_thread.is_alive():
            return  # previous send still in-flight; skip rather than stack up

        text = _build_full_message(body, cfg)
        _last_sent_at = now
        _last_body_hash = body_hash

        _send_thread = threading.Thread(
            target=_send_in_background,
            args=(session_factory, webhook_url, text, known_msg_id),
            daemon=True,
            name="discord-notifier",
        )
        _send_thread.start()

    except Exception:
        logger.warning("Discord notifier error (non-fatal)", exc_info=True)
