"""Durable monitoring history: recorded before delivery, bounded, and redacted."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import SecretStr

from app.config import settings
from app.db.database import SessionLocal
from app.db.models import NotificationEvent
from app.observability import store
from app.observability.notifications import Notifier, notify, reset_notifier


@pytest.fixture()
def delivering(monkeypatch):
    """A notifier whose channel works, wired as the process notifier."""

    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr("t" * 20))
    monkeypatch.setattr(settings, "telegram_chat_id", "12345")
    sent: list[str] = []

    def sender(text: str, chat_id: str) -> bool:
        sent.append(text)
        return True

    reset_notifier(Notifier(settings, sender=sender))
    yield sent
    reset_notifier(None)


@pytest.fixture()
def silent(monkeypatch):
    """A notifier with no channel configured — the common local case."""

    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr(""))
    monkeypatch.setattr(settings, "telegram_chat_id", "")
    reset_notifier(Notifier(settings))
    yield
    reset_notifier(None)


def _rows() -> list[NotificationEvent]:
    with SessionLocal() as session:
        return session.query(NotificationEvent).order_by(NotificationEvent.id).all()


# --- recording --------------------------------------------------------------
def test_an_event_is_recorded_even_when_nothing_is_delivered(clean_db, silent):
    """The undelivered event is the interesting one, so it must still exist."""

    assert notify("engine_started", "engine one started", account="acc-1") is False

    rows = _rows()
    assert len(rows) == 1
    assert rows[0].event == "engine_started"
    assert rows[0].delivery_status == "skipped"
    assert rows[0].account_id == "acc-1"


def test_a_delivered_event_is_marked_delivered(clean_db, delivering):
    assert notify("order_submitted", "demo order submitted") is True

    row = _rows()[0]
    assert row.delivery_status == "delivered"
    assert row.delivery_channel == "telegram"
    assert row.delivered_at is not None
    assert delivering, "the channel was never asked to send"


def test_a_failing_channel_is_recorded_as_failed(clean_db, monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr("t" * 20))
    monkeypatch.setattr(settings, "telegram_chat_id", "12345")

    def broken(text: str, chat_id: str) -> bool:
        raise RuntimeError("telegram is down")

    reset_notifier(Notifier(settings, sender=broken))
    try:
        assert notify("system_exception", "boom") is False
        row = _rows()[0]
        assert row.delivery_status == "failed"
        assert "RuntimeError" in row.delivery_error
    finally:
        reset_notifier(None)


def test_severity_and_category_come_from_the_event_name(clean_db, silent):
    notify("engine_error", "engine broke")
    notify("kill_switch", "halted")
    notify("mt5_demo_verified", "verified")

    by_event = {row.event: row for row in _rows()}
    assert by_event["engine_error"].severity == "error"
    assert by_event["engine_error"].category == "engine"
    assert by_event["kill_switch"].severity == "critical"
    assert by_event["kill_switch"].category == "risk"
    assert by_event["mt5_demo_verified"].category == "broker"


def test_an_unclassified_event_is_still_recorded(clean_db, silent):
    notify("something_new", "who knows")

    row = _rows()[0]
    assert row.severity == "info"


# --- redaction --------------------------------------------------------------
def test_a_secret_in_a_field_is_redacted_before_it_is_stored(clean_db, silent):
    """Redacting on read would mean the secret was already in the database."""

    notify(
        "broker_connection_failure",
        "login failed",
        password="hunter2-should-not-survive",
        token="Bearer abcdefghijklmnopqrstuvwxyz",
    )

    stored = str(_rows()[0].fields)
    assert "hunter2-should-not-survive" not in stored
    assert "abcdefghijklmnopqrstuvwxyz" not in stored


def test_a_secret_in_the_message_is_redacted(clean_db, silent):
    notify("system_exception", "failed with api_key=supersecretvalue123")

    assert "supersecretvalue123" not in _rows()[0].message


# --- reading ----------------------------------------------------------------
def test_history_is_newest_first_and_filterable(clean_db, silent):
    notify("engine_started", "one", account="a1")
    notify("engine_error", "two", account="a2")
    notify("engine_error", "three", account="a1")

    assert [row["message"] for row in store.latest(10)] == ["three", "two", "one"]
    assert len(store.latest(10, event="engine_error")) == 2
    assert [row["message"] for row in store.latest(10, account_id="a1")] == [
        "three",
        "one",
    ]
    assert len(store.latest(10, severity="error")) == 2


def test_the_read_never_returns_more_than_the_cap(clean_db, silent):
    for index in range(8):
        notify("engine_started", f"event {index}")

    assert len(store.latest(3)) == 3


def test_the_summary_counts_severity_and_surfaces_the_window(clean_db, silent):
    notify("engine_error", "one")
    notify("engine_started", "two")

    summary = store.summarise(days=7)

    assert summary["total"] == 2
    assert summary["by_severity"]["error"] == 1
    assert summary["by_severity"]["info"] == 1
    assert summary["by_severity"]["critical"] == 0
    assert len(summary["recent"]) == 2


def test_a_broken_store_does_not_break_the_caller(monkeypatch, clean_db):
    """History is a courtesy: a database problem must not stop a trading tick."""

    def explode(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("database is gone")

    monkeypatch.setattr(store, "record", explode)

    assert notify("engine_started", "still fine") is False


# --- retention --------------------------------------------------------------
def test_retention_removes_old_events(clean_db, silent):
    notify("engine_started", "recent")
    # Backdate one row by 40 days.
    with SessionLocal() as session:
        old = NotificationEvent(
            event="engine_started",
            message="ancient",
            severity="info",
            category="engine",
            delivery_status="skipped",
            occurred_at=datetime.now(timezone.utc) - timedelta(days=40),
        )
        session.add(old)
        session.commit()

    removed = store.prune(keep_days=30, keep_max=5000)

    assert removed["removed_expired"] == 1
    assert [row["message"] for row in store.latest(10)] == ["recent"]


def test_retention_removes_the_oldest_rows_over_the_count_ceiling(clean_db, silent):
    for index in range(6):
        notify("engine_started", f"event {index}")

    removed = store.prune(keep_days=365, keep_max=2)

    assert removed["removed_overflow"] == 4
    remaining = [row["message"] for row in store.latest(10)]
    assert remaining == ["event 5", "event 4"]


def test_retention_never_touches_anything_but_notification_rows(clean_db, silent):
    """It is a monitoring ceiling, not a data-cleanup tool."""

    from app.db.models import SignalRecord

    notify("engine_started", "nothing to do with signals")
    store.prune(keep_days=365, keep_max=1)

    with SessionLocal() as session:
        # Signals are a different table and must be untouched by a prune call.
        assert session.query(SignalRecord).count() == 0
        assert session.query(NotificationEvent).count() == 1


# --- the API surface --------------------------------------------------------
def test_the_events_endpoint_returns_history(client, clean_db, silent):
    notify("engine_error", "engine two broke", account="a2")

    body = client.get("/api/notifications/events").json()

    assert body["count"] >= 1
    record = body["events"][0]
    assert record["event"] == "engine_error"
    assert record["severity"] == "error"
    assert record["category"] == "engine"
    assert record["delivery"]["status"] == "skipped"
    assert body["severities"] and body["categories"]


def test_the_events_endpoint_filters(client, clean_db, silent):
    notify("engine_started", "one", account="a1")
    notify("engine_error", "two", account="a2")

    by_event = client.get("/api/notifications/events?event=engine_error").json()
    by_account = client.get("/api/notifications/events?account_id=a1").json()

    assert by_event["count"] == 1
    assert by_event["events"][0]["message"] == "two"
    assert by_account["count"] == 1
    assert by_account["events"][0]["message"] == "one"


def test_the_events_endpoint_rejects_an_out_of_range_limit(client):
    assert client.get("/api/notifications/events?limit=0").status_code == 422
    assert client.get("/api/notifications/events?limit=9999").status_code == 422


def test_the_summary_endpoint_reports_severities(client, clean_db, silent):
    notify("engine_error", "one")

    body = client.get("/api/notifications/summary").json()

    assert body["total"] >= 1
    assert "by_severity" in body
    assert "recent" in body


def test_retention_can_be_applied_over_http(client, clean_db, silent):
    notify("engine_started", "recent")
    with SessionLocal() as session:
        session.add(
            NotificationEvent(
                event="engine_started",
                message="ancient",
                severity="info",
                category="engine",
                delivery_status="skipped",
                occurred_at=datetime.now(timezone.utc) - timedelta(days=60),
            )
        )
        session.commit()

    response = client.post("/api/notifications/retention?keep_days=30&keep_max=5000")

    assert response.status_code == 200
    assert response.json()["removed"]["removed_expired"] == 1
    remaining = client.get("/api/notifications/events").json()["events"]
    assert [row["message"] for row in remaining] == ["recent"]


def test_the_retention_ceiling_has_a_floor_so_it_cannot_be_abused(client):
    """A caller must not be able to ask "keep almost nothing" and wipe history."""

    assert client.post("/api/notifications/retention?keep_max=2").status_code == 422
    assert client.post("/api/notifications/retention?keep_days=0").status_code == 422


def test_no_endpoint_in_the_group_can_send_an_order(client):
    """The monitoring surface is not an execution surface."""

    for path in ("/api/notifications/orders", "/api/notifications/execute"):
        assert client.post(path, json={}).json()["code"] == "EXECUTION_UNAVAILABLE"
