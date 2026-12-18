import csv
import glob
import io
import inspect
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "f" / "screener"))
import positions
import strategy_screen as ss

CFG = ss.settings_with_defaults(None)
CFG20 = ss.settings_with_defaults({"swing_min_days": 20, "swing_max_days": 20})  # short fixtures: a fixed 20-session hold


def sessions(n, start=date(2025, 1, 6)):
    days, day = [], start
    while len(days) < n:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def make_bars(rows, ticker="TEST", start=date(2025, 1, 6)):
    """rows: (open, high, low, close, volume)."""
    o, h, l, c, v = (list(map(float, x)) for x in zip(*rows))
    return ss.Bars(ticker, sessions(len(rows), start), o, h, l, c, v)


def uptrend(n, start=100.0, slope=0.5, volume=1_000_000):
    rows = []
    for i in range(n):
        close = start + slope * i
        rows.append((close - 0.2, close + 1, close - 1, close, volume))
    return rows


def pullback_rows():
    rows = uptrend(290)
    close = rows[-1][3]
    for _ in range(6):  # quiet pullback toward EMA20
        close -= 1.6
        rows.append((close + 0.8, close + 1, close - 1, close, 700_000))
    rows.append((close, close + 2.9, close - 0.6, close + 2.8, 1_200_000))  # bullish reversal bar
    return rows


def breakout_rows():
    rows = uptrend(240, slope=0.35)
    for j in range(60):  # rising base under resistance at 190
        close = min(183 + 0.08 * j + 3.5 * math.sin(j * 0.7), 188.5)
        high = 190.0 if j in (15, 35, 52) else min(close + 1.5, 189.0)
        rows.append((close - 0.3, high, close - 1.5, close, 1_000_000))
    rows.append((188.5, 192.0, 188.3, 191.6, 3_000_000))  # breakout on volume
    return rows


def downtrend(n, start=300.0, slope=-0.5, volume=1_000_000):
    rows = []
    for i in range(n):
        close = start + slope * i
        rows.append((close + 0.2, close + 1, close - 1, close, volume))
    return rows


def rally_rows(steps=(1.1, 0.9, 1.0, 1.2)):
    rows = downtrend(290)
    close = rows[-1][3]
    for _ in range(3):  # leg down to the rally low
        close -= 1.5
        rows.append((close + 1.2, close + 1.4, close - 0.6, close, 1_200_000))
    for step in steps:  # quiet rally back toward EMA20
        close += step
        rows.append((close - 0.7, close + 0.6, close - 0.9, close, 700_000))
    rows.append((close + 0.5, close + 2.6, close - 1.8, close - 1.6, 1_300_000))  # rejection bar
    return rows


def breakdown_rows(last=(201.5, 201.7, 198.0, 198.4, 3_000_000)):
    rows = downtrend(240, 330, -0.5)
    for j in range(60):  # base above support at 200
        close = max(207 - 0.05 * j - 3.5 * math.sin(j * 0.7), 201.5)
        low = 200.0 if j in (15, 35, 52) else max(close - 1.5, 201.0)
        rows.append((close + 0.3, close + 1.5, low, close, 1_000_000))
    rows.append(last)  # breakdown on volume
    return rows


def squeeze_rows(last=(183.0, 187.0, 182.6, 186.4, 3_500_000)):
    rows = downtrend(240, 300, -0.5)
    for j in range(60):  # base around 181 after a long fall
        close = 181 + 1.5 * math.sin(j * 0.6)
        rows.append((close - 0.2, close + 1.0, close - 1.0, close, 1_000_000))
    rows.append(last)  # gap up, breakout above the 20-day high on 3.5x volume
    return rows


def run(evaluator, rows, cfg=CFG, benchmarks=None, sector_etf=None):
    bars = make_bars(rows)
    assert ss.quality_problems(bars, bars.dates, cfg) == []
    series = ss.compute(bars, benchmarks or {}, cfg)
    series["sector_etf"] = sector_etf
    return evaluator(bars, series, len(bars) - 1, cfg)


def failed(result):
    return [c["name"] for c in result["checks"] if not c["passed"]]


# ---------------------------------------------------------------- indicators


def test_sma():
    assert ss.sma([1, 2, 3, 4, 5], 3) == [None, None, 2, 3, 4]


def test_ema_is_seeded_with_sma_then_recursive():
    out = ss.ema([1, 2, 3, 4], 3)
    assert out[:2] == [None, None] and out[2] == 2
    assert out[3] == pytest.approx(4 * 0.5 + 2 * 0.5)


def test_atr_wilder_by_hand():
    high, low, close = [10, 11, 12, 11], [9, 9, 10, 8], [9.5, 10.5, 11, 9]
    # true ranges from bar 1: max(2, 1.5, 0.5)=2, max(2, 1.5, 0.5)=2, max(3, 0, 3)=3
    out = ss.atr(high, low, close, 2)
    assert out[:2] == [None, None]
    assert out[2] == pytest.approx(2.0) and out[3] == pytest.approx((2.0 * 1 + 3) / 2)


def test_rsi_by_hand():
    assert ss.rsi([1, 2, 3, 4], 2)[2:] == [100.0, 100.0]
    out = ss.rsi([10, 11, 10, 11, 10], 2)
    # gains 1,0,1,0 losses 0,1,0,1 -> first averages 0.5/0.5, then 0.75/0.25 (gain), then 0.375/0.625
    assert out[2] == pytest.approx(50) and out[3] == pytest.approx(75) and out[4] == pytest.approx(37.5)


def test_prior_mean_excludes_current_bar():
    assert ss.prior_mean([1, 2, 3, 100], 2) == [None, None, 1.5, 2.5]


def test_relative_strength_aligns_by_date_and_handles_gaps():
    bars = make_bars([(1, 1, 1, c, 1) for c in (10, 11, 12, 13)])
    bench = {bars.dates[0]: 100, bars.dates[1]: 100, bars.dates[3]: 110}
    line, change = ss.relative_strength(bars, bench, 2)
    assert line == [0.1, 0.11, None, pytest.approx(13 / 110)]
    assert change[2] is None and change[3] == pytest.approx((13 / 110) / 0.11 - 1)


# ---------------------------------------------------------------- no look-ahead


def test_indicators_are_causal():
    rows = pullback_rows()
    full = make_bars(rows)
    bench = {d: 100 + i for i, d in enumerate(full.dates)}
    whole = ss.compute(full, {"QQQ": bench}, CFG)
    for m in (60, 200, 280, len(rows) - 1):
        part = ss.compute(full.head(m), {"QQQ": bench}, CFG)
        for key, values in part.items():
            assert values == whole[key][:m], key


@pytest.mark.parametrize("evaluator, rows", [(ss.evaluate_pullback, pullback_rows), (ss.evaluate_breakout, breakout_rows)])
def test_signal_ignores_future_bars(evaluator, rows):
    rows = rows()
    t = len(rows) - 1
    future = [(1, 500, 0.5, 400, 9e9), (400, 401, 1, 2, 1)]
    for extra in ([], future):
        bars = make_bars(rows + extra)
        result = evaluator(bars, ss.compute(bars, {}, CFG), t, CFG)
        if not extra:
            expected = result
    assert result == expected and expected["qualified"]


def test_completed_bars_drops_todays_partial_bar():
    bars = make_bars(uptrend(5), start=date(2026, 11, 12))
    assert bars.dates[-1] == date(2026, 11, 18)
    morning = datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc)  # 10:00 New York
    after_close = datetime(2026, 11, 18, 21, 25, tzinfo=timezone.utc)  # 16:25 New York
    just_before = datetime(2026, 11, 18, 21, 15, tzinfo=timezone.utc)  # 16:15 New York
    assert ss.completed_bars(bars, morning).dates[-1] == date(2026, 11, 17)
    assert ss.completed_bars(bars, just_before).dates[-1] == date(2026, 11, 17)
    assert ss.completed_bars(bars, after_close) is bars
    assert ss.completed_bars(bars, datetime(2026, 11, 21, 12, tzinfo=timezone.utc)) is bars


@pytest.mark.parametrize("utc, hour", [
    (datetime(2026, 3, 8, 6, 59, tzinfo=timezone.utc), 1),  # before DST starts
    (datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc), 3),  # DST starts 02:00 -> 03:00
    (datetime(2026, 7, 1, 20, 0, tzinfo=timezone.utc), 16),
    (datetime(2026, 11, 1, 5, 59, tzinfo=timezone.utc), 1),
    (datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc), 1),  # DST ends 02:00 -> 01:00
    (datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc), 16),
])
def test_new_york_time(utc, hour):
    assert ss.new_york_time(utc).hour == hour


# ---------------------------------------------------------------- data quality


def test_quality_accepts_clean_data():
    bars = make_bars(uptrend(300))
    assert ss.quality_problems(bars, bars.dates, CFG) == []


def test_quality_rejects_short_history():
    assert ss.quality_problems(make_bars(uptrend(100)), [], CFG) == ["only 100 daily bars, need 260"]


@pytest.mark.parametrize("index, row, message", [
    (10, (1, 2, 0.5, math.nan, 5), "missing or invalid"),
    (150, (100, 99, 98, 100, 5), "inconsistent high/low"),
    (200, (0, 1, 0, 1, 5), "missing or invalid"),
])
def test_quality_rejects_bad_bars_anywhere(index, row, message):
    rows = uptrend(300)
    rows[index] = row
    bars = make_bars(rows)
    assert message in ss.quality_problems(bars, bars.dates, CFG)[0]


def test_quality_rejects_stale_and_gappy_data():
    bars = make_bars(uptrend(300))
    calendar = bars.dates + sessions(2, bars.dates[-1] + timedelta(days=1))
    assert "older than the last session" in ss.quality_problems(bars, calendar, CFG)[0]
    gappy = make_bars(uptrend(300))
    for i in (-10, -20, -30):
        del gappy.dates[i], gappy.open[i], gappy.high[i], gappy.low[i], gappy.close[i], gappy.volume[i]
    assert "3 sessions missing" in ss.quality_problems(gappy, bars.dates, CFG)[0]


def test_quality_rejects_zero_volume_days():
    rows = uptrend(300)
    for i in (-1, -5, -9):
        rows[i] = rows[i][:4] + (0,)
    bars = make_bars(rows)
    assert ss.quality_problems(bars, bars.dates, CFG) == ["3 days without volume in the last 50"]


# ---------------------------------------------------------------- fetching


def chart(ticker="AAPL", n=3):
    stamps = [int(datetime(2026, 11, 16 + i, 14, tzinfo=timezone.utc).timestamp()) for i in range(n)]
    return {"ticker": ticker, "date": stamps, "open": [1.0] * n, "high": [2.0] * n, "low": [0.5] * n, "close": [1.5] * n, "volume": [10] * n}


def test_parse_chart():
    bars = ss.parse_chart(chart(), "AAPL")
    assert bars.dates == [date(2026, 11, 16), date(2026, 11, 17), date(2026, 11, 18)] and bars.close == [1.5] * 3


@pytest.mark.parametrize("change, message", [
    ({"ticker": "MSFT"}, "another ticker"),
    ({"close": [1.0]}, "uneven"),
    ({"date": [3, 2, 1]}, "strictly increasing"),
])
def test_parse_chart_rejects_bad_payloads(change, message):
    with pytest.raises(ValueError, match=message):
        ss.parse_chart({**chart(), **change}, "AAPL")


def test_fetch_bars_retries_rate_limits(monkeypatch):
    calls, sleeps = [], []

    class Response:
        def __init__(self, status):
            self.status_code = status

        def raise_for_status(self):
            assert self.status_code == 200

        def json(self):
            return chart()

    def get(url, params, headers, timeout):
        calls.append(params)
        return Response(429 if len(calls) < 3 else 200)

    monkeypatch.setattr(ss.requests, "get", get)
    monkeypatch.setattr(ss.time, "sleep", sleeps.append)
    assert len(ss.fetch_bars("AAPL", 300)) == 3
    assert sleeps == [1, 2] and calls[0] == {"instrument": "stock", "ticker": "AAPL", "timeframe": "d", "barsCount": 300}


# ---------------------------------------------------------------- strategies


def test_pullback_qualifies_with_levels_and_reasons():
    result = run(ss.evaluate_pullback, pullback_rows())
    assert failed(result) == [] and result["qualified"]
    levels = result["levels"]
    assert levels["entry"] > levels["stop"] and levels["target"] > levels["entry"]
    assert levels["reward_risk"] >= CFG["pullback_min_rr"]
    assert {c["name"] for c in result["checks"]} >= {"uptrend", "ema50_rising", "pullback_depth", "ema_touch", "holds_ema50", "reversal_bar"}
    assert all(c["detail"] for c in result["checks"])
    assert 0 <= result["score"] <= 100 and sum(s["points"] for s in result["scoring"]) == 100


def test_pullback_without_reversal_bar_is_rejected():
    rows = pullback_rows()
    o, h, l, c, v = rows[-1]
    rows[-1] = (c, c + 0.2, c - 3, c - 2.5, v)  # closes down
    result = run(ss.evaluate_pullback, rows)
    assert not result["qualified"] and "reversal_bar" in failed(result) and result["score"] is None


def test_pullback_needs_an_uptrend():
    rows = [(200 - 0.4 * i + 0.2, 201 - 0.4 * i, 199 - 0.4 * i, 200 - 0.4 * i, 1e6) for i in range(300)]
    assert {"uptrend", "ema50_rising"} <= set(failed(run(ss.evaluate_pullback, rows)))


def test_breakout_qualifies_with_levels_and_reasons():
    result = run(ss.evaluate_breakout, breakout_rows())
    assert failed(result) == [] and result["qualified"]
    levels = result["levels"]
    assert levels["resistance"] == 190 and levels["entry"] == 191.6 and levels["stop"] < 188.3
    assert levels["reward_risk"] >= CFG["breakout_min_rr"]
    assert result["indicators"]["rel_volume"] >= 1.5
    assert sum(s["points"] for s in result["scoring"]) == 100


def _with_beta(evaluator, rows, beta, cfg=CFG):
    bars = make_bars(rows)
    series = ss.compute(bars, {}, cfg)
    series["sector_etf"] = None
    series["beta"] = [beta] * len(bars)
    return evaluator(bars, series, len(bars) - 1, cfg)


@pytest.mark.parametrize("evaluator,rows", [(ss.evaluate_pullback, pullback_rows), (ss.evaluate_breakout, breakout_rows)])
def test_high_beta_widens_the_long_stop(evaluator, rows):
    base = _with_beta(evaluator, rows(), 1.0)
    wide = _with_beta(evaluator, rows(), 2.0)
    atr14 = wide["indicators"]["atr14"]
    assert base["qualified"] and wide["qualified"] and "base_stop" not in base["levels"]
    b, w = base["levels"], wide["levels"]
    assert w["entry"] == b["entry"] and w["target"] == b["target"] and w["base_stop"] == b["stop"]
    assert w["stop_buffer_atr"] == 1.0 and w["stop"] == round(b["stop"] - 1.0 * atr14, 2)
    assert w["risk_per_share"] > b["risk_per_share"] and w["reward_risk"] < b["reward_risk"]
    assert [c["name"] for c in wide["checks"]] == [c["name"] for c in base["checks"]]  # qualification uses the rule's stop
    off = _with_beta(evaluator, rows(), 2.0, ss.settings_with_defaults({"high_beta_stop_atr": 0}))
    assert off["levels"] == b
    assert _with_beta(evaluator, rows(), 1.29)["levels"] == b and _with_beta(evaluator, rows(), None)["levels"] == b


def test_low_beta_breakout_targets_2r():
    base = _with_beta(ss.evaluate_breakout, breakout_rows(), 1.0)
    low = _with_beta(ss.evaluate_breakout, breakout_rows(), 0.53)
    b, lv = base["levels"], low["levels"]
    assert base["qualified"] and low["qualified"] and b["target_source"] == "measured move" and "measured_target" not in b
    assert lv["entry"] == b["entry"] and lv["stop"] == b["stop"] and lv["measured_target"] == b["target"]
    assert lv["target"] == round(b["entry"] + 2 * (b["entry"] - b["stop"]), 2) < b["target"] and lv["reward_risk"] == 2.0
    assert lv["target_source"] == "2R (beta 0.53 below 1)"
    assert low["checks"] == base["checks"]  # qualification still uses the measured move
    off = _with_beta(ss.evaluate_breakout, breakout_rows(), 0.53, ss.settings_with_defaults({"breakout_low_beta_target_r": 0}))
    assert off["levels"] == b
    three = _with_beta(ss.evaluate_breakout, breakout_rows(), 0.9, ss.settings_with_defaults({"breakout_low_beta_target_r": 3}))
    assert three["levels"]["reward_risk"] == 3.0
    q = {"ticker": "DIS", "strategy": "breakout", "direction": "long", "action": "watch", "regime": "neutral", "beta": 0.53,
         "holding_days": 45, "time_exit": "2027-01-27", "levels": lv, "indicators": {}, "scoring": []}
    assert f"target {lv['target']} (2R (beta 0.53 below 1); the measured move {b['target']} is rarely reached)" in ss.recommendation(q)


def test_market_context_uses_bars_up_to_each_date():
    market = make_bars(uptrend(120, 100, 1.0), "QQQ")
    sector = make_bars(uptrend(400, 50, 0.5), "XLK", start=date(2024, 3, 25))
    dates = market.dates
    ctx = ss.market_context(dates, market, sector)
    assert ctx["market_change_21"][20] is None and ctx["market_change_21"][119] == pytest.approx(219 / 198 - 1)
    assert ctx["market_above_ema50"][119] is True and ctx["sector_uptrend"][119] is True
    j = sector.dates.index(dates[119])
    assert ctx["sector_vs_market_63"][119] == pytest.approx(sector.close[j] / sector.close[j - 63] - 219 / 156)
    early = ss.market_context(dates[:60], market.head(60), sector)
    assert all(early[k] == ctx[k][:60] for k in ctx)  # no look-ahead
    assert ss.market_context(dates, None) == {k: [None] * len(dates) for k in ctx}


def test_breakout_scores_market_and_volume():
    rows = breakout_rows()
    bars = make_bars(rows)
    series = ss.compute(bars, {}, CFG)
    series["sector_etf"] = "XLK"
    n = len(bars)
    series.update({"market_above_ema50": [True] * n, "market_change_21": [0.01] * n, "sector_uptrend": [True] * n,
                   "sector_vs_market_63": [0.02] * n})
    result = ss.evaluate_breakout(bars, series, n - 1, CFG)
    earned = {x["name"]: x["earned"] for x in result["scoring"]}
    assert sum(x["points"] for x in result["scoring"]) == 100
    assert earned["market_above_ema50"] == 13 and earned["market_not_hot"] == 9 and earned["sector_uptrend"] == 8
    assert earned["strong_volume"] == 12 and earned["strong_close"] == 15  # 3.0x volume, close at the top of the range
    hot = {**series, "market_change_21": [0.05] * n, "market_above_ema50": [False] * n}
    earned = {x["name"]: x["earned"] for x in ss.evaluate_breakout(bars, hot, n - 1, CFG)["scoring"]}
    assert earned["market_not_hot"] == 0 and earned["market_above_ema50"] == 0


def test_pullback_scores_beta_and_range():
    high = _with_beta(ss.evaluate_pullback, pullback_rows(), 1.25)
    low = _with_beta(ss.evaluate_pullback, pullback_rows(), 1.0)
    assert {x["name"]: x["earned"] for x in high["scoring"]}["high_beta"] == 30
    assert {x["name"]: x["earned"] for x in low["scoring"]}["high_beta"] == 0 and high["score"] == low["score"] + 30
    assert {x["name"] for x in high["scoring"]} == {"outperforms_sector", "high_beta", "wide_range", "closes_above_prior_high"}


def test_recommendation_says_what_why_and_the_plan():
    q = {"ticker": "ABC", "strategy": "breakout", "direction": "long", "action": "long", "regime": "bullish", "beta": 1.6,
         "holding_days": 37, "time_exit": "2026-01-30", "sector_trend": "up", "sector_etf": "XLK",
         "levels": {"entry": 100.0, "stop": 92.0, "base_stop": 96.0, "stop_buffer_atr": 0.8, "target": 120.0, "reward_risk": 2.5,
                    "resistance": 99.0},
         "indicators": {"rel_volume": 2.4},
         "scoring": [{"name": "strong_volume", "points": 20, "earned": 20, "detail": "relative volume 2.40"},
                     {"name": "tight_base", "points": 10, "earned": 0, "detail": "x"},
                     {"name": "outperforms_market", "points": 15, "earned": 15, "detail": "+8.0% vs QQQ"}]}
    text = ss.recommendation(q)
    assert text.startswith("ABC: PROPOSED LONG breakout (first choice in a bull market")
    assert "fresh close above the 99.0 resistance on 2.4x average volume" in text
    assert "strong volume (relative volume 2.40); stronger than the market (+8.0% vs QQQ)" in text and "tight base" not in text
    assert "stop 92.0 (0.8 ATR below the rule's 96.0 because beta is 1.6), target 120.0, reward/risk 2.5" in text
    assert "exit by 2026-01-30 (37 sessions)" in text
    watch = ss.recommendation({**q, "action": "watch", "sector_trend": "down"})
    assert "WATCH ONLY, sector ETF XLK trending down" in watch
    assert "WATCH ONLY, market neutral" in ss.recommendation({**q, "action": "watch", "regime": "neutral", "sector_trend": None})
    assert "NO TRADE, market bearish" in ss.recommendation({**q, "action": "no_trade", "regime": "bearish"})


def test_breakout_without_volume_is_rejected():
    rows = breakout_rows()
    rows[-1] = rows[-1][:4] + (1_000_000,)
    assert failed(run(ss.evaluate_breakout, rows)) == ["volume"]


@pytest.mark.parametrize("tail", [
    [(188.5, 189.5, 188.3, 189.2, 3_000_000)],
    breakout_rows()[-1:] + [(191.6, 193, 191, 192.5, 3_000_000)],
], ids=["below-resistance", "second-day-above"])
def test_breakout_must_be_fresh(tail):
    assert "fresh_breakout" in failed(run(ss.evaluate_breakout, breakout_rows()[:-1] + tail))


def test_resistance_counts_separate_tests():
    rows = [(1, h, 0.5, 1, 1) for h in (5, 10, 9.8, 5, 5, 9.9, 5, 10, 5, 5)]
    level, age, touches, low = ss.resistance(make_bars(rows), 10, 10, 0.5)
    assert (level, age, touches, low) == (10, 3, 3, 0.5)


# ---------------------------------------------------------------- squeeze


def test_squeeze_price_trigger_qualifies():
    rows = squeeze_rows()
    result = run(ss.evaluate_squeeze, rows)
    assert result["qualified"], failed(result)
    assert result["direction"] == "long" and ss.ENTRY_TYPES["squeeze"] == "open"
    levels, atr14 = result["levels"], result["indicators"]["atr14"]
    assert levels["entry"] == 186.4 and levels["stop"] == round(182.6 - 0.2 * atr14, 2) and levels["reward_risk"] == 2.0
    assert levels["breakout_level"] == round(max(r[1] for r in rows[-21:-1]), 2)
    assert sum(x["points"] for x in result["scoring"]) == 60  # the other 40 come from short interest, live only
    earned = {x["name"]: x["earned"] for x in result["scoring"]}
    assert set(earned) == {"market_not_hot", "outperforms_sector", "strong_rs", "outperforms_market", "sector_uptrend", "sector_beats_market"}
    assert result["score"] == 0  # no market or sector data in this fixture
    assert result["indicators"]["low_vs_52w_high"] < -0.2


@pytest.mark.parametrize("last, check", [
    ((183.0, 187.0, 182.6, 186.4, 1_500_000), "volume"),
    ((181.0, 183.2, 180.0, 182.5, 3_500_000), "range_breakout"),
    ((183.0, 187.0, 182.0, 183.8, 3_500_000), "strong_close"),
    ((183.0, 194.0, 182.6, 193.5, 3_500_000), "not_extended"),
])
def test_squeeze_rejections(last, check):
    assert check in failed(run(ss.evaluate_squeeze, squeeze_rows(last)))


def test_squeeze_needs_price_above_the_emas():
    rows = downtrend(301, 300, -0.5)
    o, h, l, c, v = rows[-1]
    rows[-1] = (o, max(r[1] for r in rows[-21:-1]) + 1, l, max(r[1] for r in rows[-21:-1]) + 0.9, 5_000_000)
    assert "above_emas" in failed(run(ss.evaluate_squeeze, rows))


def squeeze_signal():
    return run(ss.evaluate_squeeze, squeeze_rows())


def test_squeeze_checks_add_short_interest():
    as_of = date(2026, 11, 17)
    signal = squeeze_signal()
    warnings = ss.squeeze_checks(signal, {"short_float": 0.31, "short_ratio": 6.5, "earnings": as_of + timedelta(days=4),
                                          "earnings_text": "Nov 21 AMC"}, as_of, CFG)
    assert signal["qualified"] and signal["score"] == 40 and sum(x["points"] for x in signal["scoring"]) == 100
    assert warnings == ["earnings Nov 21 AMC in 4 days: gap risk both ways", "short float 31.0%, 6.5 days to cover"]
    low = squeeze_signal()
    ss.squeeze_checks(low, {"short_float": 0.08, "short_ratio": 9.0, "earnings": None, "earnings_text": None}, as_of, CFG)
    assert not low["qualified"] and low["score"] is None and failed(low) == ["short_interest"]
    unknown = squeeze_signal()
    ss.squeeze_checks(unknown, None, as_of, CFG)
    assert not unknown["qualified"] and "quote page not loaded" in unknown["checks"][-1]["detail"]


def test_squeeze_actions_and_horizon():
    assert ss.action_for("long", "bearish", None, "squeeze") == "countertrend_watch"
    assert ss.action_for("long", "bearish", None, "breakout") == "no_trade"
    assert ss.action_for("long", "bullish", "down", "squeeze") == "watch" and ss.action_for("long", "bullish", "up", "squeeze") == "long"
    assert ss.STRATEGY_GROUPS["long"] == ("pullback", "breakout", "squeeze") and ss.STRATEGY_GROUPS["both"] == ("pullback", "breakout")


# ---------------------------------------------------------------- SHORT strategies


def test_rally_rejection_qualifies_with_short_levels():
    rows = rally_rows()
    result = run(ss.evaluate_rally_rejection, rows)
    assert result["qualified"], failed(result)
    assert result["direction"] == "short" and result["strategy"] == "rally_rejection"
    levels, atr14 = result["levels"], result["indicators"]["atr14"]
    assert levels["entry"] == round(rows[-1][2] - 0.01, 2)
    assert levels["stop"] == round(max(r[1] for r in rows[-3:]) + 0.2 * atr14, 2)
    assert levels["stop"] > levels["entry"] > levels["target"] and levels["reward_risk"] >= 1.5
    assert levels["target_source"].startswith("2R")
    scores = {s["name"]: s["earned"] for s in result["scoring"]}
    assert set(scores) == {"underperforms_market", "underperforms_sector", "rsi_turning_down", "rally_volume_dry_up",
                           "rejection_volume", "upper_wick", "below_sma200", "failed_reclaim"}
    assert sum(s["points"] for s in result["scoring"]) == 100 and result["score"] == 55


@pytest.mark.parametrize("steps, check", [
    ((0.2, 0.2, 3.8, 0.2), "rally_not_a_spike"),
    ((0.1, 0.1, 0.1, 0.1), "rally_size"),
    ((1.6, -0.4, -0.4, 1.4), "rally_participation"),
])
def test_rally_rejection_needs_a_real_rally(steps, check):
    assert check in failed(run(ss.evaluate_rally_rejection, rally_rows(steps)))


def test_rally_rejection_rejects_a_two_bar_pop():
    rows = rally_rows()[:-5]
    close = rows[-1][3]
    rows += [(close + 0.1, close + 0.3, close - 3.0, close - 2.8, 1_000_000)]  # new low one bar before the signal...
    close -= 2.8
    rows += [(close, close + 3.6, close - 0.2, close + 3.4, 900_000), (close + 3.5, close + 5.0, close + 1.0, close + 1.2, 1_300_000)]
    assert "rally_duration" in failed(run(ss.evaluate_rally_rejection, rows))


def test_rally_rejection_needs_downtrend_resistance_and_bearish_bar():
    up = run(ss.evaluate_rally_rejection, pullback_rows())
    assert "downtrend" in failed(up)
    rows = rally_rows()
    o, h, l, c, v = rows[-1]
    green = rows[:-1] + [(l + 0.2, h, l, h - 0.2, v)]
    assert "bearish_bar" in failed(run(ss.evaluate_rally_rejection, green))
    reclaimed = rally_rows((2.5, 2.5, 2.5, 2.5))  # closes back above EMA20 and never reaches EMA50
    assert failed(run(ss.evaluate_rally_rejection, reclaimed)) == ["resistance_rejection"]


def test_rally_rejection_flags_gaps_inside_the_rally():
    rows = rally_rows()
    o, h, l, c, v = rows[-3]
    gap_open = rows[-4][1] + 4
    rows[-3] = (gap_open, gap_open + 0.5, min(l, c - 0.5), c, v)  # opens far above the previous high, closes back down
    assert any("gap up" in n for n in run(ss.evaluate_rally_rejection, rows)["notes"])


