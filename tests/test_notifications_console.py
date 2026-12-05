"""The Notifications page must show the server's log, not an invention.

It used to offer a browser-local inbox: an "Add test" button that appended a row to React
state, persisted nothing and sent nothing — while `/api/notifications/events` held hundreds of
real events with their delivery outcomes. A list that exists in one tab looks like history, so
this guard keeps it from coming back.
"""

from __future__ import annotations

from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "frontend" / "src" / "pages" / "Notifications.jsx"


def source() -> str:
    assert PAGE.is_file(), f"page missing at {PAGE}"
    return PAGE.read_text(encoding="utf-8")


def test_the_page_reads_the_recorded_events_endpoint():
    page = source()

    assert "endpoints.notificationEvents(" in page
    # Delivery outcome is per event, and a skipped or failed send must stay visible.
    assert "row.delivery?.status" in page
    assert "row.delivery?.error" in page


def test_the_preview_uses_the_server_template():
    page = source()

    assert "endpoints.notificationPreview(" in page
    assert "preview.text" in page


def test_no_client_side_inbox_is_offered():
    page = source()

    for forbidden in ("setInbox", "Local console inbox", "Add test", "no message was sent"):
        assert forbidden not in page, f"the page reintroduced a local inbox: {forbidden}"


def test_the_page_still_says_it_cannot_act():
    page = source()

    assert "no command channel" in page.lower()
