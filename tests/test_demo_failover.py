import psycopg2
import pytest
from fastapi import HTTPException

from api import main


class FakeCursor:
    def __init__(self, rows=None):
        self.rows = rows or []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params=None):
        self.query = query
        self.params = params

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, rows=None):
        self.rows = rows or [{"sample": "ok"}]
        self.readonly = False
        self.closed = False

    def set_session(self, readonly=False):
        self.readonly = readonly

    def cursor(self, cursor_factory=None):
        return FakeCursor(self.rows)

    def close(self):
        self.closed = True


def configure_databases(monkeypatch):
    monkeypatch.setenv("DB_HOST", "primary-db")
    monkeypatch.setenv("DB_PORT", "5432")
    monkeypatch.setenv("DB_NAME", "eco")
    monkeypatch.setenv("DB_USER", "reader")
    monkeypatch.setenv("DB_PASSWORD", "primary-password")
    monkeypatch.setenv("DEMO_DB_HOST", "demo-postgres")
    monkeypatch.setenv("DEMO_DB_PORT", "5432")
    monkeypatch.setenv("DEMO_DB_NAME", "eco")
    monkeypatch.setenv("DEMO_DB_USER", "reader")
    monkeypatch.setenv("DEMO_DB_PASSWORD", "demo-password")


def test_reads_from_primary_first(monkeypatch):
    configure_databases(monkeypatch)
    calls = []

    def fake_connect(**config):
        calls.append(config["host"])
        return FakeConnection([{"price": 42}])

    monkeypatch.setattr(main.psycopg2, "connect", fake_connect)

    assert main.fetch_all("SELECT 42") == [{"price": 42}]
    assert calls == ["primary-db"]


def test_falls_back_to_demo_database_when_primary_fails(monkeypatch):
    configure_databases(monkeypatch)
    calls = []

    def fake_connect(**config):
        calls.append(config["host"])
        if config["host"] == "primary-db":
            raise psycopg2.OperationalError("primary is unavailable")
        return FakeConnection([{"price": 42}])

    monkeypatch.setattr(main.psycopg2, "connect", fake_connect)

    assert main.fetch_all("SELECT 42") == [{"price": 42}]
    assert calls == ["primary-db", "demo-postgres"]


def test_returns_503_when_both_databases_fail(monkeypatch):
    configure_databases(monkeypatch)

    def fake_connect(**config):
        raise psycopg2.OperationalError(f"{config['host']} is unavailable")

    monkeypatch.setattr(main.psycopg2, "connect", fake_connect)

    with pytest.raises(HTTPException) as error:
        main.fetch_all("SELECT 42")

    assert error.value.status_code == 503


def test_health_reports_demo_fallback_when_primary_is_down(monkeypatch):
    configure_databases(monkeypatch)

    def fake_connect(**config):
        if config["host"] == "primary-db":
            raise psycopg2.OperationalError("primary is unavailable")
        return FakeConnection([{"ok": 1}])

    monkeypatch.setattr(main.psycopg2, "connect", fake_connect)

    assert main.health_check() == {
        "status": "degraded",
        "active_database": "demo_fallback",
        "primary_available": False,
        "demo_fallback_configured": True,
        "demo_fallback_available": True,
    }


def test_health_returns_503_when_no_database_is_available(monkeypatch):
    configure_databases(monkeypatch)

    def fake_connect(**config):
        raise psycopg2.OperationalError("database unavailable")

    monkeypatch.setattr(main.psycopg2, "connect", fake_connect)

    with pytest.raises(HTTPException) as error:
        main.health_check()

    assert error.value.status_code == 503


def test_fallback_can_be_disabled_without_demo_host(monkeypatch):
    configure_databases(monkeypatch)
    monkeypatch.delenv("DEMO_DB_HOST")
    calls = []

    def fake_connect(**config):
        calls.append(config["host"])
        raise psycopg2.OperationalError("primary is unavailable")

    monkeypatch.setattr(main.psycopg2, "connect", fake_connect)

    with pytest.raises(HTTPException) as error:
        main.fetch_all("SELECT 42")

    assert error.value.status_code == 503
    assert calls == ["primary-db"]
