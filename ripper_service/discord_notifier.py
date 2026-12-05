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

import base64
import hashlib
import json
import logging
import os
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
_AVATAR_SETTING = "discord_webhook_avatar_hash"
_MIN_INTERVAL_DEFAULT = 10   # seconds between board updates when no config key is set
_MIN_INTERVAL_MINIMUM = 3    # hard floor regardless of config
_HTTP_TIMEOUT = 3  # short enough that a stalled request finishes well inside the poll interval
_MAX_LINE = 28

_LONDON_TZ = ZoneInfo("Europe/London")


def _webhook_name(cfg: dict) -> str:
    return "Disc Ripper (dev)" if cfg.get("environment") == "dev" else "Disc Ripper"

# Module-level throttle state (process-local, reset on restart — acceptable).
_last_sent_at: float = 0.0
_last_body_hash: str = ""  # hash of message body (no timestamp) for change detection
_send_thread: threading.Thread | None = None
_backoff_until: float = 0.0  # set on HTTP 429; notifier skips sends until this time

# Step word abbreviations for _abridged_step.
_STEP_ABBREV = {"Copying": "Copy"}


def _get_webhook_url(cfg: dict) -> str | None:
    return cfg.get("discord", {}).get("webhook_url") or None


def _get_min_interval(cfg: dict) -> float:
    """Return the configured minimum send interval, clamped to _MIN_INTERVAL_MINIMUM."""
    raw = cfg.get("discord", {}).get("min_interval_seconds", _MIN_INTERVAL_DEFAULT)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        val = float(_MIN_INTERVAL_DEFAULT)
    return max(_MIN_INTERVAL_MINIMUM, val)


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
        return "Pausing"
    enabled = _get_setting(session, "ripping_enabled")
    return "On" if enabled == "true" else "Off"


def _abridged_step(stage: str | None) -> str:
    """'Copying Title, part 1/5' → 'Copy 1/5', 'Track 7/12' → 'Track 7/12'."""
    if not stage:
        return ""
    first = stage.split()[0]
    first = _STEP_ABBREV.get(first, first)
    m = re.search(r"\d+/\d+", stage)
    return f"{first} {m.group()}" if m else first


def _drive_num(drive: Drive) -> str:
    """Extract the numeric part of the drive label (e.g. 'Drive 2' → '2').
    Falls back to the device path, then to the DB id."""
    for src in (drive.label or "", drive.device_path or ""):
        m = re.search(r"\d+", src)
        if m:
            return str(int(m.group()))  # strip leading zeros
    return str(drive.id)


def _drive_lines(
    drive: Drive, disc: Disc | None, rip_job: RipJob | None
) -> list[str]:
    """Return one line (idle) or two lines (active disc) for the status board."""
    n = _drive_num(drive)

    if not drive.media_present or disc is None:
        state = "Open" if drive.tray_open else "Idle"
        return [f"D{n} —   {state}", "   (no disc)"]

    dtype = disc.type.value.upper() if disc.type else "??"

    status = discord_rip_status(disc)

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
    elif disc.status != DiscStatus.queued:
        # Show tool once rip has started or finished; omit while Reading.
        tool = rip_method_label(disc)

    # Line 1: "D{n} {type} {status} [{step}] [{pct}]"
    parts1 = [f"D{n}", dtype, status]
    if step:
        parts1.append(step)
    if pct_str:
        parts1.append(pct_str)
    line1 = " ".join(parts1)
    if len(line1) > _MAX_LINE:
        parts_no_step = [f"D{n}", dtype, status]
        if pct_str:
            parts_no_step.append(pct_str)
        line1 = " ".join(parts_no_step)
        if len(line1) > _MAX_LINE:
            line1 = line1[:_MAX_LINE - 1] + "…"

    # Line 2: "   {tool} {title}"
    title = disc.temp_name or disc.volume_label or ""
    tool_prefix = f"   {tool} " if tool else "   "
    max_title = _MAX_LINE - len(tool_prefix)
    if max_title > 1 and title:
        if len(title) > max_title:
            title = title[:max_title - 1] + "…"
        line2 = tool_prefix + title
    else:
        line2 = tool_prefix.rstrip()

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

        lines.extend(_drive_lines(drive, disc, rip_job))

    return "\n".join(lines)


def _build_full_message(body: str, cfg: dict) -> str:
    """Format the final Discord message as a code block.
    No DB access — state is extracted from the first line of *body*."""
    state_line = body.split("\n", 1)[0]
    state = state_line.split(":", 1)[1] if ":" in state_line else "?"
    now_str = datetime.now(_LONDON_TZ).strftime("%H:%M:%S")

    header = f"Ripper ({now_str}) : {state}"
    drive_section = "\n".join(body.split("\n")[1:])
    content = f"{header}\n{drive_section}" if drive_section else header
    return f"```\n{content}\n```"


