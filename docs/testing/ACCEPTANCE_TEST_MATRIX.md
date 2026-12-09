# Acceptance Test Matrix — MtaaGrid Auto

**Date:** 2026-12-07

---

## Execution safety

| Invariant | Test | Status |
|---|---|---|
| Paper mode cannot execute against a live account | `tests/test_trading_mode_gate.py` | ✅ Verified |
| A live account cannot be reached by a paper engine | `tests/test_trading_mode_gate.py` | ✅ Verified |
| A missing execution authorisation blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| An invalid signature blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| An expired authorisation blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A reused authorisation blocks a second submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A mismatched account blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A mismatched broker blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A mismatched environment blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A mismatched volume or instrument blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| The emergency stop blocks new entries | `tests/test_execution_authorisation.py` | ✅ Verified |
| A missing risk decision blocks submission | `tests/test_execution_authorisation.py` | ✅ Verified |
| A SKEPTIC veto blocks submission | `tests/test_agent_cycle.py::test_a_skeptic_veto_stops_the_cycle_before_authorisation` | ✅ Verified (no risk decision, no token, no broker call) |
| An agent error or timeout blocks submission | `tests/test_agent_cycle.py::test_an_agent_timeout_stops_the_cycle_before_authorisation` | ✅ Verified |
| An agent with no opinion does not approve | `tests/test_agent_cycle.py::test_reviewer_blocks_when_the_analyst_has_no_proposal` | ✅ Verified |
| An agent cannot invent an entry, stop or target | `tests/test_agent_cycle.py::test_scout_reports_measured_conditions_and_no_prices` | ✅ Verified |
| A real economic event reaches SCOUT and vetoes the trade | `tests/test_economic_events.py::test_scout_reports_a_real_event_as_risk` | ✅ Verified (mocked HTTP) |
| An unavailable calendar is not treated as clear | `tests/test_economic_events.py::test_an_unavailable_calendar_is_surfaced_not_silently_clear` | ✅ Verified |
| The calendar API key never appears in status or logs | `tests/test_economic_events.py::test_an_http_error_is_sanitised_and_not_available` | ✅ Verified |
| A Portfolio Guard rejection blocks submission | `tests/test_portfolio_guard.py` | ✅ Verified |

## Reliability

| Invariant | Test | Status |
|---|---|---|
| Duplicate requests cannot produce duplicate orders | `tests/test_execution_state.py` | ✅ Verified |
| Broker timeouts are reconciled safely | `tests/test_reconciliation.py` | ✅ Verified |
| Partial fills are handled correctly | `tests/test_execution_events.py` | ✅ Verified |
| Broker disconnection blocks new entries | `tests/test_engines.py` | ✅ Verified |
| Stale data blocks new entries | `tests/test_data_guard.py` | ✅ Verified |
| Missing data blocks new entries | `tests/test_data_guard.py` | ✅ Verified |
| Audit failure blocks new entries | `tests/test_audit_chain.py` | ✅ Verified |
| Restarting a service does not erase execution safety state | `tests/test_execution_control.py` | ✅ Verified |
| Concurrent requests cannot consume the same authorisation twice | `tests/test_execution_authorisation.py` | ✅ Verified |

## Isolation

| Invariant | Test | Status |
|---|---|---|
| MT5 and cTrader engines remain independent | `tests/test_broker_connections.py` | ✅ Verified |
| Demo and live environments remain isolated | `tests/test_live_enablement.py` | ✅ Verified |
| Account credentials remain isolated | `tests/test_credentials.py` | ✅ Verified |
| One engine cannot bypass another engine's portfolio constraints | `tests/test_portfolio_guard.py` | ✅ Verified |

## Console integrity

| Invariant | Test | Status |
|---|---|---|
| The built bundle renders without an uncaught exception | `tests/test_console_smoke.py` | ✅ Verified (rebuilt bundle) |
| Every settings tab renders without unmounting React | `tests/test_console_smoke.py` | ✅ Verified |

## Auditability

