from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.strategy_engine import (
    StrategyError,
    activate_strategy,
    delete_strategy,
    export_strategy,
    get_strategy_payload,
    import_strategy,
    import_user_module,
    save_strategy,
    simulate_strategy,
)


router = APIRouter()


class StrategyBody(BaseModel):
    strategy: dict


class ActivateBody(BaseModel):
    risk_confirmed: bool = False


class ImportBody(BaseModel):
    strategy: dict


class ModuleImportBody(BaseModel):
    manifest: dict


class SimulateBody(BaseModel):
    strategy_id: str = ""
    strategy: dict = Field(default_factory=dict)


class RiskPreviewBody(BaseModel):
    max_discount: Optional[float] = None
    risk_tolerance: Optional[float] = None
    min_breakeven_prob: Optional[float] = None
    min_volume: Optional[int] = None
    max_price: Optional[float] = None
    limit: int = Field(default=8, ge=1, le=12)


def _error(exc: Exception):
    return {"ok": False, "error": str(exc)}


@router.get("/api/strategies")
def api_strategies():
    return {"ok": True, **get_strategy_payload()}


@router.post("/api/strategies")
def api_save_strategy(body: StrategyBody):
    try:
        return {"ok": True, "strategy": save_strategy(body.strategy)}
    except StrategyError as exc:
        return _error(exc)


@router.delete("/api/strategies/{strategy_id}")
def api_delete_strategy(strategy_id: str):
    try:
        delete_strategy(strategy_id)
        return {"ok": True}
    except StrategyError as exc:
        return _error(exc)


@router.post("/api/strategies/{strategy_id}/activate")
def api_activate_strategy(strategy_id: str, body: ActivateBody):
    try:
        return activate_strategy(strategy_id, risk_confirmed=body.risk_confirmed)
    except StrategyError as exc:
        return _error(exc)


@router.post("/api/strategies/import")
def api_import_strategy(body: ImportBody):
    try:
        return {"ok": True, "strategy": import_strategy(body.strategy)}
    except StrategyError as exc:
        return _error(exc)


@router.get("/api/strategies/{strategy_id}/export")
def api_export_strategy(strategy_id: str):
    try:
        return {"ok": True, "strategy": export_strategy(strategy_id)}
    except StrategyError as exc:
        return _error(exc)


@router.post("/api/strategy-modules/import")
def api_import_strategy_module(body: ModuleImportBody):
    try:
        return {"ok": True, "module": import_user_module(body.manifest)}
    except StrategyError as exc:
        return _error(exc)


@router.post("/api/strategies/simulate")
def api_simulate_strategy(body: SimulateBody):
    try:
        payload = {"strategy_id": body.strategy_id, "strategy": body.strategy}
        return simulate_strategy(payload)
    except StrategyError as exc:
        return _error(exc)


