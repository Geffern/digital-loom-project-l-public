"""Integration tests use isolated schemas in an explicitly configured test server."""

import os
import sqlite3
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from mass_assistant.sql.database import initialize_database


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Keep connection passwords out of pytest's fixture and driver tracebacks."""
    outcome = yield
    report = outcome.get_result()
    if not report.failed:
        return
    secrets = []
    for name in ("DATABASE_URL", "TEST_DATABASE_URL"):
        value = os.environ.get(name, "")
        password = urlsplit(value).password
        if password:
            secrets.extend((password, unquote(password)))
    rendered = str(report.longrepr)
    for secret in secrets:
        rendered = rendered.replace(secret, "[REDACTED]")
    report.longrepr = rendered
    report.sections = [
        (name, _redact(text, secrets)) for name, text in report.sections
    ]


def _redact(text, secrets):
    for secret in secrets:
        text = text.replace(secret, "[REDACTED]")
    return text


@pytest.fixture
def empty_database_url():
    server_url = os.environ.get("TEST_DATABASE_URL")
    if not server_url:
        pytest.skip("Set TEST_DATABASE_URL to run real PostgreSQL integration tests")
    schema = "test_project_l_" + uuid4().hex
    parts = urlsplit(server_url)
    settings = dict(parse_qsl(parts.query, keep_blank_values=True))
    settings["options"] = f"-c search_path={schema}"
    isolated_url = urlunsplit(parts._replace(query=urlencode(settings, quote_via=quote)))
    with psycopg.connect(server_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        yield isolated_url
    finally:
        # Only this randomly generated test schema can be removed here.
        with psycopg.connect(server_url, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def database_url(empty_database_url):
    initialize_database(empty_database_url, seed=True)
    return empty_database_url


@pytest.fixture
def signed_in(database_url):
    from mass_assistant.auth import authenticate, create_user

    email = "jordan.rivera@example.test"
    password = "Correct horse battery staple 42!"
    create_user(email, password, "R001", database_url)
    token = authenticate(email, password, database_url)
    assert token is not None
    return token


@pytest.fixture
def legacy_sqlite(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    fixtures = Path(__file__).parent / "fixtures"
    with sqlite3.connect(path) as connection:
        connection.executescript((fixtures / "sqlite_v1.sql").read_text(encoding="utf-8"))
        connection.executescript((fixtures / "seed_v1.sql").read_text(encoding="utf-8"))
        connection.execute(
            "INSERT INTO schema_migrations VALUES (?, ?)", (1, "2026-10-22T12:00:00Z")
        )
    return path
