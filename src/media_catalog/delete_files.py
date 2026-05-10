"""Report and optionally delete files from one scan root that also exist in another.

This script compares a CHECK scan root against a REFERENCE scan root using
(rel_path_norm, filename) as the match key. It writes a CSV of matched entries
and a second CSV warning about parent directories in CHECK that would have no
video files left if the matched files were deleted.

Dry run is the default. Files are only deleted when --execute is supplied and
the interactive confirmation prompt is answered with exactly "Y".

Args:
    --db PATH: SQLite database path. Default: repo_root.parent / "media_inventory.db".
    --check-scan-root-id ID: Scan root to delete from. Required.
    --reference-scan-root-id ID: Scan root used as the reference. Required unless --from-csv is used.
    --matches-csv PATH: Output CSV for matched entries. Default: delete_matches.csv.
    --parent-dir-report-csv PATH: Output CSV for parent-dir risk report. Default: delete_parent_dir_risks.csv.
    --from-csv PATH: Load deletion candidates from an existing matches CSV instead of rebuilding matches.
    --exclude-file PATH: Text file of rel_path values to exclude, one per line.
    --execute: Actually delete files from CHECK root. Default is dry run only.

Examples:
    python -m media_catalog.delete_files --check-scan-root-id 3 --reference-scan-root-id 7
    python -m media_catalog.delete_files --check-scan-root-id 3 --from-csv delete_matches.csv --execute
    python -m media_catalog.delete_files --check-scan-root-id 3 --reference-scan-root-id 7 --exclude-file exclude.txt
    python -m media_catalog.delete_files --delete-empty-dirs --scan-root-id 3
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
from pathlib import Path
from typing import Any

from media_catalog.collect_dir_structure import repo_root


VIDEO_EXTS = {
    ".mp4", ".mkv", ".mpg", ".mpeg", ".mov", ".avi",
    ".wmv", ".m4v", ".ts", ".m2ts", ".webm", ".flv",
}


MATCH_COLUMNS = [
    "match_key",
    "check_scan_root_id",
    "check_label",
    "check_root_path",
    "check_volume_serial",
    "check_drive_role",
    "check_entry_id",
    "check_rel_path",
    "check_rel_path_norm",
    "check_top_level_dir",
    "check_parent_dir",
    "check_entry_type",
    "check_filename",
    "check_file_ext",
    "reference_scan_root_id",
    "reference_label",
    "reference_root_path",
    "reference_volume_serial",
    "reference_drive_role",
    "reference_entry_id",
    "reference_rel_path",
    "reference_rel_path_norm",
    "reference_top_level_dir",
    "reference_parent_dir",
    "reference_entry_type",
    "reference_filename",
    "reference_file_ext",
]


PARENT_DIR_COLUMNS = [
    "check_scan_root_id",
    "check_label",
    "check_root_path",
    "parent_dir",
    "video_files_before",
    "video_files_matched_for_deletion",
    "video_files_remaining_after_deletion",
]


def connect_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def get_scan_root(conn: sqlite3.Connection, scan_root_id: int) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT id, label, root_path, volume_serial, drive_role, status, scanned_at
        FROM scan_roots
        WHERE id = ?
        """,
        (scan_root_id,),
    ).fetchone()

    if row is None:
        raise RuntimeError(f"No scan_root found with id={scan_root_id}")

    return row


def load_exclusions(path: str | None) -> set[str]:
    if not path:
        return set()

    out: set[str] = set()

    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            out.add(normalize_rel_path_text(line))

    return out


def normalize_rel_path_text(value: str) -> str:
    return value.replace("\\", "/").strip().lower()


def make_match_key(row: sqlite3.Row) -> tuple[str, str | None]:
    return row["rel_path_norm"], row["filename"]


def make_match_key_str(rel_path_norm: str, filename: str | None) -> str:
    return f"{rel_path_norm}||{filename or ''}"


def is_excluded(row: sqlite3.Row, exclusions: set[str]) -> bool:
    rel_path_norm = row["rel_path_norm"]

    if rel_path_norm in exclusions:
        return True

    filename = row["filename"]
    if filename:
        combined = normalize_rel_path_text(f"{rel_path_norm}/{filename}")
        if combined in exclusions:
            return True

    return False


