/**
 * Broker vocabulary shared by every panel that reports execution state.
 *
 * The backend already answers in one vocabulary (the ``state`` field of
 * ``BrokerAdapter.health()``, documented in docs/MT5_BRIDGE.md §4). Mapping it
 * privately in each page is how two panels end up describing the same adapter
 * differently, so the mapping lives here once and is imported.
 */

//: How each adapter state reads to an operator. "healthy" is only ever true
//: for a connected adapter whose account the broker verified as demo.
export const BROKER_STATE_TONES = {
  connected: 'success',
  authenticated: 'warning',
  simulated: 'warning',
  disconnected: 'neutral',
  not_configured: 'neutral',
  unknown: 'warning',
  bridge_unreachable: 'danger',
  terminal_unavailable: 'danger',
  not_authenticated: 'danger',
  live_account_refused: 'danger',
  account_mismatch: 'danger',
  unavailable: 'danger',
};

export function brokerStateTone(state) {
  return BROKER_STATE_TONES[state] || 'warning';
}

export function brokerStateLabel(state) {
  if (!state) return 'UNKNOWN';
  return String(state).replace(/_/g, ' ').toUpperCase();
}

//: ``BROKER_ROUTING`` is the setting; this is how it reads. ``hybrid`` does not
//: mean "both brokers trade" — that needs ``HYBRID_DUAL_EXECUTION`` as well, so
//: the label never implies a second order on its own.
export const ROUTING_LABELS = {
  mt5_only: 'MT5 only',
  ctrader_only: 'cTrader only',
  hybrid: 'Hybrid (MT5 + cTrader)',
};

export function routingLabel(routing) {
  if (!routing) return 'routing unknown';
  return ROUTING_LABELS[routing] || String(routing);
}

//: The brokers the engine can route to, in display order.
export const ROUTABLE_BROKERS = ['mt5', 'ctrader'];

export const BROKER_DISPLAY_NAMES = {
  mt5: 'MetaTrader 5',
  ctrader: 'cTrader',
};

/**
 * What one broker is actually allowed to do right now.
 *
 * ``routed``, ``permitted`` and ``connected`` are independent: ``mt5_only`` routing leaves
 * cTrader permitted-but-unrouted, and a permitted adapter with no session cannot send
 * anything either. A panel that showed only "permitted" would promise an order the engine
 * would never send — which is exactly what happened here: both brokers read
 * **ORDERS PERMITTED: DEMO ONLY** while both said **Not connected · STANDBY** an inch above.
 */
export function describeBrokerPermission(permission, { connected = true } = {}) {
  if (!permission) {
    return { label: 'NOT CONFIGURED', tone: 'neutral', effective: false };
  }
  if (!permission.routed) {
    return { label: 'NOT ROUTED', tone: 'neutral', effective: false };
  }
  if (permission.effective) {
    if (!connected) {
      return { label: 'PERMITTED · NO SESSION', tone: 'neutral', effective: false };
    }
    return { label: 'DEMO ONLY', tone: 'warning', effective: true };
  }
  return { label: permission.reason || 'NOT PERMITTED', tone: 'neutral', effective: false };
}
