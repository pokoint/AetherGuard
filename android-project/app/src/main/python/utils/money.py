import json
import math
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple
USD_TO_CNY_DEFAULT = 7.2
CURRENCY_CNY = "CNY"
CURRENCY_USD = "USD"
from app.paths import get_config_dir

_EXCHANGE_RATE_TTL = 300
_exchange_rate_cache: Tuple[float, Dict[str, float]] = (0.0, {})


def _exchange_rate_file() -> Path:
    return get_config_dir() / "exchange_rate.json"
g_rgWalletInfo = {
    "rwgrsn": -2,
    "success": True,
    "wallet_balance": "14669",
    "wallet_country": "CN",
    "wallet_currency": 23,
    "wallet_currency_increment": "1",
    "wallet_delayed_balance": "356",
    "wallet_fee": "1",
    "wallet_fee_base": "0",
    "wallet_fee_minimum": "7",
    "wallet_fee_percent": "0.05",
    "wallet_market_minimum": "7",
    "wallet_max_balance": "1400000",
    "wallet_publisher_fee_percent_default": "0.10",
    "wallet_state": "",
    "wallet_trade_max_balance": "1260000"
}


def calculate_fee(base_amt: int, pct: float, rg_wallet: dict) -> int:
    if pct > 0:
        return max(int(rg_wallet['wallet_fee_minimum']), math.floor(base_amt * pct))
    return 0


def get_total_with_fees(base_amt: int, ppct: float, spct: float, rg_wallet: dict) -> int:
    n_base = base_amt
    n_pub_fee = calculate_fee(base_amt, ppct, rg_wallet)
    n_steam_fee = calculate_fee(base_amt, spct, rg_wallet)
    return n_base + n_pub_fee + n_steam_fee


def to_valid_market_price(n_price: int, rg_wallet: dict) -> int:
    n_floor = int(rg_wallet['wallet_market_minimum'])
    n_increment = int(rg_wallet['wallet_currency_increment'])
    if n_price <= n_floor:
        return n_floor
    if n_increment > 1:
        d_amount = n_price / n_increment
        d_sign = -1 if d_amount < 0 else 1
        d_amount = (d_sign * math.floor(abs(d_amount) + 0.5)) * n_increment
        return int(d_amount)
    return n_price


def get_item_price_from_total(n_total: int, rg_wallet: dict) -> int:
    ppct = float(rg_wallet['wallet_publisher_fee_percent_default'])
    spct = float(rg_wallet['wallet_fee_percent'])
    n_increment = int(rg_wallet['wallet_currency_increment'])
    n_floor = int(rg_wallet['wallet_market_minimum'])
    n_fee_min = int(rg_wallet['wallet_fee_minimum'])
    
    n_initial_guess = math.floor(n_total / (1.0 + ppct + spct))
    n_max_base = n_total - (2 * n_fee_min)
    n_base = to_valid_market_price(min(n_initial_guess, n_max_base), rg_wallet)
    
    for _ in range(3):
        n_calculated = get_total_with_fees(n_base, ppct, spct, rg_wallet)
        if n_calculated == n_total:
            return n_base
        if n_calculated < n_total:
            n_base += n_increment
        else:
            n_base -= n_increment
            break
    return max(n_floor, n_base)


def usd_to_cny(amount: float, rate: float = USD_TO_CNY_DEFAULT) -> float:
    return amount * rate
