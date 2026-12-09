import allure
import base64
import os
import re
import time
from datetime import datetime
from pathlib import Path

import pytest
import pytest_html
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from config import BASE_URL
from pages.dashboard_page import DashboardPage
from pages.home_page import HomePage
from pages.index_page import IndexPage
from pages.login_page import LoginPage
from pages.registration_page import RegistrationPage
from test_data.agency_registration_factory import AgencyRegistrationFactory
from utils import aio_client
from utils import failure_pages
from utils import portal_popup

# Dev's 'Portal Under Testing' pop-up covers every page — start each browser context with it marked seen.
portal_popup.install()


# ── Allure output dir ─────────────────────────────────────────────────────────
load_dotenv()
ALLURE_RESULTS_DIR = os.path.join(os.path.dirname(__file__), "reports", "allure-results")
HEADLESS = os.getenv("HEADLESS", "false").lower() == "true"
SLOW_MO = int(os.getenv("SLOW_MO", "100"))
REPORT_DIR  = os.path.join(os.path.dirname(__file__), "reports")
HTML_REPORT = os.path.join(REPORT_DIR, "report.html")

# ── Data fixture plugins ──────────────────────────────────────────────────────
# Each string is a dotted module path to a fixtures file.
# pytest discovers and registers all @pytest.fixture functions inside them
# automatically — no imports needed in test files.
pytest_plugins = [
    "fixtures.registration_fixtures",
    "fixtures.login_fixtures",
    "fixtures.dashboard_fixtures",
    "fixtures.home_fixtures",
    "fixtures.partA_fixtures",
    "fixtures.partB_fixtures",
    "fixtures.partC_fixtures",
    "fixtures.partF_fixtures",
    "fixtures.enclosures_fixtures",
    "fixtures.premises_fixtures",
    "fixtures.declaration_fixtures",
    "fixtures.preview_fixtures",
    "fixtures.payment_fixtures",
    "fixtures.agency_home_fixtures",
    "fixtures.notice_board_fixtures",
    "fixtures.contact_fixtures",
    "fixtures.forgot_password_fixtures",
    "fixtures.admin_fixtures",
    # Registered before the fixture files that import its helpers (licenses, audit log, compliance …) —
    # a plugin already imported cannot be assert-rewritten (PytestAssertRewriteWarning).
    "fixtures.drafts_fixtures",
    "fixtures.notices_fixtures",
    "fixtures.licenses_fixtures",
    "fixtures.agencies_fixtures",
    "fixtures.sessions_fixtures",
    "fixtures.admin_users_fixtures",
    "fixtures.first_appeal_fixtures",
    "fixtures.second_appeal_fixtures",
    "fixtures.notifications_fixtures",
    "fixtures.audit_log_fixtures",
    "fixtures.compliance_fixtures",
    "fixtures.district_breakup_fixtures",
    "fixtures.application_review_fixtures",
    "fixtures.compliance_map_fixtures",
    "fixtures.renewal_fixtures",
    "fixtures.certificates_fixtures",
]



# ── Allure environment file ───────────────────────────────────────────────────
def pytest_configure(config):
    os.makedirs(ALLURE_RESULTS_DIR, exist_ok=True)
    os.makedirs(REPORT_DIR, exist_ok=True)
    env_file = os.path.join(ALLURE_RESULTS_DIR, "environment.properties")
    with open(env_file, "w") as f:
        f.write(f"Base.URL={BASE_URL}\n")
        f.write(f"Browser=chromium\n")
        f.write(f"Python.Version=3.11\n")
        f.write(f"Framework=Playwright+pytest\n")
    config.addinivalue_line(
        "markers",
        "wait_before(seconds): pause for the given number of seconds before "
        "the test starts. Defaults to 60 seconds when no argument is supplied.",
    )
    config.addinivalue_line(
        "markers",
        "deprecated(reason): the test's AIO case is Deprecated. The test is skipped "
        "with the reason and no result is posted to AIO.",
    )

    # Wire up pytest-html as a self-contained single file
    # (only if the user didn't already pass --html on the CLI)
    if not config.option.__dict__.get("htmlpath"):
        config.option.htmlpath = HTML_REPORT
        config.option.self_contained_html = True


def pytest_collection_modifyitems(items):
    """Surface @aio_case keys on items so they appear in JUnit XML and are
    available to the report hook for REST upload to AIO, and skip tests
    marked @pytest.mark.deprecated."""
    for item in items:
        key = getattr(item.obj, "_aio_case_key", None)
        if key:
            item.user_properties.append(("aio_case_key", key))
        deprecated = item.get_closest_marker("deprecated")
        if deprecated:
            reason = deprecated.kwargs.get("reason") or (deprecated.args[0] if deprecated.args else "")
            item.add_marker(pytest.mark.skip(
                reason=f"Deprecated in AIO{f' ({key})' if key else ''}: {reason}".rstrip(": ")
            ))


# ── Browser lifecycle ─────────────────────────────────────────────────────────
@pytest.fixture(scope="session")
def playwright_instance():
    """The single session-wide Playwright object. Reuse this to launch
    additional browsers — never call sync_playwright() again inside a test."""
    with sync_playwright() as p:
        yield p

@pytest.fixture(scope="session")
def browser_context(playwright_instance):
    """Single browser context shared across the session.

    --deny-permission-prompts makes a headed browser deny a permission the test
    has not granted (as headless does) instead of showing a prompt that blocks
    the request — e.g. TC-479's blocked location access."""
    browser = playwright_instance.chromium.launch(
        headless=HEADLESS, slow_mo=SLOW_MO, args=["--deny-permission-prompts"]
    )
    context = browser.new_context(
        viewport={"width": 1280, "height": 800},
        accept_downloads=True,
    )
    context.set_default_timeout(30000)
    yield context
    context.close()
    browser.close()