def test_breakdown_qualifies_with_short_levels():
    rows = breakdown_rows()
    result = run(ss.evaluate_breakdown, rows)
    assert result["qualified"], failed(result)
    levels, atr14 = result["levels"], result["indicators"]["atr14"]
    assert levels["support"] == 200.0 and levels["entry"] == 197.99
    assert levels["stop"] == round(max(rows[-1][1], 200.0) + 0.5 * atr14, 2)
    assert levels["reward_risk"] >= 2 and result["score"] == 75
    assert sum(s["points"] for s in result["scoring"]) == 100
    assert result["indicators"]["ema20_distance_atr"] > 0 and result["indicators"]["rel_volume"] == 3.0


@pytest.mark.parametrize("last, check", [
    ((201.5, 201.7, 192.0, 192.2, 3_000_000), "not_extended"),
    ((201.5, 202.5, 199.0, 202.0, 3_000_000), "fresh_breakdown"),
    ((199.0, 201.0, 198.5, 199.8, 3_000_000), "bearish_bar"),
])
def test_breakdown_rejections(last, check):
    assert check in failed(run(ss.evaluate_breakdown, breakdown_rows(last)))


def test_breakdown_needs_price_below_ema50_and_short_liquidity():
    assert "below_ema50" in failed(run(ss.evaluate_breakdown, breakout_rows()))
    thin = [(o, h, l, c, 50_000) for o, h, l, c, _ in breakdown_rows()]
    assert {"liquidity"} <= set(failed(run(ss.evaluate_breakdown, thin)))
    assert "liquidity" not in failed(run(ss.evaluate_pullback, [(o, h, l, c, 60_000) for o, h, l, c, _ in pullback_rows()]))


def test_support_mirrors_resistance():
    rows = [(10, 11, 9, 10, 1), (10, 11, 9.1, 10, 1), (10, 12, 8, 10, 1), (10, 11, 9.5, 10, 1), (10, 11, 8.2, 10, 1), (10, 11, 9.5, 10, 1)]
    level, age, touches, high = ss.support(make_bars(rows), 6, 6, 0.5)
    assert (level, age, touches, high) == (8, 4, 2, 12)


def test_next_support_uses_confirmed_swing_lows_only():
    rows = downtrend(260, 200, 0.0)
    rows[240] = (200, 201, 190, 200, 1)  # swing low at 190, confirmed 5 bars later
    bars = make_bars(rows)
    series = ss.compute(bars, {}, CFG)
    assert ss.next_support(bars, series, 259, 196.0, 2.0, 1.0) == (190.1, "swing-low support 190.00 + 0.1 ATR")
    target, source = ss.next_support(bars, series, 244, 196.0, 2.0, 1.0)  # not confirmed yet at t = 244
    assert target == 192.0 and source.startswith("2R")
    assert ss.next_support(bars, series, 259, 196.0, 1.0, 1.0)[1].startswith("2R")  # 6R away: beyond 3R
    assert ss.next_support(bars, series, 259, 191.0, 2.0, 1.0)[1].startswith("2R")  # less than 1R below the entry


def short_signal(entry=10.0, stop=11.0, target=8.0, strategy="rally_rejection", atr14=1.0):
    return {"strategy": strategy, "levels": {"entry": entry, "stop": stop, "target": target}, "indicators": {"atr14": atr14}}


@pytest.mark.parametrize("bar, detail", [
    ((11.2, 11.5, 9.5, 10.0, 1), "opened at or above the stop"),
    ((7.9, 8.2, 7.5, 8.0, 1), "opened at or below the target"),
    ((8.9, 9.0, 8.5, 8.8, 1), "gap fill leaves 0.43R of reward"),
])
def test_short_pending_order_is_cancelled(bar, detail):
    out = ss.simulate(future([bar] * 3), 0, short_signal(), 2)
    assert out == {"outcome": "not_filled", "detail": detail}
    assert ss.track(future([bar] * 3), 0, short_signal(), 2)["status"] == "skipped"


def test_short_gap_fill_risk_cap():
    out = ss.simulate(future([(9.5, 9.6, 9.0, 9.2, 1)] * 2), 0, short_signal(stop=12.5, target=4.0, atr14=1.0), 2)
    assert out == {"outcome": "not_filled", "detail": "gap fill leaves a risk of 3.00 ATR"}


def test_short_not_triggered_and_fills():
    assert ss.simulate(future([(10.5, 10.8, 10.1, 10.6, 1)] * 2), 0, short_signal(), 2) == {"outcome": "not_filled"}
    win = ss.simulate(future([(10.5, 10.6, 9.8, 9.9, 1), (9.5, 9.6, 7.9, 8.0, 1)]), 0, short_signal(), 2)
    assert (win["outcome"], win["fill"], win["exit"], win["r"], win["gap"]) == ("target", 10.0, 8.0, 2.0, False)
    gap = ss.simulate(future([(9.8, 9.9, 9.5, 9.6, 1), (11.5, 11.8, 11.0, 11.2, 1)]), 0, short_signal(), 2)
    assert (gap["outcome"], gap["fill"], gap["exit"], gap["gap"]) == ("stop", 9.8, 11.5, True) and gap["r"] == round((9.8 - 11.5) / 1.2, 4)
    target_gap = ss.simulate(future([(10.5, 10.6, 9.8, 9.9, 1), (7.5, 7.8, 7.2, 7.4, 1)]), 0, short_signal(), 2)
    assert (target_gap["outcome"], target_gap["exit"], target_gap["r"]) == ("target", 7.5, 2.5)
    timeout = ss.simulate(future([(10.5, 10.6, 9.8, 9.9, 1), (9.9, 10.4, 9.5, 9.6, 1), (9.6, 9.9, 9.2, 9.4, 1)]), 0, short_signal(), 3)
    assert (timeout["outcome"], timeout["exit"], timeout["r"]) == ("timeout", 9.4, 0.6)
    assert (timeout["mae_r"], timeout["mfe_r"]) == (0.6, 0.8)  # adverse = highs, favourable = lows


def test_short_ambiguous_bars_assume_the_stop():
    entry_bar = ss.simulate(future([(10.5, 11.2, 9.9, 10.0, 1)] * 2), 0, short_signal(), 2)
    assert (entry_bar["outcome"], entry_bar["r"], entry_bar["ambiguous"]) == ("stop", -1.0, "fill_and_stop_same_bar")
    both = ss.simulate(future([(10.5, 10.6, 9.9, 10.1, 1), (10.0, 11.1, 7.9, 9.0, 1)]), 0, short_signal(), 2)
    assert (both["outcome"], both["exit"], both["ambiguous"]) == ("stop", 11.0, "stop_and_target_same_bar")
    gap_fill = ss.simulate(future([(9.8, 11.2, 9.5, 10.0, 1)] * 2), 0, short_signal(), 2)
    assert gap_fill["outcome"] == "stop" and gap_fill["ambiguous"] is None  # filled at the open, so the high came after


def test_short_track_open_and_breakout_fill_unchanged():
    running = ss.track(future([(10.5, 10.6, 9.8, 9.9, 1), (9.9, 10.0, 9.4, 9.5, 1)]), 0, short_signal(), 10)
    assert running["status"] == "open" and running["fill"] == 10.0 and running["last_close"] == 9.5 and running["r_now"] == 0.5
    long_out = ss.simulate(future([(10, 10.5, 9.6, 10.2, 1), (10.5, 12.3, 10.4, 12.1, 1)]), 0, signal("breakout", 0, 9, 12), 2)
    assert (long_out["outcome"], long_out["fill"], long_out["r"]) == ("target", 10, 2.0)


def test_short_validation_and_tracking_hold_for_the_swing_period():
    rows = rally_rows() + [(153.6, 153.9, 153.2, 153.5, 1_000_000)] * 50  # fills the sell stop, then goes nowhere
    t = len(rows) - 51
    bars = make_bars(rows)
    series = ss.compute(bars, {}, CFG)  # no beta benchmark: the midpoint of 30-45
    trades, _, _ = ss.validate(bars, series, ["rally_rejection"], 60, CFG)
    trade = [x for x in trades if x["signal_date"] == bars.dates[t].isoformat()][0]
    assert trade["direction"] == "short" and trade["outcome"] == "timeout" and trade["bars_held"] == 38
    assert trade["holding_days"] == 38 and trade["beta"] is None
    tracked = ss.track_signals(bars, series, ["rally_rejection"], 60, CFG, {bars.dates[t]: "bearish"})
    first = [x for x in tracked if x["signal_date"] == bars.dates[t].isoformat()][0]
    assert first["action"] == "watch" and first["status"] == "time_exit" and first["direction"] == "short" and first["fill"] == 153.39
    assert first["holding_days"] == 38 and first["bars_held"] == 38


def beta_pair(beta, n=300):
    """Benchmark closes by date and stock bars whose daily returns are exactly beta times the benchmark's."""
    days = sessions(n)
    bench, stock = [100.0], [50.0]
    for i in range(1, n):
        r = 0.01 * math.sin(i * 1.7) + 0.004 * math.cos(i * 0.3)
        bench.append(bench[-1] * (1 + r))
        stock.append(stock[-1] * (1 + beta * r))
    return dict(zip(days, bench)), make_bars([(c, c, c, c, 1) for c in stock])


@pytest.mark.parametrize("beta, days", [(0.6, 45), (1.0, 45), (1.4, 39), (1.6, 36), (2.0, 30), (3.1, 30)])
def test_beta_sets_the_holding_period(beta, days):
    closes, bars = beta_pair(beta)
    series = ss.compute(bars, {}, CFG, closes)
    assert series["beta"][58] is None and series["beta"][-1] == pytest.approx(beta)
    assert ss.holding_days(series["beta"][-1], CFG) == days == ss.horizon_for(CFG, series, len(bars) - 1)


def test_holding_days_settings_and_dates():
    assert ss.holding_days(None, CFG) == 38
    same = ss.settings_with_defaults({"swing_min_days": 21, "swing_max_days": 32, "beta_low": 0.8, "beta_high": 1.6})
    assert ss.holding_days(0.5, same) == 32 and ss.holding_days(1.2, same) == 26 and ss.holding_days(2, same) == 21
    with pytest.raises(ValueError, match="swing_min_days"):
        ss.settings_with_defaults({"swing_min_days": 50})
    assert ss.add_sessions(date(2026, 11, 13), 1) == date(2026, 11, 16)  # Friday + 1 session = Monday
    assert ss.add_sessions(date(2026, 11, 17), 30) == date(2026, 12, 29)
    rule = ss.holding_rule(CFG)
    assert rule["beta_vs"] == "SPY" and "45 at beta <= 1, 30 at beta >= 2" in rule["rule"]


def test_rolling_beta_skips_missing_benchmark_dates():
    closes, bars = beta_pair(1.5)
    del closes[bars.dates[150]]
    beta = ss.rolling_beta(bars, closes, 252)
    assert beta[-1] == pytest.approx(1.5, rel=0.05) and ss.rolling_beta(bars, {}, 252)[-1] is None


def test_action_for_regime_and_sector():
    assert ss.action_for("long", "bullish") == "long" and ss.action_for("long", "bullish", "down") == "watch"
    assert ss.action_for("long", "bearish", "up") == "no_trade" and ss.action_for("long", "neutral") == "watch"
    assert ss.action_for("short", "bearish") == "bear_put_spread" and ss.action_for("short", "bearish", "up") == "bear_put_spread"
    assert ss.action_for("short", "bullish", "down") == "countertrend_watch" and ss.action_for("short", "unknown") == "watch"
    # a correction makes SHORT setups bear put debit spreads in any regime; LONG setups keep the regime's action
    assert ss.action_for("short", "bullish", "up", "breakdown", "correction") == "bear_put_spread"
    assert ss.action_for("short", "neutral", None, "run_break", "correction") == "bear_put_spread"
    assert ss.action_for("long", "neutral", None, "pullback", "correction") == "watch"


def test_trend_labels():
    closes = [100 + i for i in range(230)] + [329 - 3 * i for i in range(100)]
    labels = ss.trend_labels(sessions(len(closes)), closes, 20)
    values = list(labels.values())
    assert values[150] is None and values[229] == "up" and values[-1] == "down" and "mixed" in values


AAPL_SNAPSHOT = (
    '<td>Earnings</td>'
    '<a href="x">Earnings</a></div></td><td class="snapshot-td2" align="left"><div class="snapshot-td-content">'
    '<a href="stock?t=AAPL&ty=ea" class="hover:underline"><b><small class="text-2xs">Jan 29 AMC</small></b></a></div></td>'
    '<a href="x">Short Float</a></div></td><td class="snapshot-td2" align="left"><div class="snapshot-td-content">'
    '<a href="stock?t=AAPL&ty=si" class="hover:underline"><b>24.50%</b></a></div></td>'
    '<a href="x">Short Ratio</a></div></td><td class="snapshot-td2" align="left"><div class="snapshot-td-content">'
    '<a href="stock?t=AAPL&ty=si" class="hover:underline"><b>6.20</b></a></div></td>')


def test_parse_snapshot():
    out = ss.parse_snapshot(AAPL_SNAPSHOT, date(2026, 12, 20))
    assert out == {"earnings": date(2027, 1, 29), "earnings_text": "Jan 29 AMC", "short_float": 0.245, "short_ratio": 6.2, "industry": None}
    assert ss.parse_snapshot(AAPL_SNAPSHOT, date(2026, 2, 10))["earnings"] == date(2026, 1, 29)
    assert ss.parse_snapshot("<html></html>", date(2026, 1, 1)) == {"earnings": None, "earnings_text": None, "short_float": None, "short_ratio": None,
                                                                    "industry": None}


def test_short_checks():
    as_of = date(2027, 1, 25)
    snap = ss.parse_snapshot(AAPL_SNAPSHOT, as_of)
    signal = {"checks": []}
    warnings = ss.short_checks(signal, snap, as_of, CFG)
    assert signal["checks"][0]["name"] == "no_earnings_soon" and not signal["checks"][0]["passed"]
    assert warnings == ["squeeze risk: short float 24.5% (high)", "squeeze risk: 6.2 days to cover"]
    signal = {"checks": []}
    ss.short_checks(signal, snap, date(2027, 1, 10), CFG)
    assert signal["checks"][0]["passed"]
    assert ss.short_checks({"checks": []}, None, as_of, CFG) == ["earnings date and short float unknown (quote page not loaded)"]


def test_relative_strength_scoring_uses_benchmarks():
    rows = pullback_rows()
    dates = sessions(len(rows))
    flat = {d: 100.0 for d in dates}
    soaring = {d: 100.0 * 1.02 ** i for i, d in enumerate(dates)}
    result = run(ss.evaluate_pullback, rows, benchmarks={"QQQ": flat, "sector": soaring}, sector_etf="XLK")
    scores = {s["name"]: s for s in result["scoring"]}
    assert scores["outperforms_sector"]["earned"] == 0 and "outperforms_market" not in scores  # pullback scores the sector only
    beats = run(ss.evaluate_pullback, rows, benchmarks={"QQQ": soaring, "sector": flat}, sector_etf="XLK")
    assert {s["name"]: s["earned"] for s in beats["scoring"]}["outperforms_sector"] == 38
    assert "vs XLK over 63 bars" in scores["outperforms_sector"]["detail"]
    rs = result["relative_strength"]
    assert rs["market"]["benchmark"] == "QQQ" and rs["market"]["change"] > 0
    assert rs["sector"]["benchmark"] == "XLK" and rs["sector"]["change"] < 0
    unknown = run(ss.evaluate_pullback, rows, benchmarks={"QQQ": flat})
    sector = {s["name"]: s for s in unknown["scoring"]}["outperforms_sector"]
    assert sector["earned"] == 0 and sector["detail"] == "sector unknown or no sector ETF data"
    assert unknown["relative_strength"]["sector"] == {"benchmark": None, "change": None}


# ---------------------------------------------------------------- validation


def signal(strategy, entry, stop, target):
    return {"strategy": strategy, "levels": {"entry": entry, "stop": stop, "target": target}}


def future(rows):
    return make_bars([(10, 10.5, 9.5, 10, 1)] + rows)


def test_simulate_pullback_not_filled():
    assert ss.simulate(future([(10, 10.4, 9.8, 10, 1)] * 3), 0, signal("pullback", 10.6, 9, 12), 2)["outcome"] == "not_filled"


def test_simulate_stop_wins_a_tie():
    out = ss.simulate(future([(10, 13, 8, 10, 1)] * 3), 0, signal("breakout", 0, 9, 12), 2)
    assert out["outcome"] == "stop" and out["r"] == -1.0


def test_simulate_target_and_gap_through():
    out = ss.simulate(future([(10, 10.5, 9.6, 10.2, 1), (12.5, 13, 12.4, 12.8, 1), (1, 1, 1, 1, 1)]), 0, signal("breakout", 0, 9, 12), 3)
    assert out["outcome"] == "target" and out["exit"] == 12.5 and out["r"] == 2.5 and out["bars_held"] == 2


def test_simulate_timeout_and_open():
    rows = [(10, 10.5, 9.6, 10.3, 1)] * 3
    assert ss.simulate(future(rows), 0, signal("breakout", 0, 9, 12), 3)["outcome"] == "timeout"
    assert ss.simulate(future(rows), 0, signal("breakout", 0, 9, 12), 4)["outcome"] == "open"


def test_simulate_breakout_gap_below_stop_is_skipped():
    assert ss.simulate(future([(8, 8.5, 7, 8, 1)] * 2), 0, signal("breakout", 0, 9, 12), 2)["outcome"] == "not_filled"


def test_simulate_fill_above_target_exits_at_the_open():
    # Regression: a breakout opening above its target used to exit at the lower target price.
    out = ss.simulate(future([(12.6, 13, 12.2, 12.8, 1)] * 3), 0, signal("breakout", 0, 9, 12), 2)
    assert out["outcome"] == "target" and out["gap"] and out["fill"] == out["exit"] == 12.6 and out["r"] == 0 and out["bars_held"] == 1


def test_simulate_pullback_gap_above_target_exits_at_the_open():
    out = ss.simulate(future([(12.4, 12.9, 11.9, 12.5, 1)] * 3), 0, signal("pullback", 10.6, 9, 12), 2)
    assert (out["outcome"], out["fill"], out["exit"], out["r"]) == ("target", 12.4, 12.4, 0)


@pytest.mark.parametrize("bar,outcome,price,r,gap", [
    ((12.5, 12.6, 8.5, 9, 1), "target", 12.5, 2.5, True),
    ((8, 12.5, 7.5, 12, 1), "stop", 8, -2.0, True),
    ((10, 10.2, 8.9, 9.5, 1), "stop", 9, -1.0, False),
    ((10.5, 12.3, 10.4, 12.1, 1), "target", 12, 2.0, False),
])
def test_simulate_open_before_intrabar_exits(bar, outcome, price, r, gap):
    rows = [(10, 10.5, 9.6, 10.2, 1), bar]
    out = ss.simulate(future(rows), 0, signal("breakout", 0, 9, 12), 2)
    assert (out["outcome"], out["exit"], out["r"], out["gap"]) == (outcome, price, r, gap)
    assert out["ambiguous"] is None


def test_simulate_flags_ambiguous_bars_and_assumes_the_stop():
    both = ss.simulate(future([(10, 10.5, 9.6, 10.2, 1), (10.5, 12.5, 8.8, 11, 1)]), 0, signal("breakout", 0, 9, 12), 2)
    assert (both["outcome"], both["exit"], both["r"], both["ambiguous"]) == ("stop", 9, -1.0, "stop_and_target_same_bar")
    entry_bar = ss.simulate(future([(10, 11, 8.9, 10.5, 1)] * 2), 0, signal("pullback", 10.6, 9, 12), 2)
    assert (entry_bar["outcome"], entry_bar["fill"], entry_bar["ambiguous"]) == ("stop", 10.6, "fill_and_stop_same_bar")
    gap_open = ss.simulate(future([(10.7, 11, 8.9, 10.5, 1)] * 2), 0, signal("pullback", 10.6, 9, 12), 2)
    assert gap_open["outcome"] == "stop" and gap_open["ambiguous"] is None  # filled at the open, so the low came after
    assert ss.summarize([{**both, "signal_date": "2025-01-01", "ticker": "A", "regime": "bullish"}])["ambiguous_bars"] == {
        "stop_and_target_same_bar": 1, "fill_and_stop_same_bar": 0}


def test_track_flags_ambiguous_bars():
    flat = [(10, 10, 10, 10, 1)] * 3
    both = make_bars(flat + [(10.0, 10.5, 9.9, 10.2, 1), (10.2, 12.3, 8.9, 10, 1)])
    result = ss.track(both, 2, pullback_signal(), 20)
    assert (result["status"], result["r"], result["ambiguous"]) == ("stopped", -1.0, "stop_and_target_same_bar")


def test_simulate_mae_and_mfe():
    sig = {**signal("breakout", 0, 8, 20), "indicators": {"atr14": 0.5}}
    out = ss.simulate(future([(10, 11, 9.5, 10.5, 1), (10.5, 12, 9, 11, 1), (11, 11.5, 10, 10.8, 1)]), 0, sig, 3)
    assert out["outcome"] == "timeout" and out["exit"] == 10.8
    assert (out["mae_r"], out["mfe_r"], out["mae_atr"], out["mfe_atr"]) == (0.5, 1.0, 2.0, 4.0)
    stopped = ss.simulate(future([(10, 11, 9.5, 10.5, 1), (10.5, 12, 7, 11, 1)]), 0, sig, 2)
    assert stopped["mae_r"] == 1.0 and stopped["mfe_r"] == 0.5  # the stop bar's high is not counted


def test_validate_walks_forward_without_overlap():
    rows = breakout_rows() + [(192 + i, 193.5 + i, 191.5 + i, 193 + i, 1_000_000) for i in range(25)]
    bars = make_bars(rows)
    held = ss.validate(bars, ss.compute(bars, {}, CFG20), ["breakout"], 40, CFG20)[0]
    assert held[0]["outcome"] == "held_open" and held[0]["exit"] == rows[-1][3]  # the steady rise keeps the ADX trend on
    plain = ss.settings_with_defaults({"swing_min_days": 20, "swing_max_days": 20, "momentum_hold_adx": 0})
    trades, signals, base = ss.validate(bars, ss.compute(bars, {}, plain), ["breakout"], 40, plain)
    assert [t["signal_date"] for t in trades] == [bars.dates[300].isoformat()]
    assert trades[0]["outcome"] == "target" and trades[0]["fill"] == 192 and trades[0]["regime"] == "unknown"
    assert trades[0]["earnings"] == {"known": False}
    assert [s["signal_date"] for s in signals] == [bars.dates[300].isoformat()] and not signals[0]["overlaps"]
    assert len(base) == 40 and all("fwd_20" in x for x in base)
    summary = ss.summarize(trades, signals)
    assert summary["closed"] == 1 and summary["gross"]["win_rate"] == 1 and summary["gross"]["expectancy_r"] > 0
    assert summary["forward_returns"]["all_signals"]["5d"]["n"] == 1


def test_forward_returns_start_at_the_next_open_and_never_run_past_the_data():
    bars = make_bars([(10, 10, 10, 10, 1)] + [(20, 22, 19, 21 + k, 1) for k in range(20)])
    out = ss.forward_returns(bars, 0)
    assert out["fwd_5"] == pytest.approx((21 + 4) / 20 - 1) and out["fwd_20"] == pytest.approx((21 + 19) / 20 - 1)
    assert set(ss.forward_returns(bars, 10)) == {"fwd_5", "fwd_10"}
    assert ss.forward_returns(bars, 20) == {}
    market = {"open": {bars.dates[1]: 100}, "close": {bars.dates[5]: 110}}
    assert ss.forward_returns(bars, 0, market)["excess_5"] == pytest.approx(0.25 - 0.10)


def test_validation_window_leaves_room_for_every_forward_return():
    rows = uptrend(330)
    bars = make_bars(rows)
    _, _, base = ss.validate(bars, ss.compute(bars, {}, CFG), ["pullback"], 500, CFG)
    assert base and all(set(x) == {"fwd_5", "fwd_10", "fwd_20"} for x in base)


def test_overlapping_signals_are_flagged():
    rows = breakout_rows()
    bars = make_bars(rows + [(192, 193, 191, 192.5, 1_000_000)] * 30)
    def fake(b, s, t, cfg):
        return {"qualified": t in (265, 280, 305), "signal_date": b.dates[t].isoformat(), "score": 1,
                "levels": {"entry": 0, "stop": 1, "target": 2}, "strategy": "breakout"}

    original = ss.EVALUATORS["breakout"]
    ss.EVALUATORS["breakout"] = fake
    try:
        _, signals, _ = ss.validate(bars, ss.compute(bars, {}, CFG20), ["breakout"], 60, CFG20)
    finally:
        ss.EVALUATORS["breakout"] = original
    assert [s["overlaps"] for s in signals] == [False, True, False]


def test_metrics_drawdown_and_costs():
    m = ss.metrics([1.0, -1.0, -1.0, 2.0, -0.5])
    assert m == {"trades": 5, "expectancy_r": 0.1, "median_r": -0.5, "win_rate": 0.4, "profit_factor": 1.2,
                 "total_r": 0.5, "max_drawdown_r": 2.0, "largest_loss_r": -1.0}
    trade = {"r": 1.0, "fill": 100.0, "risk": 2.0}
    assert ss.net_r(trade, 0) == 1.0 and ss.net_r(trade, 10) == pytest.approx(0.95) and ss.net_r(trade, 50) == pytest.approx(0.75)
    assert ss.metrics([]) == {"trades": 0}


def closed_trade(r, outcome="stop", regime="uptrend", gap=False, exit_date="2026-01-05", earnings=None):
    return {"ticker": "X", "signal_date": "2026-01-01", "exit_date": exit_date, "outcome": outcome, "gap": gap, "r": r,
            "fill": 100.0, "risk": 2.0, "regime": regime, "mae_r": 1, "mfe_r": 0.5, "mae_atr": 1, "mfe_atr": 0.5,
            "earnings": earnings or {"known": False}}


def test_summarize_reports_every_diagnostic():
    trades = [closed_trade(-1.0), closed_trade(-2.5, gap=True, exit_date="2026-01-06"),
              closed_trade(2.0, "target", regime="bear", exit_date="2026-01-07", earnings={"known": True, "held_through": True, "reaction_at_entry": False}),
              closed_trade(0.4, "timeout", exit_date="2026-01-08", earnings={"known": True, "held_through": False, "reaction_at_entry": True}),
              {"ticker": "X", "signal_date": "2026-01-02", "outcome": "not_filled", "regime": "uptrend"}]
    s = ss.summarize(trades)
    assert (s["trades"], s["not_filled"], s["closed"], s["exits"]) == (5, 1, 4, {"stop": 2, "target": 1, "timeout": 1})
    assert s["gross"] == s["costs"]["0bp"] and s["gross"]["max_drawdown_r"] == 3.5 and s["gross"]["largest_loss_r"] == -2.5
    assert s["costs"]["50bp"]["expectancy_r"] == pytest.approx(s["gross"]["expectancy_r"] - 0.25, abs=1e-3)
    assert s["gaps"] == {"stop_exits_through_gap": 1, "extra_loss_beyond_stop_r": 1.5, "worst_gap_stop_r": -2.5, "target_exits_at_open": 0}
    assert set(s["by_regime"]) == {"bear", "uptrend"} and s["by_regime"]["bear"]["gross"]["trades"] == 1
    assert s["earnings"]["trades_with_known_dates"] == 2 and s["earnings"]["held_through_report"]["expectancy_r"] == 2.0
    assert s["earnings"]["report_at_signal_or_entry"]["trades"] == 1
    assert s["mae_mfe"]["stop"]["trades"] == 2


def test_summarize_empty():
    s = ss.summarize([])
    assert s["closed"] == 0 and s["gross"] == {"trades": 0}


def test_market_regime_from_trend():
    closes = [100 + i for i in range(260)] + [359 - 2 * i for i in range(160)]
    dates = sessions(len(closes))
    regime = ss.market_regime(dates, closes)
    assert regime[dates[100]] == "unknown" and regime[dates[218]] == "unknown" and regime[dates[219]] == "bullish"
    labels = [regime[d] for d in dates[219:]]
    order = [label for i, label in enumerate(labels) if i == 0 or label != labels[i - 1]]
    assert order == ["bullish", "neutral", "bearish"]  # below a still-rising SMA200 is only neutral


def test_market_regime_uses_breadth():
    closes = [100 + i for i in range(300)]
    dates = sessions(len(closes))
    weak = {d: (3, 9) for d in dates}
    assert ss.market_regime(dates, closes, weak)[dates[-1]] == "neutral"
    assert ss.market_regime(dates, closes, {d: (6, 9) for d in dates})[dates[-1]] == "bullish"
    assert ss.market_regime(dates, closes, {d: (2, 5) for d in dates})[dates[-1]] == "bullish"  # too few ETFs: trend only
    dip = closes[:280] + [closes[279] - 150] * 20  # below a still-rising SMA200
    assert ss.market_regime(dates, dip)[dates[-1]] == "neutral"
    assert ss.market_regime(dates, dip, weak)[dates[-1]] == "bearish"


def test_breadth_counts_sector_etfs_above_sma200():
    up = make_bars(uptrend(210), "XLK")
    down = make_bars(uptrend(210, 300, -0.5), "XLE")
    counts = ss.breadth({"XLK": up, "XLE": down})
    assert counts[up.dates[-1]] == (1, 2) and up.dates[100] not in counts


def test_parse_sector():
    page = '<a href="screener.ashx?v=111&f=sec_technology" class="tab-link">Technology</a>'
    assert ss.parse_sector(page) == "Technology"
    assert ss.parse_sector('<a href="screener.ashx?f=sec_x">Nonsense</a>') is None
    assert ss.parse_sector("<html></html>") is None