@router.post("/api/strategies/risk_preview")
def api_risk_preview(body: RiskPreviewBody):
    import copy
    from analysis.risk_model import evaluate_item_risk, risk_preset_defaults
    from app.accounts import get_current_account
    from app.config_loader import load_app_config_validated
    from app.pipeline_steps import filter_iflow_rows
    from app.services.iflow_client import fetch_iflow_rows
    from app.services.market_router import get_market_router
    from app.services.steam_client import SteamClient, steam_market_cooldown_remaining
    from steam.request_policy import steam_market_cooldown
    from utils.money import get_live_exchange_rates

    sim_cfg = copy.deepcopy(load_app_config_validated())
    pipe_cfg = sim_cfg.setdefault("pipeline", {})
    iflow_cfg = sim_cfg.setdefault("iflow", {})
    if body.max_discount is not None:
        pipe_cfg["max_discount"] = max(0.05, min(1.0, float(body.max_discount)))
    if body.risk_tolerance is not None:
        pipe_cfg["risk_tolerance"] = max(0.0, min(1.0, float(body.risk_tolerance)))
    if body.min_breakeven_prob is not None:
        pipe_cfg["min_breakeven_prob"] = max(0.50, min(0.99, float(body.min_breakeven_prob)))
    if body.min_volume is not None:
        iflow_cfg["min_volume"] = max(1, int(body.min_volume))
    if body.max_price is not None:
        iflow_cfg["max_price"] = max(1.0, float(body.max_price))

    max_disc = float(pipe_cfg.get("max_discount", 0.85))
    rho = float(pipe_cfg.get("risk_tolerance", 0.5))
    min_be = float(pipe_cfg.get("min_breakeven_prob", risk_preset_defaults(rho)["min_breakeven_prob"]))
    max_loss = round(max(0.0, 1.0 - min_be), 4)
    fx_buf = float(pipe_cfg.get("fx_safety_buffer", 0.015) or 0.0)
    stab_days = int((sim_cfg.get("stability") or {}).get("days", 30) or 30)

    acct = get_current_account() or {}
    acct_curr = str(acct.get("currency_code") or "CNY").strip().upper() or "CNY"
    rates = get_live_exchange_rates()
    fx_rate = 1.0 if acct_curr == "CNY" else float(rates.get(acct_curr) or 0.0)

    try:
        rows = fetch_iflow_rows(sim_cfg)
    except Exception as exc:
        return {
            "ok": False,
            "error": f"拉取候选市场行情失败: {type(exc).__name__}: {exc}",
        }

    filtered = filter_iflow_rows(rows or [], sim_cfg)
    router = get_market_router()
    steam_client = SteamClient()
    evaluated_items = []
    passed_count = 0
    be_sum = 0.0
    valid_be_count = 0

    for item in filtered[: body.limit]:
        mhn = (item.get("steam_market_name") or item.get("name") or "").strip()
        buff_p = float(item.get("min_price") or 0)
        if not mhn or buff_p <= 0:
            continue
        fb = router.fetch_sell_data_fallback(mhn, sim_cfg)
        steam_p = float((fb or {}).get("smart_price") or 0)
        if steam_p <= 0:
            est_r = float(item.get("ratio") or 0)
            if est_r > 0:
                steam_p = round((buff_p / est_r) * 1.15, 2)
        if steam_p <= 0:
            continue

        raw_hist = router.fetch_history_balanced(
            mhn,
            (lambda _m=mhn: None)
            if steam_market_cooldown_remaining() > 0
            else (lambda _m=mhn: steam_client.fetch_history(_m, return_currency=True, days=stab_days)),
            sim_cfg,
            days=stab_days,
        )
        history = raw_hist.get("history") if isinstance(raw_hist, dict) else None
        hist_curr = raw_hist.get("currency") if isinstance(raw_hist, dict) else None

        risk_res = evaluate_item_risk(
            history,
            buff_p,
            steam_p,
            max_discount=max_disc,
            risk_tolerance=rho,
            min_breakeven_prob=min_be,
            daily_volume=int(item.get("daily_volume", 0) or 0),
            account_currency=acct_curr,
            fx_safety_buffer=fx_buf,
            trade_protected=False,
            days=stab_days,
            currency=hist_curr,
        )
        if risk_res.get("valid"):
            valid_be_count += 1
            be_sum += float(risk_res.get("breakeven_prob") or 0)
        if risk_res.get("passed"):
            passed_count += 1

        evaluated_items.append({
            "name": item.get("name") or mhn,
            "goods_id": item.get("goods_id"),
            "buff_price": round(buff_p, 2),
            "steam_price": round(steam_p, 2),
            "daily_volume": int(item.get("daily_volume", 0) or 0),
            "valid": bool(risk_res.get("valid")),
            "passed": bool(risk_res.get("passed")),
            "reason": risk_res.get("reason") or "",
            "effective_discount": risk_res.get("effective_discount"),
            "expected_discount": risk_res.get("expected_discount"),
            "breakeven_prob": risk_res.get("breakeven_prob"),
            "loss_prob": risk_res.get("loss_prob"),
            "target_hit_prob": risk_res.get("target_hit_prob"),
            "daily_volatility": risk_res.get("sigma_eff") or risk_res.get("daily_volatility"),
            "vol_cap": risk_res.get("vol_cap"),
            "trend_label": risk_res.get("trend_label") or "-",
            "liquidity_label": risk_res.get("liquidity_label") or "-",
            "risk_level": risk_res.get("risk_level") or "-",
            "composite_score": risk_res.get("composite_score") or 0.0,
        })

    avg_be = round(be_sum / valid_be_count, 4) if valid_be_count > 0 else 0.0
    return {
        "ok": True,
        "account_currency": acct_curr,
        "fx_rate": fx_rate,
        "fx_safety_buffer": fx_buf,
        "risk_tolerance": rho,
        "min_breakeven_prob": min_be,
        "max_loss_prob": max_loss,
        "summary": {
            "fetched": len(rows or []),
            "filtered": len(filtered),
            "evaluated": len(evaluated_items),
            "passed": passed_count,
            "avg_breakeven_prob": avg_be,
            "avg_loss_prob": round(max(0.0, 1.0 - avg_be), 4) if valid_be_count > 0 else 0.0,
        },
        "items": evaluated_items,
    }
