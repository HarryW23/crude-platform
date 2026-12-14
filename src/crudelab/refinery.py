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
          RM_{M}_FEED_{口徑} / RM_{M}_MARGIN_{口徑}   另算的口徑（feed_bases）：原料換一個基準，稅跟著重算
          RM_{M}_CRK_{產品} / RM_{M}_CRK              單品裂差和按收率加權的合計（cracks）；各口徑另有 …_{口徑}

按油種算的原料（feedstock 裡寫了 grade 的）另有三個參數：
    RM_{M}_Q_{原料} 口徑（1 手填貼水 / 2 手填價格 / 3 跟評估到岸價 / 4 跟評估貼水）
    RM_{M}_D_{原料} 手填貼水    RM_{M}_P_{原料} 手填價格
配比是 0 的油種不看價格（gate）：沒有數據的油種只要配比是 0，就不影響毛利。

含稅模型的算法（產品價、原料成本都是含增值稅價）：
    增值稅 = (產品收入 − 原料成本) / (1 + 稅率) × 稅率
    消費稅 = Σ 收率 × 從量稅額
    附加   = (增值稅 + 消費稅) × 附加稅率
    毛利   = 產品收入 − 原料成本 − 消費稅 − 增值稅 − 附加 − 各成本項
簡化之處：產品收入低於原料成本時增值稅為負（視為進項留抵當期全額抵扣）；加工環節的其他進項不計。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Protocol

import pandas as pd

from .schema import FeedDef, IndicatorDef, ParameterDef, RefineryModelDef, ReviewRule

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


MODES = {1: "手填貼水", 2: "手填價格", 3: "跟評估到岸價", 4: "跟評估貼水"}


@dataclass(frozen=True)
class Grade:
    """按油種算的原料多出來的設定：口徑、手填貼水、手填價格三個參數，以及評估價（有的話）。"""
    mode_param: str
    diff_param: str
    price_param: str
    modes: tuple[int, ...]         # 這個油種能選的口徑
    unit: str                      # 貼水、價格的單位
    assessed_price: str | None
    assessed_diff: str | None


@dataclass(frozen=True)
class Line:
    """產品或原料的一行明細。"""
    code: str
    name_zh: str
    weight_param: str              # 收率或配比的參數 key
    price_formula: str
    value_indicator: str           # 收率 × 價格 的指標代碼
    consumption_tax: str | None = None
    grade: Grade | None = None


@dataclass(frozen=True)
class Variant:
    """當天口徑之外另算的一條毛利：按採購時點（LAGGED）或換一個原油基準（feed_bases）。"""
    code: str
    name_zh: str
    margin: str
    feed: str
    note: str | None = None


@dataclass(frozen=True)
class Crack:
    """單品裂差的一行：當天口徑的指標，以及各口徑的指標（口徑代碼 → 指標）。"""
    code: str
    name_zh: str
    indicator: str
    variants: dict[str, str]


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
    variants: tuple[Variant, ...] = ()
    cracks: tuple[Crack, ...] = ()

    @property
    def feed_params(self) -> dict[str, Line]:
        """進料配比頁能改的參數 → 它屬於哪一行原料（配比，以及按油種算的口徑、貼水、價格）。"""
        out = {}
        for line in self.feeds:
            out[line.weight_param] = line
            if line.grade:
                out |= dict.fromkeys((line.grade.mode_param, line.grade.diff_param, line.grade.price_param), line)
        return out

    @property
    def code(self) -> str:
        return self.definition.code