def fetch_entries_for_scan_root(
    conn: sqlite3.Connection,
    scan_root_id: int,
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT *
        FROM entries
        WHERE scan_root_id = ?
        ORDER BY rel_path_norm
        """,
        (scan_root_id,),
    ).fetchall()


def build_matches(
    check_root: sqlite3.Row,
    reference_root: sqlite3.Row,
    check_entries: list[sqlite3.Row],
    reference_entries: list[sqlite3.Row],
    exclusions: set[str],
) -> list[dict[str, Any]]:
    reference_by_key: dict[tuple[str, str | None], list[sqlite3.Row]] = {}

    for row in reference_entries:
        if is_excluded(row, exclusions):
            continue
        reference_by_key.setdefault(make_match_key(row), []).append(row)

    matches: list[dict[str, Any]] = []

    for check in check_entries:
        if is_excluded(check, exclusions):
            continue

        key = make_match_key(check)

        for ref in reference_by_key.get(key, []):
            matches.append({
                "match_key": make_match_key_str(check["rel_path_norm"], check["filename"]),

                "check_scan_root_id": check_root["id"],
                "check_label": check_root["label"],
                "check_root_path": check_root["root_path"],
                "check_volume_serial": check_root["volume_serial"],
                "check_drive_role": check_root["drive_role"],
                "check_entry_id": check["id"],
                "check_rel_path": check["rel_path"],
                "check_rel_path_norm": check["rel_path_norm"],
                "check_top_level_dir": check["top_level_dir"],
                "check_parent_dir": check["parent_dir"],
                "check_entry_type": check["entry_type"],
                "check_filename": check["filename"],
                "check_file_ext": check["file_ext"],

                "reference_scan_root_id": reference_root["id"],
                "reference_label": reference_root["label"],
                "reference_root_path": reference_root["root_path"],
                "reference_volume_serial": reference_root["volume_serial"],
                "reference_drive_role": reference_root["drive_role"],
                "reference_entry_id": ref["id"],
                "reference_rel_path": ref["rel_path"],
                "reference_rel_path_norm": ref["rel_path_norm"],
                "reference_top_level_dir": ref["top_level_dir"],
                "reference_parent_dir": ref["parent_dir"],
                "reference_entry_type": ref["entry_type"],
                "reference_filename": ref["filename"],
                "reference_file_ext": ref["file_ext"],
            })

    return matches


def build_parent_dir_risk_report(
    check_root: sqlite3.Row,
    check_entries: list[sqlite3.Row],
    matches: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    video_counts_before: dict[str, int] = {}
    matched_video_counts: dict[str, int] = {}

    for row in check_entries:
        if row["entry_type"] != "file":
            continue

        parent_dir = row["parent_dir"]
        file_ext = row["file_ext"]

        if parent_dir is None or file_ext not in VIDEO_EXTS:
            continue

        video_counts_before[parent_dir] = video_counts_before.get(parent_dir, 0) + 1

    for row in matches:
        if row["check_entry_type"] != "file":
            continue

        parent_dir = row["check_parent_dir"]
        file_ext = row["check_file_ext"]

        if parent_dir is None or file_ext not in VIDEO_EXTS:
            continue

        matched_video_counts[parent_dir] = matched_video_counts.get(parent_dir, 0) + 1

    report: list[dict[str, Any]] = []

    for parent_dir, before in sorted(video_counts_before.items()):
        matched = matched_video_counts.get(parent_dir, 0)
        remaining = before - matched

        if before > 0 and matched > 0 and remaining == 0:
            report.append({
                "check_scan_root_id": check_root["id"],
                "check_label": check_root["label"],
                "check_root_path": check_root["root_path"],
                "parent_dir": parent_dir,
                "video_files_before": before,
                "video_files_matched_for_deletion": matched,
                "video_files_remaining_after_deletion": remaining,
            })

    return report


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def read_matches_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def safe_rel_path_to_path(root: Path, rel_path: str) -> Path:
    rel_path = rel_path.replace("\\", "/")

    parts = rel_path.split("/")

    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Unsafe rel_path: {rel_path!r}")

    return root.joinpath(*parts)


def rows_to_delete_from_matches(
    matches: list[dict[str, Any]],
    exclusions: set[str],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    for row in matches:
        if row["check_entry_type"] != "file":
            continue

        rel_path_norm = normalize_rel_path_text(str(row["check_rel_path_norm"]))

        if rel_path_norm in exclusions:
            continue

        rows.append(row)

    return rows


def preview_and_confirm(
    rows_to_delete: list[dict[str, Any]],
    check_root: sqlite3.Row,
) -> bool:
    print()
    print("DELETE CONFIRMATION")
    print("===================")
    print(f"scan_root_id: {check_root['id']}")
    print(f"label:        {check_root['label']}")
    print(f"root_path:    {check_root['root_path']}")
    print(f"volume_serial:{check_root['volume_serial']}")
    print(f"drive_role:   {check_root['drive_role']}")
    print()
    print(f"Files to delete: {len(rows_to_delete)}")
    print()
    print("Preview:")
    for row in rows_to_delete[:5]:
        print(f"  {row['check_rel_path']}")

    if len(rows_to_delete) > 5:
        print(f"  ... and {len(rows_to_delete) - 5} more")

    print()
    answer = input("Type Y to permanently delete these files from the CHECK root: ")
    return answer == "Y"


def delete_files(
    rows_to_delete: list[dict[str, Any]],
    check_root: sqlite3.Row,
) -> None:
    root = Path(str(check_root["root_path"]))
    deleted = 0
    missing = 0
    failed = 0

    for row in rows_to_delete:
        rel_path = str(row["check_rel_path"])
        file_path = safe_rel_path_to_path(root, rel_path)

        try:
            if not file_path.exists():
                print(f"MISSING: {file_path}")
                missing += 1
                continue

            if not file_path.is_file():
                print(f"SKIP non-file: {file_path}")
                continue

            file_path.unlink()
            print(f"DELETED: {file_path}")
            deleted += 1

        except OSError as e:
            print(f"FAILED: {file_path}: {e}")
            failed += 1

    print()
    print("Deletion summary")
    print(f"Deleted: {deleted}")
    print(f"Missing: {missing}")
    print(f"Failed:  {failed}")
    print()
    print("Note: database entries were not removed. Re-run collect_dir_structure.py to refresh state.")

def delete_empty_dirs_for_scan_root(conn: sqlite3.Connection, scan_root_id: int) -> None:
    scan_root = get_scan_root(conn, scan_root_id)
    root = Path(str(scan_root["root_path"]))

    dir_rows = conn.execute(
        """
        SELECT rel_path
        FROM entries
        WHERE scan_root_id = ?
          AND entry_type = 'dir'
        ORDER BY LENGTH(rel_path) DESC
        """,
        (scan_root_id,),
    ).fetchall()

    deleted = 0
    skipped = 0
    failed = 0

    print()
    print("DELETE EMPTY DIRS")
    print("=================")
    print(f"scan_root_id: {scan_root['id']}")
    print(f"label:        {scan_root['label']}")
    print(f"root_path:    {scan_root['root_path']}")
    print(f"volume_serial:{scan_root['volume_serial']}")
    print(f"drive_role:   {scan_root['drive_role']}")
    print(f"Candidate dirs: {len(dir_rows)}")
    print()

    answer = input("Type Y to delete empty directories from this scan root: ")
    if answer != "Y":
        print("Empty directory deletion cancelled.")
        return

    for row in dir_rows:
        rel_path = row["rel_path"]
        dir_path = safe_rel_path_to_path(root, rel_path)

        try:
            if not dir_path.exists():
                skipped += 1
                continue

            if not dir_path.is_dir():
                skipped += 1
                continue

            dir_path.rmdir()  # only deletes if empty
            print(f"DELETED EMPTY DIR: {dir_path}")
            deleted += 1

        except OSError:
            skipped += 1

    print()
    print("Empty directory deletion summary")
    print(f"Deleted: {deleted}")
    print(f"Skipped/not empty: {skipped}")
    print(f"Failed: {failed}")
    print()
    print("Note: database entries were not removed. Re-run collect_dir_structure.py to refresh state.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Dry-run/report and optionally delete duplicate files from one scan root using another as reference."
    )

    parser.add_argument(
        "--db",
        default=str(repo_root.parent / "media_inventory.db"),
        help="Path to SQLite database.",
    )
    parser.add_argument(
        "--check-scan-root-id",
        type=int,
        help="Scan root A: files will be considered for deletion from this root.",
    )
    parser.add_argument(
        "--reference-scan-root-id",
        type=int,
        help="Scan root B: reference root. Required unless --from-csv is used.",
    )
    parser.add_argument(
        "--matches-csv",
        default="delete_matches.csv",
        help="CSV report of matched entries. Default: delete_matches.csv",
    )
    parser.add_argument(
        "--parent-dir-report-csv",
        default="delete_parent_dir_risks.csv",
        help="CSV report of parent dirs that would lose all video files. Default: delete_parent_dir_risks.csv",
    )
    parser.add_argument(
        "--from-csv",
        help="Read deletion candidates from an existing matches CSV instead of rebuilding matches.",
    )
    parser.add_argument(
        "--exclude-file",
        help="Text file of rel_path values to exclude from deletion, one per line.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually delete files. Without this, only reports are written.",
    )
    parser.add_argument(
        "--delete-empty-dirs",
        action="store_true",
        help="Delete empty directories for the given --scan-root-id.",
    )
    parser.add_argument(
        "--scan-root-id",
        type=int,
        help="Scan root to use with --delete-empty-dirs.",
    )

    args = parser.parse_args()

    db_path = Path(args.db)
    exclusions = load_exclusions(args.exclude_file)

    conn = connect_db(db_path)

    try:
        if args.delete_empty_dirs:
            if args.scan_root_id is None:
                raise RuntimeError("--scan-root-id is required with --delete-empty-dirs.")

            delete_empty_dirs_for_scan_root(conn, args.scan_root_id)
            return

        if args.check_scan_root_id is None:
            raise RuntimeError("--check-scan-root-id is required unless --delete-empty-dirs is used.")

        check_root = get_scan_root(conn, args.check_scan_root_id)

        if args.from_csv:
            matches = read_matches_csv(Path(args.from_csv))
            print(f"Loaded matches from CSV: {args.from_csv}")
        else:
            if args.reference_scan_root_id is None:
                raise RuntimeError("--reference-scan-root-id is required unless --from-csv is used.")

            reference_root = get_scan_root(conn, args.reference_scan_root_id)
            check_entries = fetch_entries_for_scan_root(conn, args.check_scan_root_id)
            reference_entries = fetch_entries_for_scan_root(conn, args.reference_scan_root_id)

            matches = build_matches(
                check_root=check_root,
                reference_root=reference_root,
                check_entries=check_entries,
                reference_entries=reference_entries,
                exclusions=exclusions,
            )

            parent_report = build_parent_dir_risk_report(
                check_root=check_root,
                check_entries=check_entries,
                matches=matches,
            )

            write_csv(Path(args.matches_csv), matches, MATCH_COLUMNS)
            write_csv(Path(args.parent_dir_report_csv), parent_report, PARENT_DIR_COLUMNS)

            print(f"Wrote matches report: {args.matches_csv}")
            print(f"Wrote parent-dir risk report: {args.parent_dir_report_csv}")
            print(f"Matched rows: {len(matches)}")
            print(f"Parent-dir risk rows: {len(parent_report)}")

        rows_to_delete = rows_to_delete_from_matches(matches, exclusions)

        print()
        print(f"Candidate files to delete from check root: {len(rows_to_delete)}")

        if not args.execute:
            print("Dry run only. No files deleted. Use --execute to delete.")
            return

        if not preview_and_confirm(rows_to_delete, check_root):
            print("Deletion cancelled.")
            return

        delete_files(rows_to_delete, check_root)

    finally:
        conn.close()


if __name__ == "__main__":
    main()