# ---------------------------------------------------------------- tracking


def pullback_signal(entry=10.0, stop=9.0, target=12.0, strategy="pullback"):
    return {"strategy": strategy, "levels": {"entry": entry, "stop": stop, "target": target}}


def test_track_statuses():
    flat = [(10, 10, 10, 10, 1)] * 3
    not_triggered = make_bars(flat + [(9.8, 9.9, 9.6, 9.7, 1)])
    assert ss.track(not_triggered, 2, pullback_signal(), 20)["status"] == "not_triggered"
    gap_down = make_bars(flat + [(8.5, 8.6, 8.0, 8.2, 1)])
    assert ss.track(gap_down, 2, pullback_signal(strategy="breakout"), 20)["status"] == "skipped"
    stopped = make_bars(flat + [(10.0, 10.5, 9.9, 10.2, 1), (10.1, 10.2, 8.8, 9.0, 1)])
    result = ss.track(stopped, 2, pullback_signal(), 20)
    assert result["status"] == "stopped" and result["r"] == -1.0 and result["exit_date"] == stopped.dates[4].isoformat()
    target = make_bars(flat + [(10.0, 10.5, 9.9, 10.2, 1), (12.4, 12.6, 12.2, 12.5, 1)])
    result = ss.track(target, 2, pullback_signal(), 20)
    assert result["status"] == "target" and result["gap"] and result["exit"] == 12.4
    running = make_bars(flat + [(10.0, 10.5, 9.9, 10.2, 1), (10.2, 11.0, 10.1, 10.8, 1)])
    result = ss.track(running, 2, pullback_signal(), 20)
    assert result["status"] == "open" and result["r_now"] == 0.8 and result["bars_held"] == 2 and result["bars_left"] == 18
    timed = make_bars(flat + [(10.0, 10.5, 9.9, 10.2, 1), (10.2, 11.0, 10.1, 10.8, 1), (10.8, 11.0, 10.5, 10.9, 1)])
    result = ss.track(timed, 2, pullback_signal(), 2)
    assert result["status"] == "time_exit" and result["exit"] == 10.8 and result["bars_held"] == 2


def test_signal_warnings():
    def signal(entry, stop, atr):
        return {"levels": {"entry": entry, "risk_per_share": round(entry - stop, 2)}, "indicators": {"atr14": atr}}
    assert ss.signal_warnings(signal(100.0, 97.0, 3.0)) == []
    tight = ss.signal_warnings(signal(15.0, 14.9, 0.3))
    assert len(tight) == 2 and tight[0].startswith("tight stop") and "0.15 R" in tight[1]


def test_track_signals_reports_past_signals_with_regime_and_action():
    rows = pullback_rows()
    signal_bar = rows[-1]
    o, h, l, c, v = signal_bar
    rows = rows + [(c, h + 1.0, c - 0.1, h + 0.5, 1_200_000)] * 2  # triggers the buy stop above h, stays above the stop
    bars = make_bars(rows)
    series = ss.compute(bars, {}, CFG)
    t = len(rows) - 3
    regime = {bars.dates[t]: "neutral"}
    tracked = ss.track_signals(bars, series, ["pullback"], 5, CFG, regime)
    assert [x["signal_date"] for x in tracked] == [bars.dates[t].isoformat()]
    row = tracked[0]
    assert row["regime"] == "neutral" and row["action"] == "watch" and row["status"] == "open" and row["bars_held"] == 2
    summary = ss.tracking_summary(tracked)
    assert summary["signals"] == 1 and summary["status"]["open"] == 1 and summary["open_average_r_now"] == row["r_now"]
    assert ss.track_signals(bars, series, ["pullback"], 1, CFG) == []  # t = len - 2 only


# ---------------------------------------------------------------- earnings


def quote_page(events):
    import json
    return '<html><script>var data = {"ticker":"AAPL","chartEvents":' + json.dumps(events) + ',"other":[1]}</script></html>'


def test_parse_earnings_keeps_only_earnings_events():
    events = [{"eventType": "chartEvent/earnings", "dateTimestamp": 1761856200},
              {"eventType": "chartEvent/dividends", "dateTimestamp": 1762732800},
              {"eventType": "chartEvent/earnings", "dateTimestamp": 1753993800}]
    assert ss.parse_earnings(quote_page(events)) == [datetime(2025, 7, 31, 20, 30, tzinfo=timezone.utc),
                                                     datetime(2025, 10, 30, 20, 30, tzinfo=timezone.utc)]
    with pytest.raises(ValueError, match="no chart events"):
        ss.parse_earnings("<html>nothing</html>")


def test_reaction_session_depends_on_report_time():
    calendar = sessions(10, date(2026, 1, 5))  # Mon 5 Jan to Fri 16 Jan
    before_open = datetime(2026, 1, 6, 12, 0, tzinfo=timezone.utc)  # 07:00 New York, Tue
    after_close = datetime(2026, 1, 8, 21, 30, tzinfo=timezone.utc)  # 16:30 New York, Thu
    friday_close = datetime(2026, 1, 9, 21, 30, tzinfo=timezone.utc)  # reacts on Monday
    info = ss.reaction_sessions([before_open, after_close, friday_close], calendar)
    assert info["sessions"] == {date(2026, 1, 6), date(2026, 1, 9), date(2026, 1, 12)} and info["since"] == date(2026, 1, 6)
    assert ss.reaction_sessions([], calendar) == {"since": None, "sessions": set()}


def test_earnings_flags():
    info = {"since": date(2026, 1, 1), "sessions": {date(2026, 2, 10)}}
    trade = {"signal_date": "2026-02-05", "fill_date": "2026-02-06", "exit_date": "2026-02-12"}
    assert ss.earnings_flags(trade, info) == {"known": True, "held_through": True, "reaction_at_entry": False}
    entry = {"signal_date": "2026-02-10", "fill_date": "2026-02-11", "exit_date": "2026-02-20"}
    assert ss.earnings_flags(entry, info) == {"known": True, "held_through": False, "reaction_at_entry": True}
    assert ss.earnings_flags({**trade, "signal_date": "2025-12-01"}, info) == {"known": False}
    assert ss.earnings_flags(trade, None) == {"known": False}


# ---------------------------------------------------------------- inputs and main


def test_settings_must_be_an_object():
    assert ss.settings_with_defaults(None) == ss.settings_with_defaults({}) == ss.settings_with_defaults("")
    assert ss.settings_with_defaults('{"intraday": 1}')["intraday"] == 1
    for bad in (1, 0.5, [1], "intraday", "1", True):
        with pytest.raises(ValueError, match="settings must be an object"):
            ss.settings_with_defaults(bad)


def test_settings_overrides_and_validation():
    assert ss.settings_with_defaults({"min_rel_volume": 2, "benchmarks": ["QQQ"]})["min_rel_volume"] == 2
    assert ss.settings_with_defaults({"min_bars": 10})["min_bars"] == 253
    for bad, message in [({"nope": 1}, "unknown setting"), ({"benchmarks": "QQQ"}, "benchmarks"), ({"max_risk_atr": -1}, "0 or more"),
                         ({"min_rel_volume": True}, "number"), ({"breakout_lookback": 0}, "1 or more")]:
        with pytest.raises(ValueError, match=message):
            ss.settings_with_defaults(bad)
    assert ss.DEFAULTS["benchmarks"] == ["QQQ"]


def test_discover_tickers_and_finviz(monkeypatch):
    assert ss.discover("", "aapl, msft,AAPL", 5) == (["AAPL", "MSFT"], "tickers", {}, {})
    with pytest.raises(ValueError, match="not tickers"):
        ss.discover("", "AAPL,rm -rf", 5)
    with pytest.raises(ValueError, match="Finviz"):
        ss.discover("https://evil.example/screener.ashx", "", 5)
    seen = {}

    def screen(url, rows=None):
        seen["rows"] = rows
        return iter([{"Ticker": "AAA", "Sector": "Technology", "Industry": "Semiconductors"}, {"Ticker": "BBB", "Sector": "Unknown"}])

    monkeypatch.setattr(ss.Screener, "init_from_url", screen)
    assert ss.discover("https://finviz.com/screener.ashx?v=171", "", 2) == (["AAA", "BBB"], "finviz", {"AAA": "Technology"},
                                                                               {"AAA": "Semiconductors"})
    assert seen["rows"] == 2


def test_discover_merges_several_finviz_urls(monkeypatch):
    lists = {"a": [{"Ticker": "AAA", "Sector": "Technology"}, {"Ticker": "BBB", "Sector": "Energy"}, {"Ticker": "XXX"}],
             "b": [{"Ticker": "BBB", "Sector": "Energy"}, {"Ticker": "CCC", "Sector": "Healthcare"}]}
    monkeypatch.setattr(ss.Screener, "init_from_url", lambda url, rows=None: iter(lists[url[-1]]))
    urls = "https://finviz.com/screener.ashx?v=111&f=cap_midover,sh_price_o5&o=a\n  https://finviz.com/screener.ashx?f=sh_short_o15&o=b\n"
    names, source, sectors, industries = ss.discover(urls, "", 2)
    assert names == ["AAA", "BBB", "CCC"] and source == "finviz"  # 2 from each, duplicates dropped, commas inside URLs kept
    assert sectors == {"AAA": "Technology", "BBB": "Energy", "CCC": "Healthcare"}
    with pytest.raises(ValueError, match="at most 3"):
        ss.discover(" ".join(["https://finviz.com/screener.ashx"] * 4), "", 2)
    with pytest.raises(ValueError, match="evil"):
        ss.discover("https://finviz.com/screener.ashx https://evil.example/x", "", 2)


@pytest.fixture
def offline(monkeypatch):
    rows = {"PULL": pullback_rows(), "BRK": breakout_rows(), "QQQ": uptrend(301, 300, 0.1),
            "RALY": downtrend(3, 301.5) + rally_rows(), "BRKD": breakdown_rows(), "SQZ": squeeze_rows(), "SQLO": squeeze_rows()}
    rows["PULL"] = uptrend(4) + rows["PULL"]  # same length as the others
    for k, etf in enumerate(ss.DEFAULTS["context_etfs"]):
        rows[etf] = uptrend(301, 400 + k, 0.2 if etf != "IWM" else -0.05)
    for k, etf in enumerate(sorted(set(ss.SECTOR_ETFS.values()))):
        rows[etf] = uptrend(301, 50 + k, 0.05 if etf != "XLE" else -0.02)
    monkeypatch.setattr(ss.time, "sleep", lambda s: None)

    def fetch(ticker, count):
        if ticker not in rows:
            raise ValueError("chart data is for another ticker")
        return make_bars(rows[ticker], ticker)

    monkeypatch.setattr(ss, "fetch_bars", fetch)
    futures = {"VX": uptrend(296, 15, 0.01) + [(v, v + 0.5, v - 0.5, v, 1000) for v in (18, 19, 20, 22, 24)],
               "NQ": uptrend(301, 20000, 5), "CL": downtrend(301, 90, -0.05), "GC": uptrend(301, 2000, 3),
               "DX": uptrend(301, 100, 0.01)}
    rows["SMH"] = uptrend(301, 400 + ss.DEFAULTS["context_etfs"].index("SMH"), 0.2)
    rows["XLE"] = uptrend(301, 50 + sorted(set(ss.SECTOR_ETFS.values())).index("XLE"), -0.02)

    def fetch_futures(ticker, count):
        if ticker not in futures:
            raise ValueError("chart data is for another ticker")
        return make_bars(futures[ticker], ticker)

    monkeypatch.setattr(ss, "fetch_futures", fetch_futures)
    meeting = sessions(301)[-1] + timedelta(days=10)
    monkeypatch.setattr(ss, "fetch_calendar", lambda a, b: [
        {"event": ss.FED_DECISION, "date": f"{meeting.isoformat()}T14:00:00", "previous": "4%", "teforecast": "3.75%"}]
        if a <= meeting <= b else [{"event": "CPI", "date": f"{a.isoformat()}T08:30:00"}])

    def earnings(ticker):
        if ticker != "BRK":
            raise ValueError("the quote page has no chart events")
        return [datetime(2025, 12, 1, 21, 30, tzinfo=timezone.utc)]

    monkeypatch.setattr(ss, "fetch_earnings", earnings)

    def profile(ticker):
        if ticker == "BRK":
            raise ValueError("no sector")
        return "Technology", "Software"

    monkeypatch.setattr(ss, "fetch_profile", profile)

    def snapshot(ticker, today):
        if ticker in ("BRKD", "SQLO"):
            return {"earnings": today + timedelta(days=3), "earnings_text": "soon", "short_float": 0.05, "short_ratio": 1.0}
        return {"earnings": today - timedelta(days=20), "earnings_text": "past", "short_float": 0.25, "short_ratio": 2.0}

    monkeypatch.setattr(ss, "fetch_snapshot", snapshot)
    sent = []
    monkeypatch.setattr(ss, "send_email", lambda to, subject, html: sent.append((to, subject, html)))
    rows["_sent"] = sent
    return rows


def test_main_returns_structured_results(offline, capsys):
    result = ss.main(tickers="PULL,BRK,NOPE")
    assert [q["ticker"] for q in result["results"]["pullback"]["qualified"]] == ["PULL"]
    assert [q["ticker"] for q in result["results"]["breakout"]["qualified"]] == ["BRK"]
    assert [q["ticker"] for q in result["results"]["squeeze"]["qualified"]] == ["BRK"]  # the breakout bar, short float 25%
    assert {r["ticker"] for r in result["results"]["pullback"]["rejected"]} == {"BRK"}
    assert all(r["failed"] for r in result["results"]["breakout"]["rejected"])
    assert result["data_errors"] == [{"ticker": "NOPE", "reason": "chart data is for another ticker"}]
    assert set(result["benchmarks"]) == {"QQQ"} and result["validation"] is None
    assert result["as_of"] == sessions(301)[-1].isoformat()
    market = result["market"]
    assert market["regime"] == "bullish" and market["long_setups"] == "long"
    assert market["breadth"]["above_sma200"] == 10 and market["breadth"]["sector_etfs"] == 11 and not market["breadth"]["etfs"]["XLE"]["above"]
    pull = result["results"]["pullback"]["qualified"][0]
    assert pull["direction"] == "long" and pull["action"] == "long" and pull["regime"] == "bullish" and pull["sector"] == "Technology"
    assert pull["relative_strength"]["sector"]["benchmark"] == "XLK" and pull["relative_strength"]["market"]["benchmark"] == "QQQ"
    assert set(pull["levels"]) >= {"entry", "stop", "target", "reward_risk"} and pull["score"] > 0
    assert isinstance(pull["warnings"], list)
    brk = result["results"]["breakout"]["qualified"][0]
    assert brk["sector"] is None and brk["relative_strength"]["sector"] == {"benchmark": None, "change": None}
    tracking = result["tracking"]
    assert tracking["days"] == 10 and set(tracking["summary"]) == set(ss.STRATEGY_GROUPS["all"]) and isinstance(tracking["signals"], list)
    assert tracking["holding_days"]["min"] == 30 and tracking["holding_days"]["max"] == 45 and result["holding"]["beta_vs"] == "SPY"
    assert all(q["holding_days"] == ss.holding_days(q["beta"], result["settings"]) for s in result["results"] for q in result["results"][s]["qualified"])
    assert result["candidates"][0]["time_exit"] == ss.add_sessions(date.fromisoformat(result["as_of"]), result["candidates"][0]["holding_days"]).isoformat()
    assert "Summary: 3 tickers, 1 data errors, regime bullish, qualified: pullback 1, breakout 1" in capsys.readouterr().out
    assert market["actions"] == {"pullback": "long", "breakout": "long", "squeeze": "long",
                                 "rally_rejection": "countertrend_watch", "breakdown": "countertrend_watch", "run_break": "countertrend_watch",
                                 "dead_cat": "countertrend_watch"}
    assert market["index_put_spread"] is None and market["phase"]["dead_cat"] is None
    assert market["favoured"] == ["pullback", "breakout", "squeeze"] and market["short_setups"] == "countertrend_watch"
    assert market["phase"]["phase"] == "uptrend" and market["phase"]["decline"] is None and "Uptrend: long setups" in market["phase"]["advice"]
    assert set(market["context"]) == {"SPY", "IWM", "MDY", "SMH", "TLT", "HYG"} and market["context"]["TLT"]["trend"] == "up"
    assert market["benchmark"]["trend"] == "up" and market["benchmark"]["vs_sma200"] > 0 and market["benchmark"]["rsi14"] is not None
    assert market["sector_laggards"][0] == "XLE" and len(market["sector_leaders"]) == 3
    assert [(c["ticker"], c["strategy"]) for c in result["candidates"]] == [("BRK", "breakout"), ("PULL", "pullback"), ("BRK", "squeeze")]
    assert result["candidates"][0]["action"] == "long"
    assert [c["priority"] for c in result["candidates"]] == [1, 2, 3]
    assert result["candidates"][0]["recommendation"].startswith("BRK: PROPOSED LONG breakout")
    assert "email" not in offline["_sent"] and offline["_sent"] == []


def test_main_screens_squeeze_candidates(offline):
    result = ss.main(tickers="SQZ,SQLO", strategy="squeeze", track_days=0)
    (q,) = result["results"]["squeeze"]["qualified"]
    assert {x["name"] for x in q["scoring"] if x["earned"]} == {"market_not_hot", "outperforms_market", "sector_uptrend",
                                                                "sector_beats_market", "short_float_25"}
    assert q["ticker"] == "SQZ" and q["score"] == 55 and q["action"] == "long" and "short float 25.0%, 2.0 days to cover" in q["warnings"]
    (r,) = result["results"]["squeeze"]["rejected"]
    assert r["ticker"] == "SQLO" and [c["name"] for c in r["failed"]] == ["short_interest"]
    assert [(c["ticker"], c["strategy"]) for c in result["candidates"]] == [("SQZ", "squeeze")]


def test_tracked_squeeze_signals_need_short_float_today(offline):
    for ticker in ("SQZ", "SQLO"):
        offline[ticker] = offline[ticker] + [(186.5, 187.0, 186.0, 186.6, 1_000_000)] * 2
    for name in [k for k in offline if k not in ("SQZ", "SQLO", "_sent")]:
        offline[name] = offline[name] + [offline[name][-1]] * 2
    tracked = ss.main(tickers="SQZ,SQLO", strategy="squeeze", track_days=5)["tracking"]["signals"]
    assert [(x["ticker"], x["short_float_today"], x["status"]) for x in tracked] == [("SQZ", 0.25, "open")]


def test_breakdown_runs_only_by_name():
    assert "breakdown" not in ss.STRATEGY_GROUPS["all"] and "breakdown" not in ss.STRATEGY_GROUPS["short"]
    assert set(ss.STRATEGY_GROUPS["all"]) == set(ss.STRATEGIES) - {"breakdown"}


def test_main_screens_short_setups(offline):
    result = ss.main(tickers="RALY,BRKD,PULL", strategy="short")
    assert list(result["results"]) == ["rally_rejection", "run_break", "dead_cat"]
    rally = result["results"]["rally_rejection"]["qualified"]
    assert [q["ticker"] for q in rally] == ["RALY"]
    q = rally[0]
    assert q["direction"] == "short" and q["action"] == "countertrend_watch" and q["sector_trend"] == "up"  # bullish market
    assert "squeeze risk: short float 25.0% (high)" in q["warnings"]
    breakdown = ss.main(tickers="RALY,BRKD,PULL", strategy="breakdown")["results"]["breakdown"]
    brkd = {r["ticker"]: r["failed"] for r in breakdown["rejected"]}
    assert [c["name"] for c in brkd["BRKD"]] == ["no_earnings_soon"]  # qualified on price, blocked by earnings in 3 days
    assert [(c["ticker"], c["strategy"], c["action"]) for c in result["candidates"]] == [("RALY", "rally_rejection", "countertrend_watch")]


def test_main_emails_candidates_only_when_asked(offline):
    result = ss.main(tickers="PULL,RALY", settings={"compact_report": 0}, email="trader@example.com")
    (to, subject, html), = offline["_sent"]
    assert to == "trader@example.com" and result["email"] == {"to": "trader@example.com", "subject": subject, "status": "sent",
                                                                "short_report": False}
    assert result["errors"] == {}
    assert subject.startswith(f"Strategy screen {result['as_of']}: market bullish, 1 long setups")
    assert "PULL" in html and "RALY" not in html and "Favoured: pullback, breakout, squeeze" in html and "TLT " in html
    assert "<b>Proposed</b>: 1 of 1 setups" in html and "PULL: PROPOSED LONG pullback" in html
    assert "Evening email: your positions, the 30-45 session longs" in html
    short = ss.email_html(ss.email_view(result, True))
    assert "RALY: WATCH ONLY" in short and "PULL" not in short
    with pytest.raises(ValueError, match="email"):
        ss.main(tickers="PULL", email="not an address")


def test_momentum_leaders_rank_the_universe_and_keep_the_top_above_the_sma50():
    days = sessions(301)
    stocks = {f"S{k:02d}": make_bars(uptrend(301, 100, 0.01 * k), f"S{k:02d}") for k in range(18)}
    stocks["FAST"] = make_bars(uptrend(301, 20, 1.0), "FAST")  # the best 6 months
    stocks["NEWB"] = make_bars(uptrend(150, 10, 0.5), "NEWB", days[151])  # 150 sessions: too short for the setups
    falling = uptrend(286, 10, 1.0) + [(291 - 4 * k, 292 - 4 * k, 290 - 4 * k, 291 - 4 * k, 1_000_000) for k in range(15)]
    stocks["DROP"] = make_bars(falling, "DROP")  # a top 6-month return (+28%), but below its SMA50 now
    stocks["OLD"] = make_bars(uptrend(300, 1, 5.0), "OLD")  # no bar on the last day: left out
    out = ss.momentum_leaders(stocks, days[-1], {"FAST": "Semiconductors"}, {"NEWB"})
    assert out["of"] == 21 and out["top"] == 3
    assert [(x["ticker"], x["rank"]) for x in out["items"]] == [("NEWB", 1), ("FAST", 2)]  # DROP is rank 3, below its SMA50
    newb, fast = out["items"]
    assert newb["proposed"] and newb["sessions"] == 150 and newb["from_high"] == 0 and newb["above_sma50"] > 0
    assert fast["industry"] == "Semiconductors" and fast["return_6m"] == round(320 / 194 - 1, 4) and not fast["proposed"]
    assert ss.momentum_leaders(dict(list(stocks.items())[:9]), days[-1], {}) is None  # too few stocks to rank
    html = ss.leaders_html(out)
    assert "Momentum leaders" in html and "NEWB *" in html and "new, 150 sessions" in html and "1/21" in html
    assert "Watch list, not proposals" in html and ss.leaders_html({**out, "items": []}) == ""


def test_main_lists_momentum_leaders_with_recent_listings(offline, monkeypatch):
    days = sessions(301)
    fetch = ss.fetch_bars
    extra = {f"M{k:02d}": make_bars(uptrend(301, 100, 0.01 * k), f"M{k:02d}") for k in range(10)}
    extra["NEWB"] = make_bars(uptrend(150, 10, 0.5), "NEWB", days[151])
    monkeypatch.setattr(ss, "fetch_bars", lambda t, n: extra[t] if t in extra else fetch(t, n))
    result = ss.main(tickers=",".join(["PULL", *extra]), email="trader@example.com")
    leaders = result["momentum_leaders"]
    assert leaders["of"] == 12 and leaders["items"][0]["ticker"] == "NEWB" and leaders["items"][0]["rank"] == 1
    assert any(e["ticker"] == "NEWB" for e in result["data_errors"])  # still too short for the setups
    assert "NEWB" not in {c["ticker"] for c in result["candidates"]}
    (_, _, html), = offline["_sent"]
    assert "Momentum leaders" in html and ">NEWB<" in html
    assert "Momentum leaders" not in ss.email_html(ss.email_view(result, True))  # not in the intraday email
    off = ss.main(tickers=",".join(["PULL", *extra]), settings={"momentum_leaders": 0})
    assert off["momentum_leaders"] is None


def test_email_html_without_candidates():
    market = {"regime": "neutral", "favoured": [], "breadth": {"above_sma200": 5, "sector_etfs": 11},
              "benchmark": {"ticker": "QQQ", "close": 1.0, "vs_sma200": -0.02, "change_20d": None}}
    html = ss.email_html({"market": market, "candidates": []})
    assert "No setup qualified today" in html and "Favoured: none" in html and "-2.0%" in html


def test_main_single_strategy_and_validation(offline):
    result = ss.main(tickers="BRK", strategy="breakout", validation_days=20, settings={"swing_min_days": 20, "swing_max_days": 20})
    assert list(result["results"]) == ["breakout"] and set(result["validation"]["summary"]) == {"breakout"}
    validation = result["validation"]
    assert validation["cost_scenarios_bps"] == [0, 10, 25, 50] and validation["forward_days"] == [5, 10, 20]
    assert validation["earnings_data"]["tickers_with_dates"] == 1 and validation["earnings_data"]["tickers_without_dates"] == []
    assert validation["universe_base_rate"]["20d"]["n"] == 20 and validation["market_regime_benchmark"] == "QQQ"
    assert any("Survivorship" in a for a in validation["assumptions"])


def test_main_reports_missing_earnings_data(offline):
    result = ss.main(tickers="PULL", strategy="pullback", validation_days=10)
    assert result["validation"]["earnings_data"]["tickers_without_dates"] == ["PULL"]


def test_main_without_benchmarks_fails(offline, monkeypatch):
    with pytest.raises(RuntimeError, match="benchmark"):
        ss.main(tickers="PULL", settings={"benchmarks": ["NOPE"]})


@pytest.mark.parametrize("kwargs, message", [
    ({}, "Finviz screener URL or"),
    ({"tickers": "AAPL", "strategy": "scalp"}, "strategy"),
    ({"tickers": "AAPL", "max_tickers": 0}, "max_tickers"),
    ({"tickers": "AAPL", "validation_days": 5000}, "validation_days"),
    ({"tickers": "AAPL", "track_days": 61}, "track_days"),
    ({"tickers": "AAPL", "settings": {"context_etfs": "SPY"}}, "context_etfs"),
])
def test_main_rejects_bad_inputs(offline, kwargs, message):
    with pytest.raises(ValueError, match=message):
        ss.main(**kwargs)


def test_windmill_is_used_only_for_email_and_the_data_table():
    source = Path(ss.__file__).read_text()
    assert source.count("wmill.") == 2 and "wmill.get_resource(SMTP_RESOURCE)" in source and "wmill.datatable(name)" in source
    assert source.count("send_email(") == 2 and "if email.strip():" in source
    assert source.count("datatable_query()") == 1 and "datatable_query() if persist else None" in source


def test_requirements_header_is_pinned_for_ci():
    script = Path(ss.__file__).read_text().splitlines()
    header = {line.lstrip("#") for line in script[1:script.index("")]}
    pins = set((Path(__file__).resolve().parents[1] / "requirements-test.txt").read_text().split())
    assert header and header <= pins


def test_script_yaml_matches_main_signature():
    text = Path(ss.__file__).with_name("strategy_screen.script.yaml").read_text()
    order = text.split("order:\n")[1].split("  properties:")[0].split()
    assert [x for x in order if x != "-"] == list(inspect.signature(ss.main).parameters)


# ---------------------------------------------------------------- persistent tracking
#
# The SQL runs against a real PostgreSQL (the runner's, or pgserver's binaries locally) through an adapter that executes like Windmill's postgresql
# executor: statements split on ";" outside quotes and dollar quotes, run one by one in autocommit, each binding only the
# $n it uses (renumbered), lists and dicts sent as JSON, and the rows of the last statement returned as JSON.
# Like Windmill, every $n gets the type the wmill client declares for its Python value (wmill.client.infer_sql_type:
# float FLOAT8, int BIGINT, str and None TEXT, list and dict JSON), so a None bound to a number column fails here too
# unless the SQL casts it.


def split_sql(sql):
    out, start, i, quote = [], 0, 0, None
    while i < len(sql):
        if quote:
            if sql.startswith(quote, i):
                i += len(quote)
                quote = None
            else:
                i += 1
            continue
        tag = re.match(r"\$[A-Za-z_]*\$", sql[i:])
        if sql[i] == "'" or tag:
            quote = "'" if sql[i] == "'" else tag.group(0)
            i += len(quote)
            continue
        if sql[i] == ";":
            out.append(sql[start:i + 1])
            start = i + 1
        i += 1
    if sql[start:].strip():
        out.append(sql[start:])
    return [x for x in out if x.strip(" \n;")]


class WindmillLike:
    def __init__(self, conn):
        self.conn, self.calls = conn, []

    def __call__(self, sql, *args):
        from psycopg import sql as pgsql
        from psycopg.types.json import Json
        from wmill.client import infer_sql_type
        self.calls.append(sql)
        rows = []
        for statement in split_sql(sql):
            used = sorted({int(x) for x in re.findall(r"\$(\d+)", statement)})
            number = {old: k + 1 for k, old in enumerate(used)}
            text = re.sub(r"\$(\d+)", lambda m: f"${number[int(m.group(1))]}", statement)
            params = [Json(args[old - 1]) if isinstance(args[old - 1], (list, dict)) else args[old - 1] for old in used]
            if not used:
                cursor = self.conn.execute(text)
            else:
                # prepared with the declared types, as Windmill does, then executed with the values
                types = [infer_sql_type(args[old - 1]) for old in used]
                self.conn.execute(f"PREPARE wm_stmt ({', '.join(types)}) AS {text.strip().rstrip(';')}")
                try:
                    values = ", ".join(f"{pgsql.Literal(v).as_string(self.conn)}::{t}" for v, t in zip(params, types))
                    cursor = self.conn.execute(f"EXECUTE wm_stmt ({values})")
                finally:
                    self.conn.execute("DEALLOCATE wm_stmt")
            rows = cursor.fetchall() if cursor.description else []
        return json.loads(json.dumps(rows, default=str))

    def one(self, sql, *params):
        return self.conn.execute(sql, params or None).fetchone()


