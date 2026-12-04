"""
Export titles from My Movies by UK/BBFC certificate.

Connects to the My Movies SQL Server (read-only) and writes a CSV of every
title in the collection whose UK parental rating matches the requested
certificate.

Rating source
─────────────
My Movies 5 stores per-country ratings in tblMovieCountrySpecific, linked via

  tblTitles.guidMovie
      → tblMovieCountrySpecific.guidMovie  (WHERE guidCountry = UK guid)

The UK/BBFC integer codes My Movies uses are:
  2 = U    3 = PG   4 = 12/12A   5 = 15   6 = 18   7 = R18   -1 = unset

This script filters by tblMovieCountrySpecific.intRating for the row where
guidCountry matches tblCountries.nvcName = 'United Kingdom'.

Usage
─────
    DISCRIPPER_ENV=prod python3 scripts/export_rated_titles.py [options] [output.csv]

    --rating  BBFC certificate to export (default: U).
              Accepted values: U PG 12A 12 15 18 R18  (case-insensitive).
              Note: 12 and 12A share the same My Movies code (4) so both are
              returned when either is requested.

    output    Output CSV path (default: ./<rating>_rated_titles.csv).
              Written as UTF-8 with BOM so Excel opens accented titles correctly.
"""

import argparse
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from common.config import load_config
from mymovies_sync.connector import get_connection

# UK/BBFC integer codes as stored in tblMovieCountrySpecific.intRating
BBFC_MAP: dict[str, int] = {
    "U":   2,
    "PG":  3,
    "12A": 4,
    "12":  4,
    "15":  5,
    "18":  6,
    "R18": 7,
}

_QUERY = """
    SELECT
        COALESCE(t.nvcLocalTitle, t.nvcOriginalTitle) AS Title,
        t.intProductionYear                            AS Year,
        mcs.intRating                                  AS RatingCode,
        tp.intCollectionNumber                         AS ShelfNum
    FROM tblTitles t
    JOIN tblMovieCountrySpecific mcs
        ON mcs.guidMovie = t.guidMovie
    JOIN tblCountries c
        ON c.guid = mcs.guidCountry
       AND c.nvcName = 'United Kingdom'
    LEFT JOIN (
        SELECT intTitle, MIN(intCollectionNumber) AS intCollectionNumber
        FROM tblTitlePersonal
        GROUP BY intTitle
    ) tp ON tp.intTitle = t.intId
    WHERE mcs.intRating = ?
    ORDER BY Title
"""


def main() -> None:
    env = os.environ.get("DISCRIPPER_ENV", "dev")
    cfg = load_config(env)

    parser = argparse.ArgumentParser(
        description="Export UK/BBFC-rated titles from My Movies to CSV."
    )
    parser.add_argument(
        "--rating",
        default="U",
        metavar="CERT",
        help="BBFC certificate to export (U PG 12A 12 15 18 R18). Default: U",
    )
    parser.add_argument(
        "output",
        nargs="?",
        metavar="output.csv",
        help="Output CSV path. Default: ./<rating>_rated_titles.csv",
    )
    args = parser.parse_args()

    rating = args.rating.upper()
    if rating not in BBFC_MAP:
        sys.exit(
            f"Unknown rating {args.rating!r}. "
            f"Valid values: {', '.join(BBFC_MAP)}"
        )
    code = BBFC_MAP[rating]

    output_path = args.output or f"./{rating.lower()}_rated_titles.csv"

    conn = get_connection(cfg)
    try:
        cursor = conn.cursor()
        cursor.execute(_QUERY, code)
        rows = cursor.fetchall()
    finally:
        conn.close()

    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["Title", "Year", "Rating", "Shelf#"])
        for title, year, _code, shelf in rows:
            writer.writerow([title, year or "", rating, shelf or ""])

    print(f"{len(rows)} {rating}-rated titles written to {output_path}")


if __name__ == "__main__":
    main()