def _load_exchange_rates() -> Dict[str, float]:
    global _exchange_rate_cache
    now = time.time()
    ts, cached = _exchange_rate_cache
    if cached and now - ts < _EXCHANGE_RATE_TTL:
        return cached
    rates: Dict[str, float] = {}
    try:
        fx_file = _exchange_rate_file()
        if fx_file.exists():
            with open(fx_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            raw_rates = data.get("rates") if isinstance(data, dict) else None
            if isinstance(raw_rates, dict):
                rates = {
                    str(k).upper(): float(v)
                    for k, v in raw_rates.items()
                    if isinstance(v, (int, float)) and float(v) > 0
                }
    except Exception:
        rates = {}
    _exchange_rate_cache = (now, rates)
    return rates


def get_live_exchange_rates() -> Dict[str, float]:
    return dict(_load_exchange_rates())


def get_usd_to_cny(fallback: float = USD_TO_CNY_DEFAULT) -> float:
    rates = _load_exchange_rates()
    val = rates.get(CURRENCY_USD)
    if val is not None and math.isfinite(val) and val > 0:
        return float(val)
    return float(fallback)


def normalize_steam_price_to_cny(
    raw_steam_price: float,
    *,
    buff_price_cny: float = 0.0,
    declared_currency: str = "",
    usd_to_cny_rate: Optional[float] = None,
) -> Tuple[float, str]:
    """Normalize a Steam market quote to CNY, defending against USD/CNY ambiguity."""
    if not raw_steam_price or not math.isfinite(raw_steam_price) or raw_steam_price <= 0:
        return 0.0, "INVALID"
    rate = usd_to_cny_rate if (usd_to_cny_rate and usd_to_cny_rate > 0) else get_usd_to_cny()
    curr = (declared_currency or "").strip().upper()
    bp = float(buff_price_cny or 0.0)
    sp = float(raw_steam_price)

    if curr == "USD":
        if bp > 0 and (sp / bp) >= 0.75:
            return round(sp, 4), "CNY"
        return round(sp * rate, 4), "USD->CNY"

    if curr == "CNY":
        if bp > 0 and (sp / bp) < 0.45:
            return round(sp * rate, 4), "USD_AUTO->CNY"
        return round(sp, 4), "CNY"

    if curr:
        rates = _load_exchange_rates()
        r = rates.get(curr)
        if r and r > 0:
            return round(sp * r, 4), f"{curr}->CNY"

    if bp > 0 and (sp / bp) < 0.48:
        return round(sp * rate, 4), "USD_AUTO->CNY"
    return round(sp, 4), "CNY"
def apply_currency(
    prices: List[float],
    currency: Optional[str],
    usd_to_cny_rate: float = USD_TO_CNY_DEFAULT,
    rate_map: Optional[Dict[str, float]] = None,
) -> Tuple[List[float], str]:
    code = (currency or CURRENCY_CNY).strip().upper()
    if code == CURRENCY_CNY:
        return prices, CURRENCY_CNY
    rates = rate_map if rate_map is not None else _load_exchange_rates()
    if code == CURRENCY_USD:
        rate = rates.get(CURRENCY_USD) or usd_to_cny_rate
        return [p * rate for p in prices], CURRENCY_CNY
    rate = rates.get(code)
    if rate:
        return [p * rate for p in prices], CURRENCY_CNY
    return prices, code
def yuan_to_cents(yuan: float) -> int:
    return max(1, int(round(yuan * 100)))


def list_price_display_to_cents(display_amount: float, account_currency: str = "CNY") -> int:
    display_amount = round(display_amount, 2)
    total_cents = max(1, int(round(display_amount * 100)))
    
    wallet_info = dict(g_rgWalletInfo)
    if account_currency.upper() != "CNY":
        wallet_info["wallet_fee_minimum"] = "1"
        wallet_info["wallet_market_minimum"] = "1"
        
    return get_item_price_from_total(total_cents, wallet_info)
def cents_to_yuan(cents: int) -> float:
    return cents / 100.0


def steam_net_proceeds_cny(
    buyer_price_cny: float,
    *,
    account_currency: str = "CNY",
    rate_map: Optional[Dict[str, float]] = None,
) -> Tuple[Optional[float], Optional[str]]:
    """Compute exact Steam seller net proceeds in CNY after tier & minimum fee floor."""
    if not buyer_price_cny or not math.isfinite(buyer_price_cny) or buyer_price_cny <= 0:
        return None, "Steam 参考售价无效"
    code = (account_currency or "CNY").strip().upper()
    if code == "CNY":
        net_cny = cents_to_yuan(list_price_display_to_cents(buyer_price_cny, "CNY"))
        return round(net_cny, 4), None
    rates = rate_map if rate_map is not None else get_live_exchange_rates()
    rate = rates.get(code)
    if not rate or not math.isfinite(rate) or rate <= 0:
        return None, f"缺少 {code} 实时汇率，无法准确折算到手净额"
    buyer_local = buyer_price_cny / rate
    net_local = cents_to_yuan(list_price_display_to_cents(buyer_local, code))
    return round(net_local * rate, 4), None


def evaluate_arbitrage_suitability(
    buff_buy_cny: float,
    steam_buyer_cny: float,
    *,
    max_discount: Optional[float] = None,
    account_currency: str = "CNY",
    fx_safety_buffer: Optional[float] = None,
    min_net_profit_cny: float = 0.0,
    rate_map: Optional[Dict[str, float]] = None,
) -> dict:
    """Evaluate exact post-tax arbitrage discount & suitability including FX spread and fee floor."""
    code = (account_currency or "CNY").strip().upper()
    if buff_buy_cny <= 0 or steam_buyer_cny <= 0:
        return {
            "suitable": False,
            "reason": "买入价或 Steam 参考价无效",
            "account_currency": code,
            "exact_net_cny": None,
            "effective_net_cny": None,
            "nominal_discount": None,
            "effective_discount": None,
            "effective_fee_pct": None,
            "expected_profit_cny": None,
            "fx_buffer": 0.0,
        }

    if code == "CNY":
        fx_buffer = 0.0
    elif fx_safety_buffer is None:
        fx_buffer = 0.015
    else:
        fx_buffer = max(0.0, min(0.15, float(fx_safety_buffer)))

    exact_net_cny, err = steam_net_proceeds_cny(
        steam_buyer_cny, account_currency=code, rate_map=rate_map
    )
    if err or exact_net_cny is None or exact_net_cny <= 0:
        return {
            "suitable": False,
            "reason": err or "Steam 税后到手净额 <= 0",
            "account_currency": code,
            "exact_net_cny": None,
            "effective_net_cny": None,
            "nominal_discount": None,
            "effective_discount": None,
            "effective_fee_pct": None,
            "expected_profit_cny": None,
            "fx_buffer": fx_buffer,
        }

    effective_net_cny = round(exact_net_cny * (1.0 - fx_buffer), 4)
    if effective_net_cny <= 0:
        return {
            "suitable": False,
            "reason": "扣除汇率缓冲后到手净额 <= 0",
            "account_currency": code,
            "exact_net_cny": exact_net_cny,
            "effective_net_cny": effective_net_cny,
            "nominal_discount": None,
            "effective_discount": None,
            "effective_fee_pct": None,
            "expected_profit_cny": None,
            "fx_buffer": fx_buffer,
        }

    nominal_discount = buff_buy_cny / exact_net_cny
    effective_discount = buff_buy_cny / effective_net_cny
    effective_fee_pct = round((1.0 - (exact_net_cny / steam_buyer_cny)) * 100.0, 2)
    expected_profit_cny = round(effective_net_cny - buff_buy_cny, 4)

    suitable = True
    reason = ""
    if max_discount is not None and effective_discount >= float(max_discount):
        suitable = False
        reason = (
            f"实际税后折扣率 {effective_discount:.4f} >= 上限 {float(max_discount):.4f}"
            f"（含税费 {effective_fee_pct:.1f}%"
            + (f" + {code} 汇率缓冲 {fx_buffer * 100:.1f}%" if fx_buffer > 0 else "")
            + "）"
        )
    elif expected_profit_cny < float(min_net_profit_cny or 0.0):
        suitable = False
        reason = f"税后预期净收益 ¥{expected_profit_cny:.2f} 低于最低阈值"

    return {
        "suitable": suitable,
        "reason": reason,
        "account_currency": code,
        "exact_net_cny": exact_net_cny,
        "effective_net_cny": effective_net_cny,
        "nominal_discount": nominal_discount,
        "effective_discount": effective_discount,
        "effective_fee_pct": effective_fee_pct,
        "expected_profit_cny": expected_profit_cny,
        "fx_buffer": fx_buffer,
    }