def postgres_bin():
    """A PostgreSQL bin directory: PG_BIN, the newest /usr/lib/postgresql/*/bin (GitHub runners ship one), or pgserver."""
    candidates = [os.environ.get("PG_BIN", "")]
    candidates += sorted(glob.glob("/usr/lib/postgresql/*/bin"), key=lambda p: int(re.sub(r"\D", "", p) or 0), reverse=True)
    try:
        import pgserver
        candidates.append(str(Path(pgserver.__file__).parent / "pginstall" / "bin"))
    except ImportError:
        pass
    for path in candidates:
        if path and Path(path, "initdb").exists() and Path(path, "pg_ctl").exists():
            return Path(path)
    return None


@pytest.fixture(scope="session")
def pg_server(tmp_path_factory):
    pytest.importorskip("psycopg")
    bin_dir = postgres_bin()
    if bin_dir is None:
        pytest.skip("no PostgreSQL binaries (set PG_BIN)")
    root = tmp_path_factory.mktemp("pg")
    data, sockets = root / "data", Path(tempfile.mkdtemp(prefix="pg"))  # a short path: socket paths are limited to 107 bytes
    subprocess.run([bin_dir / "initdb", "-D", data, "-U", "postgres", "--auth=trust", "--no-sync", "-E", "UTF8"],
                   check=True, capture_output=True)
    subprocess.run([bin_dir / "pg_ctl", "-D", data, "-l", root / "log", "-w", "-o",
                    f"-k {sockets} -c listen_addresses='' -c fsync=off", "start"], check=True, capture_output=True)
    yield f"host={sockets} user=postgres"
    subprocess.run([bin_dir / "pg_ctl", "-D", data, "-m", "immediate", "stop"], capture_output=True)


@pytest.fixture
def db(pg_server):
    import psycopg
    from psycopg.rows import dict_row
    name = f"t_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(f"{pg_server} dbname=postgres", autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    conn = psycopg.connect(f"{pg_server} dbname={name}", autocommit=True, cursor_factory=psycopg.RawCursor, row_factory=dict_row)
    yield WindmillLike(conn)
    conn.close()


def test_split_sql_keeps_function_bodies_whole():
    parts = split_sql(ss.LOAD_SQL)
    body = [x for x in parts if "guard_signal() RETURNS" in x]
    assert len(body) == 1 and "RETURN NEW;" in body[0] and body[0].rstrip().endswith("$$;")
    assert parts[-1].strip().startswith("SELECT * FROM screener.signals")


def stored_row(**over):
    row = {"strategy": "pullback", "ticker": "AAA", "signal_date": "2026-11-02", "direction": "long", "live": True, "score": 60,
           "regime": "bullish", "sector": "Technology", "sector_trend": "up", "action": "long", "entry": 10.0, "stop": 9.0,
           "target": 12.0, "reward_risk": 2.0, "atr14": 0.5, "signal_close": 9.9, "beta": 1.2, "holding_days": 3,
           "original": {"warnings": []}, **{k: None for k in ss.STATE_FIELDS}, "status": "pending", "price_factor": 1.0,
           "data_status": "ok", "last_data_date": "2026-11-02", "stale_days": 0}
    row.update(over)
    return row


def write(db, new=(), updates=(), as_of="2026-11-17"):
    return db(ss.WRITE_SQL, list(new), list(updates), as_of, "neutral", 10, 1, {"regime": "neutral"}, [{"ticker": "AAA"}])[0]


def test_schema_is_idempotent_and_loads_active_signals(db):
    assert db(ss.LOAD_SQL) == [] and db(ss.LOAD_SQL) == []
    assert write(db, [stored_row(), stored_row(ticker="BBB", status="not_triggered")]) == {"inserted": 2, "updated": 0, "run_id": 1}
    loaded = db(ss.LOAD_SQL)
    assert [(r["ticker"], r["closed_at"] is None) for r in loaded] == [("AAA", True), ("BBB", False)]
    active = loaded[0]
    assert active["ticker"] == "AAA" and active["signal_date"] == "2026-11-02" and active["original"] == {"warnings": []}
    assert active["closed_at"] is None and active["id"] == 1
    assert db.one("SELECT closed_at IS NOT NULL AS closed FROM screener.signals WHERE ticker = 'BBB'")["closed"]


def test_reruns_insert_nothing_twice(db):
    db(ss.LOAD_SQL)
    assert write(db, [stored_row()])["inserted"] == 1
    changed = stored_row(score=99, entry=11.0)  # same key: the original row wins
    assert write(db, [changed])["inserted"] == 0
    row = db.one("SELECT score, entry FROM screener.signals")
    assert row == {"score": 60, "entry": 10.0}
    assert db.one("SELECT count(*) AS n, max(inserted) AS i FROM screener.runs") == {"n": 2, "i": 1}


def update_for(row_id, **state):
    return {"id": row_id, **{k: None for k in ss.STATE_FIELDS}, "price_factor": 1.0, "data_status": "ok", "stale_days": 0,
            "last_data_date": "2026-11-17", **state}


def test_active_signals_update_until_closed_then_freeze(db):
    db(ss.LOAD_SQL)
    write(db, [stored_row()])
    assert write(db, updates=[update_for(1, status="open", fill=10.0, fill_date="2026-11-03", r_now=0.4, bars_held=2)])["updated"] == 1
    assert db.one("SELECT status, r_now, closed_at FROM screener.signals") == {"status": "open", "r_now": 0.4, "closed_at": None}
    closing = update_for(1, status="target", fill=10.0, exit=12.0, exit_date="2026-11-05", r=2.0, bars_held=3)
    assert write(db, updates=[closing])["updated"] == 1
    assert db.one("SELECT closed_at IS NOT NULL AS closed, r FROM screener.signals") == {"closed": True, "r": 2.0}
    assert write(db, updates=[update_for(1, status="stopped", r=-1.0)])["updated"] == 0  # a closed signal is skipped
    assert [r["closed_at"] is not None for r in db(ss.LOAD_SQL)] == [True]
    write(db, [stored_row(ticker="OLD", signal_date="2020-01-02", status="stopped", exit_date="2020-01-10", r=-1.0)])
    assert [r["ticker"] for r in db(ss.LOAD_SQL)] == ["AAA"]
    assert db.one("SELECT status, r FROM screener.signals") == {"status": "target", "r": 2.0}


@pytest.mark.parametrize("statement, message", [
    ("UPDATE screener.signals SET r = 5 WHERE ticker = 'BBB'", "is closed and cannot change"),
    ("UPDATE screener.signals SET entry = 5 WHERE ticker = 'AAA'", "original fields"),
    ("UPDATE screener.signals SET original = '{}' WHERE ticker = 'AAA'", "original fields"),
    ("UPDATE screener.signals SET signal_date = '2026-11-03' WHERE ticker = 'AAA'", "original fields"),
    ("DELETE FROM screener.signals WHERE ticker = 'AAA'", "cannot be deleted"),
    ("TRUNCATE screener.signals", "cannot be truncated"),
    ("UPDATE screener.signals SET status = 'won' WHERE ticker = 'AAA'", "check constraint"),
    ("UPDATE screener.signals SET status = 'target' WHERE ticker = 'AAA'", "check constraint"),  # closed needs closed_at
])
def test_database_refuses_changes_to_history(db, statement, message):
    import psycopg
    db(ss.LOAD_SQL)
    write(db, [stored_row(original={"warnings": ["x"]}), stored_row(ticker="BBB", status="stopped", r=-1.0, exit_date="2026-11-04")])
    with pytest.raises(psycopg.Error, match=message):
        db.conn.execute(statement)
    assert db.one("SELECT count(*) AS n FROM screener.signals")["n"] == 2
    db.conn.execute("UPDATE screener.signals SET r_now = 0.5 WHERE ticker = 'AAA'")  # the trade state of an active signal may change


def test_stats_per_strategy_and_live_flag(db):
    db(ss.LOAD_SQL)
    write(db, [stored_row(ticker="A1", status="target", r=2.0, exit_date="2026-11-05"),
               stored_row(ticker="A2", status="stopped", r=-1.0, exit_date="2026-11-05"),
               stored_row(ticker="A3", status="not_triggered"),
               stored_row(ticker="A4"),
               stored_row(ticker="B1", live=False, status="stopped", r=-1.0, exit_date="2026-11-04")])
    live, recomputed = db(ss.STATS_SQL)
    assert live == {"strategy": "pullback", "live": True, "signals": 4, "active": 1, "not_filled": 1, "closed_trades": 2, "winners": 1,
                    "average_r": 0.5, "total_r": 1.0, "data_unavailable": 0}
    assert recomputed["live"] is False and recomputed["closed_trades"] == 1 and recomputed["average_r"] == -1.0


# ---------------------------------------------------------------- stored signal state (no database)

CAL = sessions(10, date(2026, 11, 2))


def stored_bars(rows, start=date(2026, 11, 2)):
    return make_bars(rows, "AAA", start)


def test_stored_update_follows_the_trade_from_pending_to_target():
    row = {**stored_row(), "id": 7}
    bars = stored_bars([(9.8, 10, 9.6, 9.9, 1)])
    assert ss.stored_update(row, bars, CAL, CAL[0])["status"] == "pending"
    bars = stored_bars([(9.8, 10, 9.6, 9.9, 1), (10.1, 10.5, 9.9, 10.4, 1)])
    state = ss.stored_update(row, bars, CAL, CAL[1])
    assert (state["status"], state["fill"], state["r_now"], state["bars_left"], state["data_status"]) == ("open", 10.1, 0.273, 2, "ok")
    assert set(state) == {"id", *ss.STATE_FIELDS} and state["last_data_date"] == CAL[1].isoformat() and state["stale_days"] == 0
    bars = stored_bars([(9.8, 10, 9.6, 9.9, 1), (10.1, 10.5, 9.9, 10.4, 1), (10.5, 12.5, 10.4, 12.2, 1)])
    done = ss.stored_update(row, bars, CAL, CAL[2])
    assert (done["status"], done["exit"], done["r"], done["r_now"], done["bars_left"]) == ("target", 12.0, round(1.9 / 1.1, 3), None, None)


def test_stored_update_time_exit_uses_the_stored_holding_days():
    row = {**stored_row(holding_days=2), "id": 1}
    bars = stored_bars([(9.8, 10, 9.6, 9.9, 1), (10.1, 10.5, 9.9, 10.4, 1), (10.4, 10.8, 10.2, 10.6, 1)])
    state = ss.stored_update(row, bars, CAL, CAL[2])
    assert state["status"] == "time_exit" and state["exit"] == 10.6 and state["bars_held"] == 2


def test_stored_update_keeps_original_prices_after_a_split():
    row = {**stored_row(), "id": 1}
    rows = [(9.8, 10, 9.6, 9.9, 1), (10.1, 10.5, 9.9, 10.4, 1)]
    split = stored_bars([tuple(x / 2 for x in r[:4]) + (r[4] * 2,) for r in rows])  # 2:1 split adjusts the whole history
    state = ss.stored_update(row, split, CAL, CAL[1])
    assert state["price_factor"] == 0.5 and "adjusted by 0.5000" in state["data_note"]
    assert (state["status"], state["fill"], state["last_close"], state["r_now"]) == ("open", 10.1, 10.4, 0.273)


def test_stored_update_marks_missing_data_without_closing():
    row = {**stored_row(status="open", fill=10.1, fill_date="2026-11-03", r_now=0.3, last_data_date="2026-11-04"), "id": 3}
    state = ss.stored_update(row, None, CAL, CAL[6], "chart data is for another ticker")
    assert (state["status"], state["fill"], state["r_now"]) == ("open", 10.1, 0.3)
    assert (state["data_status"], state["data_note"], state["stale_days"], state["last_data_date"]) == (
        "unavailable", "chart data is for another ticker", 4, "2026-11-04")
    late = ss.stored_update(row, stored_bars([(1, 1, 1, 1, 1)], date(2026, 11, 9)), CAL, CAL[6])
    assert late["data_status"] == "unavailable" and "not in the price history" in late["data_note"] and late["status"] == "open"


def test_stored_update_short_signal():
    row = {**stored_row(strategy="breakdown", direction="short", entry=10.0, stop=11.0, target=8.0, signal_close=10.2), "id": 2}
    bars = stored_bars([(10.3, 10.4, 10.1, 10.2, 1), (9.9, 10.0, 7.9, 8.1, 1)])
    state = ss.stored_update(row, bars, CAL, CAL[1])
    assert (state["status"], state["fill"], state["exit"], state["r"]) == ("target", 9.9, 8.0, round(1.9 / 1.1, 3))


def test_select_new_one_trade_per_key_at_a_time():
    stored = [{**stored_row(status="open"), "id": 1}, {**stored_row(ticker="BBB", status="open"), "id": 2},
              {**stored_row(ticker="DDD", signal_date="2026-10-20", status="target", exit_date="2026-10-28"), "id": 3}]
    updates = [{"id": 2, "status": "stopped", "exit_date": "2026-11-06"}]
    candidates = [
        stored_row(signal_date="2026-11-02"),                    # the stored signal itself: already known
        stored_row(ticker="DDD", signal_date="2026-10-20"),      # a stored closed signal: known
        stored_row(ticker="DDD", signal_date="2026-10-27"),      # inside its trade: busy
        stored_row(signal_date="2026-10-30", status="not_triggered"),  # before the open AAA signal: allowed
        stored_row(signal_date="2026-11-05"),                    # AAA still open: busy
        stored_row(ticker="BBB", signal_date="2026-11-06"),      # BBB closed on its exit date: busy that day
        stored_row(ticker="BBB", signal_date="2026-11-09"),      # after the exit: new
        stored_row(ticker="BBB", signal_date="2026-11-10"),      # the new BBB signal is pending: busy
        stored_row(ticker="CCC", signal_date="2026-11-03", status="not_triggered"),
        stored_row(ticker="CCC", signal_date="2026-11-04"),      # the previous one never filled: new
        stored_row(strategy="breakout", signal_date="2026-11-05"),  # another strategy: new
    ]
    keep, skipped = ss.select_new(stored, updates, candidates)
    assert [(r["strategy"], r["ticker"], r["signal_date"]) for r in keep] == [
        ("pullback", "AAA", "2026-10-30"), ("pullback", "CCC", "2026-11-03"), ("pullback", "CCC", "2026-11-04"),
        ("breakout", "AAA", "2026-11-05"), ("pullback", "BBB", "2026-11-09")]
    assert [(r["ticker"], r["signal_date"]) for r in skipped] == [
        ("DDD", "2026-10-27"), ("AAA", "2026-11-05"), ("BBB", "2026-11-06"), ("BBB", "2026-11-10")]


def test_new_row_from_a_live_signal_and_a_recomputed_one():
    live = run(ss.evaluate_pullback, pullback_rows())
    item = {**live, "action": "watch", "regime": "neutral", "sector": "Technology", "sector_trend": "up", "sector_etf": "XLK",
            "warnings": ["w"], "beta": 1.3, "holding_days": 40}
    row = ss.new_row(item, True, "2026-11-17")
    assert set(row) == set(ss.ORIGINAL_FIELDS) | set(ss.STATE_FIELDS)
    assert row["live"] and row["status"] == "pending" and row["signal_close"] == pytest.approx(pullback_rows()[-1][3])
    assert row["entry"] == live["levels"]["entry"] and row["atr14"] == live["indicators"]["atr14"]
    assert row["original"]["warnings"] == ["w"] and row["original"]["sector_etf"] == "XLK" and len(row["original"]["scoring"]) == len(live["scoring"])
    json.dumps(row)
    tracked = {"strategy": "breakout", "direction": "long", "ticker": "BBB", "signal_date": "2026-11-10", "score": 70, "regime": "bullish",
               "sector_trend": "up", "action": "long", "beta": None, "holding_days": 38, "atr14": 1.5, "signal_close": 50.0, "entry": 50.0,
               "stop": 48.0, "target": 56.0, "risk_per_share": 2.0, "reward_risk": 3.0, "status": "stopped", "fill": 50.2,
               "fill_date": "2026-11-11", "exit": 48.0, "exit_date": "2026-11-12", "r": -1.1, "bars_held": 2, "gap": False,
               "ambiguous": None, "sector": "Energy"}
    old = ss.new_row(tracked, False, "2026-11-17")
    assert not old["live"] and old["status"] == "stopped" and old["r"] == -1.1 and old["sector"] == "Energy"
    assert "not applied" in old["original"]["note"]


# ---------------------------------------------------------------- main with persist


def test_main_persists_and_follows_signals(offline, db, monkeypatch):
    monkeypatch.setattr(ss, "datatable_query", lambda name=ss.DATA_TABLE: db)
    first = ss.main(tickers="PULL,BRK", track_days=0, persist=True)["persistence"]
    assert first["inserted"] == len(first["new"]) > 0 and first["updated"] == 0 and first["run_id"] == 1
    assert {(r["ticker"], r["status"]) for r in first["new"]} >= {("PULL", "pending"), ("BRK", "pending")}
    again = ss.main(tickers="PULL,BRK", track_days=0, persist=True)["persistence"]
    assert again["inserted"] == 0 and again["updated"] == first["inserted"] and again["new"] == []
    stored = db(ss.LOAD_SQL)
    assert len(stored) == first["inserted"] and all(r["live"] and r["status"] == "pending" for r in stored)
    assert again["skipped_busy"] == first["skipped_busy"] == []

    # A new session: PULL left the screen and its chart cannot be loaded, BRK is still there.
    for name in [k for k in offline if k != "_sent"]:
        offline[name] = offline[name] + [offline[name][-1]]
    pull_rows = offline.pop("PULL")
    later = ss.main(tickers="BRK", track_days=0, persist=True)
    stored = {(r["ticker"], r["strategy"]): r for r in db(ss.LOAD_SQL) if r["closed_at"] is None}
    assert stored[("PULL", "pullback")]["data_status"] == "unavailable" and stored[("PULL", "pullback")]["status"] == "pending"
    assert stored[("PULL", "pullback")]["stale_days"] == 1
    assert [r["ticker"] for r in later["persistence"]["data_unavailable"]] == ["PULL"]

    # The data comes back: PULL is followed again even though it is not in the screen.
    offline["PULL"] = pull_rows + [pull_rows[-1]]
    ss.main(tickers="BRK", track_days=0, persist=True)
    pull = db.one("SELECT status, data_status, stale_days FROM screener.signals WHERE ticker = 'PULL' AND strategy = 'pullback'")
    assert pull["data_status"] == "ok" and pull["stale_days"] == 0 and pull["status"] != "pending"
    assert db.one("SELECT count(*) AS n FROM screener.runs")["n"] == 4


def test_main_backfills_recomputed_signals_as_not_live(offline, db, monkeypatch):
    monkeypatch.setattr(ss, "datatable_query", lambda name=ss.DATA_TABLE: db)
    for name in [k for k in offline if k != "_sent"]:
        offline[name] = offline[name] + [offline[name][-1]] * 2
    out = ss.main(tickers="PULL,BRK", track_days=5, persist=True)["persistence"]
    rows = db.conn.execute("SELECT ticker, strategy, live, status FROM screener.signals ORDER BY ticker, strategy").fetchall()
    assert rows and all(not r["live"] for r in rows) and out["inserted"] == len(rows)
    assert {r["ticker"] for r in rows} == {"PULL", "BRK"}
    again = ss.main(tickers="PULL,BRK", track_days=5, persist=True)["persistence"]
    assert again["inserted"] == 0 and again["skipped_busy"] == []


def test_main_without_persist_never_touches_the_data_table(offline, monkeypatch):
    monkeypatch.setattr(ss, "datatable_query", lambda name=ss.DATA_TABLE: pytest.fail("data table used"))
    assert "persistence" not in ss.main(tickers="PULL", track_days=0)


def test_email_lists_tracked_signals():
    market = {"regime": "neutral", "favoured": [], "breadth": {"above_sma200": 5, "sector_etfs": 11},
              "benchmark": {"ticker": "QQQ", "close": 1.0, "vs_sma200": -0.02, "change_20d": None}}
    persistence = {"active": [{}], "inserted": 2, "closed_today": [{"ticker": "AAA", "strategy": "pullback", "status": "target", "r": 2.0}],
                   "data_unavailable": [{"ticker": "ZZZ"}]}
    html = ss.email_html({"market": market, "candidates": [], "persistence": persistence})
    assert "1 active, 2 new" in html and "AAA pullback target +2.00R" in html and "Data unavailable: ZZZ" in html


def run_break_rows():
    """A 74% run to 250, a flat top that lets EMA50 catch up, then the first close below EMA50 on a bearish bar."""
    return uptrend(200, 50, 1.0) + [(249.8, 251, 249, 250, 1_000_000)] * 60 + [(250, 250.5, 247, 247.5, 1_500_000)]


def test_run_break_first_close_below_ema50_after_a_run():
    bars = make_bars(run_break_rows())
    series = ss.compute(bars, {}, CFG)
    t = len(bars) - 1
    signal = ss.evaluate_run_break(bars, series, t, CFG)
    assert signal["qualified"] and signal["direction"] == "short" and 0 < signal["score"] <= 100
    got = {x["name"] for x in signal["scoring"] if x["earned"]}
    assert "selling_volume" in got and "weak_close" in got and sum(x["points"] for x in signal["scoring"]) == 100
    assert signal["levels"]["entry"] == 247.5 and signal["levels"]["reward_risk"] == 2.0
    assert signal["levels"]["stop"] == round(251 + 0.2 * series["atr14"][t], 2)
    assert signal["indicators"]["prior_run"] > 0.7 and "+74%" in ss._setup_text(signal)
    failed = [c["name"] for c in ss.evaluate_run_break(bars, series, t - 1, CFG)["checks"] if not c["passed"]]
    assert failed == ["first_close_below_ema50", "bearish_bar", "volume"]
    small = make_bars(uptrend(200, 200, 0.2) + [(249.8, 251, 249, 250, 1_000_000)] * 60 + [(250, 250.5, 247, 247.5, 1_500_000)])
    weak = ss.evaluate_run_break(small, ss.compute(small, {}, CFG), t, CFG)
    assert [c["name"] for c in weak["checks"] if not c["passed"]] == ["prior_run"]


def phase_rows():
    """Steady rise, a 10-day drop of 3 a day (correction), a bounce, then a new rise."""
    rows, close = uptrend(260, 100, 1.0), 359.0
    for _ in range(10):
        close -= 3
        rows.append((close + 2.5, close + 3, close - 0.5, close, 1_000_000))
    for _ in range(4):
        close += 3
        rows.append((close - 2.5, close + 0.5, close - 3, close, 1_000_000))
    for _ in range(12):
        close += 2
        rows.append((close - 1.5, close + 0.5, close - 2, close, 1_000_000))
    return rows


def test_market_phase_switches_and_advice():
    bars = make_bars(phase_rows(), "QQQ")
    phases = ss.market_phase(bars, {}, CFG)
    at = lambda i: phases[bars.dates[i]]
    assert phases[bars.dates[100]] is None  # not enough history
    assert at(259)["phase"] == "uptrend" and at(259)["decline"] is None and at(259)["drawdown"] == 0
    assert at(262)["phase"] == "pullback" and at(262)["switched"] and at(262)["previous"] == "uptrend"
    assert at(263)["phase"] == "pullback" and not at(263)["switched"] and at(263)["since"] == bars.dates[262].isoformat()
    assert at(265)["decline"] == "correction" and at(265)["phase"] == "above_ema50"  # 5% off the high, still above EMA50
    assert at(267)["phase"] == "falling" and at(269)["drawdown"] == round(329 / 359 - 1, 4) and not at(269)["deep"]
    assert at(271)["phase"] == "bounce" and at(271)["previous"] == "falling" and at(271)["bounce_atr"] >= 2
    assert at(len(bars) - 1)["phase"] == "uptrend" and at(len(bars) - 1)["decline"] is None
    assert ss.bounce_long(at(271)) and ss.index_long_day(at(271)) and not ss.index_long_day(at(272))
    assert not ss.bounce_long(at(262)) and not ss.bounce_long(at(267))
    text = ss.phase_advice(at(271), CFG)
    assert text.startswith("ALERT: bounce inside a decline started today. Proposal: a tight long on the benchmark")
    assert "SWITCH today from falling to bounce (-6.7% from the " in text and ", correction)" in text
    assert "Tight long the bounce: pullback setups become long for 10 sessions" in text
    assert "back to a put debit spread at the rejection" in text
    # in a bounce inside a decline only pullbacks become (tight) longs, whatever the regime
    assert ss.action_for("long", "bearish", "down", "pullback", "bear", True) == "long"
    assert ss.action_for("long", "bearish", None, "breakout", "bear", True) == "no_trade"
    assert ss.action_for("short", "bearish", None, "dead_cat", "bear", True) == "bear_put_spread"
    assert ss.action_for("short", "bearish", None, "rally_rejection", "bear", True) == "watch"  # it lost as a spread
    assert ss.phase_advice(at(263), CFG).startswith(f"Phase pullback since {bars.dates[262].isoformat()} (after uptrend)")
    assert ss.phase_advice(None) .startswith("Market phase unknown")
    # a bearish regime is a decline whatever the drawdown; no run and no extension means no correction
    assert ss.market_phase(bars, {bars.dates[259]: "bearish"}, CFG)[bars.dates[259]]["decline"] == "bear"
    flat = ss.market_phase(bars, {}, {**CFG, "correction_run": 5.0, "correction_extension": 5.0})
    assert flat[bars.dates[269]]["decline"] is None and flat[bars.dates[269]]["phase"] == "pullback"


def test_bear_put_debit_spread_plan_and_recommendation():
    phase = {"decline": "correction", "deep": True}
    plan = ss.put_spread_plan(100.0, date(2026, 2, 16), phase["decline"], phase["deep"], CFG)
    assert plan["type"] == "bear put debit spread" and plan["max_loss"] == "the debit paid"
    assert plan["legs"] == [{"buy": 100.0, "sell": 95.0}] and plan["sessions"] == 5  # short-dated: 5 sessions, not 30-45
    assert plan["expiry_after"] == "2026-03-02" and plan["exit_by"] == "2026-02-23" and plan["take_profit"] == 0.5
    index = ss.put_spread_plan(100.0, date(2026, 2, 16), "bear", False, CFG, CFG["index_put_spread_days"])
    assert index["sessions"] == 10 and index["exit_by"] == "2026-03-02" and index["expiry_after"] == "2026-03-09"
    q = {"ticker": "RALY", "strategy": "breakdown", "direction": "short", "action": "bear_put_spread", "regime": "neutral",
         "levels": {"entry": 99.0, "stop": 104.0, "target": 90.0, "reward_risk": 1.8}, "scoring": [], "indicators": {},
         "holding_days": 38, "time_exit": "2026-02-23", "put_spread": plan}
    text = ss.recommendation(q)
    assert text.startswith("RALY: PROPOSED BEAR PUT DEBIT SPREAD (bear put debit spread trigger: +0.01 / -0.10")
    assert "buy the 100.0 put and sell the 95.0 put, expiry after 2026-03-02" in text and "short-dated debit spread" in text
    assert "worth 50% of the strike width, else close by 2026-02-23; the most you can lose is the debit" in text
    assert "deep in the decline, the worst case" in text and "stop 104.0" not in text


def test_main_keeps_rally_rejection_watch_only_in_a_correction(offline):
    offline["QQQ"] = uptrend(289, 200, 0.5) + [(343 - 1.8 * k, 344 - 1.8 * k, 341 - 1.8 * k, 342 - 1.8 * k, 1_000_000) for k in range(12)]
    result = ss.main(tickers="RALY,PULL", strategy="all")
    market = result["market"]
    assert market["short_setups"] == "bear_put_spread" and market["actions"]["rally_rejection"] == "watch"
    assert "rally_rejection" not in market["favoured"] and "dead_cat" in market["favoured"]
    (q,) = result["results"]["rally_rejection"]["qualified"]
    assert q["action"] == "watch" and q["put_spread"] is None
    row = [c for c in result["candidates"] if c["ticker"] == "RALY"][0]
    assert "RALY: WATCH ONLY, no put spread on this setup (it lost in the backtest)" in row["recommendation"]
    short = ss.email_html(ss.email_view(result, True))  # the watch row keeps the score and the entry-stop levels
    assert "<th " in short and ">Score</th>" in short and ">Entry-stop</th>" in short
    assert f">{ss.score_text(row)}</td><td {ss.TD}>{row['entry']:g}-{row['stop']:g}</td>" in short


