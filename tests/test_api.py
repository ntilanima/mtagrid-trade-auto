from __future__ import annotations


def test_health_reports_safe_mode(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "paper"
    assert body["live_trading_enabled"] is False
    assert body["execution_enabled"] is False
    assert body["safety"]["order_placement_available"] is False
    assert body["database"] == "ok"
    assert response.headers["X-Execution"] == "disabled"


def test_meta_lists_instruments_and_safety(client):
    from app.market_data.instruments import SUPPORTED_SYMBOLS, SUPPORTED_TIMEFRAMES

    body = client.get("/api/meta").json()
    #: The registry is the list, not a literal repeated here: adding an instrument
    #: is one edit in ``app/market_data/instruments.py``, and this test keeps
    #: asserting that the API publishes every one of them.
    assert body["symbols"] == list(SUPPORTED_SYMBOLS)
    assert body["timeframes"] == list(SUPPORTED_TIMEFRAMES)
    assert "XAUUSD" in body["symbols"]
    assert "M1" in body["timeframes"]

    #: Per-instrument facts the console formats from. Gold is 100 ounces a lot at
    #: two decimals and a 0.10 pip; a 100,000-unit default would price one lot at
    #: ~$400M and size every gold trade a thousand times too large.
    table = {row["symbol"]: row for row in body["instruments"]}
    assert table["XAUUSD"] == {
        "symbol": "XAUUSD",
        "base": "XAU",
        "quote": "USD",
        "digits": 2,
        "pip_size": 0.1,
        "contract_size": 100.0,
    }
    assert table["USDJPY"]["digits"] == 3
    assert table["EURUSD"]["contract_size"] == 100_000.0
    assert body["safety"]["simulated_only"] is True
    assert body["safety"]["live_trading_enabled"] is False


def test_gold_on_one_minute_is_served_and_labelled(client):
    """The newest instrument on the shortest frame, end to end."""

    response = client.get("/api/candles?symbol=XAUUSD&timeframe=M1&limit=120")
    assert response.status_code == 200
    body = response.json()
    assert body["symbol"] == "XAUUSD"
    assert body["timeframe"] == "M1"
    assert len(body["candles"]) == 120
    assert body["is_synthetic"] is True
    # Two decimals for gold: a five-decimal close would be a mispriced instrument.
    assert all(round(candle["close"], 2) == candle["close"] for candle in body["candles"])
    # A metal price, not a yen one.
    assert 1_000 < body["candles"][-1]["close"] < 10_000


def test_candles_are_normalised_and_labelled(client):
    response = client.get("/api/candles?symbol=EURUSD&timeframe=H1&limit=120")
    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "synthetic"
    assert body["is_synthetic"] is True
    assert len(body["candles"]) == 120
    assert {"timestamp", "open", "high", "low", "close", "volume", "source"} <= set(
        body["candles"][0]
    )
    assert body["quality"]["validation_ok"] is True


def test_invalid_symbol_returns_400(client):
    response = client.get("/api/candles?symbol=XYZUSD")
    assert response.status_code == 400
    assert "Unsupported symbol" in response.json()["detail"]


def test_indicator_endpoint_returns_snapshot_and_series(client):
    body = client.get("/api/analysis/indicators?symbol=EURUSD&timeframe=H1&limit=300").json()
    assert body["indicators"]["ema50"] is not None
    assert isinstance(body["series"], list)
    assert len(body["series"]) > 100


def test_scan_persists_research_signals(client):
    response = client.post(
        "/api/analysis/scan",
        json={"timeframe": "H1", "symbols": ["EURUSD", "GBPUSD"], "limit": 400},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["scanned"] == 2
    assert body["execution"].startswith("NONE")
    assert len(body["results"]) == 2
    for result in body["results"]:
        assert result["data"]["source"] == "synthetic"
        assert "quality" in result["data"]
        assert "risk" in result

    signals = client.get("/api/signals").json()
    assert signals["count"] >= 0


def test_backtest_endpoint_persists_run(client):
    response = client.post(
        "/api/backtests",
        json={"symbol": "EURUSD", "timeframe": "H1", "limit": 900, "spread_pips": 1.0},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["label"] == "PAPER_BACKTEST"
    assert body["data_source"] == "synthetic"
    assert body["metrics"]["bars"] == body["bars"]
    assert body["id"] > 0

    listing = client.get("/api/backtests").json()
    assert listing["count"] == 1
    detail = client.get(f"/api/backtests/{body['id']}").json()
    assert detail["metrics"] == body["metrics"]


def test_backtest_rejects_unknown_strategy(client):
    response = client.post(
        "/api/backtests",
        json={"symbol": "EURUSD", "timeframe": "H1", "limit": 400, "strategy": "nope"},
    )
    assert response.status_code == 400


def test_paper_tick_and_account(client):
    response = client.post(
        "/api/paper/tick", json={"symbol": "EURUSD", "timeframe": "H1", "limit": 400}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["label"] == "PAPER"
    assert body["account"]["simulated"] is True
    assert body["account"]["currency"] == "USD"

    account = client.get("/api/paper/account").json()
    assert account["label"] == "PAPER"
    trades = client.get("/api/paper/trades").json()
    assert trades["label"] == "PAPER"
    assert "No real money" in trades["note"]


def test_reports_and_csv_export(client):
    client.post(
        "/api/backtests", json={"symbol": "EURUSD", "timeframe": "H1", "limit": 600}
    )
    report = client.get("/api/reports/performance").json()
    assert report["backtests"]["total"] == 1
    assert report["label"] == "PAPER"

    csv_response = client.get("/api/reports/signals.csv")
    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert "symbol,timeframe,strategy" in csv_response.text


def test_ai_is_advisory_only(client):
    response = client.post(
        "/api/ai/explain", json={"symbol": "EURUSD", "timeframe": "H1", "limit": 300}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["advisory_only"] is True
    assert body["can_execute"] is False
    assert body["can_approve_trades"] is False
    assert body["is_synthetic"] is True
    assert "not financial advice" in body["disclaimer"].lower()


def test_indicators_report_provenance_freshness_and_a_read_only_contract(client):
    """The page reads these instead of re-deriving them from a single flag."""

    body = client.get(
        "/api/analysis/indicators?symbol=EURUSD&timeframe=H1&limit=300"
    ).json()

    provenance = body["provenance"]
    assert set(provenance) >= {
        "source",
        "provider",
        "provider_verified",
        "is_synthetic",
        "synced",
        "trusted",
    }
    # "trusted" is the conjunction, not a synonym for either half.
    assert provenance["trusted"] == (
        bool(provenance["provider_verified"]) and not provenance["is_synthetic"]
    )

    freshness = body["freshness"]
    assert set(freshness) >= {
        "age_minutes",
        "max_age_minutes",
        "fresh",
        "stale",
        "minutes_until_stale",
    }

    assert body["read_only"] is True
    assert body["advisory_only"] is True
    assert body["can_trade"] is False
    assert body["series_returned"] == len(body["series"])
    assert body["indicator_as_of"] == body["indicators"]["bar_time"]


def test_indicator_levels_carry_a_basis_and_a_distance(client):
    """A level must explain itself: the page used to draw these as STOP/TARGET."""

    body = client.get(
        "/api/analysis/indicators?symbol=EURUSD&timeframe=H1&limit=300"
    ).json()
    close = body["indicators"]["close"]

    for key in ("support", "resistance"):
        level = body["levels"][key]
        assert "swing pivot" in level["basis"]
        if level["price"] is None:
            continue
        assert level["distance"] == round(level["price"] - close, 6)
        assert level["side"] in ("above", "below")


def test_the_advisory_note_carries_its_own_provenance(client):
    body = client.post(
        "/api/ai/explain", json={"symbol": "EURUSD", "timeframe": "H1", "limit": 300}
    ).json()

    for key in (
        "provider",
        "provider_verified",
        "stale",
        "bar_age_minutes",
        "max_age_minutes",
        "bars",
        "generated_at",
    ):
        assert key in body, key
    assert body["bars"] > 0


def test_execution_paths_are_blocked(client):
    for path in ("/api/orders", "/api/live/execute", "/api/paper/orders", "/api/funding"):
        response = client.get(path)
        assert response.status_code == 403, path
        assert response.json()["code"] == "EXECUTION_UNAVAILABLE"


def test_dashboard_is_served(client):
    # "/" opens the operator console when it is built; the single-file dashboard
    # is always served at /dashboard.
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert "MtaaGrid Auto" in response.text
    assert "LIVE TRADING DISABLED" in response.text


def test_favicon_does_not_404(client):
    """A missing icon must not add console noise that hides real JS errors."""

    response = client.get("/favicon.ico")
    assert response.status_code == 204


# --- audit regressions: status mapping, balances, account isolation ------
def test_meta_exposes_separate_paper_and_backtest_balances(client):
    from app.config import settings

    account = client.get("/api/meta").json()["account"]
    assert account["currency"] == settings.account_currency
    assert account["paper_starting_balance"] == settings.paper_starting_balance
    assert account["backtest_starting_balance"] == settings.resolved_backtest_starting_balance
    assert account["backtest_starting_balance_source"].startswith("config:")
    assert account["risk_per_trade_pct"] == settings.risk_per_trade_pct
    assert account["risk_budget_per_trade"] == settings.risk_budget_per_trade


def test_scan_reports_no_signal_rather_than_signal_present(client):
    from app.config import settings

    body = client.post(
        "/api/analysis/scan", json={"timeframe": "H1", "limit": 400}
    ).json()

    assert body["scanned"] == len(body["results"]) == len(settings.symbol_list)
    #: A row with no data carries no risk verdict and is counted separately: it is
    #: never folded into approved/blocked to keep the arithmetic tidy.
    assert body["failed"] == sum(1 for item in body["results"] if item.get("error"))
    assert (
        body["no_signal"] + body["blocked"] + body["approved"]
        == body["scanned"] - body["failed"]
    )
    assert body["signals"] == sum(1 for item in body["results"] if item["signal"])

    for result in body["results"]:
        risk = result["risk"]
        if risk is None:
            assert result["error"], "a row without a risk verdict must say why"
            assert result["signal"] is None
            continue
        assert risk["status"] in {"APPROVED", "BLOCKED", "NO_SIGNAL"}
        assert risk["display_code"] != "SIGNAL_PRESENT"
        if result["signal"] is None:
            assert risk["status"] == "NO_SIGNAL"
            assert risk["display_code"] == "NO_SIGNAL"
            assert risk["approved"] is False
        else:
            assert risk["status"] in {"APPROVED", "BLOCKED"}


def test_backtest_uses_the_configured_balance_and_reports_agree(client):
    from app.config import settings

    body = client.post(
        "/api/backtests", json={"symbol": "EURUSD", "timeframe": "H1", "limit": 900}
    ).json()

    metrics = body["metrics"]
    assert body["starting_balance"] == settings.resolved_backtest_starting_balance
    assert body["starting_balance_source"] == "config"
    assert metrics["starting_balance"] == body["starting_balance"]
    assert metrics["return_pct"] == round(
        100.0 * metrics["net_profit"] / body["starting_balance"], 2
    )
    assert round(metrics["starting_balance"] + metrics["net_profit"], 2) == round(
        metrics["final_balance"], 2
    )
    assert body["paper_account_modified"] is False

    # The same numbers come back from the persisted run.
    stored = client.get(f"/api/backtests/{body['id']}").json()
    assert stored["starting_balance"] == body["starting_balance"]
    assert stored["starting_balance_source"] == "config"
    assert stored["metrics"] == metrics


def test_backtest_respects_the_configured_risk_budget(client):
    from app.config import settings

    body = client.post(
        "/api/backtests", json={"symbol": "EURUSD", "timeframe": "H1", "limit": 900}
    ).json()
    metrics = body["metrics"]

    budget = round(settings.resolved_backtest_starting_balance * settings.risk_per_trade_pct / 100.0, 2)
    assert metrics["risk_budget_per_trade"] == budget
    assert metrics["risk_budget_breaches"] == 0
    if metrics["largest_planned_loss"] is not None:
        # The budget is a percentage of *current* equity, so it grows (and
        # shrinks) with the account: comparing the largest planned loss with the
        # starting-balance budget asserts the wrong thing. The exact invariant
        # is the ratio of planned loss to the budget that applied at that trade,
        # which is what a breach is counted on.
        assert metrics["max_planned_loss_ratio"] <= 1.0
        assert metrics["largest_planned_loss"] <= budget * 1.5  # sanity bound
        assert metrics["max_planned_loss_ratio"] <= 1.0 + 1e-9


def test_backtest_cannot_modify_the_paper_account(client):
    before = client.get("/api/paper/account").json()
    client.post("/api/backtests", json={"symbol": "EURUSD", "timeframe": "H1", "limit": 900})
    client.post("/api/backtests", json={"symbol": "GBPUSD", "timeframe": "H1", "limit": 900})
    after = client.get("/api/paper/account").json()

    assert after["id"] == before["id"]
    assert after["balance"] == before["balance"]
    assert after["starting_balance"] == before["starting_balance"]
    assert after["equity"] == before["equity"]
    assert after["ledger"] == "paper_accounts/paper_positions/paper_trades"
    assert after["backtests_affect_this_balance"] is False


def test_backtest_ledger_is_separate_from_the_paper_ledger(client, session):
    from app.db.models import BacktestRun, BacktestTrade, PaperAccount, PaperTrade

    client.get("/api/paper/account")  # create the paper account first
    paper_before = [
        (row.id, row.balance, row.starting_balance)
        for row in session.query(PaperAccount).all()
    ]
    paper_trades_before = session.query(PaperTrade).count()
    assert paper_before

    client.post("/api/backtests", json={"symbol": "EURUSD", "timeframe": "H1", "limit": 900})

    assert session.query(BacktestRun).count() == 1
    assert session.query(BacktestTrade).count() >= 1
    assert session.query(PaperTrade).count() == paper_trades_before
    paper_after = [
        (row.id, row.balance, row.starting_balance)
        for row in session.query(PaperAccount).all()
    ]
    assert paper_after == paper_before


def test_dashboard_no_longer_hard_codes_the_backtest_balance(client):
    html = client.get("/dashboard").text
    assert 'id="btBalance"' in html
    assert 'value="10000"' not in html
    assert "backtest_starting_balance" in html
    # The configured value is the default and is only overridden on purpose, so
    # the report's starting_balance_source stays truthful.
    assert "state.backtestBalanceDefault" in html
    assert "requested !== state.backtestBalanceDefault" in html
    assert "gateBadge" in html
    assert 'status === "NO_SIGNAL"' in html


def test_a_synthetic_backtest_is_labelled_synthetic_even_when_real_bars_are_stored(client):
    """``get_candles`` reads storage first, so an explicit synthetic run must not be served
    genuine stored bars under a synthetic label (or the reverse)."""

    # Seed genuine-looking storage first by running a deployment-default backtest.
    client.post("/api/backtests", json={"symbol": "EURUSD", "timeframe": "H1", "limit": 600})

    body = client.post(
        "/api/backtests",
        json={
            "symbol": "EURUSD",
            "timeframe": "H1",
            "limit": 400,
            "source": "synthetic",
        },
    ).json()

    assert body["data_source"] == "synthetic"
    assert body["bars"] <= 400


def test_a_broker_only_backtest_refuses_rather_than_substituting(client, monkeypatch):
    """This deployment is configured for synthetic data; 'broker' must be a promise."""

    from app.config import settings

    monkeypatch.setattr(settings, "market_data_provider", "synthetic")

    response = client.post(
        "/api/backtests",
        json={"symbol": "EURUSD", "timeframe": "H1", "limit": 400, "source": "broker"},
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "NO_GENUINE_SOURCE"
    assert "simulated" in detail["message"]


def test_an_unknown_data_source_is_rejected(client):
    response = client.post(
        "/api/backtests",
        json={"symbol": "EURUSD", "timeframe": "H1", "limit": 400, "source": "csv"},
    )

    assert response.status_code == 422


def test_the_deployment_default_still_follows_the_configured_provider(client):
    body = client.post(
        "/api/backtests",
        json={"symbol": "EURUSD", "timeframe": "H1", "limit": 400, "source": "deployment"},
    ).json()

    assert body["data_source"] in {"synthetic", "ctrader"}


def test_a_backtest_reads_the_account_it_is_given(client, monkeypatch):
    """"Source: MT5 / cTrader / paper" means *whose bars*, and an account reads its own feed.

    The route is exercised with a stand-in account feed so the assertion is about the wiring
    (which source wins, and what the run is labelled) rather than about a live broker session.
    """

    from types import SimpleNamespace

    import pandas as pd

    from app.api import routes_research
    from app.market_data.synthetic import generate_synthetic_candles

    seen = {}

    def fake_bundle(session, config, account_id, symbol, timeframe, limit=400):
        seen["account_id"] = account_id
        frame = generate_synthetic_candles(symbol, timeframe, limit=limit)
        #: Label it as that account's broker would, so the run's data_source proves where
        #: the frame came from.
        frame["source"] = "mt5"
        return SimpleNamespace(frame=frame, is_synthetic=False, account_id=account_id)

    monkeypatch.setattr(routes_research, "account_bundle", fake_bundle)

    body = client.post(
        "/api/backtests",
        json={
            "symbol": "EURUSD",
            "timeframe": "H1",
            "limit": 300,
            "account_id": "acct-1",
            "source": "synthetic",
        },
    ).json()

    assert seen["account_id"] == "acct-1"
    assert body["data_source"] == "mt5", "the run must be labelled with the account's broker"
    assert body["bars"] <= 300


def test_an_unknown_account_is_refused_by_name(client):
    response = client.post(
        "/api/backtests",
        json={"symbol": "EURUSD", "timeframe": "H1", "limit": 300, "account_id": "nope"},
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "ACCOUNT_NOT_FOUND"


def test_status_reports_the_session_policy_the_gate_uses(client):
    """The Economic Calendar page reads this instead of inventing events."""

    session = client.get("/api/status").json()["session"]

    assert {
        "enforced",
        "allowed",
        "reason",
        "weekday_name",
        "weekend_now",
        "block_weekend",
        "trading_days",
        "window",
        "sessions",
        "next_open",
        "note",
    } <= set(session)
    assert len(session["sessions"]) == 4
    assert all(isinstance(item["open_now"], bool) for item in session["sessions"])
    assert all(item["window"].endswith("UTC") for item in session["sessions"])
    if not session["enforced"]:
        # The shipped default: nothing is filtered, and the page must say so rather than
        # let a configured weekend block look active.
        assert session["allowed"] is True
        assert "disabled" in session["note"]
        assert session["next_open"] is None


def test_an_enforced_filter_blocks_the_weekend_and_names_the_next_open(monkeypatch):
    from datetime import datetime, timezone

    from app.api import routes_system
    from app.runtime_config.schema import SessionSettings
    from app.runtime_config.service import runtime

    policy = SessionSettings(enforce=True, block_weekend=True, trading_days=[0, 1, 2, 3, 4])
    monkeypatch.setattr(runtime, "sessions", lambda: policy)

    saturday = datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc)
    view = routes_system.session_view(saturday)

    assert view["allowed"] is False
    assert view["reason"] == "weekend"
    assert view["weekend_now"] is True
    assert view["next_open"] is not None
    # The policy is asked rather than re-derived: the answer must be Monday.
    assert datetime.fromisoformat(view["next_open"]).weekday() == 0
    assert "enforced" in view["note"]


def test_status_reports_the_runtime_pause_that_blocks_orders(client):
    """``restrictions.paused`` refuses every submission with EXECUTION_PAUSED.

    It was set to true in this deployment and no page in the console said so: an operator could
    read READY on Automated Trading and be refused. The status payload now carries it, the shell
    shows a chip, and the cycle/ticket controls are withdrawn with the reason.
    """

    from app.runtime_config.service import runtime

    restrictions = client.get("/api/status").json()["restrictions"]

    assert restrictions["available"] is True
    assert restrictions["paused"] == bool(runtime.execution_paused())
    assert "EXECUTION_PAUSED" in restrictions["note"] or "No runtime restriction" in restrictions["note"]
