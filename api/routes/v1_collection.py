"""
External read-only collection API — v1.

GET /api/v1/collection
  Returns the DVD collection grouped by My Movies title, authenticated with
  an API key (see docs/external-api.md).
"""

import hmac
import re
from collections import defaultdict

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from common.models import Catalog, Disc, DiscType

_IMDB_PLACEHOLDER = re.compile(r"^tt0+$")

collection_v1_bp = Blueprint("v1_collection", __name__)


def _auth_check():
    """Return an error response tuple, or None if authentication passed."""
    cfg = current_app.config["DISCRIPPER_CFG"]
    api_key = (cfg.get("external_api") or {}).get("api_key") or ""
    if not api_key:
        return jsonify({"error": "not found"}), 404
    provided = request.headers.get("X-API-Key", "")
    if not hmac.compare_digest(provided, api_key):
        return jsonify({"error": "unauthorized"}), 401
    return None


@collection_v1_bp.route("/")
def collection():
    err = _auth_check()
    if err is not None:
        return err

    session = current_app.config["DB_SESSION"]()

    dvd_discs = session.scalars(
        select(Disc)
        .where(Disc.type == DiscType.dvd, Disc.catalog_id.isnot(None))
        .options(joinedload(Disc.catalog))
    ).all()

    # Group disc rows by catalog_id — all rips of the same My Movies title.
    groups: dict[int, list] = defaultdict(list)
    for disc in dvd_discs:
        groups[disc.catalog_id].append(disc)

    result = []
    for _catalog_id, disc_list in groups.items():
        cat: Catalog = disc_list[0].catalog

        # Stable group id: My Movies numeric title id, else lowest disc id.
        if cat.mymovies_id:
            try:
                group_id = int(cat.mymovies_id)
            except (ValueError, TypeError):
                group_id = min(d.id for d in disc_list)
        else:
            group_id = min(d.id for d in disc_list)

        raw_imdb = (cat.imdb_id or "").strip()
        imdb_id = None if (not raw_imdb or _IMDB_PLACEHOLDER.match(raw_imdb)) else raw_imdb

        entry: dict = {
            "id": group_id,
            "title": cat.title,
            "year": cat.year,
            "type": "movie",
            "imdb_id": imdb_id,
            "format": "DVD",
            "location": f"#{cat.collection_number}" if cat.collection_number is not None else None,
            "edition": cat.edition,
            "discs": [cat.collection_number] if cat.collection_number is not None else [],
        }

        # tmdb_id: include only when already held in raw_metadata.
        raw = cat.raw_metadata
        if isinstance(raw, dict) and raw.get("tmdb_id") is not None:
            try:
                entry["tmdb_id"] = int(raw["tmdb_id"])
            except (ValueError, TypeError):
                pass

        result.append(entry)

    result.sort(key=lambda e: (e["title"] or "").casefold())
    return jsonify(result)