def compile_model(m: RefineryModelDef) -> tuple[list[ParameterDef], list[IndicatorDef], RefinerySpec]:
    prefix = f"RM_{m.code}"
    group = f"模型：{m.name_zh}"
    params: list[ParameterDef] = []
    indicators: list[IndicatorDef] = []

    def param(key: str, name: str, unit: str, value: float | None, description: str | None = None,
              review: ReviewRule | None = REVIEW, verified: bool = False, optional: bool = False) -> str:
        params.append(ParameterDef(key=key, name_zh=name, unit=unit, group=group, value=value,
                                   description=description, verified=verified, model=m.code, optional=optional,
                                   review=review))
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
        products.append(Line(p.code, p.name_zh, weight, p.price, value, p.consumption_tax))
    def grade_price(f: FeedDef, base: str) -> str:
        """按油種算的原料在某個基準下的價格（模型單位）：先按口徑選出美元/桶的到岸價，再折成模型單位。"""
        g, shared = f.grade, m.grades
        assert g is not None and shared is not None
        branches = [f"{base} + {prefix}_D_{f.code}", f"{prefix}_P_{f.code}"]
        if g.assessed_price:
            branches.append(g.assessed_price)
        if g.assessed_diff:
            branches.append(f"{base} + {g.assessed_diff}")
        usd = f"pick({prefix}_Q_{f.code}, {', '.join(branches)})"
        return shared.to_feed.format(price=usd, bbl_per_t=g.bbl_per_t or shared.bbl_per_t)

    feeds = []
    # 原料總成本的各項（當天口徑一組，另算的口徑各一組）。按油種算的原料直接把 gate(…) 寫進總成本的式子裡：
    # 配比是 0 的日子不看價格、成本記 0，沒有報價的油種不會把整個模型拖成沒有結果。
    # （gate 要和別的項寫在同一條式子裡才知道有哪些日子：單獨一條 gate 指標在價格從來沒有數時是空的）
    terms: list[str] = []
    basis_terms: dict[str, list[str]] = {b.code: [] for b in m.feed_bases}
    for f in m.feedstock:
        # 按油種算的原料：配比、口徑、貼水、價格是人選的設定，不是「待核對的假設」，也不用每年提醒
        # （手填的貼水要自己記得更新：提醒只能按參數設，沒法只提醒配比不是 0 的那幾個）
        weight = param(f"{prefix}_S_{f.code}", f"{f.name_zh}配比", "1", f.share,
                       review=REVIEW if f.grade is None else None, verified=f.grade is not None)
        if f.grade is None:
            assert f.price is not None
            price = f.price
            # 模型能按油種配比時，這一項的配比也可能被調成 0：和各油種一樣包上 gate，配比是 0 的日子記 0，
            # 不讓它的價格（Brent 當天沒有數、歐美假日）把整條原料成本拖空。沒有油種配比的模型照舊
            def term(code: str, w: str = weight) -> str:
                return f"gate({code}, {w})" if m.grades is not None else code
            value = indicator(f"FEED_{f.code}", f"{f.name_zh}成本", f"{weight} * ({price})")
            terms.append(term(value))
            for b in m.feed_bases:
                other = f.prices.get(b.code)
                basis_terms[b.code].append(term(value if other is None else indicator(
                    f"FEED_{f.code}_{b.code}", f"{f.name_zh}成本（{b.name_zh}）", f"{weight} * ({other})")))
            feeds.append(Line(f.code, f.name_zh, weight, price, value))
            continue
        assert m.grades is not None
        g = f.grade
        unit = m.grades.unit
        grade = Grade(
            mode_param=param(f"{prefix}_Q_{f.code}", f"{f.name_zh}口徑", "1", float(g.mode),
                             "原料成本按什麼算：" + "；".join(f"{k} {MODES[k]}" for k in range(1, g.mode_count + 1))
                             + "。在後台「進料配比」頁改", review=None, verified=True),
            diff_param=param(f"{prefix}_D_{f.code}", f"{f.name_zh}貼水（手填）", unit, g.diff,
                             "到岸貼水：對模型的原油基準（各口徑用各自的基準）。正 = 比基準貴。"
                             "口徑選「手填貼水」時才用到",
                             review=None, verified=True),
            price_param=param(f"{prefix}_P_{f.code}", f"{f.name_zh}到岸價（手填）", unit, g.price,
                              "到岸價（不含稅）。口徑選「手填價格」時才用到", review=None, verified=True,
                              optional=True),
            modes=tuple(range(1, g.mode_count + 1)), unit=unit,
            assessed_price=g.assessed_price, assessed_diff=g.assessed_diff)
        # 每噸這種油的到廠成本單獨成一個指標：配比是 0 時頁面上也看得到它值多少
        price = indicator(f"PRICE_{f.code}", f"{f.name_zh}到廠成本", grade_price(f, m.grades.base))
        gated = f"gate({weight} * {price}, {weight})"
        terms.append(gated)
        value = indicator(f"FEED_{f.code}", f"{f.name_zh}成本", gated)
        for b in m.feed_bases:
            other = indicator(f"PRICE_{f.code}_{b.code}", f"{f.name_zh}到廠成本（{b.name_zh}）", grade_price(f, b.base))
            basis_terms[b.code].append(f"gate({weight} * {other}, {weight})")
        feeds.append(Line(f.code, f.name_zh, weight, price, value, grade=grade))

    revenue = indicator("REVENUE", "產品總收入", " + ".join(line.value_indicator for line in products))
    feed = indicator("FEED", "原料總成本", " + ".join(terms))
    components = [Component("產品總收入", revenue, "indicator", +1, "revenue"),
                  Component("原料總成本", feed, "indicator", -1, "feed")]
    deductions: list[str] = []
    # 另算的口徑：原料成本換一個（按採購時點 = feed_lag 期之前的；feed_bases = 換基準），
    # 和原料有關的稅（增值稅、附加）跟著重算，其餘各項不變
    alt_feeds: list[tuple[str, str, str, str | None]] = []       # (代碼, 名稱, 原料總成本指標, 說明)
    if m.feed_lag:
        alt_feeds.append(("LAGGED", "按採購時點", indicator(
            "FEED_LAGGED", f"原料總成本（{m.feed_lag} 個交易日前）", f"lag({feed}, {m.feed_lag})"),
            f"原料成本取 {m.feed_lag} 個交易日（約一個月）之前的，煉廠今天加工的是那時定價的油"))
    for b in m.feed_bases:
        alt_feeds.append((b.code, b.name_zh, indicator(
            f"FEED_{b.code}", f"原料總成本（{b.name_zh}）", " + ".join(basis_terms[b.code])), b.note))
    alt_deductions: dict[str, list[str]] = {code: [] for code, *_ in alt_feeds}

    if m.tax is not None:
        taxed = [line for line in products if line.consumption_tax]
        base: list[str] = []
        alt_base: dict[str, list[str]] = {code: [] for code in alt_deductions}
        if taxed:
            ct = indicator("CT", "消費稅",
                           " + ".join(f"{line.weight_param} * {line.consumption_tax}" for line in taxed))
            components.append(Component("消費稅", ct, "indicator", -1, "tax"))
            deductions.append(ct)
            base.append(ct)
            for code in alt_deductions:
                alt_deductions[code].append(ct)
                alt_base[code].append(ct)
        rate = m.tax.vat_rate
        vat = indicator("VAT", "增值稅", f"({revenue} - {feed}) / (1 + {rate}) * {rate}")
        components.append(Component("增值稅", vat, "indicator", -1, "tax"))
        deductions.append(vat)
        base.append(vat)
        surcharge = indicator("SURCHARGE", "城建及教育附加", f"({' + '.join(base)}) * {m.tax.surcharge_rate}")
        components.append(Component("城建及教育附加", surcharge, "indicator", -1, "tax"))
        deductions.append(surcharge)
        for code, name, alt_feed, _ in alt_feeds:
            alt_vat = indicator(f"VAT_{code}", f"增值稅（{name}）", f"({revenue} - {alt_feed}) / (1 + {rate}) * {rate}")
            alt_base[code].append(alt_vat)
            alt_deductions[code] += [alt_vat, indicator(
                f"SURCHARGE_{code}", f"城建及教育附加（{name}）",
                f"({' + '.join(alt_base[code])}) * {m.tax.surcharge_rate}")]

    for c in m.costs:
        key = param(f"{prefix}_C_{c.code}", c.name_zh, m.unit, c.value, c.description)
        components.append(Component(c.name_zh, key, "parameter", -1, "cost"))
        deductions.append(key)
        for code in alt_deductions:
            alt_deductions[code].append(key)

    if deductions:
        gross = indicator("GROSS", "產品收入 − 原料成本", f"{revenue} - {feed}", hidden=False)
        components.insert(2, Component("產品收入 − 原料成本", gross, "indicator", +1, "subtotal"))
    margin = indicator("MARGIN", "毛利", " - ".join([revenue, feed, *deductions]), hidden=False)
    components.append(Component("毛利", margin, "indicator", +1, "total"))
    variants = tuple(Variant(code, name, indicator(
        f"MARGIN_{code}", f"毛利（{name}）", " - ".join([revenue, alt_feed, *alt_deductions[code]]), hidden=False),
        alt_feed, note) for code, name, alt_feed, note in alt_feeds)
    margin_lagged = next((v.margin for v in variants if v.code == "LAGGED"), None)

    # 單品裂差：一噸產品的價格 − 它的消費稅 − 一噸原料的成本（都是模型的含稅口徑，沒有再扣增值稅和加工費）
    cracks: list[Crack] = []
    listed = [line for line in products if line.code in m.cracks]

    def crack(code: str, name: str, formula_for: Callable[[str, str], str]) -> Crack:
        """formula_for(原料總成本指標, 口徑代碼；當天口徑是空字串) → 公式。當天口徑一條，另算的口徑各一條。"""
        stem = f"CRK_{code}" if code else "CRK"
        # 另算口徑的裂差只在模型頁的裂差表裡看（hidden）：不進指標列表，出報告、總覽時也不用逐條算摘要
        return Crack(code or "ALL", name, indicator(stem, name, formula_for(feed, ""), hidden=False),
                     {alt: indicator(f"{stem}_{alt}", f"{name}（{label}）", formula_for(alt_feed, alt))
                      for alt, label, alt_feed, _ in alt_feeds})

    singles = []
    for line in listed:
        net = f"({line.price_formula})" + (f" - {line.consumption_tax}" if line.consumption_tax else "")

        def single(cost: str, _alt: str, net: str = net) -> str:
            return f"{net} - {cost}"
        singles.append(crack(line.code, f"{line.name_zh}裂差", single))
    if len(listed) > 1:
        weights = " + ".join(line.weight_param for line in listed)

        def combined(_cost: str, alt: str) -> str:
            parts = [f"{line.weight_param} * {single.variants[alt] if alt else single.indicator}"
                     for line, single in zip(listed, singles, strict=True)]
            return f"({' + '.join(parts)}) / ({weights})"
        cracks.append(crack("", "成品油裂差", combined))
    cracks += singles

    return params, indicators, RefinerySpec(m, margin, margin_lagged, revenue, feed, tuple(products), tuple(feeds),
                                            tuple(components), variants, tuple(cracks))


