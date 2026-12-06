"""AM-2: MT5 **on** and cTrader **on** — in demo and in live.

Amendment AM-1 made live trading *representable*. AM-2 makes it *reachable*: it
removes the four adapter-level refusals that made a production deployment
impossible to run with either broker actually on, and it moves the safety into
the places it belongs — the AM-1 conjunction, the production gate, the
per-broker transport switches, the Windows gateway's own switch and the
per-account authorisation.

These tests assert the amendment, not the implementation:

1. both brokers are constructible/ready in **both** environments;
2. every refusal that remains is the conjunction (or the environment
   declaration), never "this build only does demo";
3. a live label cannot outrun the live fact (``TRADING_MODE=live`` refuses to
   boot while a condition is missing);
4. the Windows gateway can only *refuse* a live session, never grant one;
5. a simulated record stays labelled paper even on a live deployment.

Nothing here contacts a broker: every client is a fake.
"""

from __future__ import annotations

import base64
import hashlib

import pytest
from pydantic import ValidationError

from app.broker.ctrader import CTraderNotAuthorised, CTraderReadOnlyProvider
from app.broker.mt5_connection import (
    MT5ConnectionManager,
    MT5ConnectionState,
    MT5EnvironmentRefused,
    verify_live_environment,
)
from app.config import (
    ALLOWED_TRADING_MODES,
    LIVE_ACKNOWLEDGEMENT_PHRASE,
    Settings,
)
from app.execution.authorisation import ExecutionAuthorisation
from bridge.mt5_bridge.accounts import (
    AccountSessionRequest,
    InvalidAccountRequest,
    parse_request,
)
from bridge.mt5_bridge.settings import BridgeSettings
from bridge.mt5_bridge.terminal import (
    AccountMismatch,
    LiveAccountRefused,
    MT5Terminal,
)


def _key() -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(b"am-2-test").digest()).decode()


#: Everything a staging/production deployment must already satisfy.
PRODUCTION_BASE = dict(
    _env_file=None,
    app_env="production",
    api_auth_enabled=True,
    api_key="k" * 32,
    rate_limit_enabled=True,
    security_headers_enabled=True,
    allowed_hosts="console.example.com",
    database_url="postgresql+psycopg://user:pass@localhost/mtaagrid",
    credential_encryption_key=_key(),
    cors_allowed_origins="https://console.example.com",
)

LIVE_CONDITIONS = dict(
    live_trading_enabled=True,
    execution_layer_enabled=True,
    execution_environment="live",
    live_trading_acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE,
)


def permitted(**overrides) -> Settings:
    values = dict(PRODUCTION_BASE)
    values.update(LIVE_CONDITIONS)
    values.update(overrides)
    return Settings(**values)


def production(**overrides) -> Settings:
    values = dict(PRODUCTION_BASE)
    values.update(overrides)
    return Settings(**values)


class FakeClient:
    """A gateway stand-in that reports whatever environment the test asks for."""

    def __init__(self, *, account: dict | None = None, status: dict | None = None) -> None:
        self.started: dict[str, dict] = {}
        self.stopped: list[str] = []
        self._account = account if account is not None else live_account()
        self._status = status if status is not None else self._account

    def start_session(self, account_id: str, **kwargs) -> dict:  # noqa: ANN003
        self.started[account_id] = kwargs
        return {"ok": True}

    def account(self, account_id: str) -> dict:
        return dict(self._account)

    def status(self, account_id: str) -> dict:
        return dict(self._status)

    def stop_session(self, account_id: str) -> dict:
        self.stopped.append(account_id)
        return {"ok": True}


def live_account(**overrides) -> dict:  # noqa: ANN003
    payload = {
        "login": "53012345",
        "server": "EGM Securities-Live",
        "currency": "USD",
        "balance": 5_000.0,
        "equity": 5_010.0,
        "is_demo": False,
    }
    payload.update(overrides)
    return payload


def demo_account(**overrides) -> dict:  # noqa: ANN003
    payload = dict(live_account())
    payload.update({"server": "EGM Securities-Demo", "is_demo": True})
    payload.update(overrides)
    return payload


