# utils/state_store.py
"""
TestStateStore
==============
Local Turso (libSQL) database that tracks every user the automation has registered
(across all three roles), their credentials, and the per-part status of every
Form-I application.

Why it exists
-------------
Full Pre-Registration including OTP verification is slow (testmail round-trips,
the pause between tests, etc.). Many tests need a *pre-existing* user in a
specific state — e.g. "an agency user who has completed parts A and B" — not a
fresh registration. The state store lets later tests query for what they need
instead of re-registering every time.

Usage
-----
After the pre-registration form is accepted by the server (TC-25)::

    from utils.state_store import TestStateStore

    store = TestStateStore()
    store.record_user(
        role="agency",
        username=data.username,
        password=data.password,
        agency_name=data.agency_name,
        email=data.email,
        mobile=data.mobile,
        alt_phone=data.alt_phone,
        pan=data.pan_number,
        district=data.district,
        city_name=data.city_name or None,      # only when district == "Other"
        registration_id=registration_id,       # None — no ID is issued at pre-registration any more
    )

Reading back for later tests::

    user = TestStateStore().get_any_agency_user()
    # user.username, user.password, user.agency_name, user.mobile, …

Form-I progress
---------------
``form_applications`` holds one row per (user, wizard step). Steps are named,
not numbered — the portal numbers them differently on different screens (the
public index counts "Create Account" as step 1, the forms count Part A as
step 1) — and run in ``FORM_STEPS`` order: part_a, part_b, part_c, part_f,
enclosures, premises, declaration, payment.

Each row also keeps a small JSON ``data`` snapshot of what was saved, limited
to the facts later tests branch on (agency type, office state, …) — never
documents or personal details. Record a step once the portal accepts it::

    store.mark_form_step_status(
        username=user.username, step="part_a", status="completed",
        data={"legal_constitution": "Private Limited Company", "state": "Maharashtra", "branches": 0},
    )

and query by progress plus those facts::

    store.get_agency_users_with_steps(["part_a"], legal_constitution="Proprietorship")
    # user.steps == {"part_a": "completed"}; user.step_data["part_a"]["legal_constitution"]

Submission and certificate
--------------------------
Paying (the "payment" step) submits the application and the portal issues a
13-digit Application ID; the certificate number follows once the officer has
cleared Desktop Scrutiny and Physical Verification. Both live on the user's row::

    store.record_application_id(username=user.username, application_id="2627498014398")
    store.record_certificate_no(username=user.username, certificate_no="MPPA/MH/2026/000046")

    store.get_agency_users_with_application(certified=False)   # submitted, no certificate yet
    store.get_agency_user_by_application_id("2627498014398")

Agency status
-------------
Where each agency stands as the Officer Console shows it (``AGENCY_STATUSES``):
an unpaid draft (Registrations in Progress), a submitted application at a review
stage, rejected, under first / second appeal, approved, or a licence that has
expired, been suspended or revoked. ``utils.agency_status_sync`` reads the
console and records them all; recording an Application ID or a certificate
also moves the status on. A JSON ``status_data`` snapshot keeps the facts tests
branch on — e.g. ``review`` (``REVIEW_STATES``) for a stage, ``valid_till`` for
a licence, ``appeal_status`` for an appeal::

    store.record_agency_status(username="yadnesh", status="desktop_scrutiny", data={"review": "show_cause"})

    store.get_agency_users_in_status("rejected")                         # not appealed yet
    store.get_agency_users_in_status(["first_appeal", "second_appeal"])
    store.get_agency_users_in_status("desktop_scrutiny", review="under_review")

A status of ``None`` means it has not been recorded yet. Agencies whose draft
was deleted on the portal are kept as ``deleted`` and left out of every other
agency query, so tests are never handed an account that no longer exists.

Compliance & Appeals Map
------------------------
``map_state`` parks an agency at one state of the map (compliance states: KAN-48 /
KAN-12; appeal states: KAN-49 / KAN-50; ``test_data.compliance_map_factory.MAP_STATES``)
so the map-state tests find it there
every run: JSON ``{"state": key, "view_id": <review page id>, "path": [...],
"appeal_id": …, "second_appeal_id": …}``. Parked agencies are left out of
``get_agency_users_in_status`` (unless ``include_parked=True``), so no other
test moves them on::

    store.park_map_state(username="omannan", state="hearing_scheduled", view_id=97, path=[...])
    store.get_map_users("hearing_scheduled")
    store.unpark_map_state(username="omannan")      # it no longer stands there

Licence renewals
----------------
``renewal_applications`` holds one row per renewal application, keyed by the
portal's renewal application number (the # on the officer's Renewal
applications page), with its status (``RENEWAL_STATUSES``: pending → renewed /
rejected) and the facts tests use — date filed, payment reference, the two
declarations, the decision date, officer, remarks and the new expiry. An agency
can have several (a rejected agency may apply again). Record a renewal when it
is filed or decided; ``utils.renewal_sync`` records every one the console lists::

    store.record_renewal(number=6, registration_no="2026528111439", status="pending", filed_on="2026-11-13")
    store.record_renewal(number=6, registration_no="2026528111439", status="rejected",
                         decided_on="2026-11-13", remarks="…")

    store.get_latest_renewal("sidhujivin")              # RenewalRecord(number=6, status="rejected", …)
    store.get_agency_users_with_renewal("pending")      # agencies whose newest renewal is pending

Storage
-------
A local Turso (libSQL) database file, ``state/mppa_state.db``, opened in-process
through Turso's ``libsql`` Python SDK — no server to run. It is kept in WAL mode,
the mode Turso's ``tursodb`` shell switches a file to, so the shell and the tests
read it the same way::

    tursodb state/mppa_state.db "SELECT username, agency_status FROM users"

``state/test_state.db`` is the SQLite store this replaced (Dec 2026); it is no
longer read. ``python -m utils.migrate_state_db`` copies its rows into the Turso DB.

The DB persists between test runs by design — it mirrors users actually
registered in the dev environment.  Delete ``state/mppa_state.db`` only if you
also reset the dev environment.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import libsql

STATE_DIR = Path(__file__).parent.parent / "state"
DEFAULT_DB_PATH = STATE_DIR / "mppa_state.db"
# The SQLite store used before the move to Turso — read only by utils.migrate_state_db.
LEGACY_DB_PATH = STATE_DIR / "test_state.db"

# Form-I wizard steps after account creation, in the order the portal unlocks them.
FORM_STEPS = ("part_a", "part_b", "part_c", "part_f", "enclosures", "premises", "declaration", "payment")
FORM_STEP_STATUSES = ("not_started", "in_progress", "completed")

# Where an agency stands, as the Officer Console shows it, in lifecycle order.
AGENCY_STATUSES = (
    # Registrations in Progress (registered, not paid)
    "filling_form",             # "Filling form"
    "ready_to_pay",             # "Ready to pay" — all steps done
    "draft_expired",            # "Expired" — past the 7-day deadline, deleted automatically soon
    # Applications (paid) — the stage under review; see REVIEW_STATES
    "desktop_scrutiny",         # Stage 1 — documents and forms
    "physical_verification",    # Stage 2 — head office premises
    "branch_verification",      # Stage 2 — branch offices
    "rejected",                 # "Refused"; listed under Appeals › Rejected applications until appealed
    "first_appeal",             # Appeals › First Appeals — Division (FORM-III)
    "second_appeal",            # Appeals › Second Appeals — Commissionerate (FORM-IV)
    # Licences & certificates
    "approved",                 # certificate issued and valid ("Active", or "Expiring" within 30 days)
    "licence_expired",
    "suspended",                # Applications › Suspended / cancelled, Approved agencies › Suspended
    "revoked",                  # revoked / cancelled
    # Not on the portal any more (a draft deleted by an officer or after its deadline)
    "deleted",
)
DRAFT_STATUSES = ("filling_form", "ready_to_pay", "draft_expired")
# status_data["review"] for a stage: the Applications "Under review" / "Compliance — with agency" /
# "Show cause / hearing" steps (the last two are the "Revert for compliance — with agency" list, ?view=on_hold)
REVIEW_STATES = ("under_review", "with_agency", "show_cause")
# A licence renewal application, as the officer's Renewal applications page shows it
# (Pending decision → Renewed / Rejected).
RENEWAL_STATUSES = ("pending", "renewed", "rejected")
# Facts recorded with a renewal (None leaves what was recorded before).
RENEWAL_FACTS = ("filed_on", "payment_ref", "changes_made", "cases_pending", "decided_on", "decided_by",
                 "remarks", "valid_upto")

# Numbered steps written before steps were named ("1" was Part A, as in the forms' headings).
# Frozen: the numbering predates the "premises" step.
_LEGACY_STEP_NAMES = {str(i): name for i, name in enumerate(
    ("part_a", "part_b", "part_c", "part_f", "enclosures", "declaration", "payment"), start=1)}


class _Row(tuple):
    """A result row readable by column name (``row["username"]``) or position, like ``sqlite3.Row`` —
    libsql returns plain tuples."""

    def __new__(cls, values, index: dict[str, int]):
        row = super().__new__(cls, values)
        row._index = index
        return row

    def __getitem__(self, key):
        return super().__getitem__(self._index[key] if isinstance(key, str) else key)

    def keys(self) -> list[str]:
        return list(self._index)


class _Cursor:
    """Wraps a libsql cursor so fetched rows are ``_Row``s."""

    def __init__(self, cursor):
        self._cursor = cursor

    def _index(self) -> dict[str, int]:
        return {col[0]: i for i, col in enumerate(self._cursor.description or ())}

    def fetchone(self) -> Optional[_Row]:
        row = self._cursor.fetchone()
        return None if row is None else _Row(row, self._index())

    def fetchall(self) -> list[_Row]:
        index = self._index()
        return [_Row(row, index) for row in self._cursor.fetchall()]

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    @property
    def lastrowid(self) -> Optional[int]:
        return self._cursor.lastrowid


class _Connection:
    """A libsql connection used as ``with store._connect() as conn:`` — commits on success, rolls back on
    error (as ``sqlite3`` does) and then closes, so no file handle outlives the block."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql: str, params=()) -> _Cursor:
        return _Cursor(self._conn.execute(sql, tuple(params)))

    def executescript(self, script: str) -> None:
        self._conn.executescript(script)

    def __enter__(self) -> "_Connection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            self._conn.close()