@pytest.fixture
def second_browser(playwright_instance, request):
    """Factory for an independent second browser (separate cookies/session).
    Used by Login TC-25 to simulate the same user logging in from another machine,
    and by the Notices dual-role tests to open an agency session alongside the
    admin one. Honours the project HEADLESS / SLOW_MO settings so the second
    window is visible and its interactions are paced just like the primary
    browser. Every page open in these browsers is screenshotted if the test
    fails (utils.failure_pages). Cleans up every browser it hands out."""
    browsers = []

    def _launch():
        browser = playwright_instance.chromium.launch(headless=HEADLESS, slow_mo=SLOW_MO)
        browsers.append(browser)
        failure_pages.register_browser(request.node, browser, "second browser")
        return browser

    yield _launch

    for b in browsers:
        b.close()

@pytest.fixture(scope="function")
def page(browser_context, request):
    """Fresh page for each test function. If the test fails, this page is screenshotted, along with any tab or
    pop-up opened beside it during the test (utils.failure_pages). That holds even when the page is reached
    through request.getfixturevalue.

    Clears the shared context's cookies first, so every test starts logged out: a session an earlier test
    left open (its teardown never ran, or a login went through by mistake) makes login.php show the home
    page or dashboard instead of the form. On 08-Dec-2026 that stalled ~160 later tests on the login field."""
    browser_context.clear_cookies()
    page = browser_context.new_page()
    failure_pages.register(request.node, page)

    def on_new_page(new_page):
        failure_pages.register(request.node, new_page, "new tab")

    browser_context.on("page", on_new_page)
    yield page
    browser_context.remove_listener("page", on_new_page)
    page.close()

@pytest.fixture(autouse=True)
def pause_before(request):
    """
    Pauses before any test marked with @pytest.mark.wait_before.

    Usage — default 60-second pause:
        @pytest.mark.wait_before
        def test_something(...): ...

    Usage — custom duration:
        @pytest.mark.wait_before(30)
        def test_something(...): ...

    The pause happens during fixture setup (before the test body runs) so it
    shows up as setup time in the Allure timeline, not as test time.
    """
    marker = request.node.get_closest_marker("wait_before")
    if marker:
        # marker.args[0] if a duration was passed, otherwise default to 60
        seconds = marker.args[0] if marker.args else 60
        print(f"\n[wait_before] Pausing {seconds}s before '{request.node.name}' ...")
        time.sleep(seconds)
        print(f"[wait_before] Resuming '{request.node.name}'.")
    yield

# Page object fixtures
@pytest.fixture
def registration_page(page) -> RegistrationPage:
    """Returns a RegistrationPage instance and navigates to the form."""
    rp = RegistrationPage(page)
    rp.open()
    return rp

@pytest.fixture
def login_page(page):
    return LoginPage(page)

@pytest.fixture
def dashboard_page(page):
    return DashboardPage(page)

@pytest.fixture
def home_page(page):
    return HomePage(page)

@pytest.fixture
def index_page(page):
    return IndexPage(page)


# ── Test reporting: screenshot on failure + AIO Tests REST upload ───────────
@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report  = outcome.get_result()

    # A test skipped by a fixture (e.g. email_otp_required) never reaches the
    # "call" phase, so its setup report is the only chance to post it to AIO.
    skipped_in_setup = report.when == "setup" and report.skipped
    if report.when != "call" and not skipped_in_setup:
        return

    # ── AIO Tests: POST status for every test that carries an @aio_case key ──
    # (except deprecated tests — their AIO cases are Deprecated)
    aio_run_id = None
    case_key = next(
        (v for k, v in report.user_properties if k == "aio_case_key"), None
    )
    if case_key and not item.get_closest_marker("deprecated"):
        status = aio_client.map_status(report.outcome)
        if status:
            if report.failed:
                comment = report.longreprtext
            elif report.skipped and isinstance(report.longrepr, tuple):
                comment = report.longrepr[2]          # (path, lineno, "Skipped: <reason>")
            else:
                comment = None
            aio_run_id = aio_client.post_test_run(
                case_key,
                status,
                comment=comment,
                effort_ms=int(report.duration * 1000),
            )

    # ── On failure: screenshot each open page, attach to Allure + HTML + AIO ──
    if report.failed:
        for label, page in failure_pages.pages(item):
            try:
                png_bytes = page.screenshot()
            except Exception:
                continue    # a page that broke mid-test must not hide the failure itself
            suffix = f" ({label})" if label else ""

            # Allure attachment
            allure.attach(
                png_bytes,
                name=f"FAILED — {item.name}{suffix}",
                attachment_type=allure.attachment_type.PNG,
            )

            # pytest-html inline attachment (base64, no external file needed)
            encoded = base64.b64encode(png_bytes).decode("utf-8")
            html_img = (
                f'<div><img src="data:image/png;base64,{encoded}" '
                f'style="max-width:900px;border:1px solid #ccc;" '
                f'alt="Screenshot on failure{suffix}"/></div>'
            )
            report.extra = getattr(report, "extra", [])
            report.extra.append(pytest_html.extras.html(html_img))

            # AIO attachment — only if the status POST above gave us a run ID
            if aio_run_id is not None:
                slug = re.sub(r"[^\w-]+", "-", label).strip("-")
                aio_client.post_attachment(
                    aio_run_id,
                    png_bytes,
                    filename=f"{item.name}{'-' + slug if slug else ''}.png",
                )


def pytest_html_report_title(report):
    report.title = "MPPA One-Stop Portal — Test Run Report"
