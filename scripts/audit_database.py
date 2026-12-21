#!/usr/bin/env python3
"""Read-only integrity audit for the Naseem Alhadeq SQLite database.

This script never changes data. It compares batch balances with the initial
quantity less recorded sales stock movements. A mismatch may indicate an
abandoned cart from older application versions or an unrecorded stock edit.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

DB_FILENAME = "tissue_sales_redesigned.db"
TOLERANCE = 0.01


def find_database() -> Path | None:
    root = Path(__file__).resolve().parents[1]
    candidates = [root / DB_FILENAME, Path.cwd() / DB_FILENAME]
    if os.name == "nt":
        data_dir = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        candidates.append(data_dir / "NaseemAlhadeq" / DB_FILENAME)
    elif sys.platform == "darwin":
        candidates.append(Path.home() / "Library" / "Application Support" / "NaseemAlhadeq" / DB_FILENAME)
    else:
        data_dir = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        candidates.append(data_dir / "NaseemAlhadeq" / DB_FILENAME)
    return next((path for path in candidates if path.is_file()), None)


def audit_database(db_path: Path, tolerance: float = TOLERANCE) -> int:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True) as conn:
            integrity = conn.execute("PRAGMA integrity_check").fetchall()
            foreign_key_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            discrepancies = conn.execute(
                """
                SELECT b.id,
                       b.quantity_initial,
                       b.remaining_quantity,
                       COALESCE(SUM(
                           CASE WHEN sm.movement_type = 'سحب' THEN sm.quantity ELSE 0 END
                       ), 0) AS recorded_out,
                       b.quantity_initial - COALESCE(SUM(
                           CASE WHEN sm.movement_type = 'سحب' THEN sm.quantity ELSE 0 END
                       ), 0) AS expected_remaining
                FROM inventory_batches AS b
                LEFT JOIN stock_movements AS sm ON sm.batch_id = b.id
                GROUP BY b.id, b.quantity_initial, b.remaining_quantity
                HAVING ABS(
                    b.remaining_quantity - (
                        b.quantity_initial - COALESCE(SUM(
                            CASE WHEN sm.movement_type = 'سحب' THEN sm.quantity ELSE 0 END
                        ), 0)
                    )
                ) > ?
                ORDER BY b.id
                """,
                (tolerance,),
            ).fetchall()
    except sqlite3.Error as exc:
        print(f"Database audit could not be completed: {exc}", file=sys.stderr)
        return 2

    print(f"Database: {db_path.resolve()}")
    print("SQLite integrity_check:", "PASS" if integrity == [("ok",)] else integrity)
    print("Foreign-key violations:", len(foreign_key_issues))
    for issue in foreign_key_issues[:20]:
        print("  Foreign-key issue:", issue)

    print("Inventory batches with balance discrepancies:", len(discrepancies))
    for batch_id, initial, actual, recorded_out, expected in discrepancies[:100]:
        delta = float(actual) - float(expected)
        suspicion = "possible unrecorded stock deduction" if delta < 0 else "possible unrecorded stock increase"
        print(
            f"  Batch {batch_id}: initial={initial:.3f}, actual={actual:.3f}, "
            f"recorded_out={recorded_out:.3f}, expected={expected:.3f}, "
            f"difference={delta:+.3f} ({suspicion})"
        )

    if integrity != [("ok",)] or foreign_key_issues or discrepancies:
        print(
            "\nReview the discrepancies and back up the database before any manual correction. "
            "This audit intentionally does not repair or modify records."
        )
        return 1
    print("PASS: no database or inventory balance discrepancies were detected.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="Path to tissue_sales_redesigned.db")
    parser.add_argument("--tolerance", type=float, default=TOLERANCE)
    args = parser.parse_args()
    if args.tolerance < 0:
        parser.error("--tolerance must be zero or greater")

    db_path = args.db or find_database()
    if db_path is None:
        print(
            "Database not found. Use --db with the full path to tissue_sales_redesigned.db.",
            file=sys.stderr,
        )
        return 2
    if not db_path.is_file():
        print(f"Database file not found: {db_path}", file=sys.stderr)
        return 2
    return audit_database(db_path, args.tolerance)


if __name__ == "__main__":
    raise SystemExit(main())
