# pyrefly: ignore [missing-import]
import pytest

from config import FORMS_BASE
from pages.login_page import LoginPage
from pages.partA_page import PartAPage
from test_data.partA_factory import PartAData, PartAFactory, TypedInput
from utils.agency_builder import AgencyBuilder
from utils.state_store import TestStateStore


def _login_and_open_step1(page, user) -> PartAPage:
    """Logs in, waits for the Form-I wizard, then opens Step 1 — Part A.

    Login lands on the step the user stopped at, so Part A is opened
    explicitly for users who have already completed it.

    Cookies are cleared first: the browser context is shared by the whole run, and a session left behind by an
    earlier test (e.g. TC-80's idle timeout, 18-Nov-2026) made the next logins land on the User Manual instead of
    the wizard."""
    page.context.clear_cookies()
    login = LoginPage(page)
    login.open()
    login.login(user.username, user.password)
    page.wait_for_url(f"{FORMS_BASE}/**", timeout=15000)
    part_a = PartAPage(page)
    part_a.open()
    page.wait_for_load_state("networkidle")
    return part_a


def _login_and_navigate_to_step1(page, user):
    """Like ``_login_and_open_step1`` but leaves Part A in edit mode — a saved
    Part A opens read-only, so "Edit this section" is clicked when it's shown."""
    _login_and_open_step1(page, user).make_editable()


def _login_fresh_user(page, listed_district_only: bool = False):
    """Logs in as an agency user who has not started the wizard and opens Part A.

    A user whose Part A was saved in the portal but never recorded (the test
    failed between saving and its state-store write) opens read-only; that user
    is recorded as Part A completed and the next one is tried. When the store
    runs out of users, a new agency is registered (always in a listed district)."""
    store = TestStateStore()
    while (user := store.get_agency_user_with_no_form(listed_district_only=listed_district_only)) is not None:
        part_a = _login_and_open_step1(page, user)
        if not (part_a.edit_section_button.count() and part_a.edit_section_button.first.is_visible()):
            return user
        store.mark_form_step_status(username=user.username, step="part_a", status="completed")
        page.context.clear_cookies()
    # None left — register a new agency.
    user = AgencyBuilder(page, store).build("registered")
    _login_and_open_step1(page, user)
    return user


# ── Page object fixture ───────────────────────────────────────────────────────

@pytest.fixture
def part_a_page(page) -> PartAPage:
    return PartAPage(page)


# ── Navigation fixtures ───────────────────────────────────────────────────────

def _wizard_user(page, listed_district_only: bool = False):
    """An agency user still filling Form-I (Part A may be saved), registered recently enough that dev has not
    deleted it. A submitted agency won't do: its login lands on Home, not the wizard, and Part A no longer
    opens for editing (09-Dec-2026: the store's first agency, tarini10, is at Second Appeal). When the store
    has none left, a new agency is registered (always in a listed district)."""
    store = TestStateStore()
    user = store.get_agency_user_in_wizard(listed_district_only=listed_district_only)
    return user or AgencyBuilder(page, store).build("registered")


@pytest.fixture
def logged_in_part_a_page(page):
    """Yields (page, user) for an agency user still filling Form-I, logged in and on Step 1 in edit mode."""
    user = _wizard_user(page)
    _login_and_navigate_to_step1(page, user)
    yield page, user


@pytest.fixture
def logged_in_part_a_fresh_page(page):
    """Yields (page, user) for an agency user who has NOT started the wizard, logged in and on Step 1.

    Use for tests that require all Step 1 fields to be empty but don't fill the
    head office address. The user may be registered with any district, including "Other".
    When the state store has no such user left, a new agency is registered."""
    user = _login_fresh_user(page)
    yield page, user


