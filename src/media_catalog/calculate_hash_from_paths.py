from __future__ import annotations

import argparse
import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from media_catalog.collect_dir_structure import get_volume_serial, repo_root


CHUNK_SIZE = 8 * 1024 * 1024


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_file(path: Path, algo: str = "blake2b") -> str:
    if algo == "blake2b":
        h = hashlib.blake2b()
    elif algo == "sha256":
        h = hashlib.sha256()
    else:
        raise ValueError(f"Unsupported hash algorithm: {algo}")

    with path.open("rb") as f:
        while chunk := f.read(CHUNK_SIZE):
            h.update(chunk)

    return h.hexdigest()


def find_scan_root_id(conn: sqlite3.Connection, root_path: str, volume_serial: str) -> int:
    row = conn.execute(
        """
        SELECT id
        FROM scan_roots
        WHERE root_path = ?
          AND volume_serial = ?
          AND status = 'complete'
        """,
        (root_path, volume_serial),
    ).fetchone()

    if row is None:
        raise RuntimeError(
            f"No completed scan root found for root_path={root_path!r}, "
            f"volume_serial={volume_serial!r}"
        )

    return int(row[0])


def get_files_to_hash(
    conn: sqlite3.Connection,
    scan_root_id: int,
    mode: str,
    algo: str,
) -> list[tuple[int, str, int | None, str | None, str | None, int | None]]:
    if mode == "missing-only":
        where_clause = """
          AND (
              hash_value IS NULL
              OR hash_algo IS NULL
              OR hash_algo != ?
          )
        """
        params = (scan_root_id, algo)

    elif mode == "all":
        where_clause = ""
        params = (scan_root_id,)

    elif mode == "stale":
        where_clause = """
          AND (
              hash_value IS NULL
              OR hash_algo IS NULL
              OR hash_algo != ?
              OR hash_mtime_ns IS NULL
              OR hash_mtime_ns != mtime_ns
          )
        """
        params = (scan_root_id, algo)

    else:
        raise ValueError(f"Unknown mode: {mode}")

    return conn.execute(
        f"""
        SELECT
            id,
            rel_path,
            mtime_ns,
            hash_value,
            hash_algo,
            hash_mtime_ns
        FROM entries
        WHERE scan_root_id = ?
          AND entry_type = 'file'
          {where_clause}
        ORDER BY rel_path
        """,
        params,
    ).fetchall()


def archive_entry_for_hash_change(conn: sqlite3.Connection, entry_id: int) -> None:
    deleted_at = now_utc()
    reason = "hash_change"

    conn.execute(
        """
        INSERT INTO deleted_entries (
            scan_root_id,
            rel_path,
            rel_path_norm,
            top_level_dir,
            parent_dir,
            entry_type,
            filename,
            file_ext,
            size,
            mtime_ns,
            mtime_date,
            first_seen,
            last_seen,
            deleted_at,
            reason,
            hash_value,
            hash_algo,
            hash_updated_at,
            hash_mtime_ns
        )
        SELECT
            scan_root_id,
            rel_path,
            rel_path_norm,
            top_level_dir,
            parent_dir,
            entry_type,
            filename,
            file_ext,
            size,
            mtime_ns,
            mtime_date,
            first_seen,
            last_seen,
            ?,
            ?,
            hash_value,
            hash_algo,
            hash_updated_at,
            hash_mtime_ns
        FROM entries
        WHERE id = ?
        """,
        (deleted_at, reason, entry_id),
    )


def update_hash(
    conn: sqlite3.Connection,
    entry_id: int,
    hash_value: str,
    hash_algo: str,
    hash_mtime_ns: int | None,
) -> None:
    conn.execute(
        """
        UPDATE entries
        SET hash_value = ?,
            hash_algo = ?,
            hash_updated_at = ?,
            hash_mtime_ns = ?
        WHERE id = ?
        """,
        (hash_value, hash_algo, now_utc(), hash_mtime_ns, entry_id),
    )


def run_hashing(
    db_path: Path,
    root_path: str,
    mode: str,
    algo: str,
    commit_every: int,
    progress_every: int,
) -> None:
    root = Path(root_path).resolve()
    volume_serial = get_volume_serial(root_path)

    print(f"Hashing root: {root_path}")
    print(f"Volume serial: {volume_serial}")
    print(f"Mode: {mode}")
    print(f"Algorithm: {algo}")

    conn = sqlite3.connect(str(db_path))

    try:
        scan_root_id = find_scan_root_id(conn, root_path, volume_serial)
        files = get_files_to_hash(conn, scan_root_id, mode, algo)

        total = len(files)
        print(f"Files to hash: {total}")

        mismatches: list[tuple[str, str, str]] = []
        processed_since_commit = 0

        for i, (
            entry_id,
            rel_path,
            mtime_ns,
            old_hash,
            old_algo,
            old_hash_mtime_ns,
        ) in enumerate(files, start=1):
            file_path = root / Path(rel_path)

            if i == 1 or i % progress_every == 0 or i == total:
                print(f"Processing {i} of {total}: {rel_path}")

            try:
                new_hash = hash_file(file_path, algo=algo)
            except OSError as e:
                print(f"Could not hash {rel_path}: {e}")
                continue

            comparable_old_hash = (
                old_hash is not None
                and old_algo == algo
            )

            if comparable_old_hash and old_hash != new_hash:
                archive_entry_for_hash_change(conn, entry_id)
                mismatches.append((rel_path, old_hash, new_hash))

            update_hash(
                conn=conn,
                entry_id=entry_id,
                hash_value=new_hash,
                hash_algo=algo,
                hash_mtime_ns=mtime_ns,
            )

            processed_since_commit += 1

            if processed_since_commit >= commit_every:
                conn.commit()
                processed_since_commit = 0

        conn.commit()

    except BaseException:
        conn.commit()
        raise

    finally:
        conn.close()

    print("Hashing complete.")

    if mismatches:
        print()
        print("HASH MISMATCHES DETECTED:")
        for rel_path, old_hash, new_hash in mismatches:
            print(f"- {rel_path}")
            print(f"  old: {old_hash}")
            print(f"  new: {new_hash}")
    else:
        print("No hash mismatches detected.")


def main() -> None:
    # Example usage: python -m media_catalog.calculate_hash_from_paths --root D:\Movies --mode all
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, help=r"Root path, e.g. D:\Movies")
    parser.add_argument(
        "--mode",
        choices=["missing-only", "stale", "all"],
        default="missing-only",
    )
    parser.add_argument(
        "--algo",
        choices=["blake2b", "sha256"],
        default="sha256",
    )
    parser.add_argument("--commit-every", type=int, default=50)
    parser.add_argument("--progress-every", type=int, default=25)

    args = parser.parse_args()

    db_path = repo_root.parent / "media_inventory.db"

    run_hashing(
        db_path=db_path,
        root_path=args.root,
        mode=args.mode,
        algo=args.algo,
        commit_every=args.commit_every,
        progress_every=args.progress_every,
    )


if __name__ == "__main__":
    main()