"""The engine's symbol map: the broker's ids, restricted to what we model.

A cTrader broker lists stocks, indices and CFDs beside FX. The per-account adapter
maps *application* symbols, so handing it the broker's whole list made
``get_instrument`` raise on the first foreign ticker (``Unsupported symbol
'1.XHKG'``) and no cTrader engine could start. These tests pin the restriction:
in-scope symbols keep the broker's ids, everything else is dropped, and a
configured suffix is stripped rather than becoming part of the key.
"""

from __future__ import annotations

from app.engines.factory import supported_symbol_map


def test_only_the_instruments_the_platform_models_are_kept():
    broker = {
        "EURUSD": 1,
        "GBPUSD": 2,
        "1.XHKG": 4001,
        "US500": 7001,
        "XAUUSD": 41,
        "USDJPY": 4,
    }

    #: XAUUSD is modelled (100 ounces a lot, two decimals), so its broker id is
    #: kept like any pair's. Equities and indices are still dropped: they are the
    #: tickers that made ``get_instrument`` raise and no cTrader engine start.
    assert supported_symbol_map(broker) == {
        "EURUSD": 1,
        "GBPUSD": 2,
        "USDJPY": 4,
        "XAUUSD": 41,
    }


def test_a_configured_suffix_is_stripped_to_the_application_symbol():
    broker = {"EURUSD.pro": 11, "GBPUSD.pro": 12, "NAS100.pro": 55}

    assert supported_symbol_map(broker, suffix=".pro") == {
        "EURUSD": 11,
        "GBPUSD": 12,
    }


def test_a_suffixed_foreign_symbol_is_still_dropped():
    assert supported_symbol_map({"1.XHKG.pro": 4001}, suffix=".pro") == {}


def test_names_are_compared_without_case_or_padding():
    assert supported_symbol_map({" eurusd ": 7, "GbpUsd": 8}) == {
        "EURUSD": 7,
        "GBPUSD": 8,
    }


def test_the_first_id_wins_when_a_broker_lists_one_instrument_twice():
    # A second listing must not silently move the engine to another contract.
    assert supported_symbol_map({"EURUSD": 1, "EURUSD.raw": 2}, suffix=".raw") == {
        "EURUSD": 1
    }


def test_an_empty_or_foreign_map_yields_nothing_rather_than_guessing():
    assert supported_symbol_map({}) == {}
    assert supported_symbol_map({"1.XHKG": 4001}) == {}
