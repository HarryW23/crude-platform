"""對話式查詢：用自然語言問，系統查數後回答。

規矩和其他用到大模型的地方一樣，而且在這裡最要緊：
  - 大模型不算數。它只能調用下面這些工具取數；「如果…會怎樣」也是調工具，由指標引擎和推演公式去算。
  - 工具都是唯讀的。問答不能改數據、參數、情境或事件。
  - 回答裡的每個數字都要能在工具返回的結果（或使用者的問題）裡找到，對不上的會被列出來。
  - 每一步調了什麼工具、拿到什麼結果，都原樣返回給頁面，使用者可以展開核對。

兩種協議（#42，config/llm.yaml 的 chat_protocol）：
  native  用各家原生的工具調用（Claude 的 tool_use、chat completions 的 tool_calls）。參數按 JSON Schema 給，
          模型不用自己拼 JSON，弱一些的模型也穩。一輪可以同時調幾個工具。
  json    通用協議：每一步讓模型輸出一個 JSON，要麼是 {"tool": 名字, "args": {...}}，要麼是 {"answer": 文字}。
          任何能輸出文字的模型都能用；給不支持原生工具調用的兼容接口用。
  auto    （預設）DeepSeek、OpenAI、Claude 用 native，其他兼容接口用 json。
兩種協議用同一套工具，結果一樣過數字核對，每一步都原樣返回給頁面。

進度（on_event，問答頁邊查邊顯示用）：answer 一邊做一邊報事件，都是字典：
  {"type": "round", "n": 第幾輪}      開始問模型新的一輪（頁面據此清掉上一輪還沒定稿的文字）
  {"type": "text", "text": 增量}      這一輪模型正在寫的文字（只有能流式輸出的那幾家有）
  {"type": "step", "step": {…}}       查完了一次數據（或搜完了一次網），內容和最後結果裡 steps 的一項相同
最後的結果照舊由 answer 回傳。on_event 拋出異常（使用者停掉了）會中止這一題。

額度（一個問題最多查幾次數據、單次結果給模型看多長）預設是 MAX_STEPS / MAX_RESULT_CHARS，各家可以不同
（LLMProvider.chat_steps / chat_result_chars；Claude 給得多）。問模型的輪數（MAX_ROUNDS）各家一樣。
"""
from __future__ import annotations

import dataclasses
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .. import arrivals as arrival_service
from .. import events as event_service
from .. import formula as fx
from .. import projection as projection_service
from .. import scenarios as scenario_service
from .. import signals as signal_service
from ..config import Config
from ..indicators import IndicatorEngine, RangedShift, Scenario
from ..models import Projection, ScenarioRow
from ..parameters import effective_versions
from ..refinery import breakdown
from ..schema import IndicatorDef
from .base import LLMError, LLMProvider, ToolSpec
from .guard import unknown_numbers

Emit = Callable[[dict], None]


def _silent(event: dict) -> None:
    """沒有人聽進度時用的。"""


MAX_STEPS = 8                 # 一個問題最多調幾次工具（預設；各家可以不同，見 LLMProvider.chat_steps）
MAX_RESULT_CHARS = 7000       # 單次工具結果給模型看的長度上限（預設；各家可以不同，見 LLMProvider.chat_result_chars）
MAX_ROUNDS = MAX_STEPS + 1    # 一個問題最多問模型幾輪：不隨供應商變。加上查滿後的那一次作答，一題最多調用 10 次大模型
                              # （config/llm.yaml 的每分鐘上限按這個數留的）。一輪能同時查幾個數的模型，次數可以比輪數多
MAX_HISTORY_TURNS = 6
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.M)


@dataclass
class _Ctx:
    session: Session
    cfg: Config
    engine: IndicatorEngine


class ToolError(ValueError):
    """工具用法不對（代碼不存在、參數不合法）。訊息會交還給模型，讓它改正。"""


# ------------------------------ 工具 ------------------------------