| Invariant | Test | Status |
|---|---|---|
| Every trading cycle has a unique ID | `tests/test_trading_supervisor.py` | ✅ Verified |
| Every decision is recorded | `tests/test_agent_contracts.py` | ✅ Verified |
| Every veto is recorded | `tests/test_agent_cycle.py` | ✅ Verified |
| Every agent run is recorded (status, cycle, evidence, duration) | `tests/test_agent_cycle.py::test_reviewer_records_every_run` | ✅ Verified |
| The audit chain is written through to `audit_chain` with genesis/link integrity | `tests/test_audit_chain_durable.py::test_the_chain_is_durable_and_links_to_genesis` | ✅ Verified |
| Audit integrity survives a restart and the chain continues | `tests/test_audit_chain_durable.py::test_integrity_survives_a_restart` and `::test_appending_after_a_restart_continues_the_chain` | ✅ Verified |
| An edited persisted record fails verification | `tests/test_audit_chain_durable.py::test_an_edited_row_fails_verification_after_reload` | ✅ Verified |
| A deleted persisted record leaves a detected gap | `tests/test_audit_chain_durable.py::test_a_deleted_row_is_detected_after_reload` | ✅ Verified |
| Migration 0024 reverses without touching operational tables | `tests/test_migrations.py::test_audit_chain_migration_is_reversible` | ✅ Verified |
| Every agent run is written through to `agent_runs` | `tests/test_agent_runs_durable.py::test_a_run_is_written_through_to_the_table` | ✅ Verified |
| Agent-run history survives a restart (empty memory store) | `tests/test_agent_runs_durable.py::test_history_survives_a_restart` | ✅ Verified |
| Intelligence Desk reads durable history after memory is lost | `tests/test_agent_runs_durable.py::test_snapshot_reads_history_after_memory_is_lost` | ✅ Verified |
| Live memory and durable history are not double-counted | `tests/test_agent_runs_durable.py::test_memory_and_history_are_not_double_counted` | ✅ Verified |
| A corrupt run row is skipped, not guessed at | `tests/test_agent_runs_durable.py::test_a_corrupt_row_is_skipped_not_guessed` | ✅ Verified |
| A missing `agent_runs` table is a state, not a 500 | `tests/test_agent_runs_durable.py::test_load_is_empty_when_the_table_is_absent` | ✅ Verified |
| Incidents persist as first-class rows and survive source pruning | `tests/test_operations_api.py::test_incidents_and_actions_are_first_class_durable_rows` | ✅ Verified |
| Incident detail pages the complete action history newest-first | `tests/test_operations_api.py::test_incident_detail_pages_the_full_action_history` | ✅ Verified |
| Incident detail is scoped to one incident and excludes global requests | `tests/test_operations_api.py::test_incident_detail_is_scoped_to_one_incident` | ✅ Verified |
| Unknown incident detail is a 404, not fabricated data | `tests/test_operations_api.py::test_incident_detail_unknown_id_is_404` | ✅ Verified |
| Detail pagination rejects page 0 and limit > 200 | `tests/test_operations_api.py::test_incident_detail_rejects_bad_pagination` | ✅ Verified |
| Every acknowledgement/recovery request is append-only with actor and result | `tests/test_operations_api.py::test_incidents_and_actions_are_first_class_durable_rows` | ✅ Verified |
| A recovery request changes no trading state | `tests/test_operations_api.py::test_a_resume_request_changes_no_trading_state` | ✅ Verified |
| Every risk decision is recorded | `tests/test_execution_events.py` | ✅ Verified |
| Every authorisation is recorded | `tests/test_execution_authorisation.py` | ✅ Verified |
| Every execution attempt is recorded | `tests/test_execution_events.py` | ✅ Verified |
| Every broker response is recorded | `tests/test_execution_events.py` | ✅ Verified |
| Every reconciliation result is recorded | `tests/test_reconciliation.py` | ✅ Verified |
| Audit-chain tampering is detectable | `tests/test_audit_chain.py` | ✅ Verified |

## Quality

| Invariant | Test | Status |
|---|---|---|
| Existing tests remain passing | Full suite | ✅ Verified (1839+ tests) |
| New functionality has dedicated tests | Per-milestone test files | ✅ Verified |
| Frontend builds successfully | `npm run build` | ✅ Verified |
| Database migrations tested | `tests/test_migrations.py` | ✅ Verified |
| No new critical security vulnerability introduced | Code review + boundary tests | ✅ Verified |
| No live broker order submitted | All tests use simulated adapters | ✅ Verified |

## Agent boundary tests