def _do_get(url: str) -> tuple[int, dict | None]:
    req = urllib.request.Request(url, headers={"User-Agent": "discripper/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
            try:
                return resp.status, json.loads(resp.read())
            except Exception:
                return resp.status, None
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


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
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, None


def _do_delete_message(webhook_url: str, msg_id: str) -> bool:
    req = urllib.request.Request(
        f"{webhook_url}/messages/{msg_id}",
        method="DELETE",
        headers={"User-Agent": "discripper/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
            return resp.status in (200, 204)
    except urllib.error.HTTPError as e:
        return e.code in (200, 204)
    except Exception:
        return False


def _do_post_or_patch(webhook_url: str, text: str, known_msg_id: str | None) -> str | None:
    """PATCH the existing message or POST a new one.
    Returns the new message ID if a fresh message was created, else None.
    Sets _backoff_until on HTTP 429."""
    global _backoff_until

    if known_msg_id:
        status, body = _do_request(
            f"{webhook_url}/messages/{known_msg_id}",
            "PATCH",
            {"content": text},
        )
        if status in (200, 204):
            return None  # success, no new ID to store
        if status == 429:
            retry = float((body or {}).get("retry_after", 60))
            _backoff_until = time.monotonic() + retry + 1.0
            logger.warning("Discord rate-limited (PATCH); backing off %.1fs", retry)
            return None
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
    if status == 429:
        retry = float((body or {}).get("retry_after", 60))
        _backoff_until = time.monotonic() + retry + 1.0
        logger.warning("Discord rate-limited (POST); backing off %.1fs", retry)
        return None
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


def _load_icon_png() -> bytes | None:
    """Load disc_icon.png from the same directory as this module."""
    icon_path = os.path.join(os.path.dirname(__file__), "disc_icon.png")
    try:
        with open(icon_path, "rb") as f:
            return f.read()
    except OSError:
        return None


def ensure_discord_avatar(session_factory, cfg: dict) -> None:
    """
    On startup: set the webhook's name to 'Disc Ripper' and avatar to
    disc_icon.png, but only if either differs from what was last set.
    If the avatar is updated, the existing board message is deleted so
    the next notify_discord call re-posts it with the new avatar.

    Never raises — all errors are logged as warnings.
    """
    webhook_url = _get_webhook_url(cfg)
    if not webhook_url:
        return

    try:
        png_bytes = _load_icon_png()
        if not png_bytes:
            logger.warning("disc_icon.png not found — skipping avatar setup")
            return

        png_hash = hashlib.sha256(png_bytes).hexdigest()

        session = session_factory()
        try:
            stored_hash = _get_setting(session, _AVATAR_SETTING)
            known_msg_id = _get_setting(session, _SETTING_KEY)
        finally:
            session.close()

        # GET current webhook to check its name.
        wh_status, wh_body = _do_get(webhook_url)
        if wh_status != 200 or not wh_body:
            logger.warning("Discord GET webhook returned HTTP %d — skipping avatar setup", wh_status)
            return

        current_name = wh_body.get("name", "")
        name_ok = current_name == _webhook_name(cfg)
        hash_ok = stored_hash == png_hash

        if name_ok and hash_ok:
            return  # nothing to do

        avatar_b64 = "data:image/png;base64," + base64.b64encode(png_bytes).decode()
        patch_status, _ = _do_request(
            webhook_url,
            "PATCH",
            {"name": _webhook_name(cfg), "avatar": avatar_b64},
        )
        if patch_status not in (200, 204):
            logger.warning("Discord PATCH webhook returned HTTP %d — avatar not updated", patch_status)
            return

        logger.info("Discord webhook avatar/name updated")

        # Store new hash so we don't re-patch on the next restart.
        session = session_factory()
        try:
            _set_setting(session, _AVATAR_SETTING, png_hash)
            if known_msg_id:
                # Delete old board message so it reposts with the new avatar.
                deleted = _do_delete_message(webhook_url, known_msg_id)
                if deleted:
                    logger.info("Discord board message deleted for avatar refresh (id=%s)", known_msg_id)
                    _set_setting(session, _SETTING_KEY, "")
                else:
                    logger.warning("Discord DELETE message returned failure for id=%s", known_msg_id)
            session.commit()
        finally:
            session.close()

    except Exception:
        logger.warning("Discord avatar setup error (non-fatal)", exc_info=True)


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
            known_msg_id = _get_setting(session, _SETTING_KEY) or None
        finally:
            session.close()

        body_hash = hashlib.md5(body.encode()).hexdigest()
        if body_hash == _last_body_hash:
            return  # nothing changed

        now = time.monotonic()
        if now < _backoff_until:
            return  # rate-limited; wait for backoff to expire

        min_interval = _get_min_interval(cfg)
        if now - _last_sent_at < min_interval:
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