class _Engine(Protocol):
    def value_at(self, name: str, on: date) -> float | None: ...
    def value_asof(self, name: str, on: date, tolerance: int) -> tuple[float | None, date | None]: ...
    def values(self, name: str) -> pd.Series: ...


def breakdown(engine: _Engine, spec: RefinerySpec, on: date) -> dict:
    """某一天的毛利拆解：逐項加減項，以及產品、原料明細（權重 × 價格 = 金額）。缺值的項目值為 None。

    顯示的是算毛利時實際用到的數：某個價格當天沒有報價時，毛利沿用它最近幾天（模型的 ffill_limit）的值，
    拆解也取那個值，並在那一行寫上是哪一天的（date）。只查當天的話，毛利有結果、明細卻是空的，各項也加不起來。"""
    tolerance = spec.definition.ffill_limit

    def used(ref: str, day: date) -> tuple[float | None, date | None]:
        return engine.value_asof(ref, day, tolerance)

    # 毛利那天沒有值（例如產品停報超過沿用上限）時用的是最近一個有毛利的日子：各項都按那一天取，
    # 否則原料是今天的、毛利是幾天前的，各項加不起來
    on = used(spec.margin, on)[1] or on

    def latest(name: str | None, day: date) -> float | None:
        """評估價（序列或指標）在 day 那天被用到的值：當天沒有就取沿用期限內最近的。"""
        if name is None:
            return None
        values = engine.values(name)
        ts = pd.Timestamp(day)
        part = values[(values.index <= ts) & (values.index >= ts - pd.Timedelta(days=tolerance))]
        return float(part.iloc[-1]) if len(part) else None

    def lines(items: tuple[Line, ...], total: str) -> list[dict]:
        base = used(total, on)[1] or on              # 合計那一項實際用的是哪一天的：明細按那一天再往下取
        out = []
        for line in items:
            weight = engine.value_at(line.weight_param, base)
            value, day = used(line.value_indicator, base)
            tax = engine.value_at(line.consumption_tax, base) if line.consumption_tax else None
            g = line.grade
            grade = None if g is None else {
                "mode_param": g.mode_param, "mode": engine.value_at(g.mode_param, base),
                "modes": [{"value": k, "label": MODES[k]} for k in g.modes],
                "diff_param": g.diff_param, "diff": engine.value_at(g.diff_param, base),
                "price_param": g.price_param, "manual_price": engine.value_at(g.price_param, base),
                "unit": g.unit, "assessed_price": latest(g.assessed_price, base),
                "assessed_diff": latest(g.assessed_diff, base)}
            # 按油種算的原料：價格是它自己的指標（配比是 0 時也要看得到這種油值多少）；配比是 0 時成本就是 0，
            # 和原料總成本裡的算法一樣（那裡是 gate：配比 0 不看價格）
            if g and weight == 0:
                value, day = 0.0, base
            price = used(line.price_formula, base)[0] if g else value / weight if value is not None and weight else None
            out.append({"code": line.code, "name_zh": line.name_zh, "weight_param": line.weight_param,
                        "weight": weight, "price_formula": line.price_formula, "value": value,
                        "price": price, "indicator": line.value_indicator, "consumption_tax": tax,
                        "date": day.isoformat() if day else None, "grade": grade})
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
            # 另算的口徑在同一天的毛利和原料總成本（試算時和當天口徑一起比）
            "variants": [{"code": v.code, "name_zh": v.name_zh, "margin": used(v.margin, on)[0],
                          "feed": used(v.feed, on)[0]} for v in spec.variants],
            "components": [{"label": c.label, "ref": c.ref, "ref_kind": c.ref_kind, "sign": c.sign,
                            "category": c.category, "value": used(c.ref, on)[0]} for c in spec.components],
            "products": products, "feeds": feeds}


