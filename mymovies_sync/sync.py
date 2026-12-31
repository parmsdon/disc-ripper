"""
Syncs the My Movies 5 SQL Server catalog (tblTitles) into our `catalog`
table. My Movies is the read-only source of truth for DVD metadata; this
sync is one-way (My Movies -> our DB), never the reverse.
"""

import logging
import time

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from common.config import get_db_url
from common.models import Catalog, MediaType, naive_utcnow
from mymovies_sync.connector import get_connection

logger = logging.getLogger(__name__)

_QUERY = """
    SELECT
        t.intId,
        t.nvcLocalTitle,
        t.nvcOriginalTitle,
        t.intProductionYear,
        t.intRunningTime,
        t.nvcIMDB,
        t.nvcUPC,
        t.datUpdateAt,
        t.nvcEdition,
        t.nvcVideoStandard,
        tp.intCollectionNumber,
        (
            SELECT STUFF((
                SELECT DISTINCT ',' + rc.nvcName
                FROM tblTitleRegionCode trc
                JOIN tblRegionCodes rc ON rc.intId = trc.intRegionCode
                WHERE trc.intTitle = t.intId
                FOR XML PATH(''), TYPE
            ).value('.','NVARCHAR(MAX)'), 1, 1, '')
        ) AS region_codes
    FROM tblTitles t
    LEFT JOIN (
        SELECT intTitle, MIN(intCollectionNumber) AS intCollectionNumber
        FROM tblTitlePersonal
        GROUP BY intTitle
    ) tp ON tp.intTitle = t.intId
    ORDER BY t.intId
"""


def sync_catalog(cfg: dict, session, progress_callback=None) -> dict:
    """
    Pull every row from My Movies' tblTitles and upsert it into our
    catalog table, keyed on collection_number (shelf position). This key
    is stable across My Movies server migrations; mymovies_id (intId) is
    stored as metadata only.

    When an upserted row's incoming title differs from the stored title,
    the update proceeds but the change is counted in "title_changes" and
    logged at WARNING level so a renumbered shelf cannot silently
    overwrite an existing rip's catalogue entry.

    Each row is committed individually so one bad row (counted in
    "errors") doesn't roll back the rest of the sync.

    progress_callback: optional callable(current, total) called after
    each row is processed.

    Returns {"synced": int, "inserted": int, "updated": int,
    "errors": int, "title_changes": int, "duration_seconds": float}.
    """
    start = time.monotonic()
    synced = inserted = updated = errors = title_changes = 0

    conn = get_connection(cfg)
    try:
        cursor = conn.cursor()
        cursor.execute(_QUERY)
        columns = [col[0] for col in cursor.description]
        rows = cursor.fetchall()
    finally:
        conn.close()

    total = len(rows)
    now = naive_utcnow()

    for i, row in enumerate(rows, 1):
        data = dict(zip(columns, row))
        try:
            mymovies_id = str(data["intId"])
            shelf_number = data.get("intCollectionNumber")
            title = data.get("nvcLocalTitle") or data.get("nvcOriginalTitle")
            if not title:
                logger.warning("Skipping My Movies row intId=%s - no usable title", data.get("intId"))
                errors += 1
                continue
            if shelf_number is None:
                logger.warning(
                    "Skipping My Movies row intId=%s (%r) - no shelf number (intCollectionNumber)",
                    data.get("intId"), title,
                )
                errors += 1
                continue

            raw_metadata = {
                key: (value.isoformat() if hasattr(value, "isoformat") else value)
                for key, value in data.items()
            }

            existing = session.scalars(
                select(Catalog).where(Catalog.collection_number == shelf_number)
            ).first()

            if existing is None:
                existing = Catalog(collection_number=shelf_number)
                session.add(existing)
                inserted += 1
            else:
                if existing.title and existing.title != title:
                    logger.warning(
                        "Title change on shelf %s: %r → %r (mymovies_id %s → %s)",
                        shelf_number, existing.title, title,
                        existing.mymovies_id, mymovies_id,
                    )
                    title_changes += 1
                updated += 1

            existing.mymovies_id = mymovies_id
            existing.title = title
            existing.year = data.get("intProductionYear")
            existing.media_type = MediaType.movie
            existing.imdb_id = data.get("nvcIMDB")
            existing.upc = data.get("nvcUPC")
            existing.raw_metadata = raw_metadata
            existing.synced_at = now
            existing.collection_number = shelf_number
            existing.edition = data.get("nvcEdition") or None   # coerce "" → None
            existing.video_standard = data.get("nvcVideoStandard") or None
            existing.region_codes = data.get("region_codes") or None
            existing.runtime_minutes = data.get("intRunningTime") or None

            session.commit()
            synced += 1
        except Exception:
            logger.exception("Failed to sync My Movies row intId=%s", data.get("intId"))
            session.rollback()
            errors += 1

        if progress_callback is not None:
            try:
                progress_callback(i, total)
            except Exception:
                pass

    if title_changes:
        logger.warning(
            "%d title change(s) detected during sync — review the log above", title_changes
        )

    return {
        "synced": synced,
        "inserted": inserted,
        "updated": updated,
        "errors": errors,
        "title_changes": title_changes,
        "duration_seconds": time.monotonic() - start,
    }


def run_sync(cfg: dict, progress_callback=None) -> dict:
    """Entry point for both manual and periodic invocation - owns its own DB session."""
    engine = create_engine(get_db_url(cfg))
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        return sync_catalog(cfg, session, progress_callback=progress_callback)
    finally:
        session.close()


if __name__ == "__main__":
    import os
    from common.config import load_config

    logging.basicConfig(level=logging.INFO)
    result = run_sync(load_config(os.environ.get("DISCRIPPER_ENV")))
    print(result)
