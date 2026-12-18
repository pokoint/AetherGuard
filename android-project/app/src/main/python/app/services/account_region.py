import time
from typing import Optional

from app.accounts import get_account, get_current_account, update_account
from app.config_loader import get_steam_credentials
from app.services.steam_auth import steam_id_from_cookie_str

_SETTLEMENT_CURRENCY_REGION = {
    "USD": "US",
    "GBP": "GB",
    "EUR": "EU",
    "RUB": "RU",
    "PLN": "PL",
    "BRL": "BR",
    "JPY": "JP",
    "NOK": "NO",
    "IDR": "ID",
    "MYR": "MY",
    "PHP": "PH",
    "SGD": "SG",
    "THB": "TH",
    "VND": "VN",
    "KRW": "KR",
    "TRY": "TR",
    "UAH": "UA",
    "MXN": "MX",
    "CAD": "CA",
    "AUD": "AU",
    "NZD": "NZ",
    "CNY": "CN",
    "INR": "IN",
    "CLP": "CL",
    "PEN": "PE",
    "COP": "CO",
    "ZAR": "ZA",
    "HKD": "HK",
    "TWD": "TW",
    "SAR": "SA",
    "AED": "AE",
    "ARS": "AR",
    "ILS": "IL",
    "KZT": "KZ",
    "KWD": "KW",
    "QAR": "QA",
}


_COUNTRY_TO_CURRENCY = {
    "CN": "CNY", "HK": "HKD", "TW": "TWD", "US": "USD", "GB": "GBP",
    "JP": "JPY", "KR": "KRW", "RU": "RUB", "UA": "UAH", "KZ": "KZT",
    "SG": "SGD", "MY": "MYR", "TH": "THB", "ID": "IDR", "VN": "VND",
    "PH": "PHP", "IN": "INR", "BR": "BRL", "CL": "CLP", "CO": "COP",
    "PE": "PEN", "MX": "MXN", "CA": "CAD", "AU": "AUD", "NZ": "NZD",
    "ZA": "ZAR", "SA": "SAR", "AE": "AED", "IL": "ILS", "PL": "PLN",
    "NO": "NOK", "CH": "CHF", "SE": "SEK", "DK": "DKK", "CZ": "CZK",
    "HU": "HUF", "RO": "RON", "KW": "KWD", "QA": "QAR", "CR": "CRC",
    "UY": "UYU", "TR": "USD", "AR": "USD", "BY": "BYN", "BG": "BGN",
    "DE": "EUR", "FR": "EUR", "IT": "EUR", "ES": "EUR", "NL": "EUR",
    "BE": "EUR", "AT": "EUR", "PT": "EUR", "FI": "EUR", "IE": "EUR",
    "GR": "EUR", "SK": "EUR", "SI": "EUR", "EE": "EUR", "LV": "EUR",
    "LT": "EUR", "LU": "EUR",
}
_VERIFIED_CURRENCY_CACHE_TTL = 21600.0  # 6 hours


def _currency_from_steam_country(cookies_raw: str) -> tuple[str, str]:
    import re
    from urllib.parse import unquote
    m = re.search(r'(?:^|;\s*)steamCountry=([^;]+)', cookies_raw or "", re.I)
    if not m:
        return "", ""
    cc = unquote(m.group(1)).split("|", 1)[0].strip().upper()
    if len(cc) != 2 or not cc.isalpha():
        return "", ""
    curr = _COUNTRY_TO_CURRENCY.get(cc, "")
    return cc, curr


def _short_error(exc: Exception, limit: int = 180) -> str:
    msg = str(exc).strip() or type(exc).__name__
    msg = " ".join(msg.split())
    return msg[:limit]


def _region_from_settlement_currency(currency_code: str, wallet_country: str = "") -> str:
    currency = (currency_code or "").strip().upper()
    country = (wallet_country or "").strip().upper()
    return _SETTLEMENT_CURRENCY_REGION.get(currency) or country


