"""Tests run against a dedicated PostgreSQL database (HG_TEST_DATABASE_URL), rebuilt and seeded once per session."""
import os
import tempfile

os.environ.setdefault("HG_ENV", "development")  # V23: the server default is production (fail closed)

from app.core.config import Settings  # noqa: E402

_settings = Settings()
os.environ["HG_DATABASE_URL"] = _settings.test_database_url
os.environ["HG_STORAGE_DIR"] = tempfile.mkdtemp(prefix="hg-test-uploads-")
# The suite must never depend on a payment gateway. `server/.env` carries real Toss TEST credentials so the
# running product can take a real test payment (V16, REPORT §135); a test run that inherited them would make
# every purchase in the suite a network call to a third party, and would make the suite's result depend on
# that third party being up. The one file that cares — tests/test_v16_payments.py — turns Toss back on for
# itself and hands it a stub.
os.environ["HG_PAYMENT_PROVIDER"] = "demo"
# V22: one TestClient address runs ~450 tests; the limiter tests set the scale back to 1 for themselves.
os.environ["HG_RATELIMIT_SCALE"] = "1000"
# The persona logins below are session-scoped: one access token per persona serves the whole run. With the product's
# 15-minute token a run slower than 15 minutes (a loaded CI host, a randomised order) failed every later test that used
# one with 401 — a result decided by wall-clock time, not by the code. Long enough for any run; nothing in the suite
# depends on the production lifetime.
os.environ["HG_ACCESS_TOKEN_MINUTES"] = "720"
# V34: no catalogue bootstrap thread or weekly-refresh scheduler inside the suite (tests drive them explicitly).
os.environ["HG_CATALOG_BOOTSTRAP_ON_START"] = "0"
os.environ["HG_CATALOG_SCHEDULER_ENABLED"] = "0"
os.environ["HG_CATALOG_LINK_CHECKS_ENABLED"] = "0"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.core.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.seed.fixtures import FIXTURE_PASSWORD as PASSWORD  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def seeded_db():
    assert "test" in str(engine.url), "Refusing to run tests against a non-test database"
    from app.seed import fixtures
    from app.seed import run as seed

    seed.reset(engine)
    fixtures.main()  # reference data + the synthetic test layer (refuses a non-test database)
    _test_fixture_guides()
    _clone_database(engine.url.database, _PRISTINE)  # the seeded state every test module starts from
    yield
    _drop_database(_PRISTINE)


# Test isolation. The application commits through its own sessions (API requests, services, jobs), so a test cannot be
# wrapped in a transaction that is rolled back afterwards. Without a reset, everything a module writes — registered
# students, paid orders, agency assignments that fill a team's case capacity, deactivated members — stays in the shared
# database and changes what later modules see (e.g. the assignment engine placing a student with a different team once
# earlier modules have filled Lotus Bridge to capacity). So the freshly seeded database is kept as a PostgreSQL template
# and the test database is re-created from it after every module: each module starts from exactly the seeded state,
# whatever ran before it and in whatever order.
_PRISTINE = f"{engine.url.database}_pristine"
assert "test" in _PRISTINE


def _admin():
    from sqlalchemy import create_engine

    return create_engine(engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT")


def _drop_database(name: str) -> None:
    from sqlalchemy import text

    assert "test" in name
    admin = _admin()
    try:
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()


def _clone_database(source: str, target: str) -> None:
    """`target` := an exact copy of `source`. Every connection to either is closed first (CREATE DATABASE … TEMPLATE needs
    the template idle; the pool reconnects on next use — `pool_pre_ping`)."""
    from sqlalchemy import text

    assert "test" in source and "test" in target
    engine.dispose()
    admin = _admin()
    try:
        with admin.connect() as c:
            c.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN (:a, :b) AND pid <> pg_backend_pid()"),
                      {"a": source, "b": target})
            c.execute(text(f'DROP DATABASE IF EXISTS "{target}" WITH (FORCE)'))
            c.execute(text(f'CREATE DATABASE "{target}" TEMPLATE "{source}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="module", autouse=True)
def _module_starts_from_seeded_state(seeded_db):
    """Torn down after the module's own fixtures (it is set up before them), so their clean-up runs first."""
    yield
    _clone_database(_PRISTINE, engine.url.database)


def _test_fixture_guides() -> None:
    from scripts.v27_test_fixture_guides import build

    build()


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


def login(client, email: str, client_name: str) -> dict:
    r = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD, "client": client_name})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(scope="session")
def student(client):
    return login(client, "student@demo.hangyul.kr", "student")


@pytest.fixture(scope="session")
def lotus_counselor(client):
    return login(client, "counselor@lotus.demo.hangyul.kr", "agency")


@pytest.fixture(scope="session")
def silk_manager(client):
    return login(client, "manager@silk.demo.hangyul.kr", "agency")


@pytest.fixture(scope="session")
def pnu_admin(client):
    return login(client, "admin@pusan.univ.demo.hangyul.kr", "university")


@pytest.fixture(scope="session")
def skku_admin(client):
    return login(client, "admin@sungkyunkwan.univ.demo.hangyul.kr", "university")


@pytest.fixture
def db():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()