def test_main_proposes_bear_put_debit_spreads_in_a_correction(offline, monkeypatch):
    monkeypatch.setattr(ss, "NO_SPREAD_STRATEGIES", frozenset())  # the spread path, on the rally rejection fixture
    offline["QQQ"] = uptrend(289, 200, 0.5) + [(343 - 1.8 * k, 344 - 1.8 * k, 341 - 1.8 * k, 342 - 1.8 * k, 1_000_000) for k in range(12)]
    result = ss.main(tickers="RALY,PULL", strategy="all", settings={"compact_report": 0}, email="trader@example.com")
    market = result["market"]
    assert market["phase"]["decline"] == "correction" and market["phase"]["drawdown"] <= -0.05
    assert market["short_setups"] == "bear_put_spread" and market["actions"]["breakdown"] == "bear_put_spread"
    assert "bear put debit spreads only, never a short" in market["phase"]["advice"]
    assert market["actions"]["pullback"] == "long" and "rally_rejection" in market["favoured"]
    (q,) = result["results"]["rally_rejection"]["qualified"]
    assert q["action"] == "bear_put_spread" and q["sector_trend"] == "up"  # the sector does not veto the spread
    assert q["put_spread"]["decline"] == "correction" and q["put_spread"]["legs"][0]["buy"] > q["put_spread"]["legs"][0]["sell"]
    row = [c for c in result["candidates"] if c["ticker"] == "RALY"][0]
    assert row["put_spread"] == q["put_spread"] and "PROPOSED BEAR PUT DEBIT SPREAD" in row["recommendation"]
    assert result["results"]["pullback"]["qualified"][0]["put_spread"] is None
    html = offline["_sent"][0][2]
    assert "<b>Market phase " in html and "RALY: PROPOSED" not in html and "<b>Proposed</b>: 1 of 1 setups" in html
    short = ss.email_html(ss.email_view(result, True))  # the spreads are in the intraday email
    assert "RALY: PROPOSED BEAR PUT DEBIT SPREAD" in short and "<b>Proposed</b>: 1 of 1 setups" in short and "PULL:" not in short


def test_settings_check_run_break_and_phase_windows():
    with pytest.raises(ValueError, match="120 or less"):
        ss.settings_with_defaults({"phase_high_bars": 200})
    with pytest.raises(ValueError, match="put_spread_take_profit"):
        ss.settings_with_defaults({"put_spread_take_profit": 1.5})
    cfg = ss.settings_with_defaults({"bounce_low_bars": 5.0, "put_spread_expiry_days": 3.0})
    assert cfg["bounce_low_bars"] == 5 and isinstance(cfg["put_spread_expiry_days"], int)


def dead_cat_rows(last=(171.5, 173.0, 168.8, 169.0, 1_500_000)):
    rows, close = uptrend(240, 100, 0.5), 219.5
    for _ in range(36):  # fall well below the 200-day lines
        close -= 2.0
        rows.append((close + 1.2, close + 1.5, close - 0.8, close, 1_000_000))
    for _ in range(8):  # bounce back up to EMA200
        close += 3.0
        rows.append((close - 2.0, close + 0.8, close - 2.3, close, 1_000_000))
    rows.append(last)  # rejected there
    return rows


def test_dead_cat_rejected_at_the_200_day_line():
    bars = make_bars(dead_cat_rows())
    series = ss.compute(bars, {}, CFG)
    t = len(bars) - 1
    signal = ss.evaluate_dead_cat(bars, series, t, CFG)
    assert signal["qualified"] and signal["direction"] == "short" and signal["score"] > 0
    assert sum(x["points"] for x in signal["scoring"]) == 100 and "sma200_falling" in {x["name"] for x in signal["scoring"]}
    assert signal["levels"]["line_name"] == "EMA200" and signal["levels"]["line"] == round(series["ema200"][t], 2)
    assert signal["levels"]["entry"] == 169.0 and signal["levels"]["stop"] == round(173.0 + 0.2 * series["atr14"][t], 2)
    assert ss._setup_text(signal).startswith("dead cat bounce rejected at the EMA200 172.0")
    assert [c["name"] for c in ss.evaluate_dead_cat(bars, series, t - 1, CFG)["checks"] if not c["passed"]] == ["rejected_at_200"]
    held = make_bars(dead_cat_rows((171.5, 173.0, 170.0, 172.5, 1_500_000)))  # closed above the open: no rejection
    failed = ss.evaluate_dead_cat(held, ss.compute(held, {}, CFG), t, CFG)["checks"]
    assert [c["name"] for c in failed if not c["passed"]] == ["rejected_at_200"]
    strict = {**CFG, "dead_cat_bounce_atr": 9.0}
    assert [c["name"] for c in ss.evaluate_dead_cat(bars, series, t, strict)["checks"] if not c["passed"]] == ["bounce", "rejected_at_200"]


def test_market_phase_dead_cat_alert_and_overextended_bull():
    bars = make_bars(dead_cat_rows(), "QQQ")
    phases = ss.market_phase(bars, {}, CFG)
    today, before = phases[bars.dates[-1]], phases[bars.dates[-2]]
    assert today["dead_cat"] == "EMA200" and before["dead_cat"] is None and today["phase"] == "bounce" and not today["overextended"]
    again = make_bars(dead_cat_rows() + [(170.0, 172.5, 167.0, 167.5, 1_000_000)], "QQQ")  # a second rejection the next day
    assert ss.market_phase(again, {}, CFG)[again.dates[-1]]["dead_cat"] is None  # the alert comes on the first rejection only
    assert ss.market_phase(again, {}, {**CFG, "dead_cat_alert_gap": 0})[again.dates[-1]]["dead_cat"] == "EMA200"
    text = ss.phase_advice(today, CFG)
    assert text.startswith("ALERT: dead cat bounce rejected at the benchmark's EMA200 today. Proposal: a bear put debit spread")
    hot = make_bars(uptrend(300, 100, 1.0), "QQQ")
    info = ss.market_phase(hot, {}, CFG)[hot.dates[-1]]
    assert info["phase"] == "uptrend" and info["overextended"] and info["vs_sma200"] > 0.3 and ss.spread_context(info) == "overextended"
    assert "Overextended bull market (benchmark +33% vs its SMA200, minimum 15%)" in ss.phase_advice(info, CFG)
    assert not ss.market_phase(hot, {}, {**CFG, "overextended_bull": 0.5})[hot.dates[-1]]["overextended"]
    # in an overextended bull market SHORT setups become debit spreads; LONG setups keep the regime's action
    assert ss.action_for("short", "bullish", "up", "dead_cat", ss.spread_context(info)) == "bear_put_spread"
    assert ss.action_for("long", "bullish", "up", "breakout", ss.spread_context(info)) == "long"
    assert ss.spread_context(None) is None and ss.spread_context({"decline": "bear", "overextended": False}) == "bear"


def test_main_proposes_an_index_debit_spread_on_a_dead_cat_rejection(offline):
    offline["QQQ"] = uptrend(20, 90, 0.5) + dead_cat_rows()
    result = ss.main(tickers="PULL", strategy="all", email="trader@example.com")
    market = result["market"]
    assert market["phase"]["dead_cat"] == "EMA200" and market["phase"]["advice"].startswith("ALERT: dead cat bounce")
    spread = market["index_put_spread"]
    assert spread["ticker"] == "QQQ" and spread["legs"][0] == {"buy": 169.0, "sell": 160.55} and spread["type"] == "bear put debit spread"
    assert market["actions"]["dead_cat"] == "bear_put_spread"
    assert "BEAR PUT SPREAD" not in offline["_sent"][0][2]  # evening email: long side only
    html = ss.email_html(ss.email_view(result, True))
    assert "QQQ: BEAR PUT SPREAD (index)" in html and "<td style='padding:0 14px 0 0;font-size:15px'><b>169</b></td><td style='padding:0 14px 0 0;font-size:15px'><b>160.55</b></td>" in html


def test_dead_cat_setting_limits():
    with pytest.raises(ValueError, match="dead_cat_below_bars"):
        ss.settings_with_defaults({"dead_cat_below_bars": 25})


def test_main_proposes_tight_longs_on_a_bounce_inside_a_decline(offline):
    offline["QQQ"] = uptrend(29, 71, 1.0) + phase_rows()[:272]  # the benchmark's bounce starts on the last day
    result = ss.main(tickers="PULL,BRK", strategy="all", email="trader@example.com")
    market = result["market"]
    phase = market["phase"]
    assert phase["phase"] == "bounce" and phase["switched"] and phase["decline"] == "correction"
    assert market["phase"]["advice"].startswith("ALERT: bounce inside a decline started today. Proposal: a tight long")
    plan = market["index_long"]
    assert plan["ticker"] == "QQQ" and plan["type"] == "tight long" and plan["sessions"] == 10 and market["index_put_spread"] is None
    rows = offline["QQQ"]
    a14 = ss.atr([r[1] for r in rows], [r[2] for r in rows], [r[3] for r in rows], 14)[-1]
    assert plan["stop_atr"] == 1.5 and plan["atr"] == round(a14, 2) and plan["stop"] == round(rows[-1][3] - 1.5 * a14, 2)
    assert "1.5 ATR below the close: move it with your fill" in offline["_sent"][-1][2] or "1.5 ATR" in ss.email_html(result)
    assert plan["target"] is None or plan["target"] > plan["close"]
    assert market["actions"]["pullback"] == "long"
    pull, = result["results"]["pullback"]["qualified"]
    assert pull["action"] == "long" and pull["tight_long"] and pull["holding_days"] == 10
    row = next(c for c in result["candidates"] if c["strategy"] == "pullback")
    assert "tight long on a bounce inside a decline" in row["recommendation"] and "(10 sessions)" in row["recommendation"]
    assert "TIGHT LONG" not in offline["_sent"][0][2]  # the evening email: 30-45 session longs only
    day = ss.email_html(ss.email_view(result, True))
    assert "QQQ: TIGHT LONG (index)" in day and "next open" in day and "PULL" in day


def cooling_rows():
    """An overextended rise (+33% vs the SMA200), then six days down: a pullback right after it."""
    rows = uptrend(300, 100, 1.0)
    close = rows[-1][3]
    for _ in range(6):
        close -= 2.5
        rows.append((close + 1, close + 1.5, close - 1, close, 1_000_000))
    return rows


def test_long_setups_are_watch_only_in_a_pullback_right_after_an_overextended_market():
    bars = make_bars(cooling_rows(), "QQQ")
    phases = ss.market_phase(bars, {}, CFG)
    last, top = phases[bars.dates[-1]], phases[bars.dates[-7]]
    assert last["phase"] == "pullback" and last["decline"] is None and last["after_overextended"] and ss.after_overextended(last)
    assert top["phase"] == "uptrend" and top["overextended"] and not top["after_overextended"]
    assert not ss.market_phase(bars, {}, {**CFG, "overextended_bull": 0.5})[bars.dates[-1]]["after_overextended"]
    assert ss.phase_advice(last, CFG).count("LONG setups are watch only") == 1
    for strategy in ("pullback", "breakout", "squeeze"):
        assert ss.action_for("long", "bullish", "up", strategy, None, False, True) == "watch"
        assert ss.action_for("long", "bullish", "up", strategy, None, False, False) == "long"
    # still 15%+ above the SMA200: SHORT setups stay put debit spreads
    assert ss.action_for("short", "bullish", "up", "dead_cat", ss.spread_context(last), False, True) == "bear_put_spread"
    q = {"action": "watch", "regime": "bullish", "direction": "long", "strategy": "breakout", "after_overextended": True}
    assert ss._verdict(q) == "WATCH ONLY, pullback right after an overextended market"


def test_main_keeps_longs_watch_only_right_after_an_overextended_market(offline):
    offline["QQQ"] = cooling_rows()[-301:]
    result = ss.main(tickers="PULL,BRK", strategy="all")
    market = result["market"]
    assert market["phase"]["after_overextended"] and market["phase"]["advice"].startswith("Phase pullback")
    assert market["actions"]["pullback"] == "watch" and market["actions"]["breakout"] == "watch"
    assert not {"pullback", "breakout", "squeeze"} & set(market["favoured"]) and "dead_cat" in market["favoured"]
    rows = [c for c in result["candidates"] if c["direction"] == "long"]
    assert rows and all(c["action"] == "watch" for c in rows)
    assert all("WATCH ONLY, pullback right after an overextended market" in c["recommendation"] for c in rows)


# ---------------------------------------------------------------- momentum hold and run break volume


def test_adx_trend_up_in_a_rising_market_and_causal():
    rows = uptrend(80, 50, 0.5)
    bars = make_bars(rows)
    a, pdi, ndi = ss.adx(bars.high, bars.low, bars.close)
    assert a[26] is None and a[27] is not None  # first ADX after 2n - 1 bars of DX
    assert a[-1] > 90 and pdi[-1] > ndi[-1] and ss.trend_up(bars, 20)[-1]
    down = make_bars(rows + downtrend(30, rows[-1][3], -2.0))
    a2, pdi2, ndi2 = ss.adx(down.high, down.low, down.close)
    assert a2[:80] == a and pdi2[-1] < ndi2[-1] and not ss.trend_up(down, 20)[-1]


def test_momentum_hold_ignores_the_stop_while_the_trend_was_on():
    bars = future([(10, 10.5, 8.5, 10.2, 1), (10, 10.2, 8.8, 9.5, 1)])
    out = ss._simulate(bars, 0, signal("breakout", 0, 9, 12), 2, [True, False, False])
    assert out["outcome"] == "stop" and out["exit_date"] == bars.dates[2].isoformat() and out["r"] == -1.0
    assert ss.simulate(bars, 0, signal("breakout", 0, 9, 12), 2)["exit_date"] == bars.dates[1].isoformat()


def test_momentum_hold_past_the_time_exit_until_the_last_bar():
    rows = [(10, 10.5, 9.6, 10.2, 1), (10.2, 10.6, 9.8, 10.4, 1), (10.4, 10.8, 10.0, 10.6, 1)]
    held = ss._simulate(future(rows), 0, signal("breakout", 0, 9, 12), 2, [True] * 4)
    assert held["outcome"] == "held_open" and held["exit"] == 10.6 and held["r"] == 0.6 and held["bars_held"] == 3
    plain = ss._simulate(future(rows), 0, signal("breakout", 0, 9, 12), 2, [True, True, False, False])
    assert plain["outcome"] == "timeout" and plain["exit"] == 10.4


def test_momentum_hold_past_the_target_exits_the_open_after_the_trend_ends():
    rows = [(10, 10.5, 9.6, 10.2, 1), (10.5, 12.3, 10.4, 12.1, 1), (12, 12.5, 11.8, 12.4, 1), (12.2, 12.6, 11.9, 12.0, 1)]
    bars = future(rows)
    on = [True, True, True, False, False]
    out = ss._simulate(bars, 0, signal("breakout", 0, 9, 12), 2, on)
    assert out["outcome"] == "momentum" and out["exit"] == 12.0 + 0.2 and out["exit_date"] == bars.dates[4].isoformat()
    assert out["r"] == pytest.approx(2.2)
    status = ss._track(bars, 0, signal("breakout", 0, 9, 12), 2, on)
    assert status["status"] == "time_exit" and "momentum hold ended" in status["detail"] and status["exit"] == 12.2
    open_now = ss._track(future(rows[:3]), 0, signal("breakout", 0, 9, 12), 2, on[:4])
    assert open_now["status"] == "open" and open_now["bars_left"] == 0 and "momentum hold" in open_now["detail"]
    assert ss.simulate(bars, 0, signal("breakout", 0, 9, 12), 2)["outcome"] == "target"


def test_momentum_hold_through_simulate_uses_the_adx_trend_and_skips_shorts():
    rows = uptrend(80, 50, 0.5)
    rows += [(rows[-1][3] + 0.5 * k - 0.2, rows[-1][3] + 0.5 * k + 1, rows[-1][3] + 0.5 * k - 1, rows[-1][3] + 0.5 * k, 1_000_000)
             for k in range(1, 6)]
    rows += downtrend(15, rows[-1][3], -2.0)
    bars = make_bars(rows)
    t = 79
    sig = signal("breakout", 0, 30.0, bars.close[t] + 1.5)
    assert ss.simulate(bars, t, sig, 3)["outcome"] == "target"
    out = ss.simulate(bars, t, sig, 3, 20)
    on = ss.trend_up(bars, 20)
    off = next(j for j in range(t + 1, len(bars)) if not on[j])
    assert out["outcome"] == "momentum" and out["exit_date"] == bars.dates[off + 1].isoformat() and out["exit"] == bars.open[off + 1]
    short = ss.simulate(bars, t, {"strategy": "rally_rejection", "levels": {"entry": 200, "stop": 300, "target": 1}}, 3, 20)
    assert short == ss.simulate(bars, t, {"strategy": "rally_rejection", "levels": {"entry": 200, "stop": 300, "target": 1}}, 3)


def test_momentum_hold_setting_and_holding_rule():
    assert CFG["momentum_hold_adx"] == 20 and "ADX14 >= 20" in ss.holding_rule(CFG)["rule"]
    assert "ADX" not in ss.holding_rule(ss.settings_with_defaults({"momentum_hold_adx": 0}))["rule"]
    with pytest.raises(ValueError, match="momentum_hold_adx"):
        ss.settings_with_defaults({"momentum_hold_adx": 101})


def test_run_break_needs_volume_unless_turned_off():
    rows = run_break_rows()
    rows[-1] = rows[-1][:4] + (1_000_000,)
    quiet = make_bars(rows)
    t = len(quiet) - 1
    series = ss.compute(quiet, {}, CFG)
    assert CFG["run_break_min_rel_volume"] == 1.25 and failed(ss.evaluate_run_break(quiet, series, t, CFG)) == ["volume"]
    off = ss.settings_with_defaults({"run_break_min_rel_volume": 0})
    off_checks = ss.evaluate_run_break(quiet, series, t, off)
    assert off_checks["qualified"] and "volume" not in [c["name"] for c in off_checks["checks"]]
    loud = make_bars(run_break_rows())
    assert ss.evaluate_run_break(loud, ss.compute(loud, {}, CFG), t, CFG)["qualified"]


def sized_candidate(ticker, action="long", direction="long", score=50):
    return {"ticker": ticker, "direction": direction, "action": action, "score": score, "recommendation": f"{ticker}: proposed."}


def held(ticker, advice="hold", stalled=False, r_now=0.0, sessions=5):
    return {"ticker": ticker, "advice": advice, "stalled": stalled, "r_now": r_now, "sessions_held": sessions, "flags": []}


def test_positions_fill_free_slots_best_first():
    mine = [held(f"T{i}") for i in range(8)] + [held("WAIT"), held("GONE", "sell")]
    rows = [sized_candidate("T3"), sized_candidate("NEW1"), sized_candidate("SPRD", "bear_put_spread", "short"),
            sized_candidate("NEW2"), sized_candidate("SEEN", "watch"), sized_candidate("GONE")]
    sizing = ss.assign_positions(rows, mine, CFG)
    assert CFG["position_size"] == 0.10 and CFG["max_open_trades"] == 10
    assert sizing == {"position_size": 0.10, "max_open_trades": 10, "open": 10, "to_sell": 1, "held": 9, "proposed": 1,
                      "free": 0, "note": None}  # the position to sell frees its slot
    assert [r["position"] for r in rows] == [{"size": 0.0, "slot": None, "reason": "already open"},
                                              {"size": 0.10, "slot": 10, "reason": None}, None,
                                              {"size": 0.0, "slot": None, "reason": "no free slot"}, None,
                                              {"size": 0.0, "slot": None, "reason": "already open"}]
    assert rows[1]["recommendation"].endswith("Size: 10% of the budget (slot 10 of 10).")
    assert rows[3]["recommendation"].endswith("Size: none, 10 of 10 slots are taken; skip.")
    assert rows[0]["recommendation"].endswith("you already hold this ticker.")


def test_positions_without_persist_count_every_slot_free():
    rows = [sized_candidate(f"N{i}") for i in range(3)] + [sized_candidate("N0")]
    sizing = ss.assign_positions(rows, [], ss.settings_with_defaults({"position_size": 0.2, "max_open_trades": 2}), known=False)
    assert [r["position"]["slot"] for r in rows] == [1, 2, None, None] and rows[2]["position"]["reason"] == "no free slot"
    assert rows[3]["position"]["reason"] == "already proposed"
    assert rows[3]["recommendation"].endswith("already proposed above as another setup.")
    assert sizing["open"] is None and sizing["note"].startswith("your positions are unknown")


def test_swaps_replace_the_weakest_stalled_position_for_a_good_setup():
    mine = [held("FLAT", stalled=True, r_now=0.1, sessions=12), held("WORS", stalled=True, r_now=-0.4, sessions=15)] + \
           [held(f"T{i}") for i in range(8)]
    rows = [sized_candidate("LOW", score=55), sized_candidate("BEST", score=85), sized_candidate("BEST", "long", score=80),
            sized_candidate("GOOD", score=70), sized_candidate("MORE", score=65)]
    ss.assign_positions(rows, mine, CFG)
    pairs = ss.plan_swaps(rows, mine, CFG)
    assert pairs == [{"sell": "WORS", "buy": "BEST", "score": 85, "r_now": -0.4, "sessions_held": 15},
                     {"sell": "FLAT", "buy": "GOOD", "score": 70, "r_now": 0.1, "sessions_held": 12}]
    assert rows[1]["position"] == {"size": 0.10, "slot": None, "reason": "swap", "replaces": "WORS"}
    assert rows[1]["recommendation"] == "BEST: proposed. Swap: sell WORS (stalled: 15 sessions, -0.40R) and buy this at 10% of the budget."
    assert rows[0]["position"]["reason"] == rows[4]["position"]["reason"] == "no free slot"  # score below 60, no stalled left
    assert mine[1]["swap_for"] == "BEST" and mine[1]["flags"] == ["swap: sell it to buy BEST (score 85)"]
    assert ss.plan_swaps(rows, mine, ss.settings_with_defaults({"swap_stalled_days": 0})) == []


def position(**over):
    return {"id": 1, "ticker": "TEST", "buy_date": "2025-12-01", "buy_price": 100.0, "size": 0.1, "stop": None, "target": None,
            "note": None, **over}


def bars_and_series(rows):
    bars = make_bars(rows)
    return bars, ss.compute(bars, {}, CFG)


def test_position_holds_in_an_uptrend_with_levels_from_the_atr_rule():
    bars, series = bars_and_series(uptrend(300, 100, 0.5))
    buy_day = bars.dates[-6]
    status = ss.position_status(position(buy_date=buy_day.isoformat(), buy_price=bars.close[-6]), bars, series, CFG)
    atr = series["atr14"][len(bars) - 6]
    assert status["advice"] == "hold" and status["levels_from"] == "2 ATR below the buy" and status["data_status"] == "ok"
    assert status["stop"] == round(bars.close[-6] - 2 * atr, 4) and status["target"] == round(bars.close[-6] + 4 * atr, 4)
    assert status["sessions_held"] == 5 and status["return"] > 0 and status["r_now"] > 0 and status["flags"] == []
    assert status["reason"].startswith(f"{status['holding_days'] - 6} of {status['holding_days']} sessions left")


def test_position_sells_at_the_stop_and_flags_the_day():
    rows = uptrend(280, 100, 0.5) + downtrend(20, 239, -1.5)
    bars, series = bars_and_series(rows)
    buy = position(buy_date=bars.dates[275].isoformat(), buy_price=237.0, stop=230.0, target=260.0)
    plain = ss.settings_with_defaults({"momentum_hold_adx": 0})
    status = ss.position_status(buy, bars, series, plain, short_today=("run_break",), earnings_days=3)
    assert status["advice"] == "sell" and status["levels_from"] == "yours" and status["exit_price"] == 230.0
    assert status["reason"].startswith("the stop 230 was hit on ") and status["reason"].endswith("sell at the next open if you still hold it")
    assert status["flags"] == [f"closed below its EMA50 ({series['ema50'][-1]:.2f})", "earnings in 3 days",
                               "SHORT setup today (run_break): the price action turned weak"]


def test_position_time_exit_and_levels_from_the_screener_signal():
    bars, series = bars_and_series(uptrend(300, 100, 0.1))
    day = bars.dates[290]
    signal = {"strategy": "pullback", "signal_date": bars.dates[289].isoformat(), "stop": 120.0, "target": 140.0, "holding_days": 3}
    stored = [{**signal, "ticker": "TEST", "direction": "long", "live": True, "id": 7},
              {**signal, "ticker": "TEST", "direction": "long", "live": False, "id": 8, "signal_date": day.isoformat()},
              {**signal, "ticker": "TEST", "direction": "long", "live": True, "id": 9, "signal_date": "2020-01-02"}]
    found = ss.position_signal(stored, "TEST", day)
    assert found["id"] == 7 and ss.position_signal(stored, "OTHER", day) is None
    plain = ss.settings_with_defaults({"momentum_hold_adx": 0})
    status = ss.position_status(position(buy_date=day.isoformat(), buy_price=bars.close[290]), bars, series, plain, found)
    assert status["levels_from"] == f"the pullback signal of {bars.dates[289].isoformat()}" and status["holding_days"] == 3
    assert (status["stop"], status["target"]) == (120.0, 140.0)
    assert status["advice"] == "sell" and status["reason"].startswith(f"time exit: the 3 sessions since the buy ended on {bars.dates[292]}")
    assert ss.position_status(position(buy_date=day.isoformat(), buy_price=bars.close[290]), bars, series, CFG, found)["advice"] == "hold"


def test_position_stalls_and_unknowns():
    rows = uptrend(270, 100, 0.5) + [(234.8, 235.6, 234.4, 235.0, 1_000_000)] * 30
    bars, series = bars_and_series(rows)
    flat = ss.position_status(position(buy_date=bars.dates[285].isoformat(), buy_price=235.0, stop=230.0), bars, series,
                              ss.settings_with_defaults({"momentum_hold_adx": 0}))
    assert flat["advice"] == "hold" and flat["stalled"] and flat["sessions_held"] == 14 and flat["r_now"] == 0.0
    assert flat["flags"][-1] == "stalled: 14 sessions, +0.00R"
    later = ss.position_status(position(buy_date="2030-01-02"), bars, series, CFG)
    assert later["advice"] == "hold" and later["reason"].startswith("bought after the last completed session")
    gone = ss.position_unknown(position(), "chart data is for another ticker")
    assert gone["advice"] == "check" and gone["data_status"] == "unavailable" and "another ticker" in gone["reason"]


def test_tight_long_position_flags_the_first_shock_day():
    rows = uptrend(280, 100, 0.5) + [(239.0, 240.5, 238.5, 240.0, 1_000_000)] * 3 + [(239.0, 239.5, 228.0, 231.0, 3_000_000)]
    rows += [(231.0, 233.0, 230.0, 232.0, 1_000_000)] * 2
    bars, series = bars_and_series(rows)
    buy = dict(buy_date=bars.dates[281].isoformat(), buy_price=240.0, stop=220.0, target=260.0)
    plain = ss.settings_with_defaults({"momentum_hold_adx": 0})
    shock_day = bars.dates[283].isoformat()
    tight = ss.position_status(position(**buy, note="QQQ Tight Long"), bars, series, plain)
    assert tight["advice"] == "hold" and tight["tight_long"] and tight["shock_day"] == shock_day
    assert tight["flags"][0].startswith(f"shock day {shock_day} (close -3.7%, ATR up, a new low since the buy)")
    assert tight["flags"][0].endswith("Consider selling at the next open") and "shock day" in ss._position_note(tight)
    swing = ss.position_status(position(**buy), bars, series, plain)
    assert not swing["tight_long"] and swing["shock_day"] is None and not any("shock day" in f for f in swing["flags"])
    signal = {"strategy": "pullback", "signal_date": bars.dates[280].isoformat(), "stop": 220.0, "target": 260.0,
              "holding_days": 10, "original": '{"tight_long": true}'}
    assert ss.is_tight_long(position(), signal) and not ss.is_tight_long(position(), {**signal, "original": "{}"})
    calm = ss.position_status(position(**{**buy, "buy_date": bars.dates[284].isoformat()}, note="tight long"), bars, series, plain)
    assert calm["tight_long"] and calm["shock_day"] is None


def test_tight_long_position_follows_the_tight_long_rules_without_the_momentum_hold():
    bars, series = bars_and_series(uptrend(300, 100, 0.5))
    i = 280
    buy = dict(buy_date=bars.dates[i].isoformat(), buy_price=bars.close[i])
    tight = ss.position_status(position(**buy, note="tight long QQQ"), bars, series, CFG)
    atr = series["atr14"][i - 1]
    assert tight["holding_days"] == CFG["bounce_long_days"] == 10 and tight["levels_from"].startswith("tight long: 1.5 ATR")
    assert tight["stop"] == round(bars.close[i] - 1.5 * atr, 4) and not tight["momentum_hold"]
    assert tight["advice"] == "sell" and tight["reason"].startswith("time exit: the 10 sessions since the buy ended on")
    swing = ss.position_status(position(**buy), bars, series, CFG)
    assert swing["advice"] == "hold" and swing["levels_from"] == "2 ATR below the buy" and swing["holding_days"] > 10
    rows = uptrend(250, 300, -0.3) + uptrend(50, 225, 0.2)  # below the 200-day lines: the target is the nearest one
    bars, series = bars_and_series(rows)
    k = len(bars) - 3
    low = ss.position_status(position(buy_date=bars.dates[k].isoformat(), buy_price=bars.close[k], note="Tight long"),
                             bars, series, CFG)
    line = min(v for v in (series["ema200"][k - 1], series["sma200"][k - 1]) if v > bars.close[k])
    assert low["target"] == round(line, 4) and low["levels_from"].endswith(", the 200-day line") and low["advice"] == "hold"
    mine = ss.position_status(position(buy_date=bars.dates[k].isoformat(), buy_price=bars.close[k], stop=200.0, target=240.0,
                                       note="tight long"), bars, series, CFG)
    assert (mine["stop"], mine["target"], mine["levels_from"], mine["holding_days"]) == (200.0, 240.0, "yours", 10)


