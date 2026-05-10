import ctypes
from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import subprocess

import sqlite3

repo_root = Path(__file__).resolve().parents[2]


def get_volume_serial(root: str) -> str:
    """Return a stable-ish filesystem identifier for the mounted root. Windows volume serial number 
    for a drive root like 'E:\\'. This is the filesystem volume serial, not the manufacturer 
    hardware serial. Should be Windows and Linux compatible

    Windows:
        Uses GetVolumeInformationW volume serial number.

    Linux/WSL:
        Falls back to filesystem UUID via findmnt.

    Returns:
        String identifier suitable for matching the same mounted volume later.
    """
    try:
        return get_windows_volume_serial(root)
    except (AttributeError, ValueError, OSError):
        return get_linux_volume_uuid(root)


def get_windows_volume_serial(root: str) -> str:
    root_path = Path(root).resolve()
    drive = root_path.drive

    if not drive:
        raise ValueError(f"Path does not include a drive letter: {root}")

    volume_path = f"{drive}\\"

    volume_name_buf = ctypes.create_unicode_buffer(261)
    fs_name_buf = ctypes.create_unicode_buffer(261)
    serial_number = ctypes.c_uint32()
    max_component_len = ctypes.c_uint32()
    fs_flags = ctypes.c_uint32()

    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(volume_path),
        volume_name_buf,
        len(volume_name_buf),
        ctypes.byref(serial_number),
        ctypes.byref(max_component_len),
        ctypes.byref(fs_flags),
        fs_name_buf,
        len(fs_name_buf),
    )

    if not ok:
        raise ctypes.WinError()

    return f"{serial_number.value:08X}"


def get_linux_volume_uuid(root: str) -> str:
    result = subprocess.run(
        ["findmnt", "-no", "UUID", "--target", str(Path(root).resolve())],
        capture_output=True,
        text=True,
        check=False,
    )

    uuid = result.stdout.strip()

    if not uuid:
        raise RuntimeError(f"Could not determine filesystem UUID for {root!r}")

    return uuid


