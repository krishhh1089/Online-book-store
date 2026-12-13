"""Shared pytest fixtures for isolated DB, rate-limiter reset, and test client."""

import re
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.database import create_db_engine, get_db, init_db
from app.main import app
from app.security import rate_limiter
from app.seed import hash_password, seed_database


ADMIN_TEST_PASSWORD = "TestTemplePassword!2026"


def extract_csrf(html: str) -> str:
    """Extract the hidden csrf_token value from an HTML form response."""
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None, "Expected csrf_token hidden input in HTML"
    return match.group(1)


@pytest.fixture()
def test_env(tmp_path):
    """Create an isolated SQLite database and upload directory for each test."""
    rate_limiter.reset()

    db_file = tmp_path / "test_store.db"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    settings = get_settings()
    orig_hash = settings.admin_password_hash
    orig_user = settings.admin_username
    orig_upload = settings.upload_dir

    settings.admin_username = "admin"
    settings.admin_password_hash = hash_password(ADMIN_TEST_PASSWORD)
    settings.upload_dir = str(upload_dir)

    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(
        bind=engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )

    with SessionFactory() as db:
        seed_database(db)

    def override_get_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    yield {
        "engine": engine,
        "session_factory": SessionFactory,
        "upload_dir": upload_dir,
        "db_file": db_file,
    }

    app.dependency_overrides.clear()
    rate_limiter.reset()
    settings.admin_password_hash = orig_hash
    settings.admin_username = orig_user
    settings.upload_dir = orig_upload
    engine.dispose()


@pytest.fixture()
def client(test_env):
    """Return a FastAPI TestClient wired to the isolated test database."""
    with TestClient(app) as test_client:
        yield test_client