def mt5_manager(config: Settings, client: FakeClient) -> MT5ConnectionManager:
    return MT5ConnectionManager(
        config,
        client_factory=lambda: client,
        sleep=lambda _seconds: None,
        clock=lambda: 0.0,
    )


# ---------------------------------------------------------------------------
# 1. The label may never outrun the fact
# ---------------------------------------------------------------------------


def test_live_is_a_representable_trading_mode():
    assert "live" in ALLOWED_TRADING_MODES
    assert permitted(trading_mode="live").trading_mode == "live"
    assert permitted(trading_mode="live").live_trading_permitted is True


def test_the_live_label_refuses_to_boot_without_the_conjunction():
    with pytest.raises(ValidationError) as excinfo:
        production(trading_mode="live")

    message = str(excinfo.value)
    assert "TRADING_MODE=live" in message
    # The reason names the missing condition, not a generic refusal.
    assert "LIVE_TRADING_ENABLED" in message


def test_a_simulated_record_is_still_labelled_paper_on_a_live_deployment():
    """Article 1.8 survives ``TRADING_MODE=live``: paper is paper."""

    live = permitted(trading_mode="live")
    assert live.trading_mode == "live"
    assert live.analysis_mode_label == "paper"
    assert production(trading_mode="research").analysis_mode_label == "research"


# ---------------------------------------------------------------------------
# 2. MT5 is reachable in both environments
# ---------------------------------------------------------------------------


def test_mt5_live_sessions_are_permitted_by_the_conjunction():
    manager = mt5_manager(
        permitted(mt5_enabled=True, mt5_environment="live", mt5_live_trading_enabled=True, mt5_simulated=False),
        FakeClient(),
    )

    assert manager.refusal() == ""
    manager.require_permitted()  # must not raise


def test_mt5_live_still_needs_the_connector_flag():
    """The environment says where to connect; the flag says this connector may."""

    manager = mt5_manager(
        permitted(mt5_enabled=True, mt5_environment="live", mt5_live_trading_enabled=False),
        FakeClient(),
    )

    assert "MT5_LIVE_TRADING_ENABLED" in manager.refusal()
    with pytest.raises(MT5EnvironmentRefused):
        manager.require_permitted()


def test_mt5_live_still_needs_the_deployment_conjunction():
    """Without the conjunction the deployment does not even boot with it on."""

    with pytest.raises(ValidationError) as excinfo:
        production(
            mt5_enabled=True,
            mt5_environment="live",
            mt5_live_trading_enabled=True,
            mt5_simulated=False,
        )

    assert "live trading is not permitted by this deployment" in str(excinfo.value)


def test_a_verified_live_session_reaches_live_verified():
    client = FakeClient(account=live_account())
    manager = mt5_manager(
        permitted(mt5_enabled=True, mt5_environment="live", mt5_live_trading_enabled=True, mt5_simulated=False),
        client,
    )

    manager.connect("acc-live")

    link = manager.link("acc-live")
    assert link.state == MT5ConnectionState.LIVE_VERIFIED
    assert link.verified_live is True
    assert link.verified_demo is False
    assert link.environment == "live"
    assert manager.is_connected("acc-live") is True
    # The declaration — not a hard-coded "demo" — reached the gateway.
    assert client.started["acc-live"]["environment"] == "live"


def test_a_demo_payload_on_a_live_declaration_is_refused():
    """The environment match is enforced in both directions."""

    client = FakeClient(account=demo_account())
    manager = mt5_manager(
        permitted(mt5_enabled=True, mt5_environment="live", mt5_live_trading_enabled=True, mt5_simulated=False),
        client,
    )

    with pytest.raises(MT5EnvironmentRefused):
        manager.connect("acc-live")

    assert manager.link("acc-live").state == MT5ConnectionState.ACCOUNT_UNVERIFIED
    assert client.stopped == ["acc-live"]


def test_a_live_payload_on_a_demo_declaration_is_refused():
    client = FakeClient(account=live_account())
    manager = mt5_manager(
        Settings(_env_file=None, mt5_enabled=True, mt5_environment="demo"),
        client,
    )

    with pytest.raises(MT5EnvironmentRefused):
        manager.connect("acc-demo")

    assert manager.link("acc-demo").verified_live is False


