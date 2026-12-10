"""煉廠模型編譯器：把聲明式的模型配置（config/refineries/*.yaml）編譯成參數和指標。

模型本身不帶任何計算代碼。編譯之後它就是一組普通指標，由同一個指標引擎計算，
所以量綱檢查、參數生效日期、計算追溯對煉廠模型全部自動適用。

命名規則（M = 模型代碼）：
    參數  RM_{M}_Y_{產品}   收率            RM_{M}_S_{原料}   原料配比        RM_{M}_C_{成本}   成本項
    指標  RM_{M}_REV_{產品} 單項產品收入    RM_{M}_REVENUE    產品總收入
          RM_{M}_FEED_{原料} 單項原料成本   RM_{M}_FEED       原料總成本
          RM_{M}_CT 消費稅   RM_{M}_VAT 增值稅   RM_{M}_SURCHARGE 附加（僅有 tax 設定時）
          RM_{M}_GROSS      產品收入 − 原料成本（僅有稅或成本項時單獨列出）
          RM_{M}_MARGIN     最終毛利
          RM_{M}_FEED_LAGGED / RM_{M}_MARGIN_LAGGED   按採購時點（僅 feed_lag > 0）：
                            原料成本取 feed_lag 期之前的，稅跟著重算

含稅模型的算法（產品價、原料成本都是含增值稅價）：
    增值稅 = (產品收入 − 原料成本) / (1 + 稅率) × 稅率
    消費稅 = Σ 收率 × 從量稅額
    附加   = (增值稅 + 消費稅) × 附加稅率
    毛利   = 產品收入 − 原料成本 − 消費稅 − 增值稅 − 附加 − 各成本項
簡化之處：產品收入低於原料成本時增值稅為負（視為進項留抵當期全額抵扣）；加工環節的其他進項不計。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol

from .schema import IndicatorDef, ParameterDef, RefineryModelDef, ReviewRule

# 模型的收率、配比、成本都是人定的假設：一年至少看一次還合不合適
REVIEW = ReviewRule(days=365, why="煉廠模型的假設（收率、配比、加工費）：對照最近的裝置情況和行業口徑看一次")


@dataclass(frozen=True)
class Component:
    """毛利拆解裡的一行。sign=+1 是加項，-1 是減項。"""
    label: str
    ref: str                       # 指標代碼或參數 key
    ref_kind: str                  # "indicator" / "parameter"
    sign: int
    category: str                  # revenue / feed / tax / cost / subtotal / total


@dataclass(frozen=True)
class Line:
    """產品或原料的一行明細。"""
    code: str
    name_zh: str
    weight_param: str              # 收率或配比的參數 key
    price_formula: str
    value_indicator: str           # 收率 × 價格 的指標代碼
    consumption_tax: str | None = None
    zero_before_data: bool = False     # 價格開始有數據之前，這一項收入按 0 算


@dataclass(frozen=True)
class RefinerySpec:
    definition: RefineryModelDef
    margin: str
    margin_lagged: str | None      # 按採購時點的毛利（模型沒設 feed_lag 時沒有）
    revenue: str
    feed: str
    products: tuple[Line, ...]
    feeds: tuple[Line, ...]
    components: tuple[Component, ...]

    @property
    def code(self) -> str:
        return self.definition.code


def compile_model(m: RefineryModelDef) -> tuple[list[ParameterDef], list[IndicatorDef], RefinerySpec]:
    prefix = f"RM_{m.code}"
    group = f"模型：{m.name_zh}"
    params: list[ParameterDef] = []
    indicators: list[IndicatorDef] = []

    def param(key: str, name: str, unit: str, value: float | None, description: str | None = None) -> str:
        params.append(ParameterDef(key=key, name_zh=name, unit=unit, group=group, value=value,
                                   description=description, verified=False, model=m.code,
                                   review=REVIEW))
        return key

    def indicator(suffix: str, name: str, formula: str, hidden: bool = True) -> str:
        code = f"{prefix}_{suffix}"
        indicators.append(IndicatorDef(code=code, name_zh=f"{m.name_zh}｜{name}", module="refinery", group=group,
                                       unit=m.unit, formula=formula, ffill_limit=m.ffill_limit,
                                       hidden=hidden, model=m.code))
        return code

    products = []
    for p in m.products:
        weight = param(f"{prefix}_Y_{p.code}", f"{p.name_zh}收率", "1", p.yield_)
        value = indicator(f"REV_{p.code}", f"{p.name_zh}收入", f"{weight} * ({p.price})")
        products.append(Line(p.code, p.name_zh, weight, p.price, value, p.consumption_tax, p.zero_before_data))
    feeds = []
    for f in m.feedstock:
        weight = param(f"{prefix}_S_{f.code}", f"{f.name_zh}配比", "1", f.share)
        value = indicator(f"FEED_{f.code}", f"{f.name_zh}成本", f"{weight} * ({f.price})")
        feeds.append(Line(f.code, f.name_zh, weight, f.price, value))

    revenue = indicator("REVENUE", "產品總收入",
                        " + ".join(f"before_start({line.value_indicator}, 0)" if line.zero_before_data
                                   else line.value_indicator for line in products))
    feed = indicator("FEED", "原料總成本", " + ".join(line.value_indicator for line in feeds))
    components = [Component("產品總收入", revenue, "indicator", +1, "revenue"),
                  Component("原料總成本", feed, "indicator", -1, "feed")]
    deductions: list[str] = []
    # 按採購時點：原料成本換成 feed_lag 期之前的，和原料有關的稅（增值稅、附加）跟著重算，其餘各項不變
    feed_lagged = indicator("FEED_LAGGED", f"原料總成本（{m.feed_lag} 個交易日前）",
                            f"lag({feed}, {m.feed_lag})") if m.feed_lag else None
    lagged: list[str] = []

    if m.tax is not None:
        taxed = [line for line in products if line.consumption_tax]
        base, base_lagged = [], []
        if taxed:
            ct = indicator("CT", "消費稅",
                           " + ".join(f"{line.weight_param} * {line.consumption_tax}" for line in taxed))
            components.append(Component("消費稅", ct, "indicator", -1, "tax"))
            deductions.append(ct)
            lagged.append(ct)
            base.append(ct)
            base_lagged.append(ct)
        rate = m.tax.vat_rate
        vat = indicator("VAT", "增值稅", f"({revenue} - {feed}) / (1 + {rate}) * {rate}")
        components.append(Component("增值稅", vat, "indicator", -1, "tax"))
        deductions.append(vat)
        base.append(vat)
        surcharge = indicator("SURCHARGE", "城建及教育附加", f"({' + '.join(base)}) * {m.tax.surcharge_rate}")
        components.append(Component("城建及教育附加", surcharge, "indicator", -1, "tax"))
        deductions.append(surcharge)
        if feed_lagged:
            vat_lagged = indicator("VAT_LAGGED", "增值稅（按採購時點）",
                                   f"({revenue} - {feed_lagged}) / (1 + {rate}) * {rate}")
            base_lagged.append(vat_lagged)
            lagged += [vat_lagged, indicator("SURCHARGE_LAGGED", "城建及教育附加（按採購時點）",
                                             f"({' + '.join(base_lagged)}) * {m.tax.surcharge_rate}")]

    for c in m.costs:
        key = param(f"{prefix}_C_{c.code}", c.name_zh, m.unit, c.value, c.description)
        components.append(Component(c.name_zh, key, "parameter", -1, "cost"))
        deductions.append(key)
        lagged.append(key)

    if deductions:
        gross = indicator("GROSS", "產品收入 − 原料成本", f"{revenue} - {feed}", hidden=False)
        components.insert(2, Component("產品收入 − 原料成本", gross, "indicator", +1, "subtotal"))
    margin = indicator("MARGIN", "毛利", " - ".join([revenue, feed, *deductions]), hidden=False)
    components.append(Component("毛利", margin, "indicator", +1, "total"))
    margin_lagged = indicator("MARGIN_LAGGED", "毛利（按採購時點）", " - ".join([revenue, feed_lagged, *lagged]),
                              hidden=False) if feed_lagged else None

    return params, indicators, RefinerySpec(m, margin, margin_lagged, revenue, feed, tuple(products), tuple(feeds),
                                            tuple(components))


class _Engine(Protocol):
    def value_at(self, name: str, on: date) -> float | None: ...
    def value_asof(self, name: str, on: date, tolerance: int) -> tuple[float | None, date | None]: ...


def breakdown(engine: _Engine, spec: RefinerySpec, on: date) -> dict:
    """某一天的毛利拆解：逐項加減項，以及產品、原料明細（權重 × 價格 = 金額）。缺值的項目值為 None。

    顯示的是算毛利時實際用到的數：某個價格當天沒有報價時，毛利沿用它最近幾天（模型的 ffill_limit）的值，
    拆解也取那個值，並在那一行寫上是哪一天的（date）。只查當天的話，毛利有結果、明細卻是空的，各項也加不起來。"""
    tolerance = spec.definition.ffill_limit

    def used(ref: str, day: date) -> tuple[float | None, date | None]:
        return engine.value_asof(ref, day, tolerance)

    def lines(items: tuple[Line, ...], total: str) -> list[dict]:
        total_value, total_day = used(total, on)
        base = total_day or on                       # 合計那一項實際用的是哪一天的：明細按那一天再往下取
        out = []
        for line in items:
            weight = engine.value_at(line.weight_param, base)
            value, day = used(line.value_indicator, base)
            if value is None and line.zero_before_data and total_value is not None:
                # 合計有數、這一項沒有：只能是價格還沒開始有數據的那段（之後缺數的話合計也不會有數），收入按 0 算
                value, day = 0.0, None
            tax = engine.value_at(line.consumption_tax, base) if line.consumption_tax else None
            out.append({"code": line.code, "name_zh": line.name_zh, "weight_param": line.weight_param,
                        "weight": weight, "price_formula": line.price_formula, "value": value,
                        "price": value / weight if value is not None and weight else None,
                        "zero_before_data": line.zero_before_data,
                        "indicator": line.value_indicator, "consumption_tax": tax,
                        "date": day.isoformat() if day else None})
        return out

    products, feeds = lines(spec.products, spec.revenue), lines(spec.feeds, spec.feed)
    problems = []
    yield_total = sum(p["weight"] or 0.0 for p in products)
    share_total = sum(f["weight"] or 0.0 for f in feeds)
    if yield_total > 1 + 1e-9:
        problems.append(f"產品收率之和是 {yield_total:.3f}，超過 1：產品比原料還多，毛利虛高")
    if abs(share_total - 1) > 1e-9:
        problems.append(f"原料配比之和是 {share_total:.3f}，不等於 1：原料成本不是一噸（桶）原料的成本")
    return {"date": on.isoformat(), "problems": problems,
            "components": [{"label": c.label, "ref": c.ref, "ref_kind": c.ref_kind, "sign": c.sign,
                            "category": c.category, "value": used(c.ref, on)[0]} for c in spec.components],
            "products": products, "feeds": feeds}


def attribution(engine: _Engine, spec: RefinerySpec, start: date, end: date) -> dict:
    """兩天之間毛利變了多少、各項各貢獻多少。各項貢獻相加正好等於毛利的變化。

    產品：收入的變化，再拆成價格變了（原來的收率 × 價格變化）和收率變了（收率變化 × 現在的價格）。
    原料、稅、成本：金額的變化取負號（成本漲 = 毛利跌）。任何一項缺值，這一項和合計都給 None。
    """
    a, b = breakdown(engine, spec, start), breakdown(engine, spec, end)

    def delta(x: float | None, y: float | None, sign: int = 1) -> float | None:
        return None if x is None or y is None else sign * (y - x)

    rows = []
    for category, sign, before, after in (("revenue", 1, a["products"], b["products"]),
                                          ("feed", -1, a["feeds"], b["feeds"])):
        for x, y in zip(before, after, strict=True):
            ready = None not in (x["weight"], y["weight"], x["price"], y["price"])
            rows.append({"label": x["name_zh"], "category": category, "from": x["value"], "to": y["value"],
                         "price_from": x["price"], "price_to": y["price"],
                         "effect": delta(x["value"], y["value"], sign),
                         "price_effect": sign * x["weight"] * (y["price"] - x["price"]) if ready else None,
                         "weight_effect": sign * (y["weight"] - x["weight"]) * y["price"] if ready else None})
    for x, y in zip(a["components"], b["components"], strict=True):
        if x["category"] in ("tax", "cost"):
            rows.append({"label": x["label"], "category": x["category"], "from": x["value"], "to": y["value"],
                         "effect": delta(x["value"], y["value"], -1)})
    return {"start": a["date"], "end": b["date"], "from": a["components"][-1]["value"],
            "to": b["components"][-1]["value"],
            "change": delta(a["components"][-1]["value"], b["components"][-1]["value"]), "rows": rows}
