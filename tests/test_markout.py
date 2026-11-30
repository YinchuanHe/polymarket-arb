import math

from pmarb.markout import normalize, summarise, trade_markouts


def trade(ts, side, outcome_index, price, size=10):
    return {"timestamp": ts, "side": side, "outcome_index": outcome_index, "price": price, "size": size}


def test_no_trades_are_expressed_in_yes_terms():
    rows = normalize([trade(5, "BUY", 1, 0.30), trade(1, "SELL", 0, 0.60)])
    assert rows[0][:3] == (1, 0.60, -1)
    ts, price, direction, shares, cash = rows[1]
    assert (ts, direction, shares) == (5, -1, 10)  # buying NO is selling YES
    assert math.isclose(price, 0.70) and math.isclose(cash, 3.0)


def test_maker_keeps_the_spread_when_the_midpoint_holds():
    # Midpoint 0.50 throughout; taker buys YES at 0.52 -> maker earns 2c a share and keeps it.
    mids = [(0, 0.50), (60, 0.50), (400, 0.50)]
    (f,) = trade_markouts(normalize([trade(100, "BUY", 0, 0.52)]), mids, 10_000, {"h": 300})
    assert math.isclose(f["spread"], 0.2) and math.isclose(f["pnl"]["h"], 0.2)


def test_maker_loses_when_the_midpoint_runs_through_the_fill():
    # Same fill, but the midpoint jumps to 0.60 -> spread earned 2c, final result -8c a share.
    mids = [(0, 0.50), (60, 0.50), (200, 0.60)]
    (f,) = trade_markouts(normalize([trade(100, "BUY", 0, 0.52)]), mids, 10_000, {"h": 300})
    assert math.isclose(f["spread"], 0.2) and math.isclose(f["pnl"]["h"], -0.8)


def test_tape_reference_and_tail_prices():
    # Against the tape the maker is marked to the next print (0.56), not the midpoint (0.55).
    mids = [(0, 0.50), (200, 0.55)]
    rows = normalize([trade(100, "BUY", 0, 0.52), trade(150, "BUY", 0, 0.56, size=1), trade(160, "BUY", 0, 0.99)])
    fills = trade_markouts(rows, mids, 10_000, {"h": 300})
    assert len(fills) == 2  # the 0.99 fill is outside the price band
    assert math.isclose(fills[0]["pnl"]["h"], 10 * (0.52 - 0.55))
    assert math.isclose(fills[0]["tape"]["h"], 10 * (0.52 - 0.99))
    assert fills[1]["off_mid"] and not fills[0]["off_mid"]


def test_unfinished_horizons_and_missing_midpoints():
    mids = [(50, 0.50), (950, 0.55)]
    fills = trade_markouts(normalize([trade(10, "BUY", 0, 0.5), trade(100, "BUY", 0, 0.5), trade(900, "BUY", 0, 0.6)]), mids, 1000, {"h": 300})
    assert len(fills) == 2  # the fill at t=10 has no midpoint before it
    assert fills[0]["pnl"]["h"] is not None and fills[1]["pnl"]["h"] is None
    assert summarise(fills, {"h": 300})["h"]["n"] == 1
