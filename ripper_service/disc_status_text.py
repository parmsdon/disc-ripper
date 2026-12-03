"""
Shared helpers that produce the human-readable status / method / progress
strings for a disc + rip_job pair.

Used by discord_notifier and any other backend path that needs to describe
rip state in text, so the drive card and the Discord board cannot drift apart.
"""

from common.models import Disc, DiscStatus, DiscType, RipJob


def rip_method_label(disc: Disc) -> str:
    """
    Returns the method name exactly as the drive card does:
      'cdparanoia'  for CDs (unless overridden by makemkv)
      'dvdbackup'   for DVDs (unless overridden by makemkv)
      'makemkv'     when disc.rip_method == 'makemkv' or disc.rip_reason is set
    """
    if disc.rip_method == "makemkv" or disc.rip_reason:
        return "makemkv"
    if disc.type == DiscType.cd:
        return "cdparanoia"
    return "dvdbackup"


def rip_detail(disc: Disc, rip_job: RipJob | None) -> str:
    """
    Returns the status/progress detail string that matches the drive-card label:

      queued              → "Reading"
      ripping (no data)   → "Ripping · cdparanoia"  (or dvdbackup / makemkv)
      ripping (stage+pct) → "Ripping · Track 7/12 · 58%"
      ripping (stage only)→ "Ripping · Track 7/12"
      ripping (pct only)  → "Ripping · 58%"
      building            → "Building ISO"
      ripped/encoding/done/identifying → "Dirty" | "Clean" | "Done"
      error               → "Failed"
      protected           → "Protected"
      cancelled           → "Not ripped"
    """
    status = disc.status

    if status == DiscStatus.queued:
        return "Reading"

    if status == DiscStatus.building:
        return "Building ISO"

    if status == DiscStatus.ripping:
        method = rip_method_label(disc)
        stage = rip_job.progress_stage if rip_job else None
        pct = rip_job.progress_percent if rip_job else None
        if stage and pct is not None:
            return f"Ripping · {method} · {stage} · {pct}%"
        if stage:
            return f"Ripping · {method} · {stage}"
        if pct is not None:
            return f"Ripping · {method} · {pct}%"
        return f"Ripping · {method}"

    if status == DiscStatus.error:
        return "Failed"
    if status == DiscStatus.protected:
        return "Protected"
    if status == DiscStatus.cancelled:
        return "Not ripped"

    # ripped / identifying / encoding / done
    if disc.rip_quality == "dirty":
        return "Dirty"
    if disc.rip_quality == "clean":
        return "Clean"
    return "Done"


def discord_rip_status(disc: Disc) -> str:
    """Short status label for the Discord board (Reading/Ripping/Clean/Dirty/Failed/Not ripped)."""
    status = disc.status
    if status == DiscStatus.queued:
        return "Reading"
    if status in (DiscStatus.ripping, DiscStatus.building):
        return "Ripping"
    if status in (DiscStatus.error, DiscStatus.protected):
        return "Failed"
    if status == DiscStatus.cancelled:
        return "Not ripped"
    # ripped / identifying / encoding / done
    if disc.rip_quality == "dirty":
        return "Dirty"
    return "Clean"