@dataclass(frozen=True)
class UserRecord:
    """
    Immutable snapshot of one row from the ``users`` table, with the
    ``form_applications`` steps joined in as a dict.
    """
    id: int
    role: str
    username: str
    password: str
    email: Optional[str]
    pan: Optional[str]
    district: Optional[str]
    registration_id: Optional[str]
    agency_name: Optional[str] = None
    mobile: Optional[str] = None
    alt_phone: Optional[str] = None
    city_name: Optional[str] = None     # set only when district == "Other"
    application_id: Optional[str] = None    # issued when the application is submitted (paid)
    certificate_no: Optional[str] = None    # issued after Desktop Scrutiny and Physical Verification
    # {"part_a": "completed", "part_b": "in_progress", …} — empty dict until Form-I starts
    steps: dict[str, str] = field(default_factory=dict)
    # {"part_a": {"legal_constitution": …}, …} — only steps saved with data
    step_data: dict[str, dict] = field(default_factory=dict)
    agency_status: Optional[str] = None     # one of AGENCY_STATUSES; None until recorded
    status_data: dict = field(default_factory=dict)
    # {"state": <MapState key>, "view_id": …, "appeal_id": …, …} while parked for the Compliance & Appeals
    # Map tests; empty otherwise. Survives status writes and the console sync.
    map_state: dict = field(default_factory=dict)
    created_at: Optional[str] = None    # "YYYY-MM-DD HH:MM:SS", UTC (SQLite CURRENT_TIMESTAMP)


