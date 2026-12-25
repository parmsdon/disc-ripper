"""
Syncs configured drives (config/<env>.yaml) and their physical hardware
identity (PhysicalDrive, keyed by udevadm hardware_id) into the database.

Safe to call repeatedly - the main loop re-syncs periodically so drives
added/removed from config are picked up without restarting the service.
"""

from sqlalchemy import select, not_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from common.models import Drive, PhysicalDrive, DiscType, naive_utcnow
from ripper_service.udev_helper import get_drive_info, read_drive_model


def sync_physical_drives(session, cfg: dict) -> dict:
    """
    Reconcile cfg["drives"] against the drives/physical_drives tables.

    For each active configured drive: look up or create its Drive row
    (by device_path + env, mirroring scripts/seed.py), look up or create
    the matching PhysicalDrive row (by hardware_id) and refresh
    last_seen_at, and always keep Drive.physical_drive_id pointing at the
    row for the CURRENT hardware (re-links on swap).

    Returns {device_path: {"drive_id", "physical_drive_id", "region",
    "region_known"}} for every active drive in config.
    """
    env = cfg["environment"]
    result = {}

    for drive_cfg in cfg.get("drives", []):
        if not drive_cfg.get("active", True):
            continue

        device_path = drive_cfg["device"]
        raw_type = drive_cfg.get("type")
        drive_type = DiscType(raw_type) if raw_type else None

        stmt = (
            pg_insert(Drive)
            .values(device_path=device_path, env=env,
                    label=drive_cfg.get("label"),
                    drive_type=drive_type, active=True)
            .on_conflict_do_update(
                index_elements=["device_path", "env"],
                set_=dict(label=drive_cfg.get("label"),
                          drive_type=drive_type, active=True),
            )
            .returning(Drive.id)
        )
        drive_id = session.execute(stmt).scalar_one()
        session.flush()
        drive = session.get(Drive, drive_id)

        hardware_id = get_drive_info(device_path)["hardware_id"]

        physical_drive = session.scalar(
            select(PhysicalDrive).where(PhysicalDrive.hardware_id == hardware_id)
        )
        if physical_drive is None:
            physical_drive = PhysicalDrive(hardware_id=hardware_id, region_known=False)
            session.add(physical_drive)
        physical_drive.last_seen_at = naive_utcnow()
        # Read the model only when it is unset — covers both initial detection
        # and a drive swap (the new physical row starts with drive_model=None).
        # This avoids the syscall overhead on every 4-second poll and ensures
        # a swapped drive gets its model populated on the first successful read.
        if physical_drive.drive_model is None:
            physical_drive.drive_model = read_drive_model(device_path)

        # Always keep Drive.physical_drive linked to the row for the current
        # hardware. Using "only set when None" leaves a stale link after a
        # drive swap: _handle_read_region writes region_known=True to the old
        # row while the main loop reads it from the new row (always False),
        # causing an infinite auto-read loop.
        linked = drive.physical_drive  # None or currently-linked PhysicalDrive
        if linked is None or linked.hardware_id != hardware_id:
            drive.physical_drive = physical_drive

        session.flush()

        result[device_path] = {
            "drive_id": drive.id,
            "physical_drive_id": drive.physical_drive_id,
            "region": physical_drive.region,
            "region_known": physical_drive.region_known,
        }

    # Deactivate any Drive rows in this env that are no longer in config.
    configured_paths = [d["device"] for d in cfg.get("drives", []) if d.get("active", True)]
    stale = session.scalars(
        select(Drive).where(
            Drive.env == env,
            Drive.active == True,
            not_(Drive.device_path.in_(configured_paths)),
        )
    ).all()
    for drive in stale:
        drive.active = False

    session.commit()
    return result