@pytest.fixture
def logged_in_part_a_mh_page(page):
    """Like ``logged_in_part_a_page`` but the user is registered in one of the listed
    Maharashtra districts (not "Other"), so Part A has a head office Taluka list.
    Pass the data through ``PartAFactory.for_user(data, user)`` so its taluka belongs
    to that district. Part A may already be saved."""
    user = _wizard_user(page, listed_district_only=True)
    _login_and_navigate_to_step1(page, user)
    yield page, user


@pytest.fixture
def logged_in_part_a_fresh_mh_page(page):
    """Like ``logged_in_part_a_fresh_page`` but the user is registered in one of the listed
    Maharashtra districts. Use for tests that fill a Maharashtra head office and/or save
    Part A (they mark Step 1 completed, using the user up) — with
    ``PartAFactory.for_user(data, user)``. When the state store has no such user left,
    a new agency is registered."""
    user = _login_fresh_user(page, listed_district_only=True)
    yield page, user


# ── Data fixtures ─────────────────────────────────────────────────────────────

@pytest.fixture
def part_a_valid_data() -> PartAData:
    """TC-58: every mandatory field, Maharashtra head office, no branches."""
    return PartAFactory.valid_mandatory_fields()


@pytest.fixture
def part_a_future_date_data() -> PartAData:
    """TC-62: a future date forced into the read-only date box."""
    return PartAFactory.future_date()


@pytest.fixture
def part_a_invalid_date_data() -> PartAData:
    """TC-63: a date in a format other than DD/MM/YYYY."""
    return PartAFactory.invalid_date_format()


@pytest.fixture
def part_a_invalid_tan_data() -> PartAData:
    """TC-64: TAN in an incorrect format."""
    return PartAFactory.invalid_tan_format()


@pytest.fixture
def part_a_tan_typed_lowercase() -> TypedInput:
    """TC-64 step 1: lower-case TAN with separators."""
    return PartAFactory.tan_typed_lowercase()


@pytest.fixture
def part_a_invalid_gstin_data() -> PartAData:
    """TC-65: 15-character GSTIN that doesn't match the format."""
    return PartAFactory.invalid_gstin_format()


@pytest.fixture
def part_a_without_branch_offices_data() -> PartAData:
    """TC-71: all mandatory fields, no branch office."""
    return PartAFactory.without_branch_offices()


@pytest.fixture
def part_a_with_branch_offices_data() -> PartAData:
    """TC-72: all mandatory fields plus two branch offices."""
    return PartAFactory.with_branch_offices()


@pytest.fixture
def part_a_unsaved_signatory_data() -> PartAData:
    """TC-78: one unsaved value before pressing browser back."""
    return PartAFactory.unsaved_signatory()


@pytest.fixture
def part_a_session_timeout_data() -> PartAData:
    """TC-80: fields entered before the session times out."""
    return PartAFactory.session_timeout_partial()


@pytest.fixture
def part_a_outside_maharashtra_data() -> PartAData:
    """TC-427 / TC-428: head office in another state (random) plus the Primary Maharashtra Office."""
    return PartAFactory.head_office_outside_maharashtra()


@pytest.fixture
def part_a_partial_data() -> PartAData:
    """TC-429: a few fields entered without saving."""
    return PartAFactory.partial_fields_only()


@pytest.fixture
def part_a_proprietorship_data() -> PartAData:
    """TC-430: Proprietorship without incorporation details."""
    return PartAFactory.proprietorship_without_incorporation()


@pytest.fixture
def part_a_branch_premise_other_data() -> PartAData:
    """TC-431: a branch whose premise type is Other."""
    return PartAFactory.branch_premise_other()


@pytest.fixture
def part_a_pincode_out_of_range_data() -> PartAData:
    """TC-434: out-of-range then in-range Maharashtra pincode."""
    return PartAFactory.pincode_outside_maharashtra()


@pytest.fixture
def part_a_as_you_type_cases() -> list[TypedInput]:
    """TC-436: raw input per text field and what the field shows."""
    return PartAFactory.as_you_type_cases()