def test_positions_sql_is_shared_by_both_scripts():
    assert ss.POSITIONS_SQL == positions.POSITIONS_SQL and ss.LOAD_POSITIONS_SQL.startswith(positions.POSITIONS_SQL)


def test_positions_script_records_buys_and_sells(db, monkeypatch):
    monkeypatch.setattr(positions, "datatable_query", lambda name=positions.DATA_TABLE: db)
    assert positions.main()["open_count"] == 0
    out = positions.main("buy", " aapl ", 190.5, "2026-11-18", note="first")
    assert out["position"]["ticker"] == "AAPL" and out["position"]["buy_date"] == "2026-11-18" and out["position"]["size"] == 0.1
    assert out["position"]["amount"] == 1000 and out["position"]["stop"] is None and out["open_count"] == 1  # 0 = 10%
    msft = positions.main("buy", "MSFT", 400, "2026-11-19", amount=1047, stop=380, target=440)["position"]
    assert msft["amount"] == 1047 and msft["size"] == 0.1047
    with pytest.raises(ValueError, match="already open"):
        positions.main("buy", "AAPL", 191, "2026-11-19")
    sold = positions.main("sell", "AAPL", 200.0, "2026-11-20")
    assert sold["position"]["return"] == round(200 / 190.5 - 1, 4) and sold["open_count"] == 1
    assert [r["ticker"] for r in sold["open"]] == ["MSFT"] and [r["ticker"] for r in sold["closed"]] == ["AAPL"]
    assert positions.main("buy", "AAPL", 195, "2026-11-20")["open_count"] == 2  # a new trade once the old one is sold
    for args, message in ((("sell", "NVDA", 100, "2026-11-20"), "no open position"), (("buy", "TSLA", 100, "2999-01-01"), "future"),
                          (("buy", "bad ticker!", 100), "not a ticker"), (("buy", "TSLA", 0), "price"),
                          (("buy", "TSLA", 100, "", 1000, 101), "stop"), (("buy", "TSLA", 100, "", 1000, 0, 99), "target"),
                          (("buy", "TSLA", 100, "", 15000), "amount"), (("buy", "TSLA", 100, "", -5), "amount"), (("hold",), "action"), (("sell", "MSFT", 390, "2026-11-01"), "no open")):
        with pytest.raises(ValueError, match=message):
            positions.main(*args)
    assert len(db(ss.LOAD_POSITIONS_SQL)) == 2


def test_positions_amount_without_column_and_old_rows(db, monkeypatch):
    # Rows recorded before amounts existed have only size: export values them at budget x size.
    db(OLD_POSITIONS_SQL + "INSERT INTO screener.positions (ticker, buy_date, buy_price, size) VALUES ('OLD', '2026-11-18', 100, 0.2);")
    monkeypatch.setattr(positions, "datatable_query", lambda name=positions.DATA_TABLE: db)
    monkeypatch.setattr(positions, "send_email", lambda *args: None)
    new = positions.main("buy", "NEW", 50, "2026-11-19", 1047.5, budget=20000)["position"]
    assert new["amount"] == 1047.5 and new["size"] == 1047.5 / 20000
    with pytest.raises(ValueError, match="budget"):
        positions.main("buy", "BAD", 50, "2026-11-19", 100, budget=0)
    trades = {t["ticker"]: t for t in positions.main("export", email="me@example.com", budget=20000)["positions"]}
    assert trades["OLD"]["invested"] == 4000 and trades["NEW"]["invested"] == 1047.5


@pytest.mark.parametrize("stop, target, note", [(0.0, 0.0, ""), (90.0, 0.0, ""), (0.0, 120.0, "x"), (90.0, 120.0, "x"),
                                               (90, 120, "x")])
def test_positions_buy_with_and_without_stop_and_target(db, monkeypatch, stop, target, note):
    # Windmill declares None (an empty stop, target or note) as text: the SQL must cast it to the column type.
    monkeypatch.setattr(positions, "datatable_query", lambda name=positions.DATA_TABLE: db)
    out = positions.main("buy", "AAPL", 100.0, "2026-11-18", 1000, stop, target, note)["position"]
    assert out["stop"] == (float(stop) or None) and out["target"] == (float(target) or None) and out["note"] == (note or None)
    row = db.one("SELECT pg_typeof(stop)::text AS stop_type, pg_typeof(target)::text AS target_type, stop, target, buy_price, size"
                 " FROM screener.positions")
    assert row == {"stop_type": "double precision", "target_type": "double precision", "stop": out["stop"],
                   "target": out["target"], "buy_price": 100.0, "size": 0.1}
    sold = positions.main("sell", "AAPL", 110, "2026-11-20")["position"]
    assert sold["sell_price"] == 110.0 and sold["stop"] == out["stop"] and sold["target"] == out["target"]


def test_wmill_declares_none_as_text_so_positions_sql_casts_every_argument(monkeypatch):
    # What Windmill receives for a buy without stop or target: the cast in the SQL is what makes it valid.
    import wmill.client
    sent = {}
    fake = type("Fake", (), {"run_inline_script_preview": lambda self, content, language, args: sent.update(sql=content) or []})()
    monkeypatch.setattr(positions.wmill, "datatable", lambda name: wmill.client.DataTableClient(fake, name))
    positions.datatable_query()(positions.BUY_SQL, "AAPL", "2026-11-18", 100.0, 0.1, None, None, None, "swing")
    assert "-- $3 arg3 (FLOAT8)\n" in sent["sql"] and "-- $5 arg5 (TEXT)\n" in sent["sql"] and "-- $6 arg6 (TEXT)\n" in sent["sql"]
    for sql_text in (positions.BUY_SQL, positions.SELL_SQL, positions.LIST_SQL, positions.EXPORT_SQL):
        statement = sql_text[len(positions.POSITIONS_SQL):]
        assert not re.search(r"\$\d+(?!\d|::)", statement), statement  # no uncast argument
    assert all(f"${n}::double precision" in positions.BUY_SQL for n in (3, 4, 5, 6))
    assert "$3::double precision" in positions.SELL_SQL


def test_positions_script_yaml_matches_main_signature():
    text = Path(positions.__file__).with_name("positions.script.yaml").read_text()
    order = text.split("order:\n")[1].split("  properties:")[0].split()
    assert [x for x in order if x != "-"] == list(inspect.signature(positions.main).parameters)
    for book in positions.BOOKS:
        assert f"        - {book}\n" in text


OLD_POSITIONS_SQL = positions.POSITIONS_SQL.split("ALTER TABLE")[0] + (
    "CREATE UNIQUE INDEX IF NOT EXISTS positions_one_open ON screener.positions (ticker) WHERE closed_at IS NULL;\n")


def test_positions_table_before_books_gets_book_swing(db, monkeypatch):
    # The live table was created without books: its rows become swing, and the one-open index moves to book and ticker.
    db(OLD_POSITIONS_SQL + "INSERT INTO screener.positions (ticker, buy_date, buy_price, size) VALUES ('AAPL', '2026-11-18', 100, 0.1);")
    db(OLD_POSITIONS_SQL + "INSERT INTO screener.positions (ticker, buy_date, buy_price, size, sell_date, sell_price, closed_at)"
                           " VALUES ('MSFT', '2026-11-10', 400, 0.2, '2026-11-12', 420, now());")
    monkeypatch.setattr(positions, "datatable_query", lambda name=positions.DATA_TABLE: db)
    out = positions.main()
    assert [r["ticker"] for r in out["open"]] == ["AAPL"] and [r["ticker"] for r in out["closed"]] == ["MSFT"]
    assert {r["book"] for r in db("SELECT book FROM screener.positions")} == {"swing"}
    indexes = {r["indexname"] for r in db("SELECT indexname FROM pg_indexes WHERE tablename = 'positions'")}
    assert "positions_one_open" not in indexes and "positions_one_open_per_book" in indexes
    db(ss.LOAD_POSITIONS_SQL)  # the screen's copy runs the same migration again without harm
    assert [r["ticker"] for r in db(ss.LOAD_POSITIONS_SQL)] == ["AAPL"]


def test_positions_books_are_kept_apart(db, monkeypatch):
    monkeypatch.setattr(positions, "datatable_query", lambda name=positions.DATA_TABLE: db)
    positions.main("buy", "AAPL", 100, "2026-11-18")
    held = positions.main("buy", "AAPL", 101, "2026-11-18", 3000, book="holding")  # the same ticker may be open in two books
    assert held["book"] == "holding" and held["position"]["book"] == "holding" and held["open_count"] == 1
    with pytest.raises(ValueError, match="already open in holding"):
        positions.main("buy", "AAPL", 102, "2026-11-19", book="holding")
    positions.main("buy", "KO", 60, "2026-11-18", book=" PMCC ")
    sold = positions.main("sell", "AAPL", 110, "2026-11-20")
    assert sold["position"]["book"] == "swing" and sold["open_count"] == 0 and len(sold["closed"]) == 1
    assert positions.main(book="holding")["open"][0]["buy_price"] == 101
    with pytest.raises(ValueError, match="no open position in KO"):
        positions.main("sell", "KO", 61, "2026-11-20")  # KO is in pmcc, not swing
    with pytest.raises(ValueError, match="book must be"):
        positions.main(book="options")
    assert db(ss.LOAD_POSITIONS_SQL) == []  # the screen follows only open swing positions


def export_trades(db, monkeypatch):
    sent = []
    monkeypatch.setattr(positions, "datatable_query", lambda name=positions.DATA_TABLE: db)
    monkeypatch.setattr(positions, "send_email", lambda *args: sent.append(args))
    positions.main("buy", "AAA", 100, "2026-11-02", 1000, stop=90)
    positions.main("sell", "AAA", 120, "2026-11-06")      # +20% of 1000: +200, 2R
    positions.main("buy", "BBB", 50, "2026-11-03", 2000)
    positions.main("sell", "BBB", 45, "2026-11-10")       # -10% of 2000: -200
    positions.main("buy", "CCC", 10, "2026-11-04", 1000)
    positions.main("sell", "CCC", 10.5, "2026-11-12")     # +5% of 1000: +50
    positions.main("buy", "DDD", 20, "2026-11-05", 1500)  # open
    positions.main("buy", "EEE", 30, "2026-11-05", 25000, book="holding", budget=50000)  # another book
    return sent


def test_positions_export_emails_kpis_and_csv_of_one_book(db, monkeypatch):
    sent = export_trades(db, monkeypatch)
    out = positions.main("export", email=" me@example.com ", budget=10000)
    stats = out["kpis"]
    assert stats["closed_trades"] == 3 and stats["open_positions"] == 1 and stats["winners"] == 2 and stats["losers"] == 1
    assert stats["realized_pnl"] == 50 and stats["realized_return_on_budget"] == 0.005 and stats["equity"] == 10050
    assert stats["win_rate"] == round(2 / 3, 4) and stats["profit_factor"] == 1.25 and stats["expectancy_per_trade"] == 16.67
    assert stats["average_win"] == 125 and stats["average_loss"] == -200 and stats["average_r"] == 2.0
    assert stats["best_trade"] == "AAA" and stats["worst_trade"] == "BBB" and stats["average_days_held"] == round((4 + 7 + 8) / 3, 1)
    assert stats["max_drawdown"] == round(200 / 10200, 4)  # 10200 after AAA, 10000 after BBB
    assert stats["invested_open"] == 1500 and stats["cash_free"] == 8550
    to, subject, html, csv_text, filename = sent[0]
    assert to == "me@example.com" and filename.startswith("positions_swing_") and filename.endswith(".csv")
    assert subject.startswith("Positions swing ") and "3 closed, 1 open, P&L +50.00" in subject
    assert "Profit factor" in html and "1.25" in html and "+0.50%" in html
    lines = csv_text.splitlines()
    assert lines[0] == ",".join(positions.CSV_COLUMNS) and len(lines) == 5 and "EEE" not in csv_text
    rows = {r["ticker"]: r for r in csv.DictReader(io.StringIO(csv_text))}
    assert rows["AAA"]["pnl"] == "200.0" and rows["AAA"]["r_multiple"] == "2.0" and rows["AAA"]["invested"] == "1000.0"
    assert rows["BBB"]["return"] == "-0.1" and rows["DDD"]["status"] == "open" and rows["DDD"]["pnl"] == ""
    assert [t["ticker"] for t in out["positions"]] == ["AAA", "BBB", "CCC", "DDD"]


def test_positions_export_other_book_budget_and_checks(db, monkeypatch):
    sent = export_trades(db, monkeypatch)
    out = positions.main("export", book="holding", email="me@example.com", budget=50000)
    assert out["kpis"]["invested_open"] == 25000 and out["kpis"]["closed_trades"] == 0 and out["kpis"]["win_rate"] is None
    assert "-" in sent[0][2] and [t["ticker"] for t in out["positions"]] == ["EEE"]
    empty = positions.main("export", book="pmcc", email="me@example.com")
    assert empty["positions"] == [] and empty["kpis"]["equity"] == 10000 and empty["kpis"]["max_drawdown"] == 0
    for kwargs, message in (({"email": ""}, "email"), ({"email": "a@b.com, c@d.com"}, "email"), ({"email": "me@example.com", "budget": 0}, "budget")):
        with pytest.raises(ValueError, match=message):
            positions.main("export", **kwargs)
    assert len(sent) == 2


def test_implied_fed_move_from_the_fed_funds_futures():
    # September 2025: August averaged 4.33%, the September contract 95.77 (4.23%), decision on the 17th
    assert ss.implied_fed_move(95.77, 95.67, date(2025, 9, 17)) == pytest.approx(-0.10 * 30 / 13)
    # a 25 bp cut on 10 December lowered December's average: the rate after it is that average plus 0.25 x 10/31
    december = {"date": date(2025, 12, 10), "actual": 3.75, "previous": 4.0}
    move = ss.implied_fed_move(96.25, 96.20, date(2026, 1, 28), december)
    assert move == pytest.approx((3.75 - (3.80 - 0.25 * 10 / 31)) * 31 / 3)
    assert ss.implied_fed_move(96, 96, date(2026, 1, 31)) is None
    assert ss._percent("4.25%") == 4.25 and ss._percent(" 4 ") == 4.0 and ss._percent(None) is None and ss._percent("n/a") is None


def test_fed_outlook_reads_the_calendar_and_the_futures():
    calls = []
    events = [{"event": ss.FED_DECISION, "date": "2025-09-17T14:00:00", "previous": "4.5%", "forecast": "4.25%"},
              {"event": ss.FED_DECISION, "date": "2025-07-30T14:00:00", "actual": "4.5%", "previous": "4.5%"},
              {"event": "Fed Press Conference", "date": "2025-09-17T14:30:00"}, "junk"]

    def fetch(a, b):
        calls.append((a, b))
        return [e for e in events if isinstance(e, dict) and a <= date.fromisoformat(e["date"][:10]) <= b]

    days = [date(2025, 8, 28), date(2025, 8, 29), date(2025, 9, 2)]
    zq = ss.Bars("ZQ", days, *[[95.67, 95.67, 95.77]] * 4, [1.0] * 3)
    out = ss.fed_outlook(date(2025, 9, 2), zq, fetch)
    assert (out["date"], out["days"], out["rate"], out["forecast"]) == ("2025-09-17", 15, 4.5, 4.25)
    assert out["implied_move_bp"] == -23 and out["outcome"] == "cut" and out["probability"] == 0.92
    assert out["note"] == "the 30-day fed funds futures price -23 bp: about 92% chance of a 25 bp cut"
    assert calls[0] == (date(2025, 9, 3), date(2025, 9, 9)) and calls[-1][1] == date(2025, 8, 31)  # August checked for a decision
    early = ss.fed_outlook(date(2025, 8, 20), zq.head(1), fetch)
    assert early["date"] == "2025-09-17" and early["probability"] is None and "first day of its month" in early["note"]
    assert ss.fed_outlook(date(2025, 10, 1), zq, fetch, weeks=2)["date"] is None


def test_vix_view_flags_a_jump_and_nasdaq_volatility():
    vx = make_bars(uptrend(300, 15, 0.0) + [(v, v, v, v, 1) for v in (16, 17, 18, 19, 20)])
    out = ss.vix_view(vx, make_bars(uptrend(305, 20000, 5)))
    assert out["spike"] and out["change_5d"] == pytest.approx(20 / 15 - 1, abs=1e-4) and out["year_rank"] == 1.0
    assert out["note"] == ss.VIX_NOTES["spike"] and out["nasdaq_vol20"] is not None and 0 <= out["nasdaq_vol_rank"] <= 1
    calm = ss.vix_view(make_bars([(v, v, v, v, 1) for v in [30 - 0.05 * i for i in range(300)]]))
    assert not calm["spike"] and calm["note"] == ss.VIX_NOTES["low"] and calm["nasdaq_vol20"] is None
    high = ss.vix_view(make_bars([(26, 26, 26, 26, 1)] * 10))
    assert high["note"] == ss.VIX_NOTES["high"] and ss.vix_view(make_bars([(26, 26, 26, 26, 1)] * 5)) is None


def test_asset_view_trend_and_new_high():
    up = ss.asset_view("Gold", make_bars(uptrend(300, 100, 1), "GC"))
    assert up["trend"] == "uptrend" and up["new_high"] and up["from_high"] == 0 and up["change_1m"] == round(399 / 378 - 1, 4)
    down = ss.asset_view("Oil", make_bars(downtrend(300, 400, -1), "CL"))
    assert down["trend"] == "downtrend" and not down["new_high"] and down["from_low"] == 0 and down["ticker"] == "CL"
    assert ss.asset_view("Short", make_bars(uptrend(50))) is None


def test_theme_rotation_ranks_against_spy_and_four_weeks_earlier():
    spy = make_bars(uptrend(120, 100, 0.0))
    late = uptrend(100, 100, 0.0) + uptrend(20, 100, 2)  # flat, then a rally in the last 4 weeks
    bars = {"AAA": make_bars(uptrend(120, 100, 0.5)), "LATE": make_bars(late), "B1": make_bars(downtrend(120, 200, -0.5)),
            "B2": make_bars(uptrend(120, 100, 0.0)), "NEW": make_bars(uptrend(30)), "GONE": None}
    themes = {"Steady": ("AAA",), "Late": ("LATE",), "Basket": ("B1", "B2", "GONE"), "Young": ("NEW",), "None": ("GONE",)}
    rows = ss.theme_rotation(bars, spy, themes)
    assert [r["theme"] for r in rows] == ["Late", "Steady", "Basket"]
    assert [(r["rank"], r["rank_4w"]) for r in rows] == [(1, 2), (2, 1), (3, 3)]
    basket = rows[2]
    assert basket["tickers"] == ["B1", "B2"] and basket["rel_1m"] == round(((200 - 0.5 * 119) / (200 - 0.5 * 98) - 1) / 2, 4)


def test_correlation_map_finds_the_drivers_and_the_closest_theme():
    days = sessions(80)
    wave = [100 * (1 + 0.01 * math.sin(i)) + i * 0.1 for i in range(80)]
    stock = dict(zip(days, wave))
    same = ss._returns(dict(zip(days, [w * 2 for w in wave])))
    opposite = {d: -r for d, r in same.items()}
    out = ss.correlation_map(stock, {"oil": opposite, "gold": {}}, {"Twin": same, "Other": opposite})
    assert out == {"drivers": {"oil": -1.0}, "theme": "Twin", "theme_correlation": 1.0}
    assert ss.correlation_map(dict(list(stock.items())[:30]), {}, {}) is None


def test_main_adds_the_market_backdrop(offline):
    result = ss.main(tickers="PULL,BRK", strategy="all", track_days=0, settings={"compact_report": 0}, email="trader@example.com")
    b = result["backdrop"]
    assert b["vix"]["spike"] and b["fed"]["forecast"] == 3.75 and b["fed"]["rate"] == 4.0 and b["fed"]["days"] == 10
    assert [a["ticker"] for a in b["assets"]] == ["CL", "GC"]
    assert {r["theme"] for r in b["rotation"]} == {"Semiconductors", "Energy"}  # the only ETFs the fixture has
    assert [m["ticker"] for m in b["mapping"]] == list(dict.fromkeys(c["ticker"] for c in result["candidates"] if c["action"] == "long"))
    assert set(b["mapping"][0]["drivers"]) == {"Nasdaq", "oil", "gold", "dollar", "VIX"} and b["mapping"][0]["theme"]
    assert {"ZQ", "QA", "DRAM", "COHR"} <= {m["ticker"] for m in b["missing"]} and result["data_errors"] == []
    html = offline["_sent"][-1][2]
    assert "<b>Market backdrop</b>" in html and "Fed: next decision" in html and "JUMP" in html and "<b>Theme rotation</b>" in html
    assert "Backdrop data unavailable: " in html
    assert ss.main(tickers="PULL", settings={"backdrop": 0})["backdrop"] is None


def test_main_follows_my_positions(offline, db, monkeypatch):
    monkeypatch.setattr(ss, "datatable_query", lambda name=ss.DATA_TABLE: db)
    monkeypatch.setattr(positions, "datatable_query", lambda name=positions.DATA_TABLE: db)
    days = make_bars(offline["PULL"]).dates
    positions.main("buy", "PULL", offline["PULL"][-10][3], days[-10].isoformat())
    positions.main("buy", "SQZ", offline["SQZ"][-5][3], days[-5].isoformat(), stop=offline["SQZ"][-5][3] - 5)  # not in the screen
    positions.main("buy", "NOPE", 50, days[-3].isoformat())
    result = ss.main(tickers="PULL,BRK", strategy="all", track_days=0, persist=True, email="trader@example.com")
    mine = result["positions"]
    assert mine["open"] == 3 and mine["max_open_trades"] == 10 and mine["swaps"] == []
    by = {p["ticker"]: p for p in mine["items"]}
    assert by["NOPE"]["advice"] == "check" and by["SQZ"]["levels_from"] == "yours" and by["SQZ"]["data_status"] == "ok"
    assert by["PULL"]["advice"] in ("hold", "sell") and by["PULL"]["sessions_held"] == 9
    sizing = result["sizing"]
    assert sizing["open"] == 3 and sizing["held"] == 3 - sizing["to_sell"] and sizing["note"] is None
    pull = [c for c in result["candidates"] if c["ticker"] == "PULL" and c["action"] == "long"]
    assert all(c["position"]["reason"] == "already open" for c in pull)
    to, subject, html = offline["_sent"][-1]
    assert "positions 3/10" in subject and "My positions <span style='color:#666666;font-size:12px'>3 of 10 open" in html
    assert "<td style='padding:4px 8px;border-top:1px solid #dddddd;font-size:13px'>NOPE</td>" in html
    assert "<b>CHECK</b></td>" in html and "no price data today" in html and ">SQZ</td>" in html


def _during_last_session(monkeypatch):
    last = sessions(301)[-1]  # the last bar of the offline data, a winter day: 15:00 UTC is 10:00 in New York
    monkeypatch.setattr(ss, "utc_now", lambda: datetime(last.year, last.month, last.day, 15, tzinfo=timezone.utc))
    return last


def test_completed_bars_keeps_every_bar_without_a_cutoff():
    bars = make_bars(uptrend(5), start=date(2026, 11, 12))
    assert ss.completed_bars(bars, None) is bars


def test_main_intraday_keeps_todays_unfinished_bar_and_marks_the_email(offline, monkeypatch):
    last = _during_last_session(monkeypatch)
    normal = ss.main(tickers="PULL", track_days=0, email="trader@example.com")
    assert normal["as_of"] == sessions(301)[-2].isoformat() and normal["intraday"] is None
    assert "intraday" not in offline["_sent"][-1][1] and "Intraday" not in offline["_sent"][-1][2]
    live = ss.main(tickers="PULL", track_days=0, settings={"intraday": 1}, email="trader@example.com")
    assert live["as_of"] == last.isoformat() and live["settings"]["intraday"] == 1
    assert live["intraday"]["partial"] and live["intraday"]["at"] == "10:00 ET" and "nothing saved" in live["intraday"]["note"]
    to, subject, html = offline["_sent"][-1]
    assert subject.startswith(f"Strategy screen {last.isoformat()} intraday 10:00 ET: market ")
    assert html.startswith("<p><b>Intraday snapshot at 10:00 ET</b>: today&#x27;s bar is not complete")


def test_main_intraday_as_its_own_input(offline, monkeypatch):
    last = _during_last_session(monkeypatch)
    live = ss.main(tickers="PULL", track_days=0, intraday=1, email="trader@example.com")
    assert live["as_of"] == last.isoformat() and live["settings"]["intraday"] == 1 and live["intraday"]["partial"]
    assert " intraday 10:00 ET: " in offline["_sent"][-1][1]
    assert ss.main(tickers="PULL", track_days=0, intraday=0)["intraday"] is None
    with pytest.raises(ValueError, match="intraday must be 0"):
        ss.main(tickers="PULL", intraday=2)
    assert inspect.signature(ss.main).parameters["intraday"].default == 0


def test_option_expiries_daily_for_spy_and_qqq_weekly_fridays_for_stocks():
    monday = date(2026, 11, 30)
    assert ss.option_expiries("QQQ", monday) == [(date(2026, 12, 1), 1), (date(2026, 12, 2), 2), (date(2026, 12, 3), 3)]
    assert ss.option_expiries("PDD", monday) == [(date(2026, 12, 4), 4)]
    wednesday = date(2026, 12, 2)  # 1 DTE Thursday and 2 DTE Friday share the Friday expiry, 3 DTE is next week's
    assert ss.option_expiries("PEP", wednesday) == [(date(2026, 12, 4), 2), (date(2026, 12, 11), 7)]
    friday = date(2026, 12, 4)
    assert ss.option_expiries("SPY", friday)[0] == (date(2026, 12, 7), 1)


def test_strike_step_and_spread_strikes():
    assert [ss.strike_step("QQQ", 600), ss.strike_step("X", 20), ss.strike_step("X", 80), ss.strike_step("X", 150),
            ss.strike_step("X", 400)] == [1.0, 0.5, 1.0, 2.5, 5.0]
    levels = {"R1": 104.0, "R2": 108.0, "S1": 97.0, "S2": 90.0}
    assert ss.spread_strikes(100.2, levels, 5.0, 1.0, "call") == {"buy": 100.0, "sell": 104.0, "at": "R1"}
    assert ss.spread_strikes(100.2, levels, 9.0, 1.0, "call") == {"buy": 100.0, "sell": 108.0, "at": "R2"}
    assert ss.spread_strikes(100.2, levels, 5.0, 1.0, "put") == {"buy": 100.0, "sell": 97.0, "at": "S1"}
    assert ss.spread_strikes(100.2, {}, 3.0, 1.0, "put") == {"buy": 100.0, "sell": 97.0, "at": "the expected move"}
    assert ss.spread_strikes(100.2, {"R1": 100.4}, 3.0, 1.0, "call")["sell"] == 101.0  # never the buy strike


def test_key_levels_use_the_last_completed_session_and_todays_range():
    rows = [(100, 102, 98, 101, 1000)] * 40 + [(101, 106, 99, 104, 1000), (104, 105, 100, 102, 500)]
    bars = make_bars(rows, "AAA")
    levels, k = ss.key_levels(bars, partial=True)
    assert k == len(bars) - 2 and levels["previous high"] == 106 and levels["previous close"] == 104
    assert levels["pivot"] == pytest.approx((106 + 99 + 104) / 3) and levels["today's high"] == 105
    assert levels["20-day low"] == 98 and "EMA200" not in levels
    done, k = ss.key_levels(bars, partial=False)
    assert k == len(bars) - 1 and done["previous high"] == 105 and "today's open" not in done
    x = ss.intraday_levels(bars, bars.dates[-1], True, ["market"], "call")
    assert x["price"] == 102 and x["pivot"] == round((106 + 99 + 104) / 3, 2) and not x["daily_expiry"]
    assert all(s["price"] < 102 for s in x["supports"]) and all(r["price"] > 102 for r in x["resistances"])
    assert x["expiries"] and all(e["call_spread"]["sell"] > e["call_spread"]["buy"] > e["put_spread"]["sell"] for e in x["expiries"])
    none = ss.intraday_levels_html([x])  # no rule fires: no spread
    assert "Index spreads, 1-3 DTE" in none and "AAA: NO SPREAD TODAY" in none and "no call or put rule" in none
    assert "spread buy / sell" not in none and "border-left:6px solid #0d47a1" in none and ss.intraday_levels_html([]) == ""
    put = [{"side": "put", "rule": "dead cat bounce", "score": 80, "why": "dead cat bounce rejected at the EMA200"}]
    html = ss.intraday_levels_html([{**x, "rules": put}])
    assert html.count("AAA: PUT SPREAD (technical)</b>") == 1 and "border-left:6px solid #b71c1c" in html
    assert ">Put spread buy / sell</th>" in html and ">Call spread buy / sell</th>" not in html and "<li>" not in html
    assert "put dead cat bounce (score 80): dead cat bounce rejected at the EMA200" in html and "weekly only (Fridays)" in html
    e = x["expiries"][0]
    assert f"{e['expiry']}</td><td {ss.TD}>{e['sessions']}</td><td {ss.TD}>\u00b1{e['move']:g}</td>" in html
    assert f"{e['put_spread']['buy']:g} / {e['put_spread']['sell']:g}" in html
    call = [{"side": "call", "rule": "pullback", "score": 70, "why": "pullback"}]
    mixed = ss.intraday_levels_html([{**x, "rules": call + put}])
    assert "CALL SPREAD + PUT SPREAD" in mixed and "signals disagree" in mixed and "\u25c0 the proposal&#x27;s side" in mixed
    assert ss.intraday_levels_html([{**x, "roles": ["proposal: long breakout"]}]) == ""  # its card is below
    assert ss.intraday_levels_html([{**x, "roles": ["your position"]}]) == ""  # positions are in the evening email
    both = ss.intraday_levels_html([{**x, "roles": ["market", "your position", "proposal: long breakout"]}])
    assert "AAA: NO SPREAD TODAY" in both and "your position" not in both and "proposal: long" not in both
    assert ss.intraday_levels(make_bars(rows[:10], "AAA"), bars.dates[-1], True, [], None) is None