def test_the_live_verifier_is_fail_closed():
    assert verify_live_environment({"environment": "live"})[0] is True
    assert verify_live_environment({"is_demo": False})[0] is True
    assert verify_live_environment({"environment": "demo"})[0] is False
    assert verify_live_environment({"is_demo": True})[0] is False
    # An unstated environment is not evidence of either one.
    assert verify_live_environment({})[0] is False


def test_a_live_heartbeat_demotes_an_account_that_turns_into_a_demo():
    client = FakeClient(account=live_account())
    manager = mt5_manager(
        permitted(mt5_enabled=True, mt5_environment="live", mt5_live_trading_enabled=True, mt5_simulated=False),
        client,
    )
    manager.connect("acc-live")
    assert manager.link("acc-live").state == MT5ConnectionState.LIVE_VERIFIED

    client._status = demo_account()
    link = manager.heartbeat("acc-live")

    assert link["state"] == MT5ConnectionState.ACCOUNT_UNVERIFIED
    assert link["verified_live"] is False


# ---------------------------------------------------------------------------
# 3. cTrader is reachable in both environments
# ---------------------------------------------------------------------------


def ctrader_config(**overrides) -> Settings:
    """A *live-capable* deployment, because a live declaration needs one."""

    values = dict(
        ctrader_api_approved=True,
        ctrader_client_id="client-id",
        ctrader_client_secret="client-secret",
        ctrader_access_token="access-token",
        ctrader_symbol_ids="EURUSD=1",
    )
    values.update(overrides)
    return permitted(**values)


def test_ctrader_reads_work_on_a_live_declaration():
    config = ctrader_config(
        ctrader_is_demo=False,
        ctrader_host="live.ctraderapi.com",
        ctrader_execution_simulated=False,
        ctrader_execution_enabled=True,
    )

    provider = CTraderReadOnlyProvider(config)

    assert provider.name == "ctrader"
    assert provider.is_synthetic is False


def test_ctrader_reads_work_on_a_demo_declaration():
    provider = CTraderReadOnlyProvider(
        ctrader_config(ctrader_is_demo=True, ctrader_host="demo.ctraderapi.com")
    )

    assert provider.name == "ctrader"


@pytest.mark.parametrize(
    "is_demo, host",
    [(True, "live.ctraderapi.com"), (False, "demo.ctraderapi.com")],
)
def test_ctrader_reads_refuse_an_environment_mismatch(is_demo, host):
    config = ctrader_config()
    # A forged config, because Settings refuses this pair at boot.
    forged = config.model_copy(update={"ctrader_is_demo": is_demo, "ctrader_host": host})

    with pytest.raises(CTraderNotAuthorised):
        CTraderReadOnlyProvider(forged)


def test_the_ctrader_autotrade_driver_can_run_live_under_the_conjunction():
    config = permitted(
        ctrader_is_demo=False,
        ctrader_host="live.ctraderapi.com",
        ctrader_execution_enabled=True,
        ctrader_execution_simulated=False,
        ctrader_api_approved=True,
        ctrader_demo_autotrade_enabled=True,
        ctrader_client_id="client-id",
        ctrader_client_secret="client-secret",
        ctrader_access_token="access-token",
    )

    assert config.ctrader_demo_autotrade_enabled is True
    authorisation = ExecutionAuthorisation.from_settings(config)
    assert authorisation.permits_broker("ctrader") is True


def test_the_ctrader_autotrade_driver_still_needs_the_matching_environment():
    with pytest.raises(ValidationError) as excinfo:
        production(
            ctrader_is_demo=True,
            ctrader_host="demo.ctraderapi.com",
            ctrader_execution_enabled=True,
            ctrader_api_approved=True,
            ctrader_demo_autotrade_enabled=True,
            execution_environment="live",
            execution_layer_enabled=True,
            live_trading_acknowledgement=LIVE_ACKNOWLEDGEMENT_PHRASE,
        )

    assert "EXECUTION_ENVIRONMENT=demo" in str(excinfo.value)