def _r(value):
    """給模型看的數字保留 4 位小數，省字數。"""
    if isinstance(value, float):
        # 無窮大也當作沒有：它不是合法的 JSON（回給頁面時會出錯），模型拿到也沒法用
        return None if pd.isna(value) or math.isinf(value) else round(value, 4)
    if isinstance(value, dict):
        return {k: _r(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_r(v) for v in value]
    if isinstance(value, (date, pd.Timestamp)):
        return str(value)[:10]
    return value


def _points(values: pd.Series, last: int) -> list[dict]:
    return [{"date": ts.date().isoformat(), "value": float(v)} for ts, v in values.iloc[-last:].items()]


def _need(ctx: _Ctx, code: str) -> None:
    if not ctx.cfg.has(code):
        raise ToolError(f"{code} 既不是序列也不是指標。先用 search 找正確的代碼")


def _scenario_engine(ctx: _Ctx, scenario: str | None) -> IndicatorEngine:
    if not scenario:
        return ctx.engine
    try:
        return IndicatorEngine(ctx.session, ctx.cfg, scenario=scenario_service.load(ctx.session, ctx.cfg, scenario))
    except scenario_service.ScenarioError as exc:
        raise ToolError(str(exc)) from exc


def tool_search(ctx: _Ctx, query: str) -> dict:
    q, cfg = str(query).strip().lower(), ctx.cfg
    if not q:
        raise ToolError("query 不能為空")
    pools = [("指標", [(i.code, i.name_zh, i.unit) for i in cfg.indicators.values() if not i.hidden]),
             ("序列", [(s.code, s.name_zh, s.unit) for s in cfg.series.values()]),
             ("參數", [(p.key, p.name_zh, p.unit) for p in cfg.parameters.values()]),
             ("煉廠模型", [(r.code, r.definition.name_zh, r.definition.unit) for r in cfg.refineries.values()]),
             ("平衡表", [(b.code, b.definition.name_zh, b.definition.unit) for b in cfg.balances.values()])]
    hits = [{"kind": kind, "code": code, "name": name, "unit": unit}
            for kind, items in pools for code, name, unit in items if q in code.lower() or q in name.lower()]
    return {"matches": hits[:25], "total": len(hits)}


def tool_get_values(ctx: _Ctx, code: str, last: int = 10, scenario: str | None = None) -> dict:
    _need(ctx, code)
    engine = _scenario_engine(ctx, scenario)
    values = engine.values(code)
    out: dict[str, Any] = {"code": code, "name": ctx.cfg.name_of(code), "unit": ctx.cfg.unit_of(code),
                           "frequency": ctx.cfg.frequency_of(code),
                           "points": _points(values, max(1, min(int(last), 60)))}
    if code in ctx.cfg.indicators:
        s = engine.summary(code)
        out.update({k: s[k] for k in ("formula", "status", "last_date", "last_value", "chg_1d", "chg_5d", "chg_20d",
                                      "percentile_1y", "forecast_until", "missing_series", "missing_parameters",
                                      "unverified_parameters", "roll_adjusted", "chg_unadjusted")})
        if s["roll_adjusted"]:
            out["note"] = ("chg_* 按同一組期貨合約對比，換月跳動已剔除；chg_unadjusted 裡列出的沒能剔除。"
                           "points 是連續合約的原始值，換月日會跳。")
        if s["last_date"] is not None:
            # 帶預測期的指標（平衡表往後有一兩年的預測）：最近幾期取到已經發生的為止，不能全是未來的預測
            out["points"] = _points(values[values.index <= s["last_date"]], max(1, min(int(last), 60)))
    elif values.empty:
        out["status"] = "missing_data"
    return out


def tool_list_indicators(ctx: _Ctx, module: str) -> dict:
    from ..signals import DATA_MODULES, MODULE_NAMES
    if module not in DATA_MODULES:
        raise ToolError("module 必須是 " + "、".join(f"{m}（{MODULE_NAMES[m]}）" for m in DATA_MODULES))
    rows = []
    for code, ind in ctx.cfg.indicators.items():
        if ind.module == module and not ind.hidden:
            s = ctx.engine.summary(code)
            rows.append({k: s[k] for k in ("code", "name_zh", "group", "unit", "status", "last_date", "last_value",
                                           "chg_1d", "chg_20d", "percentile_1y")})
    return {"indicators": rows}


def tool_get_balance(ctx: _Ctx, code: str, scenario: str | None = None) -> dict:
    if code not in ctx.cfg.balances:
        raise ToolError(f"沒有名為 {code} 的平衡表。可用的：{'、'.join(ctx.cfg.balances)}")
    spec, engine = ctx.cfg.balances[code], _scenario_engine(ctx, scenario)
    index = engine.compute(spec.balance).index
    today = pd.Timestamp(date.today())
    periods = index[index <= today][-4:].append(index[index > today][:6])
    return {"name": spec.definition.name_zh, "unit": spec.definition.unit, "note": "平衡 = 供應 − 需求，正為累庫",
            "periods": [{"date": ts.date().isoformat(), "forecast": bool(ts > today)} for ts in periods],
            "rows": [{"label": row.label, "indicator": row.indicator,
                      "values": [None if pd.isna(v) else float(v)
                                 for v in engine.compute(row.indicator).reindex(periods)]} for row in spec.rows]}


def tool_get_refinery(ctx: _Ctx, code: str) -> dict:
    if code not in ctx.cfg.refineries:
        raise ToolError(f"沒有名為 {code} 的煉廠模型。可用的：{'、'.join(ctx.cfg.refineries)}")
    spec = ctx.cfg.refineries[code]
    s = ctx.engine.summary(spec.margin)
    out = {"name": spec.definition.name_zh, "unit": spec.definition.unit, "notes": spec.definition.notes,
           **{k: s[k] for k in ("status", "last_date", "last_value", "chg_1d", "chg_20d", "missing_series",
                                "missing_parameters")},
           "unverified_assumptions": len(s["unverified_parameters"])}
    if s["last_date"]:
        detail = breakdown(ctx.engine, spec, date.fromisoformat(s["last_date"]))
        out["components"] = [{"label": c["label"], "sign": c["sign"], "value": c["value"]} for c in detail["components"]]
        out["products"] = [{"name": p["name_zh"], "yield": p["weight"], "price": p["price"], "value": p["value"]}
                           for p in detail["products"]]
    return out


def tool_get_signals(ctx: _Ctx) -> dict:
    result = signal_service.compute(ctx.session, ctx.engine)
    for module in result["modules"]:
        module["signals"] = [{k: s.get(k) for k in ("name_zh", "status", "value", "mean", "z", "direction", "bias",
                                                    "score")} for s in module["signals"]]
    return result


def tool_list_events(ctx: _Ctx) -> dict:
    return {"events": [{"id": e.id, "title": e.title, "category": e.category, "status": e.status, "bias": e.bias,
                        "started_on": e.started_on, "summary": e.summary, "scenario": e.scenario_code}
                       for e in event_service.list_events(ctx.session) if not e.draft]}


def tool_list_scenarios(ctx: _Ctx) -> dict:
    rows = ctx.session.scalars(select(ScenarioRow).where(ScenarioRow.archived_at.is_(None)))
    return {"scenarios": [{"code": s.code, "name": s.name_zh, "adjustments": [
        {"target": a.target, "delta": a.delta, "from": a.date_from, "to": a.date_to, "note": a.note}
        for a in scenario_service.adjustments(ctx.session, s.code)]} for s in rows]}


def tool_get_projection(ctx: _Ctx) -> dict:
    latest = ctx.session.scalar(select(Projection.id).where(Projection.archived_at.is_(None))
                                .order_by(Projection.id.desc()).limit(1))
    if latest is None:
        return {"status": "還沒有建立推演"}
    try:
        return projection_service.compute(ctx.session, ctx.cfg, latest)
    except projection_service.ProjectionError as exc:
        raise ToolError(str(exc)) from exc


def tool_get_fair_value(ctx: _Ctx) -> dict:
    from .. import fair_value
    from ..projection import horizons_of
    return {"models": [fair_value.describe(ctx.cfg, fair_value.current(ctx.engine, ctx.cfg, code), horizons_of(ctx.cfg))
                       for code in ctx.cfg.fair_values],
            "note": "deviation_pct 是價格高出公允價值的比例；drift.effect 是推演裡預計在期限內消退的偏離（價格單位）；status 不是 ok 時不給漂移"}


def tool_get_parameter(ctx: _Ctx, key: str) -> dict:
    if key not in ctx.cfg.parameters:
        raise ToolError(f"沒有名為 {key} 的參數。先用 search 找正確的 key")
    p = ctx.cfg.parameters[key]
    return {"key": key, "name": p.name_zh, "unit": p.unit, "description": p.description,
            "versions": [{"valid_from": v.valid_from, "value": v.value, "note": v.note}
                         for v in effective_versions(ctx.session, key)] or "尚未提供數值"}


def tool_what_if(ctx: _Ctx, adjustments: list | None = None, parameters: dict | None = None,
                 watch: list | None = None, price_adjustment: float = 0.0) -> dict:
    """臨時假設：不保存。回傳被關注的指標在假設前後的值，以及（有推演設定時）對價格的影響。"""
    ranged = []
    for item in adjustments or []:
        try:
            ranged.append(RangedShift(item["target"], date.fromisoformat(str(item.get("date_from") or date.today())),
                                      date.fromisoformat(str(item["date_to"])) if item.get("date_to") else None,
                                      float(item["delta"])))
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolError("adjustments 的每一項需要 target、delta，可選 date_from、date_to（YYYY-MM-DD）") from exc
    try:
        scenario = Scenario(parameters={k: float(v) for k, v in (parameters or {}).items()}, ranged=tuple(ranged))
        engine = IndicatorEngine(ctx.session, ctx.cfg, scenario=scenario)
    except (KeyError, TypeError, ValueError) as exc:
        raise ToolError(f"假設裡有不存在的名字或不合法的數值：{exc.args[0] if exc.args else exc}") from exc
    if not ranged and not parameters and not price_adjustment:
        raise ToolError("至少要給一項假設：adjustments、parameters 或 price_adjustment")

    codes = list(watch or ([ctx.cfg.projection.balance_indicator] if ctx.cfg.projection else []))
    today, compared = pd.Timestamp(date.today()), []
    for code in codes:
        _need(ctx, code)
        frame = pd.DataFrame({"base": ctx.engine.values(code), "scenario": engine.values(code)}).dropna()
        window = pd.concat([frame[frame.index <= today].iloc[-1:], frame[frame.index > today].iloc[:6]])
        compared.append({"code": code, "name": ctx.cfg.name_of(code), "unit": ctx.cfg.unit_of(code),
                         "rows": [{"date": ts.date().isoformat(), "forecast": bool(ts > today), "base": float(r.base),
                                   "scenario": float(r.scenario), "change": float(r.scenario - r.base)}
                                  for ts, r in window.iterrows()]})
    out: dict = {"note": "臨時試算，沒有保存", "compared": compared}
    if ctx.cfg.projection is not None:
        out["price"] = projection_service.adhoc(ctx.session, ctx.cfg, scenario, float(price_adjustment or 0))
        out["price"]["formula"] = "中樞 = 當前價格 − 敏感度 × 平衡變化 + 直接價格調整；low/high 是一倍標準差區間"
    return out


# ------------------------------ 赴華到港 ------------------------------
# Kpler 到港表不進序列和指標（見 arrivals.py），前面那些工具查不到：單給一個工具，給的是頁面上「按月」那張圖的數

ARRIVAL_SPLITS = {"total": None, "quality": "crude_quality", "origin": "origin_country", "grade": "grade",
                  "province": "destination_installation"}
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


ARRIVAL_UNITS = {"bbl": "kb", "t": "kt"}       # 工具的 unit → 到港表快照的單位


def tool_get_arrivals(ctx: _Ctx, by: str = "total", month_from: str | None = None, month_to: str | None = None,
                      price: str | None = None, top: int = 8, unit: str = "bbl") -> dict:
    if by not in ARRIVAL_SPLITS:
        raise ToolError(f"by 只能是 {' / '.join(ARRIVAL_SPLITS)}")
    if unit not in ARRIVAL_UNITS:
        raise ToolError(f"unit 只能是 {' / '.join(ARRIVAL_UNITS)}")
    tonnes = unit == "t"
    if tonnes and price is not None:
        raise ToolError("金額要按桶算（價格是美元/桶）：price 只能和 unit=\"bbl\" 一起用")
    for label, month in (("month_from", month_from), ("month_to", month_to)):
        if month is not None and not _MONTH.match(str(month)):
            raise ToolError(f"{label} 要寫成 YYYY-MM，例如 2026-01")
    data = arrival_service.summary(ctx.session, "China", unit=ARRIVAL_UNITS[unit])
    # 沒有 China 的表時 summary 會給排在最前的別的卸貨地（例如只導過 Shandong）：不能當成全國的量給出去
    splits = {s["split"]: s for s in data["splits"]} if data["zone"] == "China" else {}
    if not splits and data["zone"] == "China" and data["overview"] is not None:
        raise ToolError("庫裡只有 China 按船貨狀態的到港表，還沒有按油種、來源國這些拆分的"
                        "（這一次下載的逐筆清單沒有導全），查不到分月的到港量")
    if not splits:
        raise ToolError("還沒有導入卸貨地是 China 的 Kpler 到港表，查不到到港量")
    if not tonnes and data["unit"] != "kb":        # 只導過千噸版：summary 給的是噸，不能當成桶給出去
        raise ToolError("庫裡只有按噸的到港表，沒有按桶的：按噸查（unit=\"t\"）")
    if tonnes and data["unit"] != "kt":            # 沒有千噸版時 summary 退回千桶：不能把桶數當噸數給出去
        raise ToolError("庫裡還沒有按噸的到港量，只能按桶查（unit=\"bbl\"）。噸數要導入 Kpler 的逐筆清單"
                        "（或者千噸版的到港表）才有；不要拿桶數乘除一個換算係數冒充")
    big, rate = ("wan_t", "kt_per_day") if tonnes else ("wan_bbl", "kbd")
    wanted = ARRIVAL_SPLITS[by]
    if wanted and wanted not in splits:
        have = [k for k, v in ARRIVAL_SPLITS.items() if v in splits]
        raise ToolError(f"沒有按這種方式拆分的到港表。現在可以用的 by：total、{'、'.join(have)}")
    # 不分項的合計：取最新那次下載的表裡月份排得最多的一種（哪一種拆分加起來都是同一個合計）
    split = splits[wanted] if wanted else max(splits.values(), key=lambda s: (s["as_of"], len(s["monthly"])))
    every = split["monthly"]
    months = [m for m in every if (month_from or "0") <= m["from"][:7] <= (month_to or "9")]
    if not months:
        span = f"{every[0]['from'][:7]} 至 {every[-1]['from'][:7]}" if every else "沒有"
        raise ToolError(f"這段時間裡沒有排滿整月的到港數據。現有的月份：{span}")
    monthly_price = None
    if price is not None:
        _need(ctx, price)
        if ctx.cfg.unit_of(price) != "USD/bbl":
            raise ToolError(f"{price} 的單位是 {ctx.cfg.unit_of(price)}：粗算金額要用美元/桶的價格（例如 DATED_BRENT、BRENT_M1）")
        values = ctx.engine.values(price)
        monthly_price = values.groupby(values.index.to_period("M")).mean()
    generic, prefix, group_of = split.get("generic", {}), split.get("generic_prefix", ""), split.get("group_of")

    def name_of(key: str) -> str:
        if group_of is not None:
            return group_of.get(key, key)
        if by == "origin" and key == "Unknown":
            return "來源不明"
        return f"{prefix}{key}" if key in generic else key

    limit = max(1, min(int(top), 20))
    each = limit if len(months) <= 6 else min(limit, 3)     # 月份多時每個月只列最大的三項，不然結果太長會被截斷

    def items(kb: dict[str, float], whole: float, count: int) -> list[dict]:
        merged: dict[str, float] = {}
        for key, value in kb.items():
            merged[name_of(key)] = merged.get(name_of(key), 0.0) + value
        ranked = sorted(merged.items(), key=lambda kv: -kv[1])[:count]
        return [{"name": k, big: v / 10, "share_pct": v / whole * 100 if whole else None} for k, v in ranked]

    rows, total_kb, total_days, total_usd, priced_kb, unpriced = [], 0.0, 0, 0.0, 0.0, []
    period_kb: dict[str, float] = {}
    for m in months:
        kb = sum(m["kb"].values())
        coming = kb if m["ahead"] else sum(m["ahead_kb"].values())
        row = {"month": m["from"][:7], "days": m["days"], big: kb / 10, rate: kb / m["days"],
               "status": "整月還沒到" if m["ahead"] else "部分還沒到" if coming > 0 else "已到"}
        if coming > 0 and not m["ahead"]:
            row[f"not_arrived_{big}"] = coming / 10
        if m["as_of"]:
            row["from_download"] = m["as_of"]
        if wanted:
            row["items"] = items(m["kb"], kb, each)
            for key, value in m["kb"].items():
                period_kb[key] = period_kb.get(key, 0.0) + value
        if monthly_price is not None:
            at = pd.Period(m["from"][:7], "M")
            if at in monthly_price.index and pd.notna(monthly_price[at]):
                row["avg_price_usd_bbl"] = float(monthly_price[at])
                row["value_yi_usd"] = kb * 1000 * float(monthly_price[at]) / 1e8
                total_usd += kb * 1000 * float(monthly_price[at])
                priced_kb += kb
            else:
                unpriced.append(row["month"])
        rows.append(row)
        total_kb += kb
        total_days += m["days"]
    period = {"month_from": rows[0]["month"], "month_to": rows[-1]["month"], "months": len(rows), "days": total_days,
              big: total_kb / 10, "yi_t" if tonnes else "yi_bbl": total_kb / 1e5, rate: total_kb / total_days,
              "includes_not_arrived": any(r["status"] != "已到" for r in rows)}
    if wanted:
        period["items"] = items(period_kb, total_kb, limit)
    if monthly_price is not None:
        period.update({"price": price, "price_name": ctx.cfg.name_of(str(price)), "value_yi_usd": total_usd / 1e8,
                       "avg_price_usd_bbl": total_usd / (priced_kb * 1000) if priced_kb else None,
                       "months_without_price": unpriced,
                       "how": "粗算：各月到港量 × 這個價格的當月均價，再加總；均價是按量加權的。不是海關統計的進口金額"})
    units = ("wan_t 萬噸，yi_t 億噸，kt_per_day 千噸/日（Kpler 按它自己的密度折好的噸）" if tonnes
             else "wan_bbl 萬桶，yi_bbl 億桶，kbd 千桶/日，value_yi_usd 億美元")
    return {"zone": "China", "split": by, "unit": unit, "downloaded": split["as_of"], "units": units,
            "period": period, "months": rows,
            "note": "Kpler 到港表（Predictive 口徑）：海運的原油和凝析油，不含管道；和海關的進口量不是一個口徑。"
                    "只有表裡排滿整月的月份。status 不是「已到」的月份含還沒到的預排量，越往後越不全"}


# ------------------------------ 讓系統算 ------------------------------
# 模型不許自己做算術。一段時間的合計、平均，幾條序列相乘相除，都交給指標引擎按公式算

CALC_HOW = ("values", "sum", "mean", "last", "min", "max", "total")
_CALC = "CALC_ADHOC"


def tool_calc(ctx: _Ctx, formula: str, date_from: str | None = None, date_to: str | None = None,
              how: str = "values") -> dict:
    if how not in CALC_HOW:
        raise ToolError(f"how 只能是 {' / '.join(CALC_HOW)}")
    text = str(formula).strip()
    if not text or len(text) > 300:
        raise ToolError("formula 不能為空，也不要超過 300 個字符")
    try:
        names = fx.names(text)
    except (ValueError, SyntaxError) as exc:
        raise ToolError(f"公式寫法不對：{exc}") from exc
    if not names:
        # 只有數字的算式（把查到的兩個數相乘、相除）：直接算。原來會走指標引擎，報一句看不懂的 AttributeError
        try:
            number = float(fx.evaluate(text, {}))
        except (ValueError, TypeError, ZeroDivisionError, OverflowError) as exc:
            raise ToolError(f"這條算式算不出來：{exc}") from exc
        if not math.isfinite(number):
            raise ToolError("這條算式算不出來：結果不是有限的數")
        return {"formula": text, "value": number, "note": "只有數字的算式，直接算的"}
    unknown = [n for n in names if not (ctx.cfg.has(n) or n in ctx.cfg.parameters or n in ctx.cfg.views)]
    if unknown:
        raise ToolError(f"公式裡的 {'、'.join(unknown)} 不是序列、指標或參數的代碼。先用 search 找正確的代碼")
    try:
        start = pd.Timestamp(date_from) if date_from else None
        end = pd.Timestamp(date_to) if date_to else None
    except (ValueError, TypeError) as exc:
        raise ToolError("date_from / date_to 要寫成 YYYY-MM-DD") from exc
    base = next(iter(ctx.cfg.indicators.values()))
    adhoc = IndicatorDef(code=_CALC, name_zh="臨時計算", module=base.module, unit="", formula=text, hidden=True)
    cfg = dataclasses.replace(ctx.cfg, indicators={**ctx.cfg.indicators, _CALC: adhoc})
    # shared=False：這份臨時配置不是平台正在用的那一份，掛上共用的計算結果會把它整個換掉，下一個頁面請求又得從頭算
    engine = IndicatorEngine(ctx.session, cfg, shared=False)
    try:
        values = engine.compute(_CALC)
    except (ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
        raise ToolError(f"這條公式算不出來：{exc}") from exc
    frequency = cfg.frequency_of(_CALC)
    if _CALC in engine._step:
        # 只由參數算出來的：每個生效日一個值。取 date_to（不給就是今天）那天生效的
        at = engine.value_at(_CALC, (end or pd.Timestamp(date.today())).date())
        return {"formula": text, "inputs": {n: ctx.cfg.unit_of(n) if ctx.cfg.has(n) else "參數" for n in names},
                "frequency": "參數", "value": at, "note": "公式裡只有參數：給的是那一天生效的值"}
    if start is not None:
        values = values[values.index >= start]
    if end is not None:
        values = values[values.index <= end]
    out: dict[str, Any] = {"formula": text, "how": how, "frequency": frequency,
                           "inputs": {n: (ctx.cfg.unit_of(n) if ctx.cfg.has(n) else "參數") for n in names},
                           "n": int(len(values)),
                           "first_date": values.index[0].date().isoformat() if len(values) else None,
                           "last_date": values.index[-1].date().isoformat() if len(values) else None}
    if values.empty:
        out["status"] = "這段時間裡沒有結果（輸入缺數據，或日期對不上）"
        return out
    if how == "values":
        out["points"] = _points(values, 60)
        if len(values) > 60:
            out["note"] = "只列最近 60 個；要合計或平均請用 how"
    elif how == "total":
        # 把「每日的量」合成一段時間的總量：每個值乘上它那一期的天數再加總（月度的千桶/日 × 當月天數）。
        # 前提是結果真的一期一個值。月度的量直接乘日度的價，結果是每天一個值，再各乘 30 天就大了 30 倍
        period = {"monthly": "M", "quarterly": "Q", "weekly": "W"}.get(frequency)
        if period and values.index.to_period(period).has_duplicates:
            raise ToolError(f"這條公式標的頻率是 {frequency}，算出來卻不止一期一個值（裡面混了更密的序列，比如月度的量 × 日度的價），"
                            "不能按「每期的天數」合計。把更密的那條先折成同一頻率：月度的量 × 日度的價寫成 量 * month_avg(價)")
        if frequency == "monthly":
            days = values.index.days_in_month
        elif frequency == "quarterly":
            days = (values.index + pd.offsets.QuarterBegin(startingMonth=1) - values.index).days
        else:
            days = pd.Index([7 if frequency == "weekly" else 1] * len(values))
        out["value"] = float((values.to_numpy() * days.to_numpy()).sum())
        out["days"] = int(days.to_numpy().sum())
        out["note"] = "每個值 × 它那一期的天數後加總（把每日的量合成總量）；單位是公式的單位 × 天"
    else:
        out["value"] = float({"sum": values.sum(), "mean": values.mean(), "last": values.iloc[-1],
                              "min": values.min(), "max": values.max()}[how])
    return out


TOOLS: dict[str, tuple[Callable, str]] = {
    "search": (tool_search, 'search(query) — 按中文名或代碼的片段找指標、序列、參數、煉廠模型、平衡表。不確定代碼時先用它'),
    "get_values": (tool_get_values, 'get_values(code, last=10, scenario=null) — 一個序列或指標的最近幾個值；指標另附公式、狀態、變化、一年分位'),
    "list_indicators": (tool_list_indicators, 'list_indicators(module) — 一個模組的全部指標現況。module: spread / balance / refinery / positioning'),
    "get_balance": (tool_get_balance, 'get_balance(code, scenario=null) — 平衡表（最近 4 期 + 預測 6 期）。可指定已保存的情境'),
    "get_refinery": (tool_get_refinery, 'get_refinery(code) — 煉廠模型的毛利、拆解、產品明細'),
    "get_signals": (tool_get_signals, 'get_signals() — 四個模組的方向信號和綜合分數（−1 利空 … +1 利多）'),
    "list_events": (tool_list_events, 'list_events() — 事件庫裡已確認的地緣事件'),
    "list_scenarios": (tool_list_scenarios, 'list_scenarios() — 已保存的情境及其調整'),
    "get_projection": (tool_get_projection, 'get_projection() — 最新一個價格推演：各分支的機率、中樞、區間、機率加權價'),
    "get_fair_value": (tool_get_fair_value, 'get_fair_value() — 基本面公允價值：價格按曲線結構和庫存「應該」在哪、偏離多少、各因子的貢獻、偏離的半衰期'),
    "get_parameter": (tool_get_parameter, 'get_parameter(key) — 一個參數的數值和生效日期'),
    "get_arrivals": (tool_get_arrivals, 'get_arrivals(by="total", month_from=null, month_to=null, price=null, top=8, '
                                        'unit="bbl") — 赴華到港'
                                        '（Kpler 到港表，海運原油）按自然月的到港量，並給這段時間的合計和日均。'
                                        'by: total / origin 來源國 / grade 油種 / quality 品質 / province 卸貨省，'
                                        '不是 total 時另給各月和整段最大的幾項。month_from、month_to 寫 YYYY-MM。'
                                        'price 給一個美元/桶的價格代碼時，另粗算各月和整段的金額、按量加權的均價。'
                                        'unit: bbl 桶（預設）/ t 噸（要導入過逐筆清單或千噸版的表；不能和 price 一起用）'),
    "calc": (tool_calc, 'calc(formula, date_from=null, date_to=null, how="values") — 讓系統算。formula 用序列、指標、參數的代碼'
                        '加 + - * / 和括號寫（可用 month_avg(x) 取月均）；date_from、date_to 寫 YYYY-MM-DD。'
                        'how: values 各期的值 / sum / mean / last / min / max / total（每個值 × 當期天數後加總，'
                        '用於把千桶/日的月度序列合成一段時間的總量）'),
    "what_if": (tool_what_if, 'what_if(adjustments=[{target, delta, date_from, date_to}], parameters={key: value}, watch=[code], '
                              'price_adjustment=0) — 臨時假設後重算。adjustments 加在序列或指標上（常用平衡表的單項，如 '
                              'BAL_GLOBAL_S_OPEC）；回傳 watch 裡各指標假設前後的值，以及對價格中樞和區間的影響'),
}


# 原生工具調用用的參數說明（JSON Schema）。和上面函數的參數一一對應；tests/test_chat_native.py 會核對。
_S, _I = {"type": "string"}, {"type": "integer"}
_SCENARIO = {"type": ["string", "null"], "description": "已保存的情境代碼；不給就是基準"}


def _obj(properties: dict | None = None, required: tuple = ()) -> dict:
    return {"type": "object", "properties": properties or {}, "required": list(required),
            "additionalProperties": False}


SCHEMAS: dict[str, dict] = {
    "search": _obj({"query": {**_S, "description": "中文名或代碼的片段"}}, ("query",)),
    "get_values": _obj({"code": {**_S, "description": "序列或指標代碼"},
                        "last": {**_I, "minimum": 1, "maximum": 60, "description": "最近幾個值，預設 10"},
                        "scenario": _SCENARIO}, ("code",)),
    "list_indicators": _obj({"module": {"type": "string", "enum": ["spread", "balance", "refinery", "positioning"]}},
                            ("module",)),
    "get_balance": _obj({"code": {**_S, "description": "平衡表代碼"}, "scenario": _SCENARIO}, ("code",)),
    "get_refinery": _obj({"code": {**_S, "description": "煉廠模型代碼"}}, ("code",)),
    "get_signals": _obj(),
    "list_events": _obj(),
    "list_scenarios": _obj(),
    "get_projection": _obj(),
    "get_fair_value": _obj(),
    "get_parameter": _obj({"key": {**_S, "description": "參數的 key"}}, ("key",)),
    "get_arrivals": _obj({
        "by": {"type": "string", "enum": list(ARRIVAL_SPLITS), "description": "怎麼拆；只要合計就用 total"},
        "month_from": {"type": ["string", "null"], "description": "YYYY-MM，從哪個月起（含）"},
        "month_to": {"type": ["string", "null"], "description": "YYYY-MM，到哪個月止（含）"},
        "price": {"type": ["string", "null"], "description": "美元/桶的價格序列或指標代碼；給了就粗算金額和均價"},
        "top": {**_I, "minimum": 1, "maximum": 20, "description": "每月列出最大的幾項，預設 8"},
        "unit": {"type": "string", "enum": list(ARRIVAL_UNITS),
                 "description": "bbl 桶（預設）；t 噸：和海關、統計局、隆眾這些按噸報的數比時用"}}),
    "calc": _obj({
        "formula": {**_S, "description": "例如 KPLER_IMP_CHINA * month_avg(BRENT_M1) / 100000"},
        "date_from": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
        "date_to": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
        "how": {"type": "string", "enum": list(CALC_HOW)}}, ("formula",)),
    "what_if": _obj({
        "adjustments": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["target", "delta"],
            "properties": {"target": {**_S, "description": "序列或指標代碼，例如 BAL_GLOBAL_S_OPEC"},
                           "delta": {"type": "number", "description": "加上的量，單位同 target"},
                           "date_from": {**_S, "description": "YYYY-MM-DD，預設今天"},
                           "date_to": {**_S, "description": "YYYY-MM-DD，不給就一直持續"}}}},
        "parameters": {"type": "object", "additionalProperties": {"type": "number"},
                       "description": "臨時改的參數 {key: 數值}"},
        "watch": {"type": "array", "items": _S, "description": "要對比的指標代碼"},
        "price_adjustment": {"type": "number", "description": "直接加在價格上的調整（美元/桶），預設 0"}}),
}