def test_main_intraday_adds_levels_for_the_market_and_proposals(offline, monkeypatch):
    _during_last_session(monkeypatch)
    result = ss.main(tickers="PULL,RALY", track_days=0, intraday=1, email="trader@example.com")
    by = {x["ticker"]: x for x in result["intraday_levels"]}
    assert set(by) >= {"QQQ", "SPY"} and by["QQQ"]["roles"] == ["market"] and len(by["QQQ"]["expiries"]) == 3
    proposed = {c["ticker"] for c in result["candidates"] if c["action"] in ss.TRADE_ACTIONS}
    assert proposed and proposed <= set(by) and all(by[t]["side"] in ("call", "put") for t in proposed)
    sent = offline["_sent"][-1][2]
    assert "Index spreads, 1-3 DTE" in sent and "(proposal: " not in sent and "proposal: long" not in sent
    assert all(isinstance(by[t]["rules"], list) for t in ("QQQ", "SPY")) and ("QQQ: NO SPREAD TODAY" in sent or "QQQ: CALL SPREAD" in sent
                                                                             or "QQQ: PUT SPREAD" in sent)
    subject = offline["_sent"][-1][1]
    assert " short-term setups" in subject and "positions" not in subject and "Intraday email: short-term trades" in sent
    assert "PULL: LONG" not in sent and "My positions" not in sent and "Sizing:" not in sent
    normal = ss.main(tickers="PULL", track_days=0, email="trader@example.com")
    assert normal["intraday_levels"] is None and "Intraday levels" not in offline["_sent"][-1][2]


def test_intraday_info_outside_a_session():
    friday = date(2026, 11, 27)
    info = ss.intraday_info(datetime(2026, 11, 28, 15, tzinfo=timezone.utc), friday)  # Saturday
    assert not info["partial"] and "no session in progress at 10:00 ET" in info["note"] and "2026-11-27" in info["note"]
    assert "Intraday run" in ss.intraday_html(info) and "snapshot" not in ss.intraday_html(info)
    after_close = ss.intraday_info(datetime(2026, 11, 27, 21, 30, tzinfo=timezone.utc), friday)
    assert not after_close["partial"] and after_close["at"] == "16:30 ET"


def test_main_intraday_reads_positions_but_saves_nothing(offline, db, monkeypatch):
    monkeypatch.setattr(ss, "datatable_query", lambda name=ss.DATA_TABLE: db)
    monkeypatch.setattr(positions, "datatable_query", lambda name=positions.DATA_TABLE: db)
    _during_last_session(monkeypatch)
    days = make_bars(offline["PULL"]).dates
    positions.main("buy", "PULL", offline["PULL"][-10][3], days[-10].isoformat())
    result = ss.main(tickers="PULL,BRK", track_days=5, persist=True, settings={"intraday": 1}, email="trader@example.com")
    assert result["positions"]["open"] == 1 and result["positions"]["items"][0]["sessions_held"] == 9
    assert "persistence" not in result and result["errors"] == {}
    subject = offline["_sent"][-1][1]
    assert "positions" not in subject and "short-term setups" in subject  # positions are in the evening email
    signals = db.one("SELECT count(*) AS n FROM screener.signals")["n"] if db.one(
        "SELECT to_regclass('screener.signals') AS t")["t"] else 0
    runs = db.one("SELECT count(*) AS n FROM screener.runs")["n"] if db.one(
        "SELECT to_regclass('screener.runs') AS t")["t"] else 0
    assert signals == runs == 0


def test_main_sizes_long_candidates_and_emails_it(offline):
    result = ss.main(tickers="PULL,BRK", strategy="all", settings={"compact_report": 0}, email="trader@example.com")
    longs = [c for c in result["candidates"] if c["action"] == "long"]
    assert [c["position"]["slot"] for c in longs] == [1, 2, None]  # BRK qualifies twice: breakout, then squeeze
    assert longs[0]["ticker"] == longs[2]["ticker"] and longs[2]["position"]["reason"] == "already proposed"
    assert all(c["position"] is None for c in result["candidates"] if c["action"] != "long")
    assert result["sizing"]["note"] is not None
    html = offline["_sent"][-1][2]
    assert "<b>Sizing</b>: 10% of the budget per long trade, at most 10 open" in html and "<th>size</th>" in html


# ---------------------------------------------------------------- diversification and ETF breakouts
def test_parse_industry_from_the_quote_header():
    page = ('<a href="/screener/stocks?v=111&f=sec_financial" class="quote-header_category">Financial</a>\n'
            '<a href="/screener/stocks?v=111&f=industry_creditservices" class="quote-header_category" title="Credit Services">'
            '<span class="min-w-0 truncate">Credit Services</span></a>')
    assert ss.parse_industry(page) == "Credit Services" and ss.parse_sector(page) == "Financial"
    assert ss.parse_industry('<a href="screener.ashx?v=111&f=ind_semiconductors" class="tab-link">Semiconductors</a>') == "Semiconductors"
    assert ss.parse_industry("<html></html>") is None
    assert ss.parse_snapshot(page, date(2026, 1, 1))["industry"] == "Credit Services"


def industry_candidate(ticker, industry, score=50, strategy="breakout"):
    return {**sized_candidate(ticker, score=score), "industry": industry, "strategy": strategy}


def test_at_most_two_per_industry_the_rest_are_alternatives():
    mine = [{**held("V"), "industry": "Credit Services"}, {**held("OLD", "sell"), "industry": "Semiconductors"}]
    rows = [industry_candidate("MA", "Credit Services", 80), industry_candidate("NVDA", "Semiconductors", 75),
            industry_candidate("AXP", "Credit Services", 70, "pullback"), industry_candidate("AVGO", "Semiconductors", 65),
            industry_candidate("AMD", "Semiconductors", 60), industry_candidate("XLK", None, 55)]
    assert CFG["max_per_industry"] == 2
    sizing = ss.assign_positions(rows, mine, CFG)
    assert [r["position"]["reason"] for r in rows] == [None, None, "same industry", None, "same industry", None]
    assert rows[2]["position"]["alternative_to"] == ["V", "MA"]  # your position counts; the one to sell does not
    assert rows[2]["recommendation"].endswith("Size: none, alternative to your V, MA: at most 2 trades per industry (Credit Services).")
    assert rows[0]["alternatives"] == ["AXP"] and rows[0]["recommendation"].endswith(
        "Alternatives in the same industry: AXP (pullback, score 70).")
    assert rows[1]["alternatives"] == rows[3]["alternatives"] == ["AMD"]
    assert sizing["proposed"] == 4
    one = ss.settings_with_defaults({"max_per_industry": 1})
    rows = [industry_candidate("MA", "Credit Services", 80), industry_candidate("AXP", "Credit Services", 70)]
    ss.assign_positions(rows, [], one, known=False)
    assert rows[1]["recommendation"].endswith("alternative to MA: at most 1 trade per industry (Credit Services).")
    off = ss.settings_with_defaults({"max_per_industry": 0})
    rows = [industry_candidate(t, "Credit Services") for t in ("MA", "AXP", "COF")]
    ss.assign_positions(rows, [], off, known=False)
    assert [r["position"]["slot"] for r in rows] == [1, 2, 3]


def test_correlated_proposal_gets_a_note_only():
    days = sessions(80)
    base = [100 * (1 + 0.01 * math.sin(i * 1.3)) ** i for i in range(80)]
    other = [100 + 0.3 * ((i * 7) % 11) for i in range(80)]
    closes = {"V": dict(zip(days, base)), "MA": dict(zip(days, [x * 1.5 for x in base])), "XOM": dict(zip(days, other))}
    mine = [{**held("V"), "industry": "Credit Services"}]
    rows = [industry_candidate("MA", "Banks"), industry_candidate("XOM", "Oil")]
    ss.assign_positions(rows, mine, CFG, closes=closes)
    assert rows[0]["position"]["slot"] == 2 and rows[0]["position"]["overlap"] == [{"ticker": "V", "correlation": 1.0}]
    assert "Same exposure: it moves with your V (correlation 1.00) over 63 sessions" in rows[0]["recommendation"]
    assert "overlap" not in rows[1]["position"]
    rows = [industry_candidate("MA", "Banks")]
    ss.assign_positions(rows, mine, ss.settings_with_defaults({"overlap_correlation": 0}), closes=closes)
    assert "overlap" not in rows[0]["position"]


def test_rotation_acceleration():
    days = sessions(70)
    spy = {d: 100.0 for d in days}
    etf = {d: 100.0 for d in days[:-10]} | {d: 100.0 + i for i, d in enumerate(days[-10:], 1)}
    out = ss.rotation_acceleration(etf, spy)
    assert out["rs5"] == round(110 / 105 - 1, 4) and out["rs10"] == round(110 / 100 - 1, 4) == out["rs63"]
    assert out["acceleration"] == round(0.1 - 0.1 * 10 / 63, 4) and out["as_of"] == days[-1].isoformat()
    assert ss.rotation_acceleration({d: 1.0 for d in days[:50]}, spy) is None


def test_etf_breakout_needs_accelerating_rotation(offline):
    offline["XBI"] = breakout_rows()
    result = ss.main(tickers="PULL")
    etf = [c for c in result["candidates"] if c["ticker"] == "XBI"]
    assert len(etf) == 1 and etf[0]["etf"] == "Biotech" and etf[0]["action"] == "long" and etf[0]["position"]["slot"]
    assert etf[0]["rotation"]["acceleration"] > 0 and "Biotech ETF, return less SPY's: 5 sessions" in etf[0]["recommendation"]
    assert "47 ETFs" in etf[0]["recommendation"]
    rotation = result["etf_setups"]["rotation"]
    assert [r["acceleration"] for r in rotation] == sorted((r["acceleration"] for r in rotation), reverse=True)
    assert {"ticker": "USO", "reason": "chart data is for another ticker"} in result["etf_setups"]["missing"]
    assert all(e["ticker"] != "USO" for e in result["data_errors"])
    assert "<td>ETF: Biotech</td>" in ss.email_html({**result, "settings": {**result["settings"], "compact_report": 0}})
    html = ss.email_html({**result, "settings": {**result["settings"], "min_proposal_score": 0}})
    assert "XBI: LONG" in html and "breakout setup · ETF: Biotech" in html and "<b>XBI</b> " in html and "<b>PROPOSED</b>" in html
    xbi = next(r for r in result["etf_setups"]["rotation"] if r["ticker"] == "XBI")
    assert set(xbi["levels"]) == {"close", "high_20", "low_20", "ema50", "ema200", "above_ema50", "above_ema200"}
    strict = ss.main(tickers="PULL", settings={"etf_min_acceleration": 0.5})
    assert all(c["ticker"] != "XBI" for c in strict["candidates"])
    off = ss.main(tickers="PULL", settings={"etf_setups": 0})
    assert off["etf_setups"] is None and all(c["ticker"] != "XBI" for c in off["candidates"])


# ---------------------------------------------------------------- position lines and a failing email or database
def full_status(**over):
    return {"id": 1, "ticker": "FULL", "buy_date": "2026-11-02", "buy_price": 100.0, "size": 0.1, "note": None, "advice": "hold",
            "reason": "5 of 30 sessions left", "flags": ["closed below its EMA50 (101.00)"], "close": 103.0, "return": 0.03,
            "r_now": 0.75, "stop": 96.0, "target": 108.0, "holding_days": 30, "levels_from": "yours", "sessions_held": 5,
            "momentum_hold": False, "stalled": False, "exit_date": None, "exit_price": None, "data_status": "ok", **over}


def test_position_line_complete_incomplete_and_unavailable():
    assert ss.position_line(full_status()) == (
        "FULL bought 2026-11-02 at 100 (10%): HOLD, +3.0% (+0.75R), close 103, stop 96, target 108 (from yours). "
        "5 of 30 sessions left. Flags: closed below its EMA50 (101.00).")
    # a zero return is shown as a zero, a missing one as N/A
    assert "+0.0% (+0.00R)" in ss.position_line(full_status(**{"return": 0.0, "r_now": 0.0}))
    bare = {"ticker": "BARE", "buy_date": "2026-11-25", "buy_price": 50.0, "size": 0.1, "advice": "hold", "data_status": "ok"}
    assert ss.position_line(bare) == ("BARE bought 2026-11-25 at 50 (10%): HOLD, N/A (N/A), close N/A, stop N/A, target N/A. "
                                      "No reason given.")
    nulls = full_status(**{k: None for k in ss.POSITION_PRICE_FIELDS}, flags=None)
    assert "N/A (N/A), close N/A, stop N/A, target N/A. 5 of 30" in ss.position_line(nulls)
    assert "nan" not in ss.position_line(full_status(close=float("nan"))).lower()
    gone = ss.position_unknown(position(ticker="GONE"), "chart data is for another ticker")
    assert ss.position_line(gone) == ("GONE bought 2025-12-01 at 100 (10%): CHECK, no price data today (chart data is for "
                                      "another ticker).")
    assert {k: gone[k] for k in ss.POSITION_PRICE_FIELDS} == {k: None for k in ss.POSITION_PRICE_FIELDS}


def test_position_bought_after_the_last_session_has_every_field():
    bars, series = bars_and_series(uptrend(300, 100, 0.5))
    today = ss.position_status(position(buy_date="2030-01-02", stop=90.0), bars, series, CFG)
    assert today["data_status"] == "pending" and today["advice"] == "hold" and not today["stalled"]
    assert set(ss.POSITION_PRICE_FIELDS) <= set(today) and today["return"] is None and today["r_now"] is None
    assert (today["stop"], today["target"], today["levels_from"]) == (90.0, None, "yours")
    assert ss.position_line(today).startswith("TEST bought 2030-01-02 at 100 (10%): HOLD, N/A (N/A), close N/A, stop 90, "
                                              "target N/A (from yours). Bought after the last completed session")
    done = ss.position_status(position(buy_date=bars.dates[280].isoformat(), buy_price=bars.close[280]), bars, series, CFG)
    assert set(done) >= set(today) - {"momentum_hold"} and done["data_status"] == "ok"


def email_result(items):
    market = {"regime": "neutral", "favoured": [], "breadth": {"above_sma200": 5, "sector_etfs": 11},
              "benchmark": {"ticker": "QQQ", "close": 500.0, "vs_sma200": 0.01, "change_20d": -0.02}}
    return {"as_of": "2026-11-24", "market": market, "candidates": [], "positions": None if items is None else {
        "open": len(items), "max_open_trades": 10, "to_sell": 0, "items": items, "swaps": []}}


@pytest.mark.parametrize("items, expected", [
    ([full_status()], "FULL bought 2026-11-02 at 100 (10%): HOLD, +3.0% (+0.75R)"),
    ([{"ticker": "BARE", "buy_date": "2026-11-25", "buy_price": 50.0, "size": 0.1, "advice": "hold", "data_status": "pending",
       "reason": "bought after the last completed session"}], "BARE bought 2026-11-25 at 50 (10%): HOLD, N/A (N/A)"),
    ([ss.position_unknown(position(ticker="GONE"), "no chart")], "GONE bought 2025-12-01 at 100 (10%): CHECK, no price data"),
    ([], "None recorded: run f/screener/positions"),
    (None, "No setup qualified today."),
])
def test_email_html_with_complete_incomplete_unavailable_and_no_positions(items, expected):
    assert expected in ss.email_html(email_result(items))


def test_email_formatting_error_sends_the_short_report(offline, monkeypatch):
    monkeypatch.setattr(ss, "email_html", lambda result: {}["return"])
    result = ss.main(tickers="PULL,RALY", email="trader@example.com")
    (to, subject, html), = offline["_sent"]
    assert subject.endswith("(short report)") and "The full report could not be built</b> (KeyError: &#x27;return&#x27;)" in html
    assert "PULL: PROPOSED LONG pullback" in html and result["errors"] == {"email_format": "KeyError: 'return'"}
    assert result["email"]["status"] == "sent" and result["email"]["short_report"] and result["candidates"]


def test_email_delivery_error_keeps_the_screening_result(offline, monkeypatch):
    def broken(to, subject, html):
        raise OSError("SMTP refused")
    monkeypatch.setattr(ss, "send_email", broken)
    result = ss.main(tickers="PULL", email="trader@example.com")
    assert result["email"]["status"] == "failed" and result["errors"] == {"email_delivery": "OSError: SMTP refused"}
    assert result["results"]["pullback"]["qualified"]


def test_rerun_after_an_email_failure_adds_no_duplicate_signals(offline, db, monkeypatch):
    monkeypatch.setattr(ss, "datatable_query", lambda name=ss.DATA_TABLE: db)
    monkeypatch.setattr(positions, "datatable_query", lambda name=positions.DATA_TABLE: db)
    positions.main("buy", "BRK", 150.0)  # today: after the fixture's last session, as in the failed run
    broken, sent, real_html = {"on": True}, offline["_sent"], ss.email_html

    def html(result):
        return {}["return"] if broken["on"] else real_html(result)

    def send(to, subject, body):
        if broken["on"]:
            raise OSError("SMTP down")
        sent.append((to, subject, body))
    monkeypatch.setattr(ss, "email_html", html)
    monkeypatch.setattr(ss, "send_email", send)
    first = ss.main(tickers="PULL,BRK", track_days=5, persist=True, email="trader@example.com")
    assert set(first["errors"]) == {"email_format", "email_delivery"} and first["persistence"]["inserted"] > 0
    keys = "SELECT strategy, ticker, signal_date, direction FROM screener.signals ORDER BY 1, 2, 3, 4"
    before = db.conn.execute(keys).fetchall()
    broken["on"] = False
    again = ss.main(tickers="PULL,BRK", track_days=5, persist=True, email="trader@example.com")
    assert again["errors"] == {} and again["persistence"]["inserted"] == 0 and again["persistence"]["new"] == []
    assert db.conn.execute(keys).fetchall() == before
    brk = {p["ticker"]: p for p in again["positions"]["items"]}["BRK"]
    assert brk["data_status"] == "pending" and brk["return"] is None
    assert ">BRK</td>" in sent[-1][2] and "<b>HOLD</b></td>" in sent[-1][2] and ">N/A (N/A)</td>" in sent[-1][2]


def test_database_write_error_still_emails_with_a_warning(offline, db, monkeypatch):
    def flaky(sql, *args):
        if sql == ss.WRITE_SQL:
            raise RuntimeError("connection lost")
        return db(sql, *args)
    monkeypatch.setattr(ss, "datatable_query", lambda name=ss.DATA_TABLE: flaky)
    result = ss.main(tickers="PULL", track_days=0, persist=True, email="trader@example.com")
    assert result["errors"] == {"persistence": "RuntimeError: connection lost"} and result["persistence"]["status"] == "failed"
    assert result["persistence"]["inserted"] is None and db.one("SELECT count(*) AS n FROM screener.signals")["n"] == 0
    html = offline["_sent"][-1][2]
    assert html.startswith("<p><b>Not saved</b>: the database write failed (RuntimeError: connection lost)")
    assert result["email"]["status"] == "sent"


# ---------------------------------------------------------------- compact report, extreme move, alerts
def jump_rows(change, n=300, start=100.0):
    rows = uptrend(n, start, 0.1)
    last = rows[-1][3]
    close = last * (1 + change)
    rows.append((last, max(last, close) + 0.5, min(last, close) - 0.5, close, 2_000_000))
    return rows


def test_extreme_move_odds_levels_and_proposal():
    up = make_bars(jump_rows(0.04), "QQQ")
    day = up.dates[-1]
    x = ss.extreme_move(up, day, {"decline": None}, CFG)
    assert CFG["extreme_move"] == 0.03 and x["change"] == 0.04 and (x["direction"], x["size"], x["market"]) == ("up", "3-5%", "no decline")
    assert x["stats"]["n"] == 27 and x["proposal"] == "put spread" and x["put_spread"]["legs"][0]["buy"] == x["close"]
    assert list(x["levels"].values()) == sorted(x["levels"].values(), reverse=True) and x["levels"]["high"] == round(up.high[-1], 2)
    assert x["tight_long"]["stop"] == round(up.close[-1] - 1.5 * ss.atr(up.high, up.low, up.close, 14)[-1], 2)
    assert x["long_stop"] == "1.5 ATR below the entry"
    html = ss.extreme_html(x)
    assert "Extreme move: QQQ +4.0% today" in html and "PROPOSED: put spread" in html and "outside a decline" in html
    assert "10 sessions later 15% (any day 59%)" in html and "Key levels: high " in html
    bear = ss.extreme_move(up, day, {"decline": "bear", "deep": True}, CFG)
    assert bear["market"] == "decline" and bear["proposal"] is None and "No proposal: neither trade won" in ss.extreme_html(bear)
    big = ss.extreme_move(make_bars(jump_rows(-0.07), "QQQ"), day, {"decline": "bear"}, CFG)
    assert (big["direction"], big["size"], big["market"], big["stats"]["n"]) == ("down", "5%+", "any", 54)
    assert ss.extreme_move(make_bars(jump_rows(0.02), "QQQ"), day, {}, CFG) is None
    assert ss.extreme_move(up, day, {}, ss.settings_with_defaults({"extreme_move": 0})) is None


def recovery_rows():
    """An uptrend, a 36% fall below the 200-day lines, a base, then a bounce rejected at the EMA200 (the last bar)."""
    rows = uptrend(300, 100.0, 0.5)
    close = rows[-1][3]
    for _ in range(30):
        close -= 3.0
        rows.append((close + 1.5, close + 2, close - 1, close, 1_000_000))
    for i in range(20):
        c = close + (1 if i % 2 else -1)
        rows.append((c, c + 1.5, c - 1.5, c, 1_000_000))
    closes = [r[3] for r in rows]
    step = (min(ss.ema(closes, 200)[-1], ss.sma(closes, 200)[-1]) - 1 - close) / 6
    for _ in range(6):
        close += step
        rows.append((close - step / 2, close + 0.5, close - step / 2 - 0.5, close, 1_000_000))
    closes = [r[3] for r in rows]
    line = min(ss.ema(closes, 200)[-1], ss.sma(closes, 200)[-1])
    rows.append((close, line + 0.2, close - 3, close - 2.5, 1_000_000))
    return rows


def test_recovery_watch_rejection_then_return_or_continuation():
    rows = recovery_rows()
    rejected = ss.recovery_watch(make_bars(rows, "QQQ"), date(2026, 5, 19), CFG)
    assert CFG["recovery_watch"] == 1 and CFG["recovery_drawdown"] == 0.15 and CFG["recovery_window"] == 40
    assert rejected["status"] == "rejected" and rejected["high"] == 249.5 and rejected["drawdown"] < -0.15
    r = rejected["rejection"]
    assert r["line"] == "EMA200" and r["low"] == 157.0 and r["high"] == round(max(x[1] for x in rows[-3:]), 2)
    assert rejected["proposal"] is None and "below 157 (the bounce low) the decline continues" in ss.recovery_html(rejected)
    assert "Recovery watch QQQ: WATCHING" in ss.recovery_html(rejected)

    up = make_bars(rows + [(200.0, 212.0, 199.0, 210.0, 2_000_000)], "QQQ")
    back = ss.recovery_watch(up, up.dates[-1], CFG)
    assert back["status"] == "return" and back["today"] and back["outcome_date"] == up.dates[-1].isoformat()
    p = back["proposal"]
    assert (p["buy"], p["sell"], p["take_profit"], p["size"], p["max_open"]) == (210.0, 241.5, 0.8, [0.01, 0.02], 3)
    assert p["expiry_after"] == (up.dates[-1] + timedelta(days=182)).isoformat()
    assert p["exit_by"] == (up.dates[-1] + timedelta(days=152)).isoformat()
    html = ss.recovery_html(back)
    assert "Recovery watch QQQ: LONG" in html and "bull call spread" in html
    assert "<td style='padding:0 14px 0 0;font-size:15px'><b>210</b></td><td style='padding:0 14px 0 0;font-size:15px'><b>241.5</b></td>" in html and "<td style='padding:0 14px 0 0;font-size:15px'><b>1%-2%</b></td><td style='padding:0 14px 0 0;font-size:15px'><b>3</b></td>" in html
    assert "Backtest since 1999" in html and "Backtest" not in ss.recovery_html(back, stats=False)

    later = make_bars(rows + [(200.0, 212.0, 199.0, 210.0, 2_000_000), (210.0, 211.0, 207.0, 209.0, 1_000_000)], "QQQ")
    seen = ss.recovery_watch(later, later.dates[-1], CFG)
    assert seen["status"] == "return" and not seen["today"] and seen["proposal"] is None
    assert "no new entry later" in ss.recovery_html(seen)

    down = make_bars(rows + [(180.0, 181.0, 150.0, 151.0, 2_000_000)], "QQQ")
    cont = ss.recovery_watch(down, down.dates[-1], CFG)
    assert cont["status"] == "continuation" and cont["today"] and cont["proposal"] is None
    assert "Recovery watch QQQ: NO TRADE" in ss.recovery_html(cont) and "the decline goes on. No trade" in ss.recovery_html(cont)

    flat = make_bars(rows + [(186.0, 187.0, 185.0, 186.0, 1_000_000)] * 41, "QQQ")
    assert ss.recovery_watch(flat, flat.dates[-1], CFG)["status"] == "armed"  # the window ended: waiting for the next rejection
    assert "Recovery watch QQQ: WAITING" in ss.recovery_html(ss.recovery_watch(flat, flat.dates[-1], CFG))
    assert "ARMED" not in ss.recovery_html(ss.recovery_watch(flat, flat.dates[-1], CFG))


def test_recovery_watch_only_in_a_deep_decline():
    calm = make_bars(uptrend(320, 100.0, 0.5), "QQQ")
    assert ss.recovery_watch(calm, calm.dates[-1], CFG) is None
    bars = make_bars(recovery_rows(), "QQQ")
    assert ss.recovery_watch(bars, bars.dates[-1], ss.settings_with_defaults({"recovery_watch": 0})) is None
    assert ss.recovery_watch(bars, bars.dates[-1], ss.settings_with_defaults({"recovery_drawdown": 0.4})) is None
    with pytest.raises(ValueError, match="recovery_drawdown"):
        ss.settings_with_defaults({"recovery_drawdown": 1})
    x = ss.recovery_watch(bars, bars.dates[-1], CFG)
    result = {**email_result([]), "settings": {"compact_report": 1}, "recovery_watch": x}
    assert "Recovery watch QQQ: WATCHING" in ss.email_html(result)
    assert "Recovery watch QQQ: WATCHING" in ss.email_html({**result, "settings": {"compact_report": 0}})


def test_macro_alerts_only_past_their_levels():
    flat = make_bars(uptrend(30, 100, 0.0))
    series = {"VX": make_bars(uptrend(29, 20, 0.0) + [(20, 24, 20, 23.2, 1)], "VX"),   # +16% in a session
              "CL": make_bars(uptrend(25, 60, 0.0) + [(60, 67, 60, 61 + i * 1.5, 1) for i in range(5)], "CL"),  # +11.5% in 5
              "GC": flat, "DX": make_bars(uptrend(29, 100, 0.0) + [(100, 101, 99, 99.5, 1)], "DX")}  # -0.5%: quiet
    fed = {"date": "2026-12-09", "days": 5, "rate": 4.0, "forecast": 3.75, "note": "the futures price this meeting later"}
    rotation = [{"theme": "Gold miners", "tickers": ["GDX"], "rank": 2, "rank_4w": 7, "rel_1m": 0.08},
                {"theme": "Software", "tickers": ["IGV"], "rank": 1, "rank_4w": 1, "rel_1m": 0.05},
                {"theme": "Commodities", "tickers": ["DBC"], "rank": 3, "rank_4w": 9, "rel_1m": -0.08}]  # up only as others fell
    alerts = ss.macro_alerts(series, fed, rotation)
    assert alerts == ["VIX futures 23.2: +16% today.",
                      "WTI crude (CL) 67: +11.7% in 5 sessions.",
                      "Fed decision 2026-12-09 (in 5 days), rate now 4%, forecast 3.75%; the futures price this meeting later.",
                      "Theme rotation: Gold miners (GDX) rose to rank 2 of the themes from 7 four weeks ago (+8.0% vs SPY in 1 month)."]
    assert ss.macro_alerts({"GC": flat}, {**fed, "days": 20}, rotation[1:]) == []
    assert ss.macro_alerts({}, None, [{**rotation[0], "rank_4w": 4}]) == []  # one place up is no rotation