def crack_table(engine: _Engine, spec: RefinerySpec, days: int = 7) -> list[dict]:
    """單品裂差表：每個口徑一組，每行是最新值、days 天前（當天沒有就取之前最近的）的值、漲跌值和漲跌幅。"""
    def row(name: str, code: str) -> dict:
        values = engine.values(code)
        today = getattr(engine, "_today", None)
        if today is not None:                                  # 和摘要一樣只看到今天為止
            values = values[values.index <= pd.Timestamp(today())]
        out: dict = {"name_zh": name, "indicator": code, "date": None, "value": None, "prev_date": None,
                     "prev": None, "change": None, "pct": None}
        if values.empty:
            return out
        out["date"], out["value"] = values.index[-1].date().isoformat(), float(values.iloc[-1])
        earlier = values[values.index <= values.index[-1] - pd.Timedelta(days=days)]
        if len(earlier):
            prev = float(earlier.iloc[-1])
            out.update(prev_date=earlier.index[-1].date().isoformat(), prev=prev, change=out["value"] - prev,
                       pct=(out["value"] - prev) / abs(prev) * 100 if prev else None)
        return out

    bases = [("SPOT", "當天口徑")] + [(v.code, v.name_zh) for v in spec.variants]
    return [{"code": code, "name_zh": label,
             "rows": [row(c.name_zh, c.indicator if code == "SPOT" else c.variants[code]) for c in spec.cracks]}
            for code, label in bases] if spec.cracks else []


