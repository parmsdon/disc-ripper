"""
udevadm-based drive identity and media detection.
"""

import logging
import os
import subprocess

logger = logging.getLogger(__name__)


def get_drive_info(device_path: str) -> dict:
    """
    Query udevadm for the hardware identity and current media state of an
    optical drive.

    Returns a dict:
        hardware_id: str  (ID_SERIAL, else ID_SERIAL_SHORT, else ID_PATH,
                            else device_path as a last resort)
        media_present: bool
        media_type: "dvd" | "cd" | None
        fs_label: str | None  (ID_FS_LABEL - disc volume label cached by kernel)

    Never raises - if udevadm is missing, exits nonzero, or the device is
    gone, returns all None/False.
    """
    result = {"hardware_id": None, "media_present": False, "media_type": None, "fs_label": None}

    try:
        proc = subprocess.run(
            ["udevadm", "info", "--query=all", "--name", device_path],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("Failed to run udevadm for %s: %s", device_path, exc)
        return result

    if proc.returncode != 0:
        logger.warning(
            "udevadm exited %d for %s: %s",
            proc.returncode, device_path, proc.stderr.strip(),
        )
        return result

    props = {}
    for line in proc.stdout.splitlines():
        if not line.startswith("E: ") or "=" not in line:
            continue
        key, _, value = line[len("E: "):].partition("=")
        props[key] = value

    hardware_id = props.get("ID_SERIAL") or props.get("ID_SERIAL_SHORT") or props.get("ID_PATH")
    if not hardware_id:
        hardware_id = device_path
        logger.warning(
            "No stable hardware identifier (ID_SERIAL/ID_SERIAL_SHORT/ID_PATH) for %s - "
            "falling back to device path, which is not stable across reassignment.",
            device_path,
        )
    result["hardware_id"] = hardware_id

    media_present = props.get("ID_CDROM_MEDIA") == "1"
    result["media_present"] = media_present

    if media_present:
        if props.get("ID_CDROM_MEDIA_DVD") == "1":
            result["media_type"] = "dvd"
        elif props.get("ID_CDROM_MEDIA_CD") == "1":
            result["media_type"] = "cd"
        # Kernel-cached volume label; available even when isoinfo times out on a
        # slow or damaged disc. Used as a fallback for soft duplicate detection.
        fs_label = props.get("ID_FS_LABEL") or None
        result["fs_label"] = fs_label

    return result


def read_drive_model(device_path: str) -> str | None:
    """
    Read vendor + model for an optical drive from /sys/block/srN/device/.

    Resolves device_path (which may be a symlink like /dev/sr_drv01) to the
    real block device name (e.g. sr0), then reads the vendor and model sysfs
    attributes.  Whitespace is trimmed and the two strings are joined with a
    single space, e.g. "ASUS DRW-24D5MT".

    Returns None if the path can't be resolved, the sysfs files don't exist,
    or reading fails for any reason.
    """
    try:
        real_path = os.path.realpath(device_path)
        dev_name = os.path.basename(real_path)
        base = f"/sys/block/{dev_name}/device"
        vendor = open(f"{base}/vendor").read().strip()
        model = open(f"{base}/model").read().strip()
        combined = f"{vendor} {model}".strip()
        return combined or None
    except OSError:
        return None
