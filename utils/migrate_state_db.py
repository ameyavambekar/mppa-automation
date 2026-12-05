# utils/migrate_state_db.py
"""
Copies the old SQLite state store (``state/test_state.db``) into the Turso state
store (``state/mppa_state.db``) — users, Form-I steps and renewal applications,
with their ids and the users' AUTOINCREMENT counter, so nothing is renumbered.

    python -m utils.migrate_state_db              # refuses if the Turso DB already has users
    python -m utils.migrate_state_db --replace    # empties the Turso DB first

The old file is only read, never changed. Every row is compared after the copy.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from utils.state_store import DEFAULT_DB_PATH, LEGACY_DB_PATH, TestStateStore

# Parents before children, so the foreign keys hold while copying.
TABLES = ("users", "form_applications", "renewal_applications")


def _columns(conn, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _rows(conn, table: str, cols: list[str]) -> list[tuple]:
    return [tuple(r) for r in conn.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY rowid").fetchall()]


def migrate(source: Path = LEGACY_DB_PATH, target: Path = DEFAULT_DB_PATH, replace: bool = False) -> dict[str, int]:
    if not source.exists():
        raise SystemExit(f"No old state store at {source}")

    # Opening the store creates the current schema; the old file may predate a column or two.
    store = TestStateStore(target)
    old = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    old_tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    copied: dict[str, int] = {}
    with store._connect() as new:
        if new.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            if not replace:
                raise SystemExit(f"{target} already has users; pass --replace to overwrite them")
            for table in reversed(TABLES):
                new.execute(f"DELETE FROM {table}")

        for table in TABLES:
            if table not in old_tables:
                copied[table] = 0
                continue
            cols = [c for c in _columns(old, table) if c in set(_columns(new, table))]
            rows = _rows(old, table, cols)
            sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})"
            for row in rows:
                new.execute(sql, row)
            copied[table] = len(rows)

        # Keep the old id counter (it runs past deleted users), so new users never reuse an old id.
        seq = old.execute("SELECT seq FROM sqlite_sequence WHERE name = 'users'").fetchone()
        if seq:
            new.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'users'", (seq[0],))

    # Verify: every copied column of every row matches.
    with store._connect() as new:
        for table in TABLES:
            if table not in old_tables:
                continue
            cols = [c for c in _columns(old, table) if c in set(_columns(new, table))]
            if _rows(old, table, cols) != _rows(new, table, cols):
                raise SystemExit(f"Verification failed: {table} differs after the copy")
    old.close()
    return copied


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=LEGACY_DB_PATH)
    parser.add_argument("--target", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--replace", action="store_true", help="empty the Turso DB before copying")
    args = parser.parse_args(argv)
    copied = migrate(args.source, args.target, args.replace)
    for table, count in copied.items():
        print(f"{table}: {count} rows copied")
    print(f"Verified. The state store is now {args.target}")


if __name__ == "__main__":
    main(sys.argv[1:])