@dataclass(frozen=True)
class RenewalRecord:
    """One row of ``renewal_applications``. Dates are ISO (yyyy-mm-dd) strings."""
    number: int                             # the portal's renewal application number (#)
    registration_no: str                    # the agency's Registration No. (= its Application ID)
    status: str                             # one of RENEWAL_STATUSES
    username: Optional[str] = None          # the state-store agency, when known
    filed_on: Optional[str] = None
    payment_ref: Optional[str] = None       # TEST-RNW-… on dev
    changes_made: Optional[str] = None      # 'no' / 'yes'
    cases_pending: Optional[str] = None     # 'no' / 'yes'
    decided_on: Optional[str] = None
    decided_by: Optional[str] = None        # officer name as the console shows it
    remarks: Optional[str] = None           # approval remarks / rejection reasons
    valid_upto: Optional[str] = None        # the new expiry, once renewed
    updated_at: Optional[str] = None


class TestStateStore:
    # Not a pytest test class — the leading 'Test' in the name otherwise makes
    # pytest try (and fail) to collect it because of the __init__ constructor.
    __test__ = False

    def __init__(self, db_path: Path = DEFAULT_DB_PATH):
        self.db_path = db_path
        self._ensure_schema()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _connect(self) -> _Connection:
        conn = libsql.connect(str(self.db_path))
        conn.execute("PRAGMA foreign_keys = ON")
        return _Connection(conn)

    def _ensure_schema(self) -> None:
        """
         Creates tables and indexes if they do not already exist.

         Also validates that existing tables have the expected columns.
         Optional user columns added after the table was first created
         (``ADDED_USERS_COLS``) are added in place with ``ALTER TABLE`` so
         existing rows survive.  Only if a *core* column is missing (e.g. a DB
         created by a much older version of this file) is the table dropped and
         recreated cleanly.  User rows are preserved when only
         ``form_applications`` is stale because the drop-recreate only targets
         the table whose schema is wrong.

         A ``form_applications`` table from before steps were named (numbered
         steps, no ``data`` column) is rebuilt with its rows carried over —
         "1" becomes "part_a" and so on (``_LEGACY_STEP_NAMES``). So is one whose
         step CHECK constraint predates a step added to ``FORM_STEPS``.
         """
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        EXPECTED_USERS_COLS = {
            "id", "role", "username", "password",
            "email", "pan", "district", "registration_id", "created_at",
        }
        # Redesigned pre-registration form (Oct 2026) — nullable, migrated in place.
        ADDED_USERS_COLS = {
            "agency_name": "TEXT",
            "mobile": "TEXT",
            "alt_phone": "TEXT",
            "city_name": "TEXT",
            # Submitted application and the certificate issued for it (Oct 2026).
            "application_id": "TEXT",
            "certificate_no": "TEXT",
            # Where the agency stands on the Officer Console (Nov 2026).
            "agency_status": "TEXT",
            "status_data": "TEXT",
            "status_updated_at": "TIMESTAMP",
            # Parked at a Compliance & Appeals Map state (Nov 2026) — see park_map_state.
            "map_state": "TEXT",
        }
        EXPECTED_FORM_COLS = {"user_id", "step", "status", "updated_at"}

        with self._connect() as conn:
            # Persistent; tursodb would switch the file to WAL on first open anyway.
            conn.execute("PRAGMA journal_mode = WAL")

            # ── Detect and fix stale form_applications table ──────────────────
            existing_tables = {
                row[0] for row in
                conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }

            migrate_legacy_steps = False
            migrate_new_steps = False
            if "form_applications" in existing_tables:
                actual_cols = {
                    row[1] for row in
                    conn.execute("PRAGMA table_info(form_applications)").fetchall()
                }
                table_sql = conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='form_applications'"
                ).fetchone()[0]
                if not EXPECTED_FORM_COLS.issubset(actual_cols):
                    # Stale schema — drop and let CREATE TABLE rebuild it below
                    conn.execute("DROP TABLE form_applications")
                elif "data" not in actual_cols:
                    # Numbered steps — set aside, rows are copied back once the table is rebuilt.
                    # The index would follow the renamed table and block its re-creation below.
                    conn.execute("DROP INDEX IF EXISTS idx_form_app_status")
                    conn.execute("ALTER TABLE form_applications RENAME TO form_applications_legacy")
                    migrate_legacy_steps = True
                elif any(f"'{step}'" not in table_sql for step in FORM_STEPS):
                    # A step was added to FORM_STEPS — the CHECK constraint can only change by
                    # rebuilding the table; rows are copied back once it is re-created.
                    conn.execute("DROP INDEX IF EXISTS idx_form_app_status")
                    conn.execute("ALTER TABLE form_applications RENAME TO form_applications_old")
                    migrate_new_steps = True

            if "users" in existing_tables:
                actual_cols = {
                    row[1] for row in
                    conn.execute("PRAGMA table_info(users)").fetchall()
                }
                if not EXPECTED_USERS_COLS.issubset(actual_cols):
                    conn.execute("DROP TABLE IF EXISTS form_applications")
                    conn.execute("DROP TABLE users")
                else:
                    for col, col_type in ADDED_USERS_COLS.items():
                        if col not in actual_cols:
                            conn.execute(f"ALTER TABLE users ADD COLUMN {col} {col_type}")

            # ── Create tables (no-ops if already correct) ─────────────────────
            step_names = ",".join(f"'{s}'" for s in FORM_STEPS)
            renewal_statuses = ",".join(f"'{s}'" for s in RENEWAL_STATUSES)
            status_names = ",".join(f"'{s}'" for s in FORM_STEP_STATUSES)
            conn.executescript(f"""
                 CREATE TABLE IF NOT EXISTS users (
                     id              INTEGER PRIMARY KEY AUTOINCREMENT,
                     role            TEXT NOT NULL
                                     CHECK (role IN ('agency','admin','super_admin')),
                     username        TEXT NOT NULL UNIQUE,
                     password        TEXT NOT NULL,
                     email           TEXT,
                     pan             TEXT,
                     district        TEXT,
                     registration_id TEXT,
                     created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                     agency_name     TEXT,
                     mobile          TEXT,
                     alt_phone       TEXT,
                     city_name       TEXT,
                     application_id  TEXT,
                     certificate_no  TEXT,
                     agency_status   TEXT,
                     status_data     TEXT,
                     status_updated_at TIMESTAMP,
                     map_state       TEXT
                 );

                 CREATE TABLE IF NOT EXISTS form_applications (
                     user_id     INTEGER NOT NULL
                                 REFERENCES users(id) ON DELETE CASCADE,
                     step        TEXT NOT NULL
                                 CHECK (step IN ({step_names})),
                     status      TEXT NOT NULL DEFAULT 'not_started'
                                 CHECK (status IN ({status_names})),
                     data        TEXT CHECK (data IS NULL OR json_valid(data)),
                     updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                     PRIMARY KEY (user_id, step)
                 );

                 CREATE TABLE IF NOT EXISTS renewal_applications (
                     number          INTEGER PRIMARY KEY,
                     user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
                     registration_no TEXT NOT NULL,
                     status          TEXT NOT NULL CHECK (status IN ({renewal_statuses})),
                     filed_on        TEXT,
                     payment_ref     TEXT,
                     changes_made    TEXT CHECK (changes_made IS NULL OR changes_made IN ('no','yes')),
                     cases_pending   TEXT CHECK (cases_pending IS NULL OR cases_pending IN ('no','yes')),
                     decided_on      TEXT,
                     decided_by      TEXT,
                     remarks         TEXT,
                     valid_upto      TEXT,
                     updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                 );

                 CREATE INDEX IF NOT EXISTS idx_renewal_user
                     ON renewal_applications(user_id, number);

                 CREATE INDEX IF NOT EXISTS idx_users_role
                     ON users(role);

                 CREATE INDEX IF NOT EXISTS idx_form_app_status
                     ON form_applications(step, status);
             """)

            if migrate_legacy_steps:
                legacy = ",".join("?" * len(_LEGACY_STEP_NAMES))
                case = " ".join(f"WHEN '{old}' THEN '{new}'" for old, new in _LEGACY_STEP_NAMES.items())
                conn.execute(
                    f"""
                    INSERT OR IGNORE INTO form_applications (user_id, step, status, updated_at)
                    SELECT user_id, CASE step {case} END, status, updated_at
                    FROM form_applications_legacy
                    WHERE step IN ({legacy})
                    """,
                    tuple(_LEGACY_STEP_NAMES),
                )
                conn.execute("DROP TABLE form_applications_legacy")

            if migrate_new_steps:
                conn.execute(
                    """
                    INSERT INTO form_applications (user_id, step, status, data, updated_at)
                    SELECT user_id, step, status, data, updated_at FROM form_applications_old
                    """
                )
                conn.execute("DROP TABLE form_applications_old")

    def _row_to_record(self, row: _Row, conn: _Connection) -> UserRecord:
        steps_rows = conn.execute(
            "SELECT step, status, data FROM form_applications WHERE user_id = ?", (row["id"],)
        ).fetchall()
        steps = {r["step"]: r["status"] for r in steps_rows}
        step_data = {r["step"]: json.loads(r["data"]) for r in steps_rows if r["data"]}
        return UserRecord(
            id=row["id"],
            role=row["role"],
            username=row["username"],
            password=row["password"],
            email=row["email"],
            pan=row["pan"],
            district=row["district"],
            registration_id=row["registration_id"],
            agency_name=row["agency_name"],
            mobile=row["mobile"],
            alt_phone=row["alt_phone"],
            city_name=row["city_name"],
            application_id=row["application_id"],
            certificate_no=row["certificate_no"],
            steps=steps,
            step_data=step_data,
            agency_status=row["agency_status"],
            status_data=json.loads(row["status_data"]) if row["status_data"] else {},
            map_state=json.loads(row["map_state"]) if row["map_state"] else {},
            created_at=row["created_at"],
        )

    # ── Writers ───────────────────────────────────────────────────────────────

    def record_user(
        self,
        *,
        role: str,
        username: str,
        password: str,
        email: str = None,
        pan: str = None,
        district: str = None,
        registration_id: str = None,
        agency_name: str = None,
        mobile: str = None,
        alt_phone: str = None,
        city_name: str = None,
    ) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO users (role, username, password, email, pan, district, registration_id,
                                   agency_name, mobile, alt_phone, city_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET
                    password=excluded.password,
                    email=excluded.email,
                    pan=excluded.pan,
                    district=excluded.district,
                    registration_id=excluded.registration_id,
                    agency_name=excluded.agency_name,
                    mobile=excluded.mobile,
                    alt_phone=excluded.alt_phone,
                    city_name=excluded.city_name
                """,
                (role, username, password, email, pan, district, registration_id,
                 agency_name, mobile, alt_phone, city_name),
            )
            return cursor.lastrowid

    def update_password(self, *, username: str, password: str) -> None:
        """Records a password changed on the portal (e.g. through Forgot password)."""
        with self._connect() as conn:
            updated = conn.execute(
                "UPDATE users SET password = ? WHERE username = ?", (password, username)
            ).rowcount
            if not updated:
                raise ValueError(f"No user found with username '{username}'")

    def delete_user(self, *, username: str) -> None:
        """Forgets a user whose account no longer exists on the portal (e.g. a draft an admin deleted).
        Its renewal applications are kept, without the user."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE renewal_applications SET user_id = NULL "
                "WHERE user_id IN (SELECT id FROM users WHERE username = ?)", (username,)
            )
            conn.execute(
                "DELETE FROM form_applications WHERE user_id IN (SELECT id FROM users WHERE username = ?)", (username,)
            )
            if not conn.execute("DELETE FROM users WHERE username = ?", (username,)).rowcount:
                raise ValueError(f"No user found with username '{username}'")

    def record_application_id(self, *, username: str, application_id: str) -> None:
        """Records the Application ID issued when the application was submitted (paid). A submitted
        application starts at Desktop Scrutiny, so a draft (or unrecorded) status moves there."""
        drafts = ",".join("?" * len(DRAFT_STATUSES))
        with self._connect() as conn:
            updated = conn.execute(
                "UPDATE users SET application_id = ? WHERE username = ?", (application_id, username)
            ).rowcount
            if not updated:
                raise ValueError(f"No user found with username '{username}'")
            conn.execute(
                f"""UPDATE users SET agency_status = 'desktop_scrutiny', status_data = ?,
                        status_updated_at = CURRENT_TIMESTAMP
                    WHERE username = ? AND (agency_status IS NULL OR agency_status IN ({drafts}))""",
                (json.dumps({"review": "under_review"}), username, *DRAFT_STATUSES),
            )

    def record_certificate_no(self, *, username: str, certificate_no: str) -> None:
        """Records the certificate number issued once the application has cleared Desktop
        Scrutiny and Physical Verification. Only a submitted application (one with a recorded
        Application ID) can be certified."""
        with self._connect() as conn:
            user = conn.execute(
                "SELECT application_id FROM users WHERE username = ?", (username,)
            ).fetchone()
            if user is None:
                raise ValueError(f"No user found with username '{username}'")
            if not user["application_id"]:
                raise ValueError(f"'{username}' has no recorded Application ID — record it before the certificate")
            conn.execute(
                """UPDATE users SET certificate_no = ?, agency_status = 'approved', status_data = NULL,
                       status_updated_at = CURRENT_TIMESTAMP
                   WHERE username = ?""",
                (certificate_no, username),
            )

    def record_agency_status(self, *, username: str, status: str, data: Optional[dict] = None) -> None:
        """Records where the agency stands on the Officer Console (one of ``AGENCY_STATUSES``).

        ``data`` replaces the status snapshot (``review``, ``deadline``, ``valid_till``,
        ``appeal_status``, …); leave it ``None`` to clear it."""
        if status not in AGENCY_STATUSES:
            raise ValueError(f"Unknown agency status '{status}' — expected one of {AGENCY_STATUSES}")
        if data and "review" in data and data["review"] not in REVIEW_STATES:
            raise ValueError(f"Unknown review state '{data['review']}' — expected one of {REVIEW_STATES}")
        with self._connect() as conn:
            updated = conn.execute(
                """UPDATE users SET agency_status = ?, status_data = ?, status_updated_at = CURRENT_TIMESTAMP
                   WHERE username = ? AND role = 'agency'""",
                (status, json.dumps(data) if data else None, username),
            ).rowcount
            if not updated:
                raise ValueError(f"No agency user found with username '{username}'")

    def mark_form_step_status(
        self, *, username: str, step: str, status: str, data: Optional[dict] = None
    ) -> None:
        """
               Upsert a Form-I step status for a given user.

               ``step`` is one of ``FORM_STEPS`` ('part_a' … 'payment'). Call with
               ``status='in_progress'`` when a step is saved as draft, and
               ``status='completed'`` when it is finalised / submitted.

               ``data`` replaces the step's stored snapshot; leave it ``None`` to
               keep what was recorded before (e.g. when only the status changes).
        """
        if step not in FORM_STEPS:
            raise ValueError(f"Unknown Form-I step '{step}' — expected one of {FORM_STEPS}")
        with self._connect() as conn:
            user = conn.execute(
                "SELECT id FROM users WHERE username = ?", (username,)
            ).fetchone()
            if user is None:
                raise ValueError(f"No user found with username '{username}'")
            conn.execute(
                """
                INSERT INTO form_applications (user_id, step, status, data, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id, step) DO UPDATE SET
                    status=excluded.status,
                    data=COALESCE(excluded.data, form_applications.data),
                    updated_at=CURRENT_TIMESTAMP
                """,
                (user["id"], step, status, json.dumps(data) if data is not None else None),
            )

    def record_renewal(self, *, number: int, registration_no: str, status: str, username: Optional[str] = None,
                       **facts) -> None:
        """Records (or updates) renewal application ``number`` of the agency with ``registration_no``.

        ``status`` is one of ``RENEWAL_STATUSES``; ``facts`` are any of ``RENEWAL_FACTS`` (a fact left out or
        ``None`` keeps what was recorded before). The agency is matched by ``username`` when given, otherwise
        by its Application ID (= Registration No.); a renewal of an agency the store does not know is kept
        without one."""
        if status not in RENEWAL_STATUSES:
            raise ValueError(f"Unknown renewal status '{status}' — expected one of {RENEWAL_STATUSES}")
        unknown = set(facts) - set(RENEWAL_FACTS)
        if unknown:
            raise ValueError(f"Unknown renewal fact(s) {sorted(unknown)} — expected {RENEWAL_FACTS}")
        values = [facts.get(f) for f in RENEWAL_FACTS]
        cols = ", ".join(RENEWAL_FACTS)
        keep = ", ".join(f"{f} = COALESCE(excluded.{f}, renewal_applications.{f})" for f in RENEWAL_FACTS)
        with self._connect() as conn:
            if username:
                user = conn.execute(
                    "SELECT id FROM users WHERE username = ? AND role = 'agency'", (username,)
                ).fetchone()
                if user is None:
                    raise ValueError(f"No agency user found with username '{username}'")
            else:
                user = conn.execute(
                    "SELECT id FROM users WHERE application_id = ? AND role = 'agency'", (registration_no,)
                ).fetchone()
            conn.execute(
                f"""
                INSERT INTO renewal_applications (number, user_id, registration_no, status, {cols}, updated_at)
                VALUES (?, ?, ?, ?, {",".join("?" * len(RENEWAL_FACTS))}, CURRENT_TIMESTAMP)
                ON CONFLICT(number) DO UPDATE SET
                    user_id = COALESCE(excluded.user_id, renewal_applications.user_id),
                    registration_no = excluded.registration_no,
                    status = excluded.status,
                    {keep},
                    updated_at = CURRENT_TIMESTAMP
                """,
                (int(number), user["id"] if user else None, registration_no, status, *values),
            )

    # ── Readers ───────────────────────────────────────────────────────────────

    _RENEWAL_SELECT = "SELECT r.*, u.username FROM renewal_applications r LEFT JOIN users u ON u.id = r.user_id"

    @staticmethod
    def _row_to_renewal(row: _Row) -> RenewalRecord:
        return RenewalRecord(**{k: row[k] for k in RenewalRecord.__dataclass_fields__})

    def get_renewals(self, username: Optional[str] = None, status: Optional[str] = None) -> list[RenewalRecord]:
        """Recorded renewal applications, newest (highest number) first — of one agency and / or in one
        status (``RENEWAL_STATUSES``) when given."""
        if status is not None and status not in RENEWAL_STATUSES:
            raise ValueError(f"Unknown renewal status '{status}' — expected one of {RENEWAL_STATUSES}")
        with self._connect() as conn:
            rows = conn.execute(
                f"""{self._RENEWAL_SELECT} WHERE (? IS NULL OR u.username = ?) AND (? IS NULL OR r.status = ?)
                    ORDER BY r.number DESC""",
                (username, username, status, status),
            ).fetchall()
            return [self._row_to_renewal(r) for r in rows]

    def get_renewal(self, number: int) -> Optional[RenewalRecord]:
        with self._connect() as conn:
            row = conn.execute(f"{self._RENEWAL_SELECT} WHERE r.number = ?", (int(number),)).fetchone()
            return self._row_to_renewal(row) if row else None

    def get_latest_renewal(self, username: str) -> Optional[RenewalRecord]:
        """The agency's newest recorded renewal application, or None."""
        renewals = self.get_renewals(username=username)
        return renewals[0] if renewals else None

    def get_agency_users_with_renewal(self, status: str, include_parked: bool = True) -> list[UserRecord]:
        """Agencies whose NEWEST recorded renewal application is in ``status``, oldest agency first. Parked
        agencies (``park_map_state``) are left out when ``include_parked`` is False."""
        if status not in RENEWAL_STATUSES:
            raise ValueError(f"Unknown renewal status '{status}' — expected one of {RENEWAL_STATUSES}")
        parked_sql = "" if include_parked else " AND u.map_state IS NULL"
        with self._connect() as conn:
            rows = conn.execute(
                f"""SELECT u.* FROM users u
                    JOIN renewal_applications r ON r.user_id = u.id
                    WHERE u.role = 'agency' {self._LIVE_SQL}{parked_sql} AND r.status = ?
                      AND r.number = (SELECT MAX(number) FROM renewal_applications WHERE user_id = u.id)
                    ORDER BY u.id""",
                (status,),
            ).fetchall()
            return [self._row_to_record(row, conn) for row in rows]

    # "Other" at registration carries no Maharashtra district into Part A.
    _LISTED_DISTRICT_SQL = "AND u.district IS NOT NULL AND u.district NOT IN ('', 'Other')"
    # Accounts the portal no longer has are never handed to a test.
    _LIVE_SQL = "AND (agency_status IS NULL OR agency_status != 'deleted')"
    # Dev deletes a registration that is not paid within 7 days of registering; the hour of margin keeps an
    # agency from expiring mid-test. created_at is UTC (CURRENT_TIMESTAMP), as is datetime('now').
    _UNPAID_NOT_EXPIRED_SQL = "AND u.created_at > datetime('now', '-7 days', '+1 hour')"

    def get_any_agency_user(
        self, district: Optional[str] = None, listed_district_only: bool = False
    ) -> Optional[UserRecord]:
        """Returns any agency user — registered in ``district`` when one is given.
        ``listed_district_only`` excludes users registered with "Other" (or no district),
        i.e. users whose registration carries a Maharashtra district into Part A."""
        with self._connect() as conn:
            row = conn.execute(
                f"""SELECT * FROM users u WHERE u.role = 'agency' AND (? IS NULL OR u.district = ?) {self._LIVE_SQL}
                    {self._LISTED_DISTRICT_SQL if listed_district_only else ''} LIMIT 1""",
                (district, district),
            ).fetchone()
            return self._row_to_record(row, conn) if row else None

    def get_any_admin(self) -> Optional[UserRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE role = 'admin' LIMIT 1"
            ).fetchone()
            return self._row_to_record(row, conn) if row else None

    def get_any_super_admin(self) -> Optional[UserRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE role = 'super_admin' LIMIT 1"
            ).fetchone()
            return self._row_to_record(row, conn) if row else None

    def get_agency_user_with_steps(
        self, steps: list[str], legal_constitution: Optional[str] = None
    ) -> Optional[UserRecord]:
        """Returns an agency user where every listed step has status='completed'
        (see ``get_agency_users_with_steps``)."""
        users = self.get_agency_users_with_steps(steps, legal_constitution)
        return users[0] if users else None

    def get_agency_users_with_steps(
        self, steps: list[str], legal_constitution: Optional[str] = None
    ) -> list[UserRecord]:
        """Every agency user where each listed step has status='completed', oldest first.
        ``legal_constitution`` keeps only users whose Part A was recorded with that
        agency type — it decides the key-person label and fields in Part B."""
        with self._connect() as conn:
            placeholders = ",".join("?" * len(steps))
            rows = conn.execute(
                f"""
                SELECT u.* FROM users u
                WHERE u.role = 'agency' {self._LIVE_SQL}
                  AND (
                      SELECT COUNT(*) FROM form_applications fa
                      WHERE fa.user_id = u.id
                        AND fa.step IN ({placeholders})
                        AND fa.status = 'completed'
                  ) = ?
                  AND (? IS NULL OR EXISTS (
                      SELECT 1 FROM form_applications fa
                      WHERE fa.user_id = u.id AND fa.step = 'part_a'
                        AND json_extract(fa.data, '$.legal_constitution') = ?
                  ))
                ORDER BY u.id
                """,
                (*steps, len(steps), legal_constitution, legal_constitution),
            ).fetchall()
            return [self._row_to_record(row, conn) for row in rows]

    def get_agency_user_with_step_in_status(
        self, step: str, status: str
    ) -> Optional[UserRecord]:
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT u.* FROM users u
                JOIN form_applications fa ON fa.user_id = u.id
                WHERE u.role = 'agency' AND fa.step = ? AND fa.status = ? {self._LIVE_SQL}
                LIMIT 1
                """,
                (step, status),
            ).fetchone()
            return self._row_to_record(row, conn) if row else None

    def get_agency_users_with_email_and_pan(self) -> list[UserRecord]:
        """Every agency user recorded with its registered e-mail and PAN, oldest first."""
        with self._connect() as conn:
            rows = conn.execute(
                f"""SELECT * FROM users WHERE role = 'agency' AND email IS NOT NULL AND email != ''
                   AND pan IS NOT NULL AND pan != '' {self._LIVE_SQL} ORDER BY id"""
            ).fetchall()
            return [self._row_to_record(row, conn) for row in rows]

    def get_agency_users_with_application(self, certified: Optional[bool] = None) -> list[UserRecord]:
        """Every agency user with a recorded Application ID, oldest first. ``certified=True``
        keeps only those issued a certificate, ``certified=False`` only those still awaiting one."""
        certificate_sql = {None: "", True: "AND certificate_no IS NOT NULL",
                           False: "AND certificate_no IS NULL"}[certified]
        with self._connect() as conn:
            rows = conn.execute(
                f"""SELECT * FROM users WHERE role = 'agency' AND application_id IS NOT NULL
                    {certificate_sql} {self._LIVE_SQL} ORDER BY id"""
            ).fetchall()
            return [self._row_to_record(row, conn) for row in rows]

    def get_agency_user_by_application_id(self, application_id: str) -> Optional[UserRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE role = 'agency' AND application_id = ?", (application_id,)
            ).fetchone()
            return self._row_to_record(row, conn) if row else None

    def get_agency_users_in_status(self, statuses, include_parked: bool = False, **data) -> list[UserRecord]:
        """Every agency user whose recorded status is ``statuses`` (one of ``AGENCY_STATUSES``, or a
        list of them), oldest first. Keyword arguments also match ``status_data`` facts, e.g.
        ``review="show_cause"`` or ``appeal_status="rejected"``.

        Agencies parked at a Compliance & Appeals Map state (``park_map_state``) are left out unless
        ``include_parked`` — they are kept where they are for the map tests, so no other test moves them."""
        statuses = [statuses] if isinstance(statuses, str) else list(statuses)
        unknown = set(statuses) - set(AGENCY_STATUSES)
        if unknown:
            raise ValueError(f"Unknown agency status(es) {sorted(unknown)} — expected {AGENCY_STATUSES}")
        data_sql = "".join(f" AND json_extract(status_data, '$.{key}') = ?" for key in data)
        parked_sql = "" if include_parked else " AND map_state IS NULL"
        with self._connect() as conn:
            rows = conn.execute(
                f"""SELECT * FROM users WHERE role = 'agency'
                    AND agency_status IN ({",".join("?" * len(statuses))}){data_sql}{parked_sql} ORDER BY id""",
                (*statuses, *data.values()),
            ).fetchall()
            return [self._row_to_record(row, conn) for row in rows]

    # ── Compliance & Appeals Map ──────────────────────────────────────────────

    def park_map_state(self, *, username: str, state: str, **facts) -> None:
        """Parks the agency at a Compliance & Appeals Map state (``utils.map_states.MAP_STATES`` key), with
        the facts the map tests need to find it again (``view_id``, ``appeal_id`` …). A parked agency is left
        out of ``get_agency_users_in_status`` so other tests never move it on."""
        with self._connect() as conn:
            updated = conn.execute(
                "UPDATE users SET map_state = ? WHERE username = ? AND role = 'agency'",
                (json.dumps({"state": state, **facts}), username),
            ).rowcount
            if not updated:
                raise ValueError(f"No agency user found with username '{username}'")

    def unpark_map_state(self, *, username: str) -> None:
        """Releases a parked agency (e.g. found somewhere else on the portal than where it was parked)."""
        with self._connect() as conn:
            conn.execute("UPDATE users SET map_state = NULL WHERE username = ? AND role = 'agency'", (username,))

    def get_map_users(self, state: Optional[str] = None) -> list[UserRecord]:
        """Agencies parked at ``state`` (or at any map state), oldest first."""
        sql = "SELECT * FROM users WHERE role = 'agency' AND map_state IS NOT NULL"
        args = ()
        if state:
            sql += " AND json_extract(map_state, '$.state') = ?"
            args = (state,)
        with self._connect() as conn:
            rows = conn.execute(sql + " ORDER BY id", args).fetchall()
            return [self._row_to_record(row, conn) for row in rows]

    def get_agency_user_in_status(self, statuses, **data) -> Optional[UserRecord]:
        """The oldest agency user in ``statuses`` (see ``get_agency_users_in_status``)."""
        users = self.get_agency_users_in_status(statuses, **data)
        return users[0] if users else None

    def get_agency_users(self, include_deleted: bool = False) -> list[UserRecord]:
        """Every agency user still on the portal (not ``deleted``, unless ``include_deleted``), oldest first."""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM users WHERE role = 'agency' {'' if include_deleted else self._LIVE_SQL} ORDER BY id"
            ).fetchall()
            return [self._row_to_record(row, conn) for row in rows]

    def get_user_by_username(self, username: str) -> Optional[UserRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()
            return self._row_to_record(row, conn) if row else None

    def get_agency_user_with_no_form(
        self, district: Optional[str] = None, listed_district_only: bool = False
    ) -> Optional[UserRecord]:
        """Returns an agency user who has not started the Form-I wizard at all —
        registered in ``district`` when one is given. ``listed_district_only``
        excludes users registered with "Other" (see ``get_any_agency_user``).
        Such a user has not paid, so only one registered in the last 7 days is
        returned: dev has deleted older ones."""
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT * FROM users u
                WHERE u.role = 'agency' {self._LIVE_SQL} {self._UNPAID_NOT_EXPIRED_SQL}
                  AND (? IS NULL OR u.district = ?)
                  {self._LISTED_DISTRICT_SQL if listed_district_only else ''}
                  AND NOT EXISTS (
                      SELECT 1 FROM form_applications fa WHERE fa.user_id = u.id
                  )
                LIMIT 1
                """,
                (district, district),
            ).fetchone()
            return self._row_to_record(row, conn) if row else None

    def get_agency_user_in_wizard(self, listed_district_only: bool = False) -> Optional[UserRecord]:
        """Returns the newest agency user still filling Form-I — it may have saved
        steps, but has not submitted (no Application ID, payment not started) — and
        registered in the last 7 days, so dev has not deleted it as unpaid. Logging
        in takes it into the wizard; a submitted agency lands on its Home page.
        ``listed_district_only`` as in ``get_any_agency_user``."""
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT * FROM users u
                WHERE u.role = 'agency' {self._LIVE_SQL} {self._UNPAID_NOT_EXPIRED_SQL}
                  {self._LISTED_DISTRICT_SQL if listed_district_only else ''}
                  AND (u.application_id IS NULL OR u.application_id = '')
                  AND NOT EXISTS (
                      SELECT 1 FROM form_applications fa
                      WHERE fa.user_id = u.id AND fa.step = 'payment'
                        AND fa.status IN ('in_progress', 'completed')
                  )
                ORDER BY u.created_at DESC, u.id DESC
                LIMIT 1
                """,
            ).fetchone()
            return self._row_to_record(row, conn) if row else None