def test_compact_email_is_the_default(offline):
    offline["QQQ"] = jump_rows(0.045, 300, 300.0)
    result = ss.main(tickers="PULL,RALY", email="trader@example.com")
    html = offline["_sent"][-1][2]
    assert result["settings"]["compact_report"] == 1 and "PROPOSED LONG" not in html
    assert "Proposals <span style='color:#666666;font-size:12px'>1 of 1 proposed (top 5 and score above 75), best first" in html
    assert "1. PULL: LONG · top pick</b> <span style='color:#555555;font-size:13px'>pullback setup · Software · score 83" in html
    assert ">Entry</td>" in html and "".join(f"<td style='padding:0 14px 0 0;font-size:15px'><b>{v}</b></td>" for v in ("237.81", "170.25", "245.5", "0.11", "30 sessions",
                                                                         "2026-04-13", "10%")) in html
    assert "<b>Why:</b> pullback in an uptrend" in html and "the stop or the target" in html
    assert "<b>Watch only</b>" not in html and "RALY" not in html  # short side: intraday email
    html = ss.email_html(ss.email_view(result, True))
    assert "<b>Watch only</b>" in html and "My positions" not in html and "Sizing:" not in html and f"<td style='padding:4px 8px;border-top:1px solid #dddddd;font-size:13px'>RALY</td><td style='padding:4px 8px;border-top:1px solid #dddddd;font-size:13px'>rally rejected</td><td style='padding:4px 8px;border-top:1px solid #dddddd;font-size:13px'>against the bullish market</td>" in html
    assert "backtest" not in html.split("Extreme move")[0]
    assert result["extreme_move"]["change"] == 0.045 and "Extreme move: QQQ +4.5% today" in html
    assert result["recovery_watch"] is None and "Recovery watch" not in html
    assert "Alerts <span style='color:#666666;font-size:12px'>only moves larger than usual" in html and "VIX futures 24.0: +34% in 5 sessions. In 2020-2026" in html and "in 5 sessions" in html
    assert "Rotation, fastest accelerating ETFs" in html or not [r for r in result["etf_setups"]["rotation"] if r["acceleration"] > 0]
    assert "Market backdrop" not in html and "Correlation of daily returns" not in html
    long_html = ss.email_html({**result, "settings": {**result["settings"], "compact_report": 0}})
    assert "<table" in long_html and "Market backdrop" in long_html


TD_ = "<td style='padding:4px 8px;border-top:1px solid #dddddd;font-size:13px'>"


def test_compact_email_with_positions_and_nothing_proposed():
    result = {**email_result([full_status(), ss.position_unknown(position(ticker="GONE"), "no chart")]), "settings": {"compact_report": 1},
              "candidates": [{"ticker": "RALY", "strategy": "rally_rejection", "action": "watch", "recommendation": "RALY: WATCH ONLY",
                              "score": 40, "entry": 150.0, "stop": 158.2, "target": 143.7, "reward_risk": 2.0, "holding_days": 30,
                              "time_exit": "2026-04-13", "industry": None, "warnings": ["earnings in 5 days"]}],
              "backdrop": {"alerts": []}}
    html = ss.email_html(result)
    assert "none today, 1 setups to watch only" in html and "top pick" not in html
    assert ">143.7</td>" + TD_ + "earnings in 5 days</td></tr>" in html
    assert html.index(TD_ + "GONE</td>") < html.index(TD_ + "FULL</td>")  # to check first
    assert TD_ + "FULL</td>" + "<td style='padding:4px 8px;border-top:1px solid #dddddd;font-size:13px;background:#e8f5e9;" \
        "color:#1b5e20'><b>HOLD</b></td>" in html
    assert TD_ + "+3.0% (+0.75R)</td>" + TD_ + "96</td>" + TD_ + "108</td>" + TD_ + "24 of 30</td>" + TD_ + \
        "closed below its EMA50 (101.00)</td>" in html
    assert "Alerts <span style='color:#666666;font-size:12px'>none today" in html and "Extreme move" not in html
    assert "None recorded" not in ss.email_html({**email_result([]), "settings": {"compact_report": 1}})


def test_run_break_and_dead_cat_are_scored_now():
    assert ss.UNSCORED == ()
    assert ss.score_text({"strategy": "dead_cat", "score": 0}) == "0"
    assert ss.score_text({"strategy": "run_break", "score": None}) == "n/a"
    assert ss.score_text({"strategy": "pullback", "score": 0}) == "0"
    assert ss.score_text({"strategy": "breakout", "score": 72.5}) == "72.5"
    row = {"ticker": "PDD", "strategy": "dead_cat", "action": "bear_put_spread", "score": 0, "entry": 87.62, "stop": 91.97,
           "target": 78.91, "reward_risk": 2.0, "holding_days": 30, "time_exit": "2027-01-08", "industry": "Retail",
           "warnings": [], "position": None, "recommendation": "PDD: PROPOSED", "beta": 0.5, "sector": "x",
           "put_spread": {"legs": [{"buy": 87.62, "sell": 83.24}], "expiry_after": "2026-12-14", "take_profit": 0.5,
                          "exit_by": "2026-12-07", "sessions": 5}}
    compact = ss.proposals_html([row])
    assert "1. PDD: BEAR PUT SPREAD · top pick" in compact and "dead cat bounce setup · Retail · score 0" in compact
    assert "<b>0</b>" in compact and "<b>87.62-91.97</b>" in compact and ">Entry-stop</td>" in compact
    long_html = ss.email_html({**email_result(None), "settings": {"compact_report": 0}, "candidates": [row]})
    assert "<td>bear_put_spread</td><td>-</td><td>0</td>" in long_html


def test_main_marks_unscored_candidates(offline):
    result = ss.main(tickers="PULL", track_days=0)
    assert all(c["scored"] == (c["strategy"] not in ss.UNSCORED) for c in result["candidates"]) and result["candidates"]


def test_compact_proposals_spread_row_and_notes():
    spread = {"legs": [{"buy": 301.08, "sell": 286.03}], "expiry_after": "2026-12-08", "take_profit": 0.5, "exit_by": "2026-12-01",
              "sessions": 5}
    rows = [{"ticker": "AVGO", "strategy": "rally_rejection", "action": "bear_put_spread", "score": 81, "entry": 301.08, "stop": 320.5,
             "target": 270.0, "reward_risk": 1.6, "holding_days": 30, "time_exit": "2027-01-08", "put_spread": spread,
             "industry": "Semiconductors", "warnings": [], "position": None,
             "recommendation": "AVGO: PROPOSED BEAR PUT DEBIT SPREAD (x backtest). Why: rally rejected at resistance in a "
                               "downtrend in a correction; caps the loss; market deep in the decline, the worst case in the backtest; "
                               "+0.1R in the backtest. Plan: buy the 301.08 put. Size: none."},
            {"ticker": "MA", "strategy": "pullback", "action": "long", "score": 70, "entry": 500.0, "stop": 480.0, "target": 540.0,
             "reward_risk": 2.0, "holding_days": 10, "time_exit": "2026-12-09", "industry": "Credit Services", "warnings": [],
             "alternatives": ["V"], "position": {"size": 0.1, "slot": 1, "reason": None,
                                                  "overlap": [{"ticker": "AXP", "correlation": 0.83}]}, "recommendation": "MA"}]
    html = ss.proposals_html(rows)
    assert ("<b>Why:</b> rally rejected at resistance in a downtrend in a correction; caps the loss; market deep in the "
            "decline</div>") in html
    assert "".join(f"<td style='padding:0 14px 0 0;font-size:15px'><b>{v}</b></td>" for v in ("301.08", "286.03", "2026-12-08", "50% of width", "2026-12-01", "5 sessions",
                                               "small")) in html
    assert "Stock 301.08: the idea fails above 320.5, the move aims at 270" in html
    assert html.index("1. AVGO: BEAR PUT SPREAD · top pick") < html.index("2. MA: LONG</b>")
    assert html.count("border-left:6px solid #b71c1c") == 1 and html.count("border-left:6px solid #1b5e20") == 1
    assert "<b>Note:</b> same exposure as AXP (0.83); alternatives V" in html
    advice = "SWITCH today from bounce to falling. ALERT: bounce inside a decline started today. Proposal: a tight long."
    market = {**email_result([])["market"], "phase": {"phase": "bounce", "switched": True, "dead_cat": "EMA200", "advice": advice},
              "index_long": {"ticker": "QQQ", "stop": 607.74, "target": 679.5, "target_line": "EMA200", "exit_by": "2026-12-22"}}
    html = ss.email_html({**email_result([]), "market": market, "settings": {"compact_report": 1}})
    assert "QQQ: TIGHT LONG (index)" in html and "SWITCH today" not in html and "Proposal: a tight long" not in html


def rot(ticker, name, rs5, rs10, rs20, rs63, **levels):
    return {"ticker": ticker, "name": name, "rs5": rs5, "rs10": rs10, "rs20": rs20, "rs63": rs63,
            "acceleration": round(rs10 - rs63 * 10 / 63, 4), "levels": levels or None}


def test_rotation_block_is_one_sector_table_with_grades_etfs_and_setups():
    up = {"close": 100.0, "high_20": 104.0, "low_20": 95.0, "ema50": 99.0, "ema200": 97.0, "above_ema50": True,
          "above_ema200": True}
    rotation = [rot("XBI", "Biotech", 0.02, 0.12, 0.08, 0.03, **up), rot("IBB", "Biotech", 0.01, 0.08, 0.07, 0.09, **up),
                rot("ARKK", "Innovation", -0.01, 0.05, -0.05, -0.07, **{**up, "above_ema50": False}),
                rot("CIBR", "Cybersecurity", 0.05, 0.10, 0.07, 0.12, **{**up, "close": 105.0}),
                rot("SMH", "Semiconductors", 0.0, 0.04, 0.0, 0.0), rot("XLE", "Energy", 0.0, -0.01, 0.0, 0.05),
                rot("XLV", "Health care", 0.0, 0.03, 0.0, 0.0, **up), rot("XOP", "Oil & gas producers", 0.0, -0.02, 0.0, 0.0)]
    ranks = [{"ticker": t, "name": n, "rs10": rs10, "rs63": rs63, "acceleration": acc, "rank": k, "of": 11}
             for k, (t, n, rs10, rs63, acc) in enumerate([("XLV", "Healthcare", 0.03, 0.0, 0.03), ("XLK", "Technology", 0.02, 0.01, 0.01),
                                                         ("XLF", "Financial", 0.0, 0.02, -0.005), ("XLU", "Utilities", -0.01, -0.01, -0.008),
                                                         ("XLE", "Energy", -0.01, 0.05, -0.02)], 1)]
    assert [ss.sector_grade(r) for r in ranks] == [5, 5, 3, 2, 3]
    assert ss.sector_grade({**ranks[2], "rank": 2, "of": 11, "acceleration": 0.01}) == 5
    assert ss.sector_grade({"rank": 5, "of": 11, "acceleration": 0.01, "rs63": -0.02}) == 4
    assert ss.sector_grade({"rank": 5, "of": 11, "acceleration": -0.01, "rs63": -0.02}) == 2
    rows = [{"ticker": "XLV", "etf": "Health care", "action": "long"}, {"ticker": "CIBR", "etf": "Cybersecurity", "action": "long"},
            {"ticker": "NVDA", "sector_etf": "XLK", "action": "long"}, {"ticker": "AMD", "sector_etf": "XLK", "action": "watch"},
            {"ticker": "XOM", "sector_etf": "XLE", "action": "watch"}]
    html = ss.rotation_html(rotation, ranks, rows)
    assert html.index("<b>XLV</b> Healthcare") < html.index("<b>XLK</b> Technology") < html.index("<b>XLE</b> Energy")
    assert "<b>Money in:</b> Healthcare (XLV), Technology (XLK) · <b>Money out:</b> Energy (XLE), Utilities (XLU), " \
           "Financial (XLF)" in html
    assert "<b>Reading:</b> Mixed: no single kind of sector leads" in html  # XLV defensive, XLK growth
    growth = ss.rotation_html(None, [{**ranks[1], "rank": 1}, {**ranks[0], "ticker": "XLC", "rank": 2}, ranks[2]])
    assert "<b>Reading:</b> Money is moving into growth and speculative areas" in growth
    assert "\u25cf\u25cf\u25cf\u25cf\u25cf <b>STRONG IN</b>" in html and "\u25cf\u25cf\u25cb\u25cb\u25cb <b>OUT</b>" in html
    assert ss.sector_grade({**ranks[4], "rank": 11}) == 1 and "<b>STRONG OUT</b>" in ss.rotation_html(None, [{**ranks[4], "rank": 11}])
    assert "\u25cf\u25cf\u25cf\u25cb\u25cb <b>SLOWING</b>" in html  # XLF: leader over 3 months, slowing
    assert "+3.0%</td>" in html and "width:48px;height:10px" in html  # the fastest sector fills the bar
    assert TD_ + "+3.0% / +0.0%</td>" + TD_ + "up</td>" in html and TD_ + "N/A</td>" in html  # no levels for XLK
    tech = html[html.index("<b>XLK</b> Technology"):html.index("<b>XLF</b>")]
    assert "<b>CIBR</b> +8.1% <b>PROPOSED</b> · <b>ARKK</b> +6.1% · setups: NVDA, AMD (watch)" in tech
    assert "SMH" not in tech  # only the 2 fastest, plus a proposed one
    assert "<b>XLV PROPOSED</b> · <b>XBI</b> +11.5%" in html and "<b>XBI</b> +11.5% breakout" not in html
    energy = html[html.index("<b>XLE</b> Energy"):]
    assert "setups: XOM (watch)" in energy and "XOP" not in energy  # no accelerating theme ETF
    assert ss.rotation_html(rotation, [], rows) == "" and ss.rotation_html(None, None) == ""
    quiet = ss.rotation_html(None, ranks[2:], None)
    assert "Reading" not in quiet and "<b>Money in:</b> none" in quiet and TD_ + "-</td>" in quiet
    breaking = ss.rotation_html([{**rotation[0], "levels": {**up, "close": 105.0}}], [{**ranks[0], "ticker": "XLV"}])
    assert "<b>XBI</b> +11.5% breakout above 104" in breaking
    bars = make_bars(uptrend(260, 100, 0.2))
    lv = ss.etf_levels(bars)
    assert lv["high_20"] == round(max(bars.high[-21:-1]), 2) and lv["low_20"] == round(min(bars.low[-20:]), 2)
    assert lv["above_ema50"] and lv["above_ema200"] and lv["close"] == round(bars.close[-1], 2)


def test_sector_rank_orders_sectors_by_acceleration():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(80)]
    spy = {d: 100.0 for d in days}
    fast = {d: 100.0 + (5.0 if i >= 70 else 0.0) for i, d in enumerate(days)}  # jumps in the last 10 sessions
    slow = {d: 100.0 * 1.001 ** i for i, d in enumerate(days)}  # steady leader, no acceleration
    down = {d: 100.0 - (3.0 if i >= 70 else 0.0) for i, d in enumerate(days)}
    ranks = ss.sector_ranking({"XLK": slow, "XLE": fast, "XLU": down, "XLP": {days[0]: 1.0}}, spy)
    assert [(r["ticker"], r["rank"], r["of"]) for r in ranks] == [("XLE", 1, 3), ("XLK", 2, 3), ("XLU", 3, 3)]
    assert ranks[0]["name"] == "Energy" and ranks[0]["acceleration"] > 0 > ranks[1]["acceleration"] > ranks[2]["acceleration"]
    result = {**email_result(None), "settings": {"compact_report": 1}, "candidates": [], "sector_ranks": ranks}
    html = ss.email_html(result)
    assert "Rotation: where the money is moving" in html and "Sector rank of today" not in html


def test_main_puts_the_sector_rank_on_candidates(offline):
    result = ss.main(tickers="PULL", track_days=0)
    assert result["sector_ranks"] and [r["rank"] for r in result["sector_ranks"]] == list(range(1, len(result["sector_ranks"]) + 1))
    with_etf = [c for c in result["candidates"] if c.get("sector_etf")]
    assert all(c["sector_rank"]["of"] == len(result["sector_ranks"]) for c in with_etf)


def test_readable_market_line_and_watch_reasons():
    html = ss.market_html({"regime": "neutral", "long_setups": "watch", "phase": {"phase": "bounce", "decline": "correction"},
                           "benchmark": {"ticker": "QQQ", "close": 666.26, "vs_sma200": -0.027, "change_20d": -0.028}})
    assert ("Market NEUTRAL</b> · phase: bounce in a correction · QQQ 666.26 (-2.7% vs its 200-day average, -2.8% in 20 days) "
            "· new long trades: no, watch only") in html
    row = lambda rec, strategy="pullback": {"recommendation": rec, "strategy": strategy}
    assert ss._watch_reason(row("ABT: WATCH ONLY, market neutral pullback (second choice). Why: x.")) == "market neutral"
    assert ss._watch_reason(row("R: WATCH ONLY, against the bullish market rally_rejection (x). Why: y", "rally_rejection")) == \
        "against the bullish market"
    assert ss._watch_reason(row("R: WATCH ONLY rally_rejection (x). Why: y", "rally_rejection")) == "not in favour in this market"
    assert ss._sessions_left(full_status(momentum_hold=True)) == "trend hold"
    assert ss._sessions_left(full_status(advice="sell")) == "-" and ss._sessions_left(full_status(holding_days=None)) == "-"
    assert ss._position_note(full_status(flags=[])) == "-"
    assert ss._position_note(full_status(momentum_hold=True, flags=[])).startswith("momentum hold: the trend is up")


def test_score_breakdown_on_the_card():
    items = [{"name": "outperforms_sector", "points": 38, "earned": 0, "detail": "-0.7% vs XLP over 63 bars"},
             {"name": "high_beta", "points": 30, "earned": 0, "detail": "beta -0.24, best above 1.2"},
             {"name": "wide_range", "points": 17, "earned": 17, "detail": "ATR14 2.5% of the price, best above 2.15%"},
             {"name": "closes_above_prior_high", "points": 15, "earned": 0, "detail": "close 94.85 vs previous high 95.63"}]
    row = {"ticker": "KO", "strategy": "pullback", "action": "long", "score": 17, "entry": 95.04, "stop": 93.25, "target": 100.56,
           "reward_risk": 3.09, "holding_days": 10, "time_exit": "2026-12-17", "industry": "Beverages", "warnings": [],
           "position": {"size": 0.1, "slot": 1, "reason": None}, "scoring": items, "recommendation": "KO: PROPOSED LONG. Why: x. Plan: y."}
    assert ss.score_breakdown(row) == ("17 of 100; got: wide daily range +17; missed: stronger than its sector (-0.7% vs XLP over "
                                       "63 bars); high beta (beta -0.24, best above 1.2); closed above the previous high "
                                       "(close 94.85 vs previous high 95.63)")
    assert "<b>Score:</b> 17 of 100; got: wide daily range +17" in ss.proposals_html([row])
    zero = {**row, "score": 0, "scoring": [{**x, "earned": 0} for x in items]}
    assert ss.score_breakdown(zero).startswith("0 of 100; missed: stronger than its sector")
    assert ss.score_breakdown({**row, "scoring": []}) == ""
    assert "<b>Score:</b>" not in ss.proposals_html([{**row, "scoring": []}])


def test_candidates_carry_their_score_items(offline):
    result = ss.main(tickers="PULL", track_days=0)
    row = next(c for c in result["candidates"] if c["strategy"] == "pullback")
    assert row["scoring"] and sum(x["earned"] for x in row["scoring"]) == row["score"]
    assert set(row["scoring"][0]) == {"name", "points", "earned", "detail"}


def test_extreme_move_up_in_a_decline_notes_the_recent_tight_long():
    up = make_bars(jump_rows(0.04), "QQQ")
    x = ss.extreme_move(up, up.dates[-1], {"decline": "correction"}, CFG)
    assert x["recent"].startswith(f"since mid-2022 (13 cases) a tight long with the stop at today's low {round(up.low[-1], 2):g}")
    assert x["proposal"] is None and "Note: since mid-2022" in ss.extreme_html(x) and "not a proposal." in ss.extreme_html(x)
    assert ss.extreme_move(up, up.dates[-1], {"decline": None}, CFG)["recent"] is None
    down = make_bars(jump_rows(-0.04), "QQQ")
    assert ss.extreme_move(down, down.dates[-1], {"decline": "correction"}, CFG)["recent"] is None


def test_email_view_puts_short_term_trades_intraday_and_positions_and_swing_longs_in_the_evening():
    market = {"regime": "neutral", "index_long": {"ticker": "QQQ"}, "index_put_spread": {"ticker": "QQQ"}}
    rows = [{"ticker": "AAA", "direction": "long", "strategy": "pullback", "action": "long"},
            {"ticker": "BBB", "direction": "short", "strategy": "rally_rejection", "action": "bear_put_spread"},
            {"ticker": "CCC", "direction": "short", "strategy": "breakdown", "action": "watch"},
            {"ticker": "EEE", "direction": "long", "strategy": "squeeze", "action": "long"},
            {"ticker": "FFF", "direction": "long", "strategy": "pullback", "action": "long", "tight_long": True}]
    recovery = {"status": "return"}
    result = {"market": market, "candidates": rows, "positions": {"items": [{"ticker": "DDD"}]}, "sizing": {"open": 1},
              "sector_ranks": [{"ticker": "XLK"}], "recovery_watch": recovery,
              "backdrop": {"mapping": [{"ticker": t} for t in ("AAA", "BBB", "DDD", "EEE")]}}
    day = ss.email_view(result, True)
    assert [c["ticker"] for c in day["candidates"]] == ["BBB", "CCC", "EEE", "FFF"]
    assert day["market"]["index_long"] and day["market"]["index_put_spread"] and day["recovery_watch"] is recovery
    assert day["positions"] is day["sizing"] is day["sector_ranks"] is None
    assert [m["ticker"] for m in day["backdrop"]["mapping"]] == ["BBB", "EEE"]
    evening = ss.email_view(result, False)
    assert [c["ticker"] for c in evening["candidates"]] == ["AAA", "EEE"]
    assert "index_put_spread" not in evening["market"] and "index_long" not in evening["market"]
    assert evening["positions"] and evening["sizing"] and evening["sector_ranks"]
    assert [m["ticker"] for m in evening["backdrop"]["mapping"]] == ["AAA", "DDD", "EEE"]
    assert result["candidates"] == rows and "index_long" in market  # the run result keeps everything
    assert "Intraday email: short-term trades" in ss.email_scope_note(True) and "Evening email" in ss.email_scope_note(False)


def test_etf_watch_call_spread_with_flow(offline):
    offline["XBI"] = breakout_rows()
    result = ss.main(tickers="PULL")
    watch = result["etf_watch"]
    xbi = [x for x in watch["signals"] if x["ticker"] == "XBI"]
    assert len(xbi) == 1 and "breakout" in xbi[0]["setups"] and xbi[0]["spread"] == "call"
    x = xbi[0]
    assert x["buy"] == x["close"] and x["sell"] > x["buy"] and x["sector_etf"] == "XLV" and x["score"] is not None
    grade = next((ss.sector_grade(r) for r in result["sector_ranks"] if r["ticker"] == "XLV"), None)
    assert x["flow_grade"] == grade
    assert x["flow"] == (None if grade is None else "agrees" if grade >= 4 else "against" if grade <= 2 else "neutral")
    assert any(r["ticker"] == "XBI" and r["setups"] == xbi[0]["setups"] for r in watch["levels"])
    html = ss.email_html(ss.email_view(result, True))
    assert "XBI: CALL SPREAD · " in html and "breakout" in html.split("XBI: CALL SPREAD")[1][:60] and "ETF spreads" in html
    evening = ss.email_html(ss.email_view(result, False))
    assert "CALL SPREAD" not in evening and "Near a key level" in evening
    off = ss.main(tickers="PULL", settings={"etf_watch": 0})
    assert off["etf_watch"] is None and "ETF spreads" not in ss.email_html(off)


def test_etf_watch_put_spread_flow_and_order(monkeypatch):
    bars = make_bars(uptrend(260), ticker="XLE")
    series = {"atr14": [1.0] * len(bars)}
    close = bars.close[-1]

    def fake(levels, score):
        return lambda b, s, t, cfg: {"checks": [{"name": "x", "passed": True}], "score": score, "levels": levels}

    monkeypatch.setitem(ss.EVALUATORS, "rally_rejection", fake({"stop": close + 5, "target": close - 10}, 70))
    monkeypatch.setitem(ss.EVALUATORS, "pullback", fake({"stop": close - 5, "target": None}, 60))
    monkeypatch.setattr(ss, "horizon_for", lambda cfg, series, t: 30)
    ranks = [{"ticker": t, "rank": i, "of": 11, "acceleration": 0.05 - i * 0.01, "rs63": -0.01}
             for i, t in enumerate(["XLK", "XLF", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB", "XLC", "XLRE", "XLE"], 1)]
    out = ss.etf_watch({"XLE": (bars, series), "ZZZ": (bars, series)}, ranks, date(2026, 1, 5),
                       ["pullback", "rally_rejection"], ss.DEFAULTS, ss.DEFAULTS)
    put, call = out["signals"]  # XLE is bottom 3 and slowing: grade 1, the put agrees, the call is against it
    assert put["spread"] == "put" and put["flow"] == "agrees" and put["flow_grade"] == 1
    assert put["buy"] == round(close, 2) and put["sell"] == round(close - 10, 2) and put["sessions"] == ss.DEFAULTS["put_spread_days"]
    assert call["spread"] == "call" and call["flow"] == "against" and call["sessions"] == 30
    assert call["sell"] == round(close * (1 + ss.ETF_CALL_SPREAD_WIDTH), 2)
    assert [r["ticker"] for r in out["levels"]] == ["XLE"]
    ranks[-1], ranks[0] = {**ranks[0], "ticker": "XLE"}, {**ranks[-1], "ticker": "XLK"}  # XLE now leads: the put is hidden
    hidden = ss.etf_watch({"XLE": (bars, series)}, ranks, date(2026, 1, 5), ["pullback", "rally_rejection"], ss.DEFAULTS,
                          ss.DEFAULTS)
    assert [x["spread"] for x in hidden["signals"]] == ["call"] and hidden["levels"][0]["setups"] == ["pullback", "rally_rejection"]
    html = ss.etf_watch_html(out)
    assert "XLE: PUT SPREAD · rally rejected" in html and "FLOW AGREES" in html and "FLOW AGAINST" in html
    assert html.index("PUT SPREAD") < html.index("CALL SPREAD") and "STRONG OUT" in html
    assert ">Entry-stop</td>" in html and f"<b>{put['close']:g}-{put['stop']:g}</b>" in html
    assert ss.etf_watch_html(None) == "" and ss.etf_watch_html({"signals": [], "levels": []}) == ""


def test_select_proposals_keeps_the_top_scores_above_the_floor():
    def row(t, score, action="long"):
        return {"ticker": t, "strategy": "breakout", "action": action, "score": score, "entry": 10.0, "stop": 9.0, "target": 12.0,
                "reward_risk": 2.0, "holding_days": 30, "time_exit": "2027-01-29", "industry": "x", "warnings": [], "position": None,
                "recommendation": f"{t}: PROPOSED. Why: breakout."}
    rows = [row("A", 60), row("B", 90), row("C", 75), row("D", 80), row("E", 99, "watch"), row("F", 76), row("G", 88),
            row("H", 77), row("I", 95, "bear_put_spread"), row("J", None)]
    cards, rest = ss.select_proposals(rows, 5, 75)
    assert [r["ticker"] for r in cards] == ["I", "B", "G", "D", "H"]  # best score first, at most 5, watch rows never
    assert {r["ticker"]: r["cut"] for r in rest} == {"A": "score 75 or less", "C": "score 75 or less", "F": "not in the top 5",
                                                    "J": "score 75 or less"}
    assert len(ss.select_proposals(rows, 0, 0)[0]) == 9 and ss.select_proposals(rows, 2, 0)[0][1]["ticker"] == "B"
    html = ss.proposals_html(rows, 5, 75)
    assert "5 of 9 proposed (top 5 and score above 75), best first" in html and "Other proposals" not in html
    assert ">F<" not in html and ">A<" not in html and "<b>Watch only</b>" in html
    assert "1. I: BEAR_PUT_SPREAD · top pick" in html and "6. " not in html
    low = ss.proposals_html([row("A", 60)], 5, 75)
    assert "0 of 1 proposed" in low and "No proposal has a top 5 and score above 75 today.</p>" in low and "1. A:" not in low


def test_mark_top_flags_the_cards_of_either_email():
    rows = [{"ticker": t, "strategy": "breakout", "action": "long", "direction": "long", "score": s}
            for t, s in (("A", 90), ("B", 70))] + [{"ticker": "C", "strategy": "breakdown", "action": "bear_put_spread",
                                                    "direction": "short", "score": 80}, {"ticker": "D", "action": "watch"}]
    ss.mark_top(rows, ss.DEFAULTS)
    assert [r["top"] for r in rows] == [True, False, True, None]


def test_index_rules_name_the_screener_rules_that_fire():
    bars = make_bars(dead_cat_rows(), "SPY")
    series = ss.compute(bars, {}, CFG)
    series.update(ss.market_context(bars.dates, None, None, CFG["regime_slope_bars"]))
    series["sector_etf"] = None
    market = {"actions": {"dead_cat": "bear_put_spread"}, "index_put_spread": {"x": 1}, "index_long": None}
    rules = ss.index_rules(bars, series, ["dead_cat"], market, CFG, reference=True)
    assert [(r["side"], r["rule"]) for r in rules] == [("put", "dead cat bounce"), ("put", "index dead cat")]
    assert rules[0]["score"] > 0 and rules[0]["why"].startswith("dead cat bounce rejected at the EMA200")
    assert ss.index_rules(bars, series, ["dead_cat"], {"actions": {"dead_cat": "watch"}}, CFG) == []  # market rules say no spread
    assert ss.index_rules(bars, series, ["rally_rejection"], {"actions": {"rally_rejection": "bear_put_spread"}}, CFG) == []
    extreme = {"proposal": "put spread", "change": 0.045, "note": "stretched"}
    assert ss.index_rules(bars, series, [], {}, CFG, True, None, extreme)[0]["rule"] == "extreme move"