def tool_specs() -> list[ToolSpec]:
    return [ToolSpec(name, doc.split(" — ", 1)[-1], SCHEMAS[name]) for name, (_, doc) in TOOLS.items()]


# ------------------------------ 對話循環 ------------------------------

_RULES = """規則：
- 你不知道任何行情或數據，一切數字都必須來自工具的返回結果。不要用你自己記得的價格、庫存、產量。
- 不要自己做算術。需要「如果…會怎樣」時調用 what_if，讓系統去算；需要差值、變化時用工具結果裡已有的字段；
  需要一段時間的合計、平均，或幾條序列相乘相除（總量、金額、比值）時調用 calc，讓系統去算。
- 中國的原油到港量（Kpler 到港表：按月合計、來源國、油種、品質、卸貨省）不在序列和指標裡，用 get_arrivals 查。
  要和海關、統計局、隆眾這些按噸報的數比時用 unit="t" 查 Kpler 折好的噸數，不要自己拿桶數乘除換算係數；查不到噸數就照實說。
- 查詢次數有限（{limit}）。先想好要哪幾個數，能一次查到的不要分幾次；查不到的就照實說缺什麼，不要反覆試。
- 工具結果裡標明缺數據、缺參數、樣本不足、待核對的地方，要如實告訴使用者，不要繞過或猜測。
- 你只能查詢和試算，不能修改任何數據、參數、情境或事件。使用者要求修改時，告訴他去哪個頁面操作。
- 使用者的假設裡沒有給數量時（例如只說「霍爾木茲中斷」而沒說影響多少），不要自己編一個數量：請他給出，或說明你用的是他在問題裡給的數字。
- 回答用繁體中文，簡潔，先給結論再給依據。提到的每個數字都要說明是哪個指標、哪一天。
- 頁面會排版 Markdown：幾個數並排比較時用表格，要點用列表，不要用標題把短回答切碎。"""


