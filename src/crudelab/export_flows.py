"""全球出口：Kpler 按裝貨國的原油出口，月、周、現在三層並排（前台「全球出口」頁）。

口徑（2026-12-16 倉庫主人說「直接做決定」，Claude 定的；依據見 docs/handoff.md「全球出口：月、周、現在」）：
  - 月：上一個完整的月，取月度序列（KPLER_EXP_*）。定論，和 IEA、OPEC 月報對照用它。不拿周度去拼月度：
    一周跨兩個月切不準，拼出來單月差 1%–4%。
  - 周：近 4 周平均，取周度序列（KPLER_EXPW_*），**不含最新那一周**。單周噪音大（沙特單周標準差是均值的 25%），
    4 周平均才看得出趨勢。
  - 現在：最新一周，單獨列，標「未齊」。剛過完的那一周 Kpler 還沒統計全（2026-12-15 的樣本裡全球合計只有
    前 13 周中位數的 85%），算進 4 周平均會把它拉低近 4%，和信號一個量級。偏多少只有一個樣本，不做修正。
  - 小計按地區，不按 OPEC+：配額管產量不管出口，哈薩克的油從俄羅斯港口走，成員會變。
    埃及、巴拿馬、土耳其、馬來西亞裝的多是別國的油（管道過境、過駁），單獨一組（Claude 的判斷）。
  - 全球合計是平台把表裡全部國家加起來的那條序列，含沒單獨設序列的小國和 Unknown，所以比各地區加起來多。
不進指標和信號。
"""
from __future__ import annotations

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from .ingest import load_points, to_series
from .models import Series

MONTHLY, WEEKLY, WORLD = "KPLER_EXP_", "KPLER_EXPW_", "WORLD"
AVERAGE_WEEKS = 4             # 近幾周的平均
NOISY = 0.4                   # 單周標準差超過均值這麼多：標「單周噪音大」
NOISE_WEEKS = 104             # 噪音看最近這麼多周
REGIONS: list[tuple[str, tuple[str, ...]]] = [
    ("中東", ("SAUDI", "IRAQ", "UAE", "KUWAIT", "IRAN", "QATAR", "OMAN", "NEUTRAL_ZONE")),
    ("俄羅斯", ("RUSSIA",)),
    ("美洲", ("US", "BRAZIL", "CANADA", "GUYANA", "VENEZUELA", "MEXICO", "COLOMBIA", "ECUADOR", "ARGENTINA")),
    ("非洲", ("NIGERIA", "LIBYA", "ANGOLA", "ALGERIA", "CONGO", "GABON", "CAMEROON", "SUDAN", "GHANA")),
    ("歐洲和亞太", ("NORWAY", "UK", "AUSTRALIA")),
    ("轉運地（裝的多是別國的油）", ("EGYPT", "PANAMA", "TURKEY", "MALAYSIA")),
]
OTHER = "其他"
NUMBERS = ("month", "month_year_ago", "four", "four_year_ago", "latest")


def _row(monthly: pd.Series, weekly: pd.Series) -> dict:
    """一個國家（或合計）的三層數字和畫圖用的歷史。沒有數據的格子是 None。"""
    out: dict = {k: None for k in (*NUMBERS, "month_date", "four_from", "four_to", "latest_date", "noise")}
    out["monthly"], out["rolling"] = [], []
    if not monthly.empty:
        out["month"], out["month_date"] = float(monthly.iloc[-1]), monthly.index[-1].date().isoformat()
        year_ago = monthly.index[-1] - pd.DateOffset(years=1)
        if year_ago in monthly.index:
            out["month_year_ago"] = float(monthly[year_ago])
        out["monthly"] = [{"date": d.date().isoformat(), "value": float(v)} for d, v in monthly.iloc[-36:].items()]
    if len(weekly) > AVERAGE_WEEKS:
        out["latest"], out["latest_date"] = float(weekly.iloc[-1]), weekly.index[-1].date().isoformat()
        settled = weekly.iloc[:-1]                               # 最新那一周還沒統計全：不進平均
        window = settled.iloc[-AVERAGE_WEEKS:]
        out["four"] = float(window.mean())
        out["four_from"], out["four_to"] = (window.index[0].date().isoformat(), window.index[-1].date().isoformat())
        before = settled[(settled.index >= window.index[0] - pd.Timedelta(weeks=52))
                         & (settled.index <= window.index[-1] - pd.Timedelta(weeks=52))]
        if len(before) == AVERAGE_WEEKS:
            out["four_year_ago"] = float(before.mean())
        recent = settled.iloc[-NOISE_WEEKS:]
        if len(recent) >= 26 and recent.mean() > 0:
            out["noise"] = float(recent.std(ddof=0) / recent.mean())
        rolling = settled.rolling(AVERAGE_WEEKS).mean().dropna().iloc[-156:]
        out["rolling"] = [{"date": d.date().isoformat(), "value": float(v)} for d, v in rolling.items()]
    return out


def _add(total: dict, row: dict) -> None:
    for key in NUMBERS:
        if row[key] is not None:
            total[key] = (total[key] or 0.0) + row[key]
    for key in ("month_date", "four_from", "four_to", "latest_date"):
        total[key] = total[key] or row[key]


def summary(session: Session) -> dict:
    names = {code: name for code, name in session.execute(
        select(Series.code, Series.name_zh).where(Series.code.like(f"{MONTHLY}%"), Series.active.is_(True)))}
    keys = sorted({code[len(MONTHLY):] for code in names if not code.startswith(WEEKLY)}
                  & {code[len(WEEKLY):] for code in names if code.startswith(WEEKLY)})
    points = load_points(session, [f"{prefix}{key}" for key in keys for prefix in (MONTHLY, WEEKLY)])
    rows = {}
    for key in keys:
        row = _row(to_series(points, f"{MONTHLY}{key}"), to_series(points, f"{WEEKLY}{key}"))
        row["key"] = key
        row["name"] = names[f"{MONTHLY}{key}"].replace("原油出口合計（Kpler）", "").replace("原油出口（Kpler）", "")
        row["noisy"] = row["noise"] is not None and row["noise"] > NOISY
        if row["month"] is not None or row["latest"] is not None:       # 兩份表裡都沒有這個國家：不列
            rows[key] = row
    world = rows.pop(WORLD, None)
    if world is not None:
        world["name"] = "全球合計"
    placed = {key for _, members in REGIONS for key in members}
    groups = [*REGIONS, (OTHER, tuple(k for k in rows if k not in placed))]
    regions = []
    for name, members in groups:
        present = sorted((rows[k] for k in members if k in rows), key=lambda r: -(r["month"] or r["four"] or 0.0))
        if not present:
            continue
        total: dict = {k: None for k in (*NUMBERS, "month_date", "four_from", "four_to", "latest_date")}
        for row in present:
            _add(total, row)
        regions.append({"name": name, "total": total, "rows": present})
    everything = [*rows.values(), *([world] if world else [])]
    has_data = any(r["month"] is not None or r["latest"] is not None for r in everything)
    return {"average_weeks": AVERAGE_WEEKS, "noisy_above": NOISY, "world": world, "regions": regions,
            "has_monthly": any(r["month"] is not None for r in rows.values()),
            "has_weekly": any(r["latest"] is not None for r in rows.values()), "has_data": has_data}