def check_feed_mix(spec: RefinerySpec, current: dict[str, float | None], changes: dict[str, float]) -> list[str]:
    """進料配比一次改一組（配比、口徑、貼水、價格）：改完之後的整組設定有沒有問題。回問題清單，空 = 可以保存。

    current：改之前各參數的值；changes：這次要改的。只查這個模型的進料參數。"""
    params = spec.feed_params
    problems = [f"{key} 不是這個模型的進料參數" for key in changes if key not in params]
    if problems:
        return problems
    after = {**current, **changes}
    total = 0.0
    for line in spec.feeds:
        share = after.get(line.weight_param) or 0.0
        if not 0 <= share <= 1:
            problems.append(f"{line.name_zh}：配比要在 0 和 1 之間")
        total += share
        g = line.grade
        if g is None:
            continue
        mode, price = after.get(g.mode_param), after.get(g.price_param)
        if mode is None or mode != int(mode) or int(mode) not in g.modes:
            problems.append(f"{line.name_zh}：口徑只能選 " + "、".join(f"{k}（{MODES[k]}）" for k in g.modes))
        if price is not None and price <= 0:
            problems.append(f"{line.name_zh}：手填的到岸價要大於 0")
        if share > 0 and mode == 2 and price is None:
            problems.append(f"{line.name_zh}：口徑選了手填價格，要先填到岸價")
    if abs(total - 1) > 1e-6:
        problems.append(f"各原料的配比加起來是 {total * 100:.1f}%，要正好是 100%")
    return problems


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
