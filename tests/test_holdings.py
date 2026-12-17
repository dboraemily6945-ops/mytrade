import pytest

from mytrade.holdings import HoldingsError, Trade, replay, value


def T(date, side, qty, price, name="TIGER 200", ticker="102110", cat="국내ETF", created=None):
    return Trade(date, created or date + "T00:00:00Z", name, ticker, side, qty, price, cat)


def test_buy_adds_quantity_and_weighted_average():
    h = replay([T("2026-09-01", "매수", 5, 113089), T("2026-10-06", "매수", 2, 111885)])
    assert len(h) == 1
    assert h[0].qty == 7
    assert h[0].avg_price == pytest.approx((5 * 113089 + 2 * 111885) / 7)


def test_new_ticker_adds_row():
    h = replay([T("2026-09-01", "매수", 5, 100), T("2026-09-01", "매수", 3, 50, "ACE", "367380")])
    assert {x.ticker for x in h} == {"102110", "367380"}


def test_sell_reduces_quantity_and_keeps_avg_price():
    h = replay([T("2026-09-01", "매수", 10, 100), T("2026-09-02", "매도", 4, 150)])
    assert h[0].qty == 6
    assert h[0].avg_price == 100


def test_sell_to_zero_removes_row():
    h = replay([T("2026-09-01", "매수", 5, 100), T("2026-09-02", "매도", 5, 120)])
    assert h == []


def test_rebuy_after_full_sell_starts_fresh_average():
    h = replay([
        T("2026-09-01", "매수", 5, 100),
        T("2026-09-02", "매도", 5, 120),
        T("2026-09-03", "매수", 2, 90),
    ])
    assert (h[0].qty, h[0].avg_price) == (2, 90)


def test_order_is_by_date_not_input_order():
    h = replay([T("2026-09-02", "매도", 5, 120), T("2026-09-01", "매수", 5, 100)])
    assert h == []


def test_oversell_raises():
    with pytest.raises(HoldingsError):
        replay([T("2026-09-01", "매수", 1, 100), T("2026-09-02", "매도", 2, 100)])


def test_valuation():
    h = replay([T("2026-09-01", "매수", 10, 100)])[0]
    v = value(h, 94)
    assert (v.value, v.profit, v.rate) == (940, -60, -0.06)


def test_summary_rate_is_profit_over_total_cost():
    from mytrade.sync import summarize

    a = replay([T("2026-09-01", "매수", 10, 100)])[0]
    b = replay([T("2026-09-01", "매수", 5, 200, "B", "000002")])[0]
    s = summarize([value(a, 90), value(b, 220)])
    assert s.total_value == 900 + 1100
    assert s.total_profit == 2000 - 2000 + 0 + (-100 + 100)
    assert s.total_rate == 0
    s2 = summarize([value(a, 80), value(b, 200)])
    assert s2.total_profit == -200 and s2.total_rate == pytest.approx(-200 / 2000)