def _budget(provider: LLMProvider | None, protocol: str = "native") -> tuple[int, int]:
    """這一家在問答裡的額度：（最多查幾次數據, 單次結果給模型看多長）。
    通用協議一輪只能查一個，次數多於輪數也用不上，按預設的來。"""
    steps = int(getattr(provider, "chat_steps", MAX_STEPS)) if protocol == "native" else MAX_STEPS
    return max(1, steps), int(getattr(provider, "chat_result_chars", MAX_RESULT_CHARS))


def _limit(steps: int) -> str:
    return f"最多 {steps} 次" + (f"，分在最多 {MAX_ROUNDS} 輪裡，同一輪可以同時查幾個" if steps > MAX_STEPS else "")


_WEB_RULE = """
- 可以聯網搜索（web_search）。只用來查平台沒有的東西：新聞、政策、事件的來龍去脈、平台沒有收錄的背景。
  平台有的數據（價格、價差、庫存、供需、到港、信號、指標）一律用平台的工具查，以平台為準，不要拿網上的數字代替。
  用到網上的內容時說明出處和日期；網上的數字只引用搜索結果裡寫明的，不要自己推算，也不要和平台的數字混在一起算。"""


def _system_prompt(steps: int = MAX_STEPS) -> str:
    """通用協議（json）的系統提示：工具清單和輸出格式都寫在這裡。"""
    return f"""你是一個原油研究平台的查詢助手。使用者用自然語言提問，你通過調用工具取得數據，然後回答。今天是 {date.today()}。

{_RULES.format(limit=_limit(steps))}

每一步只輸出一個 JSON 對象，不要輸出別的文字：
- 需要數據時：{{"tool": "工具名", "args": {{...}}}}
- 可以回答時：{{"answer": "回答的文字"}}

可用的工具：
{chr(10).join("- " + doc for _, doc in TOOLS.values())}"""