def create_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS scan_roots (
            id INTEGER PRIMARY KEY,
            label TEXT NOT NULL,
            root_path TEXT NOT NULL,
            volume_serial TEXT NOT NULL,
            drive_role TEXT NOT NULL CHECK (drive_role IN ('master', 'backup', 'retired', 'renamed', 'reformatted')), 
            status TEXT NOT NULL CHECK (status IN ('running', 'complete', 'failed')), 
            scanned_at TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_scan_roots_root_serial
        ON scan_roots(root_path, volume_serial)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS entries (
            id INTEGER PRIMARY KEY,
            scan_root_id INTEGER NOT NULL,
            rel_path TEXT NOT NULL,
            rel_path_norm TEXT NOT NULL,
            top_level_dir TEXT,
            parent_dir TEXT,
            entry_type TEXT NOT NULL,
            filename TEXT,
            file_ext TEXT,
            size INTEGER,
            mtime_ns INTEGER,
            mtime_date TEXT,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            seen_in_scan INTEGER NOT NULL DEFAULT 0,
            hash_value TEXT,
            hash_algo TEXT,
            hash_updated_at TEXT,
            hash_mtime_ns INTEGER, 
            FOREIGN KEY (scan_root_id) REFERENCES scan_roots(id)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS deleted_entries (
            id INTEGER PRIMARY KEY,
            scan_root_id INTEGER NOT NULL,
            rel_path TEXT NOT NULL,
            rel_path_norm TEXT NOT NULL,
            top_level_dir TEXT,
            parent_dir TEXT,
            entry_type TEXT NOT NULL,
            filename TEXT,
            file_ext TEXT,
            size INTEGER,
            mtime_ns INTEGER,
            mtime_date TEXT,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            deleted_at TEXT NOT NULL,
            reason TEXT NOT NULL CHECK (reason IN ('not_found', 'hash_change')),
            hash_value TEXT,
            hash_algo TEXT,
            hash_updated_at TEXT,
            hash_mtime_ns INTEGER,
            FOREIGN KEY (scan_root_id) REFERENCES scan_roots(id)
        )
    """)

    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_entries_root_relpath
        ON entries(scan_root_id, rel_path_norm)
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_entries_root_type
        ON entries(scan_root_id, entry_type)
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_entries_file_ext
        ON entries(file_ext)
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_deleted_reason
        ON deleted_entries(reason)
    """)

    conn.execute("""
    CREATE INDEX IF NOT EXISTS idx_entries_top_level_dir
    ON entries(top_level_dir)
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_entries_parent_dir
        ON entries(parent_dir)
    """)

    conn.commit()


def normalize_rel_path(path: Path) -> str:
    return path.as_posix().lower()

def derive_path_fields(rel_obj: Path) -> tuple[str | None, str | None]:
    parts = rel_obj.parts
    top_level_dir = parts[0] if len(parts) >= 1 else None
    parent_dir = parts[-2] if len(parts) >= 2 else None
    return top_level_dir, parent_dir


def mtime_ns_to_iso(mtime_ns: int | None) -> str | None:
    if mtime_ns is None:
        return None
    return datetime.fromtimestamp(mtime_ns / 1e9, tz=timezone.utc).isoformat()


def get_or_create_scan_root(
    conn: sqlite3.Connection,
    label: str,
    root_path: str,
    volume_serial: str,
    drive_role: str,
    status: str = "running",
) -> int:
    scanned_at = datetime.now(timezone.utc).isoformat()

    cur = conn.execute(
        """
        SELECT id
        FROM scan_roots
        WHERE root_path = ? AND volume_serial = ?
        """,
        (root_path, volume_serial),
    )
    row = cur.fetchone()

    if row is not None:
        scan_root_id = int(row[0])
        conn.execute(
            """
            UPDATE scan_roots
            SET label = ?, drive_role = ?, status = ?, scanned_at = ?
            WHERE id = ?
            """,
            (label, drive_role, status, scanned_at, scan_root_id),
        )
        conn.commit()
        return scan_root_id

    cur = conn.execute(
        """
        INSERT INTO scan_roots
        (label, root_path, volume_serial, drive_role, status, scanned_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (label, root_path, volume_serial, drive_role, status, scanned_at),
    )
    conn.commit()
    return int(cur.lastrowid)


def mark_existing_entries_unseen(conn: sqlite3.Connection, scan_root_id: int) -> None:
    conn.execute(
        """
        UPDATE entries
        SET seen_in_scan = 0
        WHERE scan_root_id = ?
        """,
        (scan_root_id,),
    )
    conn.commit()


def archive_deleted_entries(conn: sqlite3.Connection, scan_root_id: int) -> None:
    deleted_at = datetime.now(timezone.utc).isoformat()
    reason = "not_found"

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
        WHERE scan_root_id = ?
          AND seen_in_scan = 0
        """,
        (deleted_at, reason, scan_root_id),
    )

    conn.execute(
        """
        DELETE FROM entries
        WHERE scan_root_id = ?
          AND seen_in_scan = 0
        """,
        (scan_root_id,),
    )

    conn.commit()


def scan_into_db(conn: sqlite3.Connection, scan_root_id: int, root_path: str) -> None:
    root = Path(root_path).resolve()
    batch: list[tuple] = []
    now = datetime.now(timezone.utc).isoformat()

    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirpath_p = Path(dirpath)

        # store subdirectories
        for dname in dirnames:
            full_path = dirpath_p / dname
            rel_obj = full_path.relative_to(root)
            rel_path = rel_obj.as_posix()
            rel_path_norm = normalize_rel_path(rel_obj)
            top_level_dir, parent_dir = derive_path_fields(rel_obj)

            filename = None
            file_ext = None

            try:
                st = full_path.stat()
                size = None
                mtime_ns = st.st_mtime_ns
            except OSError:
                size = None
                mtime_ns = None

            mtime_date = mtime_ns_to_iso(mtime_ns)
            hash_value = None
            hash_algo = None
            hash_updated_at = None
            hash_mtime_ns = None

            batch.append((
                scan_root_id,
                rel_path,
                rel_path_norm,
                top_level_dir,
                parent_dir,
                "dir",
                filename,
                file_ext,
                size,
                mtime_ns,
                mtime_date,
                now,
                now,
                1,
                hash_value,
                hash_algo,
                hash_updated_at,
                hash_mtime_ns, 
            ))

        # store files
        for fname in filenames:
            full_path = dirpath_p / fname
            rel_obj = full_path.relative_to(root)
            rel_path = rel_obj.as_posix()
            rel_path_norm = normalize_rel_path(rel_obj)
            top_level_dir, parent_dir = derive_path_fields(rel_obj)

            filename = full_path.name
            file_ext = full_path.suffix.lower() or None

            try:
                st = full_path.stat()
                size = st.st_size
                mtime_ns = st.st_mtime_ns
            except OSError:
                size = None
                mtime_ns = None

            mtime_date = mtime_ns_to_iso(mtime_ns)
            hash_value = None
            hash_algo = None
            hash_updated_at = None
            hash_mtime_ns = None

            batch.append((
                scan_root_id,
                rel_path,
                rel_path_norm,
                top_level_dir,
                parent_dir,
                "file",
                filename,
                file_ext,
                size,
                mtime_ns,
                mtime_date,
                now,
                now,
                1,
                hash_value,
                hash_algo,
                hash_updated_at, 
                hash_mtime_ns, 
            ))

        if len(batch) >= 1000:
            conn.executemany(
                """
                INSERT INTO entries
                (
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
                    seen_in_scan,
                    hash_value,
                    hash_algo,
                    hash_updated_at, 
                    hash_mtime_ns
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(scan_root_id, rel_path_norm)
                DO UPDATE SET
                    rel_path = excluded.rel_path,
                    top_level_dir = excluded.top_level_dir,
                    parent_dir = excluded.parent_dir,
                    entry_type = excluded.entry_type,
                    filename = excluded.filename,
                    file_ext = excluded.file_ext,
                    size = excluded.size,
                    mtime_ns = excluded.mtime_ns,
                    mtime_date = excluded.mtime_date,
                    last_seen = excluded.last_seen,
                    seen_in_scan = 1
                """,
                batch,
            )
            conn.commit()
            batch.clear()

    if batch:
        conn.executemany(
            """
            INSERT INTO entries
            (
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
                seen_in_scan,
                hash_value,
                hash_algo,
                hash_updated_at, 
                hash_mtime_ns
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scan_root_id, rel_path_norm)
            DO UPDATE SET
                rel_path = excluded.rel_path, 
                top_level_dir = excluded.top_level_dir,
                parent_dir = excluded.parent_dir,
                entry_type = excluded.entry_type,
                filename = excluded.filename,
                file_ext = excluded.file_ext,
                size = excluded.size,
                mtime_ns = excluded.mtime_ns,
                mtime_date = excluded.mtime_date,
                last_seen = excluded.last_seen,
                seen_in_scan = 1
            """,
            batch,
        )
        conn.commit()


def main() -> None:
    # Example usage: python -m media_catalog.collect_dir_structure
    db_path = repo_root.parent / "media_inventory.db"

    # Change these for the drive/root you want to scan
    label = "MASTER_03_20TB_WDELEMENTS"
    root_path = r"D:\!TV Shows"
    drive_role = "master"

    conn = sqlite3.connect(db_path)
    create_schema(conn)

    volume_serial = get_volume_serial(root_path)
    print(f"Scanning {root_path}")
    print(f"Volume serial: {volume_serial}")

    scan_root_id = get_or_create_scan_root(
        conn,
        label,
        root_path,
        volume_serial,
        drive_role,
        status="running",
    )

    mark_existing_entries_unseen(conn, scan_root_id)

    try:
        scan_into_db(conn, scan_root_id, root_path)
    except BaseException:   # KeyboardInterrupt inherits from BaseException not Exception
        conn.execute(
            "UPDATE scan_roots SET status = 'failed' WHERE id = ?",
            (scan_root_id,)
        )
        conn.commit()
        raise
    else:
        archive_deleted_entries(conn, scan_root_id)
        conn.execute(
            "UPDATE scan_roots SET status = 'complete' WHERE id = ?",
            (scan_root_id,)
        )
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    main()