def test_ctrader_broker_permission_follows_the_conjunction_not_the_environment():
    live = permitted(
        ctrader_is_demo=False,
        ctrader_host="live.ctraderapi.com",
        ctrader_execution_enabled=True,
        ctrader_execution_simulated=False,
        ctrader_api_approved=True,
        ctrader_client_id="client-id",
        ctrader_client_secret="client-secret",
        ctrader_access_token="access-token",
    )
    assert ExecutionAuthorisation.from_settings(live).permits_broker("ctrader") is True

    # Same approval, demo account: the demo half permits cTrader and the live
    # half is closed. What is refused is the conjunction, not the broker.
    locked = production(
        ctrader_is_demo=True,
        ctrader_host="demo.ctraderapi.com",
        ctrader_execution_enabled=True,
        ctrader_api_approved=True,
        ctrader_client_id="client-id",
        ctrader_client_secret="client-secret",
        ctrader_access_token="access-token",
        execution_layer_enabled=True,
        execution_environment="demo",
    )
    authorisation = ExecutionAuthorisation.from_settings(locked)
    assert authorisation.permits_broker("ctrader") is True
    assert authorisation.deny_reason("ctrader") == "PERMITTED"
    assert authorisation.live_allowed is False


# ---------------------------------------------------------------------------
# 4. The Windows gateway can refuse a live session, never grant one
# ---------------------------------------------------------------------------


def bridge_settings(**overrides) -> BridgeSettings:
    values = dict(
        _env_file=None,
        mt5_bridge_token="test-token-0123456789abcdef",
        mt5_bridge_symbols="EURUSD",
    )
    values.update(overrides)
    return BridgeSettings(**values)


def session_payload(**overrides) -> dict:  # noqa: ANN003
    payload = {
        "account_id": "acc-live",
        "login": "53012345",
        "password": "secret-value",
        "server": "EGM Securities-Live",
        "environment": "live",
        "live_authorised": True,
    }
    payload.update(overrides)
    return payload


def test_a_live_session_request_is_refused_unless_the_gateway_allows_it():
    with pytest.raises(InvalidAccountRequest) as excinfo:
        parse_request(session_payload(), bridge_settings())

    assert "MT5_BRIDGE_ALLOW_LIVE" in str(excinfo.value)


def test_a_live_session_request_is_accepted_when_the_gateway_allows_it():
    allowed = bridge_settings(mt5_bridge_allow_live=True)
    request = parse_request(session_payload(), allowed)

    assert request.environment == "live"
    assert request.public()["live_authorised"] is True
    assert "secret-value" not in str(request.public())
    # The declaration travels to the terminal with the credentials.
    assert request.terminal_settings(allowed).mt5_bridge_account_environment == "live"


def test_a_live_session_request_must_claim_an_authorisation():
    with pytest.raises(InvalidAccountRequest) as excinfo:
        parse_request(
            session_payload(live_authorised=False),
            bridge_settings(mt5_bridge_allow_live=True),
        )

    assert "live_authorised" in str(excinfo.value)


def test_a_demo_session_request_needs_no_live_permission():
    request = parse_request(
        session_payload(environment="demo", live_authorised=False),
        bridge_settings(),
    )

    assert request.environment == "demo"


class FakeMT5:
    """The slice of ``MetaTrader5`` the terminal reaches during connect."""

    def __init__(self, *, trade_mode: int) -> None:
        self.trade_mode = trade_mode

    def initialize(self, **_kwargs) -> bool:
        return True

    def account_info(self):
        return {
            "login": 53012345,
            "server": "EGM Securities",
            "currency": "USD",
            "trade_mode": self.trade_mode,
        }

    def shutdown(self) -> None:
        return None

    def symbol_select(self, _symbol, _enable) -> bool:  # pragma: no cover - unused
        return True


def terminal_for(environment: str, *, allow_live: bool, trade_mode: int) -> MT5Terminal:
    settings = bridge_settings(
        mt5_login="53012345",
        mt5_password="secret-value",
        mt5_server="EGM Securities",
        mt5_bridge_account_environment=environment,
        mt5_bridge_allow_live=allow_live,
    )
    return MT5Terminal(settings, module=FakeMT5(trade_mode=trade_mode))