def _native_system_prompt(steps: int = MAX_STEPS, web: bool = False) -> str:
    """原生工具調用的系統提示：工具和參數由接口另外傳，這裡只寫規則。web：這一家開了聯網搜索。"""
    return f"""你是一個原油研究平台的查詢助手。使用者用自然語言提問，你通過調用提供的工具取得數據，然後回答。今天是 {date.today()}。

{_RULES.format(limit=_limit(steps))}{_WEB_RULE if web else ""}

需要數據就調用工具（可以一次調幾個）；數據夠了就直接用文字回答，不要再調工具。"""


def _parse(raw: str) -> dict | None:
    try:
        value = json.loads(_FENCE.sub("", raw.strip()))
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _run_tool(ctx: _Ctx, name, args) -> dict:
    """執行一個工具。用法不對時回 {"error": …}，交還給模型讓它改正；不拋給調用方。"""
    if name not in TOOLS or not isinstance(args, dict):
        return {"error": f"沒有名為 {name} 的工具，或 args 不是對象。可用的工具：{'、'.join(TOOLS)}"}
    try:
        return _r(TOOLS[name][0](ctx, **args))
    except ToolError as exc:
        return {"error": str(exc)}
    except TypeError as exc:                    # 參數名不對或缺參數
        return {"error": f"參數不對：{exc}"}
    except (ValueError, AttributeError, LookupError, ArithmeticError) as exc:
        # 參數的類型不對（last 給了 "abc"、parameters 給了字串…）：同樣交還給模型改正，不讓整個問答變成 500
        return {"error": f"參數的類型或取值不對（{type(exc).__name__}）：{exc}"}
    except SQLAlchemyError as exc:              # 參數拿去查庫時被拒絕；訊息裡有 SQL，不轉述
        # 先把這次失敗的事務收掉：PostgreSQL 上一條語句失敗以後，同一個會話裡後面的查詢（別的工具、最後寫操作日誌）
        # 都會被拒絕，一個參數寫錯整個問答就變成 500
        ctx.session.rollback()
        return {"error": f"參數的類型不對，查詢被拒絕（{type(exc).__name__}）"}


