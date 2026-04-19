import sqlite3

import ctypes
from datetime import datetime, timezone
import os
from pathlib import Path


def get_volume_serial(root: str) -> str:
    """
    Return the Windows volume serial number for a drive root like 'E:\\'.
    This is the filesystem volume serial, not the manufacturer hardware serial.
    """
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


def create_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS scan_roots (
            id INTEGER PRIMARY KEY,
            label TEXT NOT NULL,
            root_path TEXT NOT NULL,
            volume_serial TEXT NOT NULL,
            drive_role TEXT NOT NULL CHECK (drive_role IN ('master', 'backup')), 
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
            entry_type TEXT NOT NULL,
            size INTEGER,
            mtime_ns INTEGER,
            first_seen TEXT NOT NULL, 
            last_seen TEXT NOT NULL, 
            seen_in_scan INTEGER NOT NULL DEFAULT 0, 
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
        CREATE TABLE IF NOT EXISTS deleted_entries (
            id INTEGER PRIMARY KEY,
            scan_root_id INTEGER NOT NULL,
            rel_path TEXT NOT NULL,
            rel_path_norm TEXT NOT NULL,
            entry_type TEXT NOT NULL,
            size INTEGER,
            mtime_ns INTEGER,
            first_seen TEXT NOT NULL, 
            last_seen TEXT NOT NULL,
            deleted_at TEXT NOT NULL,
            FOREIGN KEY (scan_root_id) REFERENCES scan_roots(id)
        )
    """)

    conn.commit()


def normalize_rel_path(path: Path) -> str:
    return path.as_posix().lower()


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

    conn.execute(
        """
        INSERT INTO deleted_entries (
            scan_root_id,
            rel_path,
            rel_path_norm,
            entry_type,
            size,
            mtime_ns,
            first_seen,
            last_seen,
            deleted_at
        )
        SELECT
            scan_root_id,
            rel_path,
            rel_path_norm,
            entry_type,
            size,
            mtime_ns,
            first_seen,
            last_seen,
            ?
        FROM entries
        WHERE scan_root_id = ?
          AND seen_in_scan = 0
        """,
        (deleted_at, scan_root_id),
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

            try:
                st = full_path.stat()
                size = None
                mtime_ns = st.st_mtime_ns
            except OSError:
                size = None
                mtime_ns = None

            batch.append((
                scan_root_id,
                rel_path,
                rel_path_norm,
                "dir",
                size,
                mtime_ns,
                now,   # first_seen for new rows
                now,   # last_seen
                1,     # seen_in_scan
            ))

        # store files
        for fname in filenames:
            full_path = dirpath_p / fname
            rel_obj = full_path.relative_to(root)
            rel_path = rel_obj.as_posix()
            rel_path_norm = normalize_rel_path(rel_obj)

            try:
                st = full_path.stat()
                size = st.st_size
                mtime_ns = st.st_mtime_ns
            except OSError:
                size = None
                mtime_ns = None

            batch.append((
                scan_root_id,
                rel_path,
                rel_path_norm,
                "file",
                size,
                mtime_ns,
                now,   # first_seen for new rows
                now,   # last_seen
                1,     # seen_in_scan
            ))

        if len(batch) >= 1000:
            conn.executemany(
                """
                INSERT INTO entries
                (
                    scan_root_id,
                    rel_path,
                    rel_path_norm,
                    entry_type,
                    size,
                    mtime_ns,
                    first_seen,
                    last_seen,
                    seen_in_scan
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(scan_root_id, rel_path_norm)
                DO UPDATE SET
                    rel_path = excluded.rel_path,
                    entry_type = excluded.entry_type,
                    size = excluded.size,
                    mtime_ns = excluded.mtime_ns,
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
                entry_type,
                size,
                mtime_ns,
                first_seen,
                last_seen,
                seen_in_scan
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scan_root_id, rel_path_norm)
            DO UPDATE SET
                rel_path = excluded.rel_path,
                entry_type = excluded.entry_type,
                size = excluded.size,
                mtime_ns = excluded.mtime_ns,
                last_seen = excluded.last_seen,
                seen_in_scan = 1
            """,
            batch,
        )
        conn.commit()


def main() -> None:
    db_path = "media_inventory.db"

    # Change these for the drive/root you want to scan
    label = "BACKUP_01_2TB"
    root_path = r"D:\Movies"
    drive_role = "backup"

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