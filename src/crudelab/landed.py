"""到岸價對的是哪個 Brent 合約：用數據商評估的到岸價和到岸升貼水反推。

數據商報「到岸價」和「到岸升貼水」兩個數，到岸價 − 升貼水就是它用的那個基準價。拿這個基準價和 Brent 各個合約
（當天的、前一個交易日的）逐一比，差得最小的那個就是它實際對的合約。到岸實貨升水（LANDED_PREM_*）裡
「近月往後第幾個合約」的參數（CN_LAND_K_*）是人估的，這張表用來核對估得對不對。純讀數，不改任何東西。
"""
from __future__ import annotations

import pandas as pd

from .config import Config
from .indicators import IndicatorEngine

WINDOW = 60          # 用最近這麼多個有數的日子比
MIN_POINTS = 10      # 少於這麼多個點不下結論
MONTHS = range(1, 7)


def grades(cfg: Config) -> list[dict]:
    """有評估到岸價、升貼水，而且設了對齊參數的油種（從煉廠模型的進料油種裡找）。"""
    out, seen = [], set()
    for spec in cfg.refineries.values():
        for line in spec.feeds:
            g = line.grade
            key, premium = f"CN_LAND_K_{line.code}", f"LANDED_PREM_{line.code}"
            if g and g.assessed_price and g.assessed_diff and key in cfg.parameters and line.code not in seen:
                seen.add(line.code)
                out.append({"code": line.code, "name_zh": line.name_zh, "price": g.assessed_price,
                            "diff": g.assessed_diff, "parameter": key,
                            "premium": premium if premium in cfg.indicators else None})
    return out


def implied_contract(engine: IndicatorEngine, price: str, diff: str, curve: str = "BRENT") -> dict:
    """到岸價 − 升貼水 最貼近 curve 的哪個合約。回 {month, lag, error, n, last_date, table}；
    數據不夠時 month 是 None。"""
    base = (engine.values(price) - engine.values(diff)).dropna().iloc[-WINDOW:]
    out: dict = {"month": None, "lag": None, "error": None, "n": int(len(base)),
                 "last_date": base.index[-1].date().isoformat() if len(base) else None, "table": []}
    if len(base) < MIN_POINTS:
        return out
    for n in MONTHS:
        contract = engine.series_values(f"{curve}_M{n}").dropna()
        if contract.empty:
            continue
        for lag in (0, 1):
            # 評估日可能是期貨的假日：取評估日當天或之前最近的收盤（lag=1 再往前一個交易日）
            # lag=1：嚴格早於評估日的最近一個收盤。不能先整條往後挪一行再對日期：評估日是期貨假日時，
            # 那樣取到的是再往前一個交易日的
            at = base.index - pd.Timedelta(days=lag)
            aligned = pd.Series(contract.reindex(at, method="ffill", tolerance=pd.Timedelta(days=5)).to_numpy(),
                                index=base.index)
            gap = (base - aligned).dropna()
            if len(gap) >= MIN_POINTS:
                out["table"].append({"month": n, "lag": lag, "error": float(gap.abs().mean()),
                                     "bias": float(gap.mean()), "n": int(len(gap))})
    if out["table"]:
        best = min(out["table"], key=lambda row: row["error"])
        out.update(month=best["month"], lag=best["lag"], error=best["error"])
    return out


def basis_table(engine: IndicatorEngine) -> list[dict]:
    rows = []
    for g in grades(engine.cfg):
        found = implied_contract(engine, g["price"], g["diff"])
        k = engine.value_at(g["parameter"], engine._today())        # 今天生效的值：以後才生效的版本不算
        premium = engine.summary(g["premium"]) if g["premium"] else None
        rows.append({**g, "setting": k, "setting_month": None if k is None else k + 1,
                     "implied_month": found["month"], "implied_lag": found["lag"], "implied_error": found["error"],
                     "n": found["n"], "last_date": found["last_date"],
                     # 實測的合約和參數差了半個合約以上：該看一眼參數
                     "mismatch": found["month"] is not None and k is not None and abs(found["month"] - (k + 1)) > 0.5,
                     "premium_value": premium["last_value"] if premium else None,
                     "premium_date": premium["last_date"] if premium else None})
    return rows