def _shown(result: dict, limit: int = MAX_RESULT_CHARS) -> str:
    text = json.dumps(result, ensure_ascii=False, default=str)
    if len(text) > limit:
        text = text[:limit] + "…（結果過長，已截斷；請用更具體的查詢）"
    return text


def protocol_for(provider: LLMProvider, setting: str = "auto") -> str:
    if setting == "json" or not provider.supports_tools:
        return "json"
    if setting == "native" or provider.name in NATIVE_BY_DEFAULT:
        return "native"
    return "json"


NATIVE_BY_DEFAULT = {"deepseek", "openai", "anthropic"}     # 其他兼容接口未必支持，auto 時用通用協議


def _out_of_steps(provider: LLMProvider, protocol: str, question: str, history_text: str, steps: list[dict],
                  cited: list[dict] | None = None) -> dict:
    """查滿了次數還沒有回答：不再給工具，讓它只用已經查到的東西作答（答不了的部分說明缺什麼），而不是直接報錯。
    原來查滿就報「請把問題問得更具體一些」，前面查到的全部白費，使用者也不知道卡在哪。
    兩種協議都走一次普通的文字回覆（不帶工具）：各家接口對「帶着工具調用的歷史卻不許再調工具」的要求不一樣，這樣最穩。"""
    max_steps, chars = _budget(provider, protocol)
    if not steps:                       # 一次都沒查成（模型一直發壞的調用）：沒有東西可答，照原來的報錯
        raise LLMError(f"查了 {max_steps} 步仍沒有得出回答，已停止。請把問題問得更具體一些")
    asked = "".join(f"第 {i} 次：{s['tool']}({json.dumps(s['args'], ensure_ascii=False, default=str)})\n"
                    f"結果：{_shown(s['result'], chars)}\n" for i, s in enumerate(steps, 1))
    system = f"""你是一個原油研究平台的查詢助手。今天是 {date.today()}。

{_RULES.format(limit=_limit(max_steps))}

這個問題的查詢次數已經用完（查了 {len(steps)} 次），不能再查。請只用下面已經查到的結果回答：能答的部分直接答；答不了的部分說明缺什麼數據、
或者為什麼算不出來，並告訴使用者可以怎樣問得更具體。不要輸出 JSON，不要再提出要調用工具。"""
    text = provider.complete(system, f"{history_text}使用者：{question}\n\n已經查到的：\n{asked}", max_tokens=2000).strip()
    if not text:
        raise LLMError(f"查了 {max_steps} 步仍沒有得出回答，已停止。請把問題問得更具體一些")
    return {**_finish(provider, protocol, question, history_text, text, steps, cited), "out_of_steps": True}