def test_the_terminal_carries_a_live_session_when_the_host_allows_it():
    terminal = terminal_for("live", allow_live=True, trade_mode=2)  # 2 == REAL

    payload = terminal.connect()

    assert payload["is_demo"] is False
    assert payload["trade_mode"] == 2
    status = terminal.status()
    assert status["account_verified"] is True
    assert status["trade_allowed"] is True
    assert status["state"] == "connected"


def test_the_terminal_refuses_live_when_the_host_does_not_allow_it():
    terminal = terminal_for("live", allow_live=False, trade_mode=2)

    with pytest.raises(LiveAccountRefused) as excinfo:
        terminal.connect()

    assert "MT5_BRIDGE_ALLOW_LIVE" in str(excinfo.value)


def test_the_terminal_refuses_a_live_account_on_a_demo_declaration():
    terminal = terminal_for("demo", allow_live=True, trade_mode=2)

    with pytest.raises(LiveAccountRefused):
        terminal.connect()


def test_the_terminal_refuses_a_demo_account_on_a_live_declaration():
    terminal = terminal_for("live", allow_live=True, trade_mode=0)  # 0 == DEMO

    with pytest.raises(AccountMismatch):
        terminal.connect()


def test_a_live_request_never_needs_the_database():
    """Article 1.9: the gateway holds no authorisation of its own."""

    request = AccountSessionRequest.model_validate(session_payload())

    assert request.live_authorised is True
    # The model carries the claim and nothing else: no scope, no account record.
    assert set(request.model_dump()) >= {"environment", "live_authorised", "login"}
    assert "live_trading_authorised" not in request.model_dump()

# ---------------------------------------------------------------------------
# 5. Verification follows the conjunction, not a demo-only rule
# ---------------------------------------------------------------------------


def test_the_ctrader_verifier_refuses_a_live_account_the_deployment_locks():
    from app.accounts.verification import CTraderVerifier

    called: list[dict] = []

    def factory(creds, **kwargs):  # pragma: no cover - must not run
        called.append(kwargs)
        raise AssertionError("a locked live account must not open a session")

    result = CTraderVerifier(config=production(), session_factory=factory).verify(
        {"id": "acc-live", "broker": "ctrader", "environment": "live"},
        {"client_id": "c", "client_secret": "s", "access_token": "t", "account_id": "1"},
    )

    assert result.verified is False
    assert result.code == "LIVE_ACCOUNT_LOCKED"
    assert result.attempted is False
    assert called == []


def test_the_ctrader_verifier_reads_a_live_account_the_deployment_permits():
    from app.accounts.verification import CTraderVerifier
    from app.broker.ctrader_session import AccountSnapshot

    class FakeSession:
        def __init__(self, _creds, **_kwargs) -> None:
            self.closed = False

        def snapshot(self) -> AccountSnapshot:
            return AccountSnapshot(
                account_id=1,
                environment="live",
                broker="Acme FX",
                currency="USD",
                balance=1_000.0,
                equity=1_010.0,
                equity_source="balance+netUnrealizedPnL",
                margin_used=None,
                margin_free=None,
                leverage=None,
                money_digits=None,
                positions=(),
                pending_orders=(),
                symbols_count=1,
                warnings=(),
            )

        def close(self) -> None:
            self.closed = True

    result = CTraderVerifier(config=permitted(), session_factory=FakeSession).verify(
        {"id": "acc-live", "broker": "ctrader", "environment": "live"},
        {"client_id": "c", "client_secret": "s", "access_token": "t", "account_id": "1"},
    )

    assert result.verified is True
    assert result.attempted is True
    assert result.environment == "live"


def test_the_mt5_verifier_refuses_a_live_account_the_deployment_locks():
    from app.accounts.verification import MT5Verifier

    class Gateway:  # pragma: no cover - must not be called
        def start_session(self, *_args, **_kwargs):
            raise AssertionError("a locked live account must not open a session")

    config = production(mt5_bridge_url="http://gateway.local", mt5_bridge_token="t" * 16)
    result = MT5Verifier(config=config, client_factory=lambda _cfg: Gateway()).verify(
        {"id": "acc-live", "broker": "mt5", "environment": "live"},
        {"login": "1", "password": "p", "server": "s"},
    )

    assert result.verified is False
    assert result.code == "LIVE_ACCOUNT_LOCKED"
    assert result.attempted is False
