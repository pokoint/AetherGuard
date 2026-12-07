"""Probabilistic risk-return model for CS2 market balance arbitrage (`smart_risk`)."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from analysis.stability import (
    _apply_currency,
    _ema,
    _linear_regression_r_squared,
    _linear_regression_slope,
    _parse_item_date,
    clean_prices_iqr,
)


def _norm_cdf(z: float) -> float:
    """Standard normal cumulative distribution function."""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


_RISK_ANCHORS: Tuple[Tuple[float, float], ...] = (
    (0.00, 0.96),
    (0.20, 0.92),
    (0.50, 0.85),
    (0.75, 0.75),
    (0.95, 0.62),
    (1.00, 0.58),
)


def risk_preset_defaults(risk_tolerance: float) -> Dict[str, float]:
    """Map continuous risk tolerance rho in [0, 1] to recommended breakeven/loss gates."""
    try:
        rho = float(risk_tolerance)
    except (TypeError, ValueError):
        rho = 0.5
    rho = max(0.0, min(1.0, rho))

    min_be = _RISK_ANCHORS[-1][1]
    for idx in range(len(_RISK_ANCHORS) - 1):
        x0, y0 = _RISK_ANCHORS[idx]
        x1, y1 = _RISK_ANCHORS[idx + 1]
        if x0 <= rho <= x1:
            t = (rho - x0) / max(1e-9, x1 - x0)
            min_be = y0 + t * (y1 - y0)
            break
    min_be = round(max(0.50, min(0.99, min_be)), 4)
    return {
        "risk_tolerance": round(rho, 4),
        "min_breakeven_prob": min_be,
        "max_loss_prob": round(1.0 - min_be, 4),
    }


def _safe_volume(item: list) -> int:
    if len(item) < 3:
        return 0
    try:
        return max(0, int(float(item[2])))
    except (TypeError, ValueError):
        return 0


def _winsorize(vals: List[float], lo: float = -0.35, hi: float = 0.35) -> List[float]:
    return [max(lo, min(hi, v)) for v in vals]


def _linear_regression_xy(xs: List[float], ys: List[float]) -> Tuple[float, float]:
    """Return (slope_per_x, r_squared) against explicit calendar day offsets."""
    n = len(xs)
    if n < 2 or len(ys) != n:
        return 0.0, 0.0
    mx = statistics.mean(xs)
    my = statistics.mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 1e-12:
        return 0.0, 0.0
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    syy = sum((y - my) ** 2 for y in ys)
    if syy <= 1e-12:
        return slope, 0.0
    ss_res = sum((y - (my + slope * (x - mx))) ** 2 for x, y in zip(xs, ys))
    r2 = max(0.0, min(1.0, 1.0 - ss_res / syy))
    return slope, r2


def _holding_days(eff_daily_vol: int, trade_protected: bool) -> float:
    if eff_daily_vol >= 300:
        base = 1.0
    elif eff_daily_vol >= 100:
        base = 1.5
    elif eff_daily_vol >= 30:
        base = 2.5
    elif eff_daily_vol >= 10:
        base = 4.0
    else:
        base = 6.5
    return base + (7.0 if trade_protected else 0.0)


def _liquidity_label(eff_daily_vol: int) -> str:
    if eff_daily_vol >= 300:
        return "极高"
    if eff_daily_vol >= 100:
        return "高"
    if eff_daily_vol >= 25:
        return "中"
    return "低"


def _trend_label(raw_daily_drift: float, trend_r2: float) -> str:
    if raw_daily_drift >= 0.004 and trend_r2 >= 0.35:
        return "上涨"
    if raw_daily_drift <= -0.015 and trend_r2 >= 0.45:
        return "下跌"
    if raw_daily_drift <= -0.005:
        return "阴跌"
    return "平稳"


def _risk_level_label(loss_prob: float, sigma_eff: float) -> str:
    if loss_prob <= 0.08 and sigma_eff <= 0.06:
        return "低风险"
    if loss_prob <= 0.18 and sigma_eff <= 0.11:
        return "中风险"
    if loss_prob <= 0.30 and sigma_eff <= 0.16:
        return "较高风险"
    return "高风险"


def evaluate_item_risk(
    history: Optional[List],
    buff_price: float,
    steam_price: float,
    *,
    max_discount: float = 0.85,
    risk_tolerance: float = 0.5,
    min_breakeven_prob: Optional[float] = None,
    max_loss_prob: Optional[float] = None,
    daily_volume: Optional[int] = None,
    account_currency: str = "CNY",
    fx_safety_buffer: Optional[float] = None,
    trade_protected: bool = False,
    days: int = 30,
    currency: Optional[str] = None,
    usd_to_cny: Optional[float] = None,
) -> Dict[str, Any]:
    """Evaluate probabilistic breakeven/loss/volatility suitability for one CS2 item."""
    if not buff_price or buff_price <= 0 or not steam_price or steam_price <= 0:
        return {"valid": False, "passed": False, "reason": "BUFF 或 Steam 价格无效", "reasons": ["BUFF 或 Steam 价格无效"]}
    if not history:
        return {"valid": False, "passed": False, "reason": "无历史行情数据", "reasons": ["无历史行情数据"]}

    try:
        rho = max(0.0, min(1.0, float(risk_tolerance)))
    except (TypeError, ValueError):
        rho = 0.5

    try:
        max_disc = max(0.05, min(1.0, float(max_discount)))
    except (TypeError, ValueError):
        max_disc = 0.85

    if min_breakeven_prob is not None:
        req_be_prob = max(0.50, min(0.99, float(min_breakeven_prob)))
    elif max_loss_prob is not None:
        req_be_prob = max(0.50, min(0.99, 1.0 - float(max_loss_prob)))
    else:
        req_be_prob = risk_preset_defaults(rho)["min_breakeven_prob"]

    # 1) Currency & calendar-day normalization
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(7, int(days)))
    dt_raw: List[Tuple[datetime, float, int]] = []
    for item in history:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        dt = _parse_item_date(str(item[0]))
        if dt is None or dt < cutoff:
            continue
        try:
            p = float(item[1])
        except (TypeError, ValueError):
            continue
        if p <= 0:
            continue
        dt_raw.append((dt, p, _safe_volume(list(item))))

    if len(dt_raw) < 5:
        return {
            "valid": False,
            "passed": False,
            "reason": f"近 {days} 天有效样本不足 ({len(dt_raw)} 条)",
            "reasons": [f"近 {days} 天有效样本不足 ({len(dt_raw)} 条)"],
        }

    raw_prices = [p for _, p, _ in dt_raw]
    prices, out_currency = _apply_currency(raw_prices, currency, usd_to_cny)
    # Prevent double conversion when history series is already denominated in CNY
    if currency and str(currency).upper() != "CNY":
        raw_med = statistics.median(raw_prices)
        conv_med = statistics.median(prices)
        if conv_med > steam_price * 3.5 and 0.4 <= (raw_med / steam_price) <= 2.2:
            prices = list(raw_prices)
            out_currency = "CNY"

    by_day: Dict[Any, List[float]] = defaultdict(list)
    vol_by_day: Dict[Any, int] = defaultdict(int)
    for (dt, _, vol), p_cny in zip(dt_raw, prices):
        d = dt.date()
        by_day[d].append(p_cny)
        vol_by_day[d] += vol

    daily_series = [
        (d, statistics.median(ps), vol_by_day[d])
        for d, ps in sorted(by_day.items())
        if ps
    ]
    if len(daily_series) < 3:
        return {
            "valid": False,
            "passed": False,
            "reason": f"有效交易日过少 ({len(daily_series)} 天)",
            "reasons": [f"有效交易日过少 ({len(daily_series)} 天)"],
        }

    # 2) Exact tax & FX arbitrage baseline
    from utils.money import evaluate_arbitrage_suitability

    arb = evaluate_arbitrage_suitability(
        float(buff_price),
        float(steam_price),
        max_discount=max_disc,
        account_currency=account_currency,
        fx_safety_buffer=fx_safety_buffer,
    )
    net_proceeds_cny = float(arb.get("net_proceeds_cny") or (steam_price / 1.15))
    net_ratio = max(0.01, net_proceeds_cny / float(steam_price))
    effective_discount = float(arb.get("effective_discount") or (float(buff_price) / net_proceeds_cny))

    # 3) Time-normalized daily volatility sigma_d
    daily_prices_all = [p for _, p, _ in daily_series]
    cleaned_daily = clean_prices_iqr(daily_prices_all)
    avg30 = statistics.mean(cleaned_daily) if cleaned_daily else statistics.mean(daily_prices_all)
    median30 = statistics.median(cleaned_daily) if cleaned_daily else statistics.median(daily_prices_all)
    ema30 = _ema(daily_prices_all[-min(30, len(daily_prices_all)):], span=min(30, len(daily_prices_all)))
    ema7 = _ema(daily_prices_all[-min(7, len(daily_prices_all)):], span=min(7, len(daily_prices_all)))
    stdev30 = statistics.stdev(cleaned_daily) if len(cleaned_daily) > 1 else 0.0
    cv30 = (stdev30 / avg30) if avg30 > 0 else 0.0

    log_returns: List[float] = []
    for idx in range(1, len(daily_series)):
        d0, p0, _ = daily_series[idx - 1]
        d1, p1, _ = daily_series[idx]
        if p0 > 0 and p1 > 0:
            delta_days = max(1, (d1 - d0).days)
            log_returns.append(math.log(p1 / p0) / math.sqrt(delta_days))
    log_returns = _winsorize(log_returns)
    sigma_ret = statistics.stdev(log_returns) if len(log_returns) >= 2 else (abs(log_returns[0]) if log_returns else 0.025)
    daily_volatility = max(0.012, min(0.30, 0.7 * sigma_ret + 0.3 * (cv30 / math.sqrt(7.0))))

    # 4) Calendar-day log-drift & anti-spike mean-reversion anchor
    last_day = daily_series[-1][0]
    cutoff_14_day = last_day - timedelta(days=14)
    recent_daily = [(d, p) for d, p, _ in daily_series if d >= cutoff_14_day]
    if len(recent_daily) < 4:
        recent_daily = [(d, p) for d, p, _ in daily_series]
    d0_ref = recent_daily[0][0]
    xs_days = [float((d - d0_ref).days) for d, _ in recent_daily]
    ys_log = [math.log(max(0.01, p)) for _, p in recent_daily]
    raw_daily_drift, trend_r2 = _linear_regression_xy(xs_days, ys_log)

    if raw_daily_drift < 0:
        eff_drift = max(-0.08, raw_daily_drift * (0.35 + 0.65 * trend_r2))
    else:
        eff_drift = min(0.003, raw_daily_drift * 0.25)

    fair_center = max(0.01, 0.5 * ema30 + 0.5 * median30)
    spike_cap = fair_center * 1.05
    if steam_price <= spike_cap:
        anchor_price = float(steam_price)
        spike_pct = 0.0
        sigma_eff = daily_volatility
    else:
        excess = float(steam_price) - spike_cap
        keep = 0.35 + 0.20 * trend_r2
        anchor_price = spike_cap + excess * keep
        spike_pct = max(0.0, (float(steam_price) - fair_center) / fair_center)
        sigma_eff = math.hypot(daily_volatility, min(0.12, spike_pct * 0.35))

    # 5) Liquidity & expected holding horizon
    if daily_volume is not None and daily_volume > 0:
        eff_daily_vol = int(daily_volume)
    else:
        sum_vol = sum(v for _, _, v in daily_series)
        eff_daily_vol = int(round(sum_vol / max(1, len(daily_series)))) if sum_vol > 0 else 0
    holding_days = _holding_days(eff_daily_vol, trade_protected=bool(trade_protected))

    # 6) Log-normal horizon distribution & probabilities
    mean_log = math.log(max(0.01, anchor_price)) + (eff_drift - 0.5 * sigma_eff * sigma_eff) * holding_days
    std_log = max(0.015, sigma_eff * math.sqrt(holding_days))

    s_be = float(buff_price) / net_ratio
    z_be = (mean_log - math.log(max(0.001, s_be))) / std_log
    breakeven_prob = max(0.0, min(1.0, _norm_cdf(z_be)))
    loss_prob = max(0.0, min(1.0, 1.0 - breakeven_prob))

    s_tgt = float(buff_price) / max(0.005, max_disc * net_ratio)
    z_tgt = (mean_log - math.log(max(0.001, s_tgt))) / std_log
    target_hit_prob = max(0.0, min(1.0, _norm_cdf(z_tgt)))

    exp_price = math.exp(mean_log + 0.5 * std_log * std_log)
    expected_discount = float(buff_price) / max(0.005, exp_price * net_ratio)

    z_risk = 1.65 - 1.15 * rho
    var_price = math.exp(mean_log - z_risk * std_log)
    var_discount = float(buff_price) / max(0.005, var_price * net_ratio)

    # 7) Decision rules & composite score (0-100)
    discount_margin = max(0.0, 1.0 - effective_discount - 0.10)
    vol_cap = (0.045 + 0.14 * rho) + 0.35 * discount_margin

    reasons: List[str] = []
    if not arb.get("suitable", True):
        reasons.append(str(arb.get("reason") or f"税后折扣 {effective_discount:.4f} 不达标"))
    elif effective_discount >= max_disc:
        reasons.append(f"税后折扣 {effective_discount:.4f} >= 目标上限 {max_disc:.4f}")

    if eff_daily_vol > 0 and eff_daily_vol < 3:
        reasons.append(f"日成交量过低({eff_daily_vol}<3)")

    if raw_daily_drift < -0.035 and trend_r2 >= 0.55 and rho < 0.8:
        reasons.append(f"急跌趋势明显(日斜率 {raw_daily_drift*100:.2f}%, R²={trend_r2:.2f})")

    if breakeven_prob < req_be_prob:
        reasons.append(
            f"保本几率 {breakeven_prob*100:.1f}% < 要求 {req_be_prob*100:.1f}% (亏损概率 {loss_prob*100:.1f}%)"
        )

    exp_cap = max_disc * (1.0 + 0.035 * rho)
    if expected_discount > exp_cap:
        reasons.append(f"回归后期望折扣 {expected_discount:.4f} > 容忍上限 {exp_cap:.4f}")

    if sigma_eff > vol_cap:
        reasons.append(
            f"日波动系数 {sigma_eff*100:.1f}% > 风险上限 {vol_cap*100:.1f}%"
        )

    passed = len(reasons) == 0

    disc_score = max(0.0, min(1.0, (0.96 - effective_discount) / 0.30)) * 30.0
    be_score = max(0.0, min(1.0, (breakeven_prob - 0.50) / 0.50)) * 35.0
    tgt_score = max(0.0, min(1.0, target_hit_prob)) * 15.0
    liq_score = max(0.0, min(1.0, math.log1p(max(1, eff_daily_vol)) / math.log1p(500.0))) * 10.0
    stab_score = max(0.0, min(1.0, 1.0 - (sigma_eff / 0.20))) * 10.0
    composite_score = round(max(0.0, min(100.0, disc_score + be_score + tgt_score + liq_score + stab_score)), 1)

    return {
        "valid": True,
        "passed": passed,
        "reason": "" if passed else " | ".join(reasons),
        "reasons": reasons,
        "currency": out_currency,
        "account_currency": account_currency,
        "buff_price": round(float(buff_price), 4),
        "steam_price": round(float(steam_price), 4),
        "anchor_price": round(anchor_price, 4),
        "fair_center": round(fair_center, 4),
        "spike_pct": round(spike_pct, 4),
        "effective_discount": round(effective_discount, 4),
        "expected_discount": round(expected_discount, 4),
        "var_discount": round(var_discount, 4),
        "breakeven_prob": round(breakeven_prob, 4),
        "loss_prob": round(loss_prob, 4),
        "target_hit_prob": round(target_hit_prob, 4),
        "required_breakeven_prob": round(req_be_prob, 4),
        "daily_volatility": round(daily_volatility, 4),
        "sigma_eff": round(sigma_eff, 4),
        "vol_cap": round(vol_cap, 4),
        "cv30": round(cv30, 4),
        "raw_daily_drift": round(raw_daily_drift, 5),
        "eff_drift": round(eff_drift, 5),
        "trend_r2": round(trend_r2, 4),
        "holding_days": round(holding_days, 2),
        "daily_volume": eff_daily_vol,
        "avg": round(avg30, 2),
        "median": round(median30, 2),
        "ema7": round(ema7, 2),
        "ema30": round(ema30, 2),
        "trend_label": _trend_label(raw_daily_drift, trend_r2),
        "liquidity_label": _liquidity_label(eff_daily_vol),
        "risk_level": _risk_level_label(loss_prob, sigma_eff),
        "composite_score": composite_score,
        "risk_tolerance": round(rho, 4),
    }


def format_risk_log(res: Dict[str, Any]) -> str:
    """Format concise risk-return metrics for pipeline status/debug logs."""
    if not res or not res.get("valid"):
        return str((res or {}).get("reason") or "风控数据无效")
    return (
        f"保本={res['breakeven_prob']*100:.1f}% 亏损={res['loss_prob']*100:.1f}% "
        f"达标={res['target_hit_prob']*100:.1f}% 期望折={res['expected_discount']:.3f} "
        f"日波动={res['sigma_eff']*100:.1f}%(上限{res['vol_cap']*100:.1f}%) "
        f"趋势={res['trend_label']} 流动性={res['liquidity_label']} "
        f"评分={res['composite_score']:.1f}"
    )