def _finish(provider: LLMProvider, protocol: str, question: str, history_text: str, text: str,
            steps: list[dict], cited: list[dict] | None = None) -> dict:
    """cited：回答引用的網頁（聯網搜索時才有）。數字核對時，引用的那幾段原文也算「查到的」：
    網上的數字要出現在它引用的原文裡才算數，沒有引用就寫出來的照樣列為對不上。"""
    cited = cited or []
    # 能當依據的：平台工具查成功的結果。聯網搜索那幾步的結果只有標題、網址和日期（正文讀不到），不算——網上的數字
    # 只認下面引用的原文；出錯的調用也不算——錯誤訊息裡會把模型自己寫的參數原樣帶回來（calc("88.5 美元")）
    found = [s["result"] for s in steps
             if not s.get("web") and not (isinstance(s["result"], dict) and "error" in s["result"])]
    reference = question + history_text + json.dumps(found, ensure_ascii=False, default=str)
    reference += json.dumps([c.get("cited_text") for c in cited], ensure_ascii=False)
    unknown = unknown_numbers(text, reference)
    sources: list[dict] = []
    for c in cited:                             # 同一個網頁引用了幾段的只列一次；只列 http(s) 的鏈接
        url = str(c.get("url") or "")
        if url.startswith(("https://", "http://")) and all(s["url"] != url for s in sources):
            sources.append({"url": url, "title": str(c.get("title") or url)})
    return {"answer": text, "steps": steps, "unknown_numbers": unknown, "guard_passed": not unknown,
            "provider": provider.name, "model": provider.model, "protocol": protocol,
            "effort": getattr(provider, "effort", None), "web": bool(getattr(provider, "web", False)),
            "sources": sources}


