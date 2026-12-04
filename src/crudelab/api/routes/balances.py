"""供需平衡表：列表、按期間展開的表（基準與情境對照）。"""
from __future__ import annotations

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query

from ...balance import BalanceSpec
from ...indicators import IndicatorEngine
from ..deps import AppState, get_base_engine, get_engine, get_state

router = APIRouter(tags=["balances"])


def _info(spec: BalanceSpec, engine: IndicatorEngine) -> dict:
    d = spec.definition
    return {"code": d.code, "name_zh": d.name_zh, "unit": d.unit, "frequency": d.frequency, "notes": d.notes,
            "balance": engine.summary(spec.balance)}


@router.get("/balances")
def list_balances(state: AppState = Depends(get_state), engine: IndicatorEngine = Depends(get_engine)):
    return [_info(spec, engine) for spec in state.cfg.balances.values()]


@router.get("/balances/{code}")
def balance_table(code: str, past: int = Query(9, ge=1, le=120), future: int = Query(9, ge=0, le=120),
                  state: AppState = Depends(get_state), engine: IndicatorEngine = Depends(get_engine),
                  base: IndicatorEngine = Depends(get_base_engine)):
    """按期間展開的平衡表：最近 past 個已發生的期間 + 之後 future 個預測期間。

    values 是當前視圖（套了情境就是情境值），base_values 是不套情境的值；兩者不同的格子就是被調整過的。
    某一項在某個期間沒有數據時值為 null，合計和平衡在那個期間也為 null。
    """
    if code not in state.cfg.balances:
        raise HTTPException(404, f"沒有名為 {code} 的平衡表")
    spec = state.cfg.balances[code]
    index = pd.DatetimeIndex([])
    for row in spec.rows:
        index = index.union(engine.compute(row.indicator).index).union(base.compute(row.indicator).index)
    # 平衡這一行有暫估的期間（期間 → 怎麼補的）：也列進表裡，哪怕那一期所有分項都還沒有正式值
    total = engine.estimate_info(spec.balance)
    estimated = {pd.Timestamp(k): v["how"] for k, v in (total["periods"] if total else {}).items()}
    index = index.union(pd.DatetimeIndex(list(estimated)))
    today = pd.Timestamp(engine._today())
    periods = index[index <= today][-past:].append(index[index > today][:future])

    def cells(source: IndicatorEngine, indicator: str) -> list[float | None]:
        values = source.compute(indicator).reindex(periods)
        return [None if pd.isna(v) else float(v) for v in values]

    def estimates(indicator: str, official: list[float | None]) -> list[float | None]:
        """平衡這一行有暫估的期間（見 IndicatorEngine.estimate_info）裡，各行缺正式值的格子按同一套補法算出來的數；
        其餘為 null。整列用同一套補法，合計和分項才對得上。"""
        values = engine.estimating().compute(indicator).reindex(periods)
        return [None if ts not in estimated or official[i] is not None or pd.isna(values[ts]) else float(values[ts])
                for i, ts in enumerate(periods)]

    def row_cells(indicator: str) -> dict:
        official = cells(engine, indicator)
        return {"values": official, "base_values": cells(base, indicator), "estimates": estimates(indicator, official)}

    return {**_info(spec, engine),
            "periods": [{"date": ts.date().isoformat(), "forecast": bool(ts > today)} for ts in periods],
            # 暫估的期間是怎麼補的（期間 → 一句話），給表下面的說明用
            "estimate_notes": {ts.date().isoformat(): how for ts, how in estimated.items() if ts in periods},
            "rows": [{"label": row.label, "kind": row.kind, "indicator": row.indicator, "adjustable": row.adjustable,
                      **row_cells(row.indicator)} for row in spec.rows]}