def refresh_account_region_currency(
    account_id: Optional[str] = None,
    *,
    cookies_raw: Optional[str] = None,
    skip_unconfigured: bool = False,
    prefer_cached: bool = False,
) -> dict:
    """Refresh Steam wallet currency and persist the matching display region.

    Includes safe fallbacks for manual-locked currency, recently verified 6h
    currency cache (so transient /market/ 429 does not paralyze selling), and
    steamCountry inference when wallet activation/store cookies are unavailable.
    """
    acc = get_account(account_id) if account_id else get_current_account()
    if not acc:
        return {"ok": False, "skipped": True, "status": "no_account", "error": "未设置当前 Steam 账号"}
    aid = acc.get("id")
    checked_at = time.time()
    cred = get_steam_credentials()
    cookies = cookies_raw if cookies_raw is not None else cred.get("cookies", "")
    store_cookies = str(cred.get("store_cookies") or "")
    try:
        if not cookies or "steamLoginSecure" not in cookies:
            if skip_unconfigured:
                return {
                    "ok": False,
                    "skipped": True,
                    "status": "missing_cookie",
                    "error": "尚未配置有效 Steam Cookie，跳过结算币种检查",
                    "checked_at": checked_at,
                }
            raise RuntimeError("缺少有效 Steam Cookie，无法确认结算币种")
        expected_steam_id = str(acc.get("steam_id") or "").strip()
        saved_steam_id = str(cred.get("steam_id") or "").strip()
        actual_steam_id = steam_id_from_cookie_str(cookies) or saved_steam_id
        if expected_steam_id and actual_steam_id and expected_steam_id != actual_steam_id:
            raise RuntimeError("当前账号与已保存的 Steam Cookie 不一致，请重新验证当前账号或重新登录 Steam")

        if prefer_cached:
            prev_curr = str(acc.get("currency_code") or "").strip().upper()
            prev_reg = str(acc.get("region_code") or "").strip().upper()
            prev_ok = bool(acc.get("region_check_ok"))
            prev_ts = float(acc.get("currency_checked_at") or 0.0)
            manual_locked = bool(acc.get("manual_currency_locked"))
            if manual_locked and prev_curr:
                return {
                    "ok": True,
                    "source": "manual_lock",
                    "currency_code": prev_curr,
                    "region_code": prev_reg or _region_from_settlement_currency(prev_curr),
                    "checked_at": checked_at,
                }
            if prev_curr and prev_ok and prev_ts > 0 and (checked_at - prev_ts) <= _VERIFIED_CURRENCY_CACHE_TTL:
                return {
                    "ok": True,
                    "cached": True,
                    "currency_code": prev_curr,
                    "region_code": prev_reg or _region_from_settlement_currency(prev_curr),
                    "checked_at": checked_at,
                }

        from app.gift_engine import get_wallet_balance

        wallet = get_wallet_balance(cookies, store_cookies_raw=store_cookies)
        currency_code = (wallet.get("currency_code") or "").strip().upper()
        if not currency_code:
            raise RuntimeError("Steam 未返回钱包结算币种")
        region_code = _region_from_settlement_currency(
            currency_code,
            wallet.get("country_code") or wallet.get("wallet_country") or "",
        )

        updated = update_account(
            aid,
            region_code=region_code,
            currency_code=currency_code,
            region_check_ok=True,
            region_check_error="",
            region_checked_at=checked_at,
            currency_checked_at=checked_at,
            wallet_currency_id=wallet.get("currency_id"),
        )
        return {
            "ok": True,
            "account": updated,
            "region_code": region_code,
            "currency_code": currency_code,
            "wallet_currency_id": wallet.get("currency_id"),
            "checked_at": checked_at,
        }
    except Exception as exc:
        error = _short_error(exc)
        prev_curr = str(acc.get("currency_code") or "").strip().upper()
        prev_reg = str(acc.get("region_code") or "").strip().upper()
        prev_ok = bool(acc.get("region_check_ok"))
        prev_ts = float(acc.get("currency_checked_at") or 0.0)
        manual_locked = bool(acc.get("manual_currency_locked"))

        if manual_locked and prev_curr:
            reg = prev_reg or _region_from_settlement_currency(prev_curr)
            return {
                "ok": True,
                "source": "manual_lock",
                "currency_code": prev_curr,
                "region_code": reg,
                "warning": error,
                "checked_at": checked_at,
            }

        if prev_curr and prev_ok and prev_ts > 0 and (checked_at - prev_ts) <= _VERIFIED_CURRENCY_CACHE_TTL:
            reg = prev_reg or _region_from_settlement_currency(prev_curr)
            return {
                "ok": True,
                "cached": True,
                "currency_code": prev_curr,
                "region_code": reg,
                "warning": error,
                "checked_at": checked_at,
            }

        inf_cc, inf_curr = _currency_from_steam_country(cookies)
        if inf_curr and aid:
            inf_reg = _region_from_settlement_currency(inf_curr, inf_cc)
            updated = update_account(
                aid,
                region_code=inf_reg,
                currency_code=inf_curr,
                region_check_ok=True,
                region_check_error=f"已按Cookie地区({inf_cc})推断{inf_curr}（实时拉取失败: {error}）",
                region_checked_at=checked_at,
                currency_checked_at=checked_at,
            )
            return {
                "ok": True,
                "inferred_from_cookie": True,
                "account": updated,
                "currency_code": inf_curr,
                "region_code": inf_reg,
                "warning": error,
                "checked_at": checked_at,
            }

        if aid:
            update_account(
                aid,
                region_check_ok=False,
                region_check_error=error,
                region_checked_at=checked_at,
            )
        return {"ok": False, "error": error, "checked_at": checked_at}