def answer(provider: LLMProvider, session: Session, cfg: Config, question: str,
           history: list[dict] | None = None, protocol: str = "auto", on_event: Emit | None = None,
           should_stop: Callable[[], bool] | None = None) -> dict:
    """回答一個問題。回傳 {answer, steps, unknown_numbers, guard_passed, provider, model, protocol, effort,
    web, sources}。web：這一家開着聯網搜索；sources：回答引用的網頁 [{url, title}]（沒聯網就是空的）。

    steps 是完整的取數過程：每一步調了什麼工具、參數是什麼、結果是什麼。protocol 見文件開頭。
    should_stop：使用者是不是把這一題停了。on_event 只在有進度時才有機會中止；等對方回覆的那幾分鐘裡
    （思考時沒有任何進度）要靠接入那一層自己看這個、把連接斷開。
    """
    ctx = _Ctx(session, cfg, IndicatorEngine(session, cfg))
    turns: list[dict] = []
    for t in (history or []):
        if t.get("role") not in ("user", "assistant") or not t.get("content"):
            continue
        if turns and turns[-1]["role"] == t["role"]:
            # 連着兩條同一方的話（等回答時刷新了頁面，那個問題沒等到回答，之後又問了別的）：只留後一條。
            # Claude 要求一問一答交替，不交替的話每次都報錯，直到清空對話
            turns[-1] = t
        else:
            turns.append(t)
    turns = turns[-2 * MAX_HISTORY_TURNS:]
    while turns and turns[0]["role"] != "user":     # 對話必須從使用者開始（截斷後可能以助手開頭，Claude 會拒絕）
        turns = turns[1:]
    while turns and turns[-1]["role"] == "user":    # 末尾沒等到回答的問題（等回答時刷新了頁面）：後面緊跟新問題，不留
        turns = turns[:-1]
    history_text = "".join(f"{'使用者' if t['role'] == 'user' else '助手'}：{t['content']}\n" for t in turns)
    emit = on_event or _silent
    listen = getattr(provider, "listen", None)
    if on_event is not None and listen is not None:
        listen(lambda delta: emit({"type": "text", "text": delta}))
    stop_when = getattr(provider, "stop_when", None) if should_stop is not None else None
    if stop_when is not None:
        stop_when(should_stop)
    try:
        if protocol_for(provider, protocol) == "native":
            return _answer_native(provider, ctx, question, turns, history_text, emit)
        return _answer_json(provider, ctx, question, history_text, emit)
    finally:
        if on_event is not None and listen is not None:
            listen(None)
        if stop_when is not None:
            stop_when(None)


def _answer_native(provider: LLMProvider, ctx: _Ctx, question: str, turns: list[dict], history_text: str,
                   emit: Emit = _silent) -> dict:
    messages = [{"role": t["role"], "text": str(t["content"])} for t in turns] + [{"role": "user", "text": question}]
    max_steps, chars = _budget(provider)
    # 系統提示和工具一題裡不變：有的接口要求前面的內容不能改
    specs, system = tool_specs(), _native_system_prompt(max_steps, bool(getattr(provider, "web", False)))
    steps: list[dict] = []
    cited: list[dict] = []
    said = ""                                       # 被暫停的那幾段已經寫出來的文字：和後面接着寫的是同一段回答

    def used() -> int:                              # 平台工具查了幾次；聯網搜索是對方執行的，另有它自己的次數上限
        return sum(1 for s in steps if not s.get("web"))
    # 輪數要有上限：參數解析失敗的調用不算一步，模型一直發壞參數的話，只看步數永遠停不下來
    def record(step: dict) -> None:
        steps.append(step)
        emit({"type": "step", "step": step})
    for n in range(1, MAX_ROUNDS + 1):
        emit({"type": "round", "n": n})
        turn = provider.chat_tools(system, messages, specs, max_tokens=2000)
        for w in turn.web:
            record({"tool": "web_search", "args": {"query": w["query"]}, "result": w["result"], "web": True})
        cited += turn.sources
        if turn.paused:                             # 對方把這一輪暫停了（搜索還沒跑完）：原樣帶回，再問一次它接着做
            messages.append({"role": "assistant", "raw": turn.raw})
            said += turn.text
            continue
        if not turn.calls:
            return _finish(provider, "native", question, history_text, (said + turn.text).strip(), steps, cited)
        said = ""                                   # 接着去查數據了：前面那段是過程中的話，不是最後的回答
        if used() >= max_steps:
            break
        results = []
        for call in turn.calls:
            if used() >= max_steps:                 # 這一輪調得太多：多出的不執行，告訴模型
                result = {"error": f"已達到 {max_steps} 次查詢的上限，這次沒有執行。請用已有的數據回答"}
            elif call.args is None:
                result = {"error": f"{call.error}，請重新調用"}
            else:
                result = _run_tool(ctx, call.name, call.args)
                record({"tool": call.name, "args": call.args, "result": result})
            results.append((call.id, _shown(result, chars), "error" in result))
        messages += [{"role": "assistant", "raw": turn.raw}, {"role": "tool_results", "results": results}]
    emit({"type": "round", "n": MAX_ROUNDS + 1})
    return _out_of_steps(provider, "native", question, history_text, steps, cited)


def _answer_json(provider: LLMProvider, ctx: _Ctx, question: str, history_text: str, emit: Emit = _silent) -> dict:
    transcript = history_text + f"使用者：{question}\n"
    steps: list[dict] = []
    max_steps, chars = _budget(provider, "json")
    system = _system_prompt(max_steps)
    listen = getattr(provider, "listen", None)
    if listen is not None:
        listen(None)                # 通用協議每一步輸出的是 JSON，不是給人看的文字：不轉給頁面
    for n in range(1, MAX_ROUNDS + 1):
        emit({"type": "round", "n": n})
        raw = provider.complete(system, transcript + "\n請輸出下一步的 JSON。", json=True, max_tokens=2000)
        reply = _parse(raw)
        if reply is None:                       # 不是 JSON：當作直接回答（照樣要過數字核對）
            reply = {"answer": raw.strip()}
        if reply.get("answer") is not None:     # {"answer": null, "tool": …}：沒有回答，按工具調用走
            # 核對只拿歷史對話當依據，不拿 transcript：那裡面有模型自己寫進工具參數的數字，不能算「已知」
            return _finish(provider, "json", question, history_text, str(reply["answer"]).strip(), steps)
        name, args = reply.get("tool"), reply.get("args") or {}
        if len(steps) >= max_steps:
            break
        result = _run_tool(ctx, name, args)
        steps.append({"tool": name, "args": args, "result": result})
        emit({"type": "step", "step": steps[-1]})
        transcript += (f"你調用了 {name}({json.dumps(args, ensure_ascii=False, default=str)})，"
                       f"結果：{_shown(result, chars)}\n")
    emit({"type": "round", "n": MAX_ROUNDS + 1})
    return _out_of_steps(provider, "json", question, history_text, steps)
