""" Analyse database

Run:
    python -m media_catalog.analyze_db <command> [options]

Commands:
    duplicates  Find duplicate files within one role.
    compare     Compare roles for singletons, renames, corruptions.

Args:
    --db PATH  SQLite database path. Default: repo_root.parent / "media_inventory.db"

duplicates args:
    --role {master,backup}   Required.
    --by {name,hash}         Required. name=(parent_dir+filename), hash=(hash_algo+hash_value)
    --exclude NAMES...       Ignore filenames (case-insensitive). Example: folder.jpg poster.jpg
    --output PATH            Optional report file (.csv => CSV, otherwise text)

compare args:
    --left-role {master,backup}   Default: master
    --right-role {master,backup}  Default: backup
    --exclude NAMES...            Ignore filenames
    --output PATH                 Optional report file

Example usage:
python -m media_catalog.analyze_db duplicates --role backup --by name
python -m media_catalog.analyze_db duplicates --role backup --by hash --output backup_duplicate_hashes.csv
python -m media_catalog.analyze_db compare --left-role master --right-role backup --exclude folder.jpg poster.jpg
python -m media_catalog.analyze_db compare --output comparison_report.csv
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
from pathlib import Path
from typing import Any

from media_catalog.collect_dir_structure import repo_root


DEFAULT_COLUMNS = [
    "issue_type",
    "match_key",
    "drive_role",
    "drive_label",
    "scan_root",
    "volume_serial",
    "scan_root_id",
    "id",
    "rel_path",
    "top_level_dir",
    "parent_dir",
    "filename",
    "file_ext",
    "size",
    "mtime_date",
    "hash_algo",
    "hash_value",
    "hash_updated_at",
    "hash_mtime_ns",
]


def connect_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def normalize_excluded(values: list[str] | None) -> set[str]:
    if not values:
        return set()
    return {v.lower() for v in values}


def is_excluded(row: sqlite3.Row, excluded: set[str]) -> bool:
    filename = row["filename"]
    return filename is not None and filename.lower() in excluded


def make_name_key(row: sqlite3.Row) -> str:
    return f"{row['parent_dir'] or ''}/{row['filename'] or ''}"


def make_hash_key(row: sqlite3.Row) -> str | None:
    if row["hash_value"] is None or row["hash_algo"] is None:
        return None
    return f"{row['hash_algo']}:{row['hash_value']}"


def row_to_dict(row: sqlite3.Row, issue_type: str, match_key: str) -> dict[str, Any]:
    return {
        "issue_type": issue_type,
        "match_key": match_key,
        "drive_role": row["drive_role"],
        "drive_label": row["drive_label"],
        "scan_root": row["scan_root"],
        "volume_serial": row["volume_serial"],
        "scan_root_id": row["scan_root_id"],
        "id": row["id"],
        "rel_path": row["rel_path"],
        "top_level_dir": row["top_level_dir"],
        "parent_dir": row["parent_dir"],
        "filename": row["filename"],
        "file_ext": row["file_ext"],
        "size": row["size"],
        "mtime_date": row["mtime_date"],
        "hash_algo": row["hash_algo"],
        "hash_value": row["hash_value"],
        "hash_updated_at": row["hash_updated_at"],
        "hash_mtime_ns": row["hash_mtime_ns"],
    }


def fetch_files_for_role(
    conn: sqlite3.Connection,
    role: str,
    excluded: set[str],
) -> list[sqlite3.Row]:
    rows = conn.execute(
        """
        SELECT
            e.*,
            sr.label AS drive_label,
            sr.root_path AS scan_root,
            sr.volume_serial,
            sr.drive_role
        FROM entries e
        JOIN scan_roots sr ON sr.id = e.scan_root_id
        WHERE e.entry_type = 'file'
          AND sr.drive_role = ?
          AND sr.status = 'complete'
        ORDER BY e.parent_dir, e.filename, e.rel_path
        """,
        (role,),
    ).fetchall()

    return [r for r in rows if not is_excluded(r, excluded)]


def find_duplicates_by_name(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    grouped: dict[str, list[sqlite3.Row]] = {}

    for row in rows:
        key = make_name_key(row)
        grouped.setdefault(key, []).append(row)

    output: list[dict[str, Any]] = []

    for key, group in grouped.items():
        if len(group) <= 1:
            continue

        for row in group:
            output.append(row_to_dict(row, "duplicate_name", key))

    return output


def find_duplicates_by_hash(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    grouped: dict[str, list[sqlite3.Row]] = {}

    for row in rows:
        key = make_hash_key(row)
        if key is None:
            continue
        grouped.setdefault(key, []).append(row)

    output: list[dict[str, Any]] = []

    for key, group in grouped.items():
        if len(group) <= 1:
            continue

        for row in group:
            output.append(row_to_dict(row, "duplicate_hash", key))

    return output


def report_duplicates(
    conn: sqlite3.Connection,
    role: str,
    by: str,
    excluded: set[str],
) -> list[dict[str, Any]]:
    rows = fetch_files_for_role(conn, role, excluded)

    if by == "name":
        results = find_duplicates_by_name(rows)
    elif by == "hash":
        results = find_duplicates_by_hash(rows)
    else:
        raise ValueError(f"Unknown duplicate mode: {by}")

    print()
    print(f"Duplicate report")
    print(f"Role: {role}")
    print(f"By: {by}")
    print(f"Files considered: {len(rows)}")
    print(f"Duplicate rows found: {len(results)}")
    print()

    print_grouped_results(results)

    return results


def index_by_name(rows: list[sqlite3.Row]) -> dict[str, list[sqlite3.Row]]:
    out: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        out.setdefault(make_name_key(row), []).append(row)
    return out


def index_by_hash(rows: list[sqlite3.Row]) -> dict[str, list[sqlite3.Row]]:
    out: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        key = make_hash_key(row)
        if key is not None:
            out.setdefault(key, []).append(row)
    return out


def find_corruptions(
    left_rows: list[sqlite3.Row],
    right_rows: list[sqlite3.Row],
) -> list[dict[str, Any]]:
    right_by_name = index_by_name(right_rows)
    output: list[dict[str, Any]] = []

    for left in left_rows:
        name_key = make_name_key(left)
        left_hash_key = make_hash_key(left)

        if left_hash_key is None:
            continue

        for right in right_by_name.get(name_key, []):
            right_hash_key = make_hash_key(right)

            if right_hash_key is None:
                continue

            same_algo = left["hash_algo"] == right["hash_algo"]
            different_hash = left["hash_value"] != right["hash_value"]

            if same_algo and different_hash:
                match_key = name_key
                output.append(row_to_dict(left, "corruption", match_key))
                output.append(row_to_dict(right, "corruption", match_key))

    return output


def find_renames(
    left_rows: list[sqlite3.Row],
    right_rows: list[sqlite3.Row],
) -> list[dict[str, Any]]:
    right_by_hash = index_by_hash(right_rows)
    output: list[dict[str, Any]] = []

    seen_pairs: set[tuple[int, int]] = set()

    for left in left_rows:
        left_hash_key = make_hash_key(left)

        if left_hash_key is None:
            continue

        left_name_key = make_name_key(left)

        for right in right_by_hash.get(left_hash_key, []):
            pair_key = (left["id"], right["id"])
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)

            right_name_key = make_name_key(right)

            if left_name_key != right_name_key:
                match_key = left_hash_key
                output.append(row_to_dict(left, "rename", match_key))
                output.append(row_to_dict(right, "rename", match_key))

    return output


def find_singletons(
    left_rows: list[sqlite3.Row],
    right_rows: list[sqlite3.Row],
    left_role: str,
    right_role: str,
) -> list[dict[str, Any]]:
    right_names = set(index_by_name(right_rows))
    right_hashes = set(index_by_hash(right_rows))

    output: list[dict[str, Any]] = []

    for row in left_rows:
        name_key = make_name_key(row)
        hash_key = make_hash_key(row)

        name_matches = name_key in right_names
        hash_matches = hash_key is not None and hash_key in right_hashes

        if not name_matches and not hash_matches:
            issue_type = f"singleton_{left_role}_not_in_{right_role}"
            output.append(row_to_dict(row, issue_type, name_key))

    return output


def compare_roles(
    conn: sqlite3.Connection,
    left_role: str,
    right_role: str,
    excluded: set[str],
) -> list[dict[str, Any]]:
    left_rows = fetch_files_for_role(conn, left_role, excluded)
    right_rows = fetch_files_for_role(conn, right_role, excluded)

    corruptions = find_corruptions(left_rows, right_rows)
    renames = find_renames(left_rows, right_rows)

    left_singletons = find_singletons(
        left_rows=left_rows,
        right_rows=right_rows,
        left_role=left_role,
        right_role=right_role,
    )

    right_singletons = find_singletons(
        left_rows=right_rows,
        right_rows=left_rows,
        left_role=right_role,
        right_role=left_role,
    )

    results = corruptions + renames + left_singletons + right_singletons

    print()
    print("Role comparison report")
    print(f"Left role: {left_role}")
    print(f"Right role: {right_role}")
    print(f"Left files considered: {len(left_rows)}")
    print(f"Right files considered: {len(right_rows)}")
    print(f"Corruption rows: {len(corruptions)}")
    print(f"Rename rows: {len(renames)}")
    print(f"{left_role} singleton rows: {len(left_singletons)}")
    print(f"{right_role} singleton rows: {len(right_singletons)}")
    print(f"Total issue rows: {len(results)}")
    print()

    print_grouped_results(results)

    return results


def print_grouped_results(rows: list[dict[str, Any]], max_rows: int = 200) -> None:
    if not rows:
        print("No issues found.")
        return

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for row in rows:
        key = (str(row["issue_type"]), str(row["match_key"]))
        grouped.setdefault(key, []).append(row)

    printed = 0

    for (issue_type, match_key), group in grouped.items():
        if printed >= max_rows:
            print(f"... output truncated after {max_rows} rows")
            return

        print(f"[{issue_type}] {match_key}")

        for row in group:
            print(
                f"  {row['drive_role']} | "
                f"{row['drive_label']} | "
                f"{row['scan_root']} | "
                f"{row['rel_path']}"
            )
            printed += 1

            if printed >= max_rows:
                print(f"... output truncated after {max_rows} rows")
                return

        print()


def write_csv(rows: list[dict[str, Any]], output_path: Path) -> None:
    if not rows:
        output_path.write_text("", encoding="utf-8")
        return

    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=DEFAULT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_text(rows: list[dict[str, Any]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for row in rows:
        key = (str(row["issue_type"]), str(row["match_key"]))
        grouped.setdefault(key, []).append(row)

    with output_path.open("w", encoding="utf-8") as f:
        if not rows:
            f.write("No issues found.\n")
            return

        for (issue_type, match_key), group in grouped.items():
            f.write(f"[{issue_type}] {match_key}\n")

            for row in group:
                f.write(
                    f"  {row['drive_role']} | "
                    f"{row['drive_label']} | "
                    f"{row['scan_root']} | "
                    f"{row['rel_path']}\n"
                )

            f.write("\n")


def write_output(rows: list[dict[str, Any]], output: str | None) -> None:
    if not output:
        return

    output_path = Path(output)

    if output_path.suffix.lower() == ".csv":
        write_csv(rows, output_path)
    else:
        write_text(rows, output_path)

    print(f"Wrote report: {output_path}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Analyze media inventory database."
    )

    parser.add_argument(
        "--db",
        default=str(repo_root.parent / "media_inventory.db"),
        help="Path to SQLite database.",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    dup = subparsers.add_parser("duplicates", help="Find duplicates within one role.")
    dup.add_argument("--role", required=True, choices=["master", "backup"])
    dup.add_argument("--by", required=True, choices=["name", "hash"])
    dup.add_argument(
        "--exclude",
        nargs="*",
        default=[],
        help="Filenames to ignore, e.g. folder.jpg poster.jpg",
    )
    dup.add_argument(
        "--output",
        help="Optional output path. Use .csv for CSV; anything else for text.",
    )

    comp = subparsers.add_parser("compare", help="Compare files between two roles.")
    comp.add_argument("--left-role", default="master", choices=["master", "backup"])
    comp.add_argument("--right-role", default="backup", choices=["master", "backup"])
    comp.add_argument(
        "--exclude",
        nargs="*",
        default=[],
        help="Filenames to ignore, e.g. folder.jpg poster.jpg",
    )
    comp.add_argument(
        "--output",
        help="Optional output path. Use .csv for CSV; anything else for text.",
    )

    args = parser.parse_args()

    db_path = Path(args.db)
    excluded = normalize_excluded(args.exclude)

    conn = connect_db(db_path)

    try:
        if args.command == "duplicates":
            rows = report_duplicates(
                conn=conn,
                role=args.role,
                by=args.by,
                excluded=excluded,
            )
            write_output(rows, args.output)

        elif args.command == "compare":
            rows = compare_roles(
                conn=conn,
                left_role=args.left_role,
                right_role=args.right_role,
                excluded=excluded,
            )
            write_output(rows, args.output)

        else:
            raise ValueError(f"Unknown command: {args.command}")

    finally:
        conn.close()


if __name__ == "__main__":
    main()