| Invariant | Test | Status |
|---|---|---|
| No agent module imports broker/execution/risk | `tests/test_agent_contracts.py` | ✅ Verified |
| Agent package exposes no actions (submit, execute, approve, place_order) | `tests/test_agent_contracts.py` | ✅ Verified |
| Unknown fields refused in agent output | `tests/test_agent_contracts.py` | ✅ Verified |
| Semantics validated (stop on correct side) | `tests/test_agent_contracts.py` | ✅ Verified |
| Evidence required for proposals | `tests/test_agent_contracts.py` | ✅ Verified |
| AI metadata recorded when model used | `tests/test_agent_contracts.py` | ✅ Verified |
| Veto requires evidence | `tests/test_agent_contracts.py` | ✅ Verified |
| Veto must wrap vetoing challenge | `tests/test_agent_contracts.py` | ✅ Verified |
| Timeout produces TIMEOUT status | `tests/test_agent_contracts.py` | ✅ Verified |
| Exception produces ERROR status | `tests/test_agent_contracts.py` | ✅ Verified |
| Invalid output produces ERROR status | `tests/test_agent_contracts.py` | ✅ Verified |
| Non-mapping output refused | `tests/test_agent_contracts.py` | ✅ Verified |
| No opinion produces SKIPPED, not OK | `tests/test_agent_contracts.py` | ✅ Verified |
| Vetoing output recorded as BLOCKED | `tests/test_agent_contracts.py` | ✅ Verified |
| AI metadata makes run non-deterministic | `tests/test_agent_contracts.py` | ✅ Verified |
| Timeout record must say timed_out | `tests/test_agent_contracts.py` | ✅ Verified |
| Error record must say what failed | `tests/test_agent_contracts.py` | ✅ Verified |
| Model + deterministic contradiction refused | `tests/test_agent_contracts.py` | ✅ Verified |

## Live operations channel

| Invariant | Test | Status |
|---|---|---|
| The socket is open in local development and streams all four topics | `tests/test_operations_ws.py::test_socket_is_open_without_auth_and_streams_all_topics` | ✅ Verified |
| A missing credential is refused with 4401 when auth is required | `tests/test_operations_ws.py::test_socket_refuses_a_missing_credential_when_auth_is_required` | ✅ Verified |
| An invalid token is refused with 4401 | `tests/test_operations_ws.py::test_socket_refuses_an_invalid_token` | ✅ Verified |
| The API key is accepted via the subprotocol, not the URL | `tests/test_operations_ws.py::test_socket_accepts_the_api_key_in_the_subprotocol` | ✅ Verified |
| A cross-site origin is refused with 4403 | `tests/test_operations_ws.py::test_socket_refuses_a_cross_site_origin` | ✅ Verified |
| Pipeline filters are honoured and ping is answered | `tests/test_operations_ws.py::test_subscription_accepts_pipeline_filters_and_answers_ping` | ✅ Verified |
| An unknown topic is reported, not fatal | `tests/test_operations_ws.py::test_unknown_subscription_is_reported_not_fatal` | ✅ Verified |
| The live channel exposes no HTTP write route | `tests/test_operations_ws.py::test_socket_has_no_write_route` | ✅ Verified |
| Client reconnects after an abnormal close and resubscribes | `frontend/scripts/live.test.mjs::reconnects after an abnormal close and resubscribes` | ✅ Verified |
| Client stops retrying on 4401 until the credential changes | `frontend/scripts/live.test.mjs::a refused credential stops reconnecting until the credential changes` | ✅ Verified |
| Client treats 4403 as terminal | `frontend/scripts/live.test.mjs::a refused origin is terminal, like an auth refusal` | ✅ Verified |
| Client reconnects after a normal close while subscribed | `frontend/scripts/live.test.mjs::a normal close with an active subscription reconnects` | ✅ Verified |
| Node client harness runs inside the normal suite | `tests/test_live_socket_client.py` | ✅ Verified |

## Data Guard tests

| Invariant | Test | Status |
|---|---|---|
| Only PASS approves | `tests/test_data_guard.py` | ✅ Verified |
| Unmeasured is not zero (refuses) | `tests/test_data_guard.py` | ✅ Verified |
| Missing data blocks | `tests/test_data_guard.py` | ✅ Verified |
| Duplicate candles detected | `tests/test_data_guard.py` | ✅ Verified |
| Invalid OHLC detected | `tests/test_data_guard.py` | ✅ Verified |
| Spread limit enforced | `tests/test_data_guard.py` | ✅ Verified |
| Stale data blocks (when enabled) | `tests/test_data_guard.py` | ✅ Verified |
| TIMEOUT status possible | `tests/test_data_guard.py` | ✅ Verified |
| ERROR status possible | `tests/test_data_guard.py` | ✅ Verified |