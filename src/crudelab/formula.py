"""公式語言：解析、取名字、量綱推導、求值。純函數，不碰數據庫。

語法是 Python 表達式的一個很小的子集：
    數字、名字、+ - * / **、括號，以及 FUNCTIONS 裡的函數。
名字可以是 序列代碼 / 參數 key / 指標代碼。用語法樹白名單解析，不會執行任意代碼。
"""
from __future__ import annotations

import ast
from collections.abc import Callable
from functools import lru_cache

import numpy as np
import pandas as pd

from . import analytics, units
from .units import DIMENSIONLESS, Dim

# 函數表：新增函數時在這裡加一行；會改變單位的（目前只有 per_day）在 infer_unit 裡寫明。
FUNCTIONS: dict[str, Callable] = {
    "lag": lambda x, n: x.shift(int(n)),             # 滯後 n 期
    "ma": lambda x, n: x.rolling(int(n)).mean(),     # n 期均值
    "diff": lambda x, n=1: x.diff(int(n)),           # n 期變化
    "abs": lambda x: abs(x),
    "yoy": lambda x: x - analytics.year_ago(x),      # 同比變化：減去一年前同期的值
    "seasonal_avg": lambda x, n: analytics.seasonal_stats(x, int(n))["avg"],   # 前 n 年同期均值（n 年不齊則無值）
    "mtd": lambda x: _month_to_date_mean(x),         # 當月 1 日到當天的平均（月底那天 = 整月均價）
    # month_avg(x)：自然月均值，記在當月 1 日（和月度序列同一個記法），用來把日度的數和月度的數放在一起比。
    # 最後一個有數的月份可能還沒過完，不出結果。先單獨算成一個指標，再和月度序列組合（混頻率的公式不能用按期函數）
    "month_avg": lambda x: _month_average(x),
    # week_avg_fri_thu(x)：上周五到本周四的均值，記在本周日：和隆眾周度數據同一個統計周期、同一個記法
    # （隆眾周四發佈，庫裡記在周日）。最後一周要等周四有了數才出，免得拿半周的均值去比整周的數
    "week_avg_fri_thu": lambda x: _week_average_fri_thu(x),
    "per_day": lambda x: x / x.index.days_in_month,  # 月度總量 ÷ 當月天數 = 日均（萬噸/月 → 萬噸/日）；單位多一個 /d
    # gate(x, 開關)：開關不是 0 的日子取 x，開關是 0 的日子記 0（那天 x 沒有數也記 0）。
    # 用在「退出之後不再計入合計」：直接乘開關的話，退出之後這一項一旦沒有數，0 × 空值還是空值，整個合計都沒了
    "gate": lambda x, flag: _gate(x, flag),
    # hold_year_end(x)：12 月 20 日起到年底，沿用 12 月 20 日之前最後一個值。用在「按年換的數」上：
    # 近月合約在 12 月下旬就換成 1 月的合約，從它算出來的基準費率會提前幾天跳到明年的，而現貨到 12 月 31 日還按今年的
    "hold_year_end": lambda x: _hold_year_end(x),
    # before_start(x, v)：x 第一次有值之前的日子取 v（x 從來沒有值就全取 v），之後照原樣（中間缺數還是缺數）。
    # v 可以是常數，也可以是同單位的另一條序列。用在「數據商晚幾年才開始報的價格」上：
    # 例如山東渣油 2022-04 才有報價，之前用瀝青價頂替，煉廠模型的歷史不用跟着縮短
    "before_start": lambda x, v: _before_start(x, v),
    # pick(k, a, b, …)：每天按 k 的值（1、2、3…，一般是一個參數）取第 k 個。k 不在範圍裡的日子沒有結果。
    # 用在「同一個數有幾種算法，由人選用哪一種」：例如原料成本按手填貼水、手填價格還是數據商的評估價。
    # 沒被選中的那幾個沒有數也不要緊（寫在 gate 裡面時，連它們一條數據都沒有也照算）
    "pick": lambda k, *options: _pick(k, *options),
    # curve_at(n, M1, M2, …)：期貨曲線上「第 n 個合約」的價格；n 可以帶小數，在相鄰兩個合約之間按比例取
    # （2.5 = M2 和 M3 各一半）。n 一般是一個參數。超出給定的合約範圍沒有結果。
    # 用在「貨要過一段時間才到，應該和到貨時的那個合約比」：例如 Tupi 到中國比 ESPO 晚兩三個月
    "curve_at": lambda n, *months: _curve_at(n, *months),
}
# 第一個參數必須是序列（要用到日期）
SERIES_ONLY = {"per_day", "gate", "hold_year_end", "month_avg", "before_start", "week_avg_fri_thu"}
# 會用到別的日期的值（更早的；month_avg 還用到當月之後幾天的）
WINDOW_FUNCTIONS = {"lag", "ma", "diff", "yoy", "seasonal_avg", "mtd", "hold_year_end", "month_avg",
                    "week_avg_fri_thu"}
# 每個函數的參數個數（最少, 最多），以及哪些位置必須是正整數常數（期數、年數）
ARITY = {"lag": (2, 2), "ma": (2, 2), "diff": (1, 2), "abs": (1, 1), "yoy": (1, 1), "seasonal_avg": (2, 2),
         "mtd": (1, 1), "per_day": (1, 1), "gate": (2, 2), "hold_year_end": (1, 1), "month_avg": (1, 1),
         "before_start": (2, 2), "week_avg_fri_thu": (1, 1), "pick": (3, 9), "curve_at": (3, 13)}
# 結果的單位取第二個參數的（第一個參數是序號，必須無量綱；後面幾個單位要相同）
SELECTORS = {"pick", "curve_at"}
COUNT_ARGS = {"lag": {1}, "ma": {1}, "diff": {1}, "seasonal_avg": {1}}
_BINOPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
           ast.Div: lambda a, b: a / b, ast.Pow: lambda a, b: a ** b}


class FormulaError(ValueError):
    pass


def _gate(x: pd.Series, flag) -> pd.Series:
    if isinstance(flag, pd.Series):
        flag = flag.reindex(x.index)
        return x.where(flag != 0, 0.0).where(flag.notna())      # 開關本身沒有值的日子：沒有結果
    return x if flag != 0 else pd.Series(0.0, index=x.index)


def _index_of(*values) -> pd.DatetimeIndex | None:
    return next((v.index for v in values if isinstance(v, pd.Series)), None)


def _pick(k, *options):
    index = _index_of(k, *options)
    if index is None:                                   # 全是常數
        chosen = int(round(k))
        return float(options[chosen - 1]) if 1 <= chosen <= len(options) else float("nan")
    which = (k.reindex(index) if isinstance(k, pd.Series) else pd.Series(float(k), index=index)).round()
    out = pd.Series(np.nan, index=index, dtype=float)
    for i, option in enumerate(options, start=1):
        values = option.reindex(index) if isinstance(option, pd.Series) else pd.Series(float(option), index=index)
        out = out.where(which != i, values)
    return out


def _curve_at(n, *months):
    index = _index_of(n, *months)
    if index is None:
        raise FormulaError("curve_at() 的合約要是序列")
    position = (n.reindex(index).to_numpy(dtype=float) if isinstance(n, pd.Series)
                else np.full(len(index), float(n)))
    table = np.column_stack([m.reindex(index).to_numpy(dtype=float) if isinstance(m, pd.Series)
                             else np.full(len(index), float(m)) for m in months])
    valid = np.isfinite(position) & (position >= 1) & (position <= len(months))
    low = np.clip(np.floor(np.where(valid, position, 1)), 1, len(months)).astype(int)
    share = np.where(valid, position, 1) - low            # 往下一個合約靠多少
    rows = np.arange(len(index))
    near = table[rows, low - 1]
    far = table[rows, np.minimum(low, len(months) - 1)]
    # 正好落在一個合約上時只看那個合約：下一個合約沒有數也不影響
    out = np.where(share > 1e-9, near * (1 - share) + far * share, near)
    return pd.Series(np.where(valid, out, np.nan), index=index)


def _before_start(x: pd.Series, v) -> pd.Series:
    first = x.first_valid_index()
    if first is None:
        return pd.Series(v, index=x.index, dtype=float)
    return x.where(x.index >= first, v)


YEAR_END_FROM_DAY = 20          # 12 月的這一天起算「年底」：近月合約最早在聖誕節前換成 1 月的


def _hold_year_end(x: pd.Series) -> pd.Series:
    x = x.dropna()
    late = (x.index.month == 12) & (x.index.day >= YEAR_END_FROM_DAY)
    held = x.where(~late).groupby(x.index.year).ffill()       # 只在同一年裡沿用；那一年 12 月 20 日前沒有值就保持原值
    return held.where(held.notna(), x)


def _month_to_date_mean(x: pd.Series) -> pd.Series:
    """每天的值 = 同一個自然月裡、到這一天為止所有有值日子的平均。只用當天及以前的數據。"""
    x = x.dropna()
    if x.empty:
        return x
    months = x.index.to_period("M")
    return x.groupby(months).cumsum() / x.groupby(months).cumcount().add(1)


def _month_average(x: pd.Series) -> pd.Series:
    """每個自然月裡有值日子的平均，記在當月 1 日。最後一個有數的月份不出結果：它可能還沒過完，
    半個月的均值和整月的數放在一起比會誤導（那個月真的過完了，也要等下個月有了數才出）。"""
    x = x.dropna()
    if x.empty:
        return x
    monthly = x.groupby(x.index.to_period("M")).mean().iloc[:-1]
    return pd.Series(monthly.to_numpy(dtype=float), index=monthly.index.to_timestamp(), name=x.name)


def _week_average_fri_thu(x: pd.Series) -> pd.Series:
    x = x.dropna()
    if x.empty:
        return x
    weekly = x.resample("W-THU").mean().dropna()           # 標籤是每周的周四
    weekly = weekly[weekly.index <= x.index[-1]]            # 最後一周還沒到周四：不出
    return pd.Series(weekly.to_numpy(dtype=float), index=weekly.index + pd.Timedelta(days=3), name=x.name)


def _func(node: ast.Call) -> str:
    """函數名（parse 已保證只能是 FUNCTIONS 裡的名字，不能是 a.b() 之類）。"""
    assert isinstance(node.func, ast.Name)
    return node.func.id


def _number(node: ast.Constant) -> float:
    """常數的值（parse 已保證只能是整數或小數，不能是字串、布爾值）。"""
    assert isinstance(node.value, (int, float))
    return float(node.value)


@lru_cache(maxsize=4096)
def parse(formula: str) -> ast.Expression:
    """解析並檢查公式。結果會被記住：同一條公式在一次頁面請求裡要用上百次（依賴分析、量綱、計算），
    原來每次都重新解析。返回的語法樹是共用的，調用方只能讀、不能改。"""
    try:
        tree = ast.parse(str(formula), mode="eval")
    except SyntaxError as exc:
        raise FormulaError(f"公式語法錯誤：{formula}") from exc
    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.Name, ast.Load, ast.BinOp, ast.UnaryOp)):
            ok = True
        elif isinstance(node, (ast.operator, ast.unaryop)):
            ok = isinstance(node, (*_BINOPS, ast.USub, ast.UAdd))
        elif isinstance(node, ast.Constant):
            ok = isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
        elif isinstance(node, ast.Call):
            ok = isinstance(node.func, ast.Name) and node.func.id in FUNCTIONS and not node.keywords
            if ok:
                _check_call(node, formula)
        else:
            ok = False
        if not ok:
            raise FormulaError(f"公式裡有不允許的寫法：{formula}")
    return tree


def _check_call(node: ast.Call, formula: str) -> None:
    name = _func(node)
    low, high = ARITY[name]
    if not low <= len(node.args) <= high:
        expected = str(low) if low == high else f"{low} 到 {high}"
        raise FormulaError(f"{name}() 要 {expected} 個參數，寫了 {len(node.args)} 個：{formula}")
    for i in COUNT_ARGS.get(name, ()):
        if i < len(node.args):
            arg = node.args[i]
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, int) and not isinstance(arg.value, bool)
                    and arg.value >= 1):
                raise FormulaError(f"{name}() 的第 {i + 1} 個參數必須是正整數（期數或年數）：{formula}")


def names(formula: str) -> list[str]:
    """公式引用的名字：去重、按出現順序、不含函數名。"""
    return list(_names(formula))


@lru_cache(maxsize=4096)
def _names(formula: str) -> tuple[str, ...]:
    tree = parse(formula)
    function_nodes = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    found = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and id(n) not in function_nodes]
    found.sort(key=lambda n: (n.lineno, n.col_offset))
    return tuple(dict.fromkeys(n.id for n in found))


def names_inside(formula: str, func: str, first: int = 0, last: int | None = 1) -> list[str]:
    return list(_names_inside(formula, func, first, last))


@lru_cache(maxsize=16384)
def _names_inside(formula: str, func: str, first: int, last: int | None) -> tuple[str, ...]:
    """公式裡寫在 func(...) 某幾個參數裡面的名字。預設只看第一個參數（例如 per_day(A - B) → [A, B]）；
    first / last 是參數位置的範圍（pick 的可選項是第二個起：first=1, last=None）。"""
    out: list[str] = []
    tree = parse(formula)
    function_nodes = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}     # 函數名不是引用的名字
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _func(node) == func:
            for arg in node.args[first:last]:
                out += [n.id for n in ast.walk(arg) if isinstance(n, ast.Name) and id(n) not in function_nodes]
    return tuple(dict.fromkeys(out))


@lru_cache(maxsize=16384)
def names_only_inside(formula: str, func: str) -> frozenset[str]:
    """只寫在 func(...) 第一個參數裡、公式別處沒有用到的名字（例如 month_avg(A) * P → {A}；month_avg(A) - A → 空）。"""
    tree = parse(formula)
    function_nodes = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}     # 函數名不是引用的名字
    within: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _func(node) == func and node.args:
            within |= {id(n) for n in ast.walk(node.args[0]) if isinstance(n, ast.Name)}
    found = [(n.id, id(n) in within) for n in ast.walk(tree) if isinstance(n, ast.Name) and id(n) not in function_nodes]
    return frozenset(n for n, inside in found if inside) - frozenset(n for n, inside in found if not inside)


def inactive_names(formula: str, value_of: Callable[[str], float | None], funcs: tuple[str, ...] = ("gate", "pick"),
                   ) -> set[str]:
    """公式裡「這一次用不到」的名字：gate(x, 開關) 的開關是 0 時 x 裡面的名字；pick(k, a, b, …) 裡沒被選中的那幾個
    裡面的名字。value_of 給出開關 / 序號的值（只認直接寫名字的，拿不到值就當作都用得到）。
    同一個名字在別處也用到的不算。追溯和「缺什麼數據」用它，免得列出一堆其實沒用到的輸入。"""
    tree = parse(formula)
    active: set[str] = set()
    every: set[str] = set()

    def visit(node: ast.AST, on: bool) -> None:
        if isinstance(node, ast.Name):
            every.add(node.id)
            if on:
                active.add(node.id)
            return
        if isinstance(node, ast.Call) and _func(node) in funcs:
            head = node.args[1] if _func(node) == "gate" else node.args[0]
            value = value_of(head.id) if isinstance(head, ast.Name) else None
            visit(head, on)
            if _func(node) == "gate":
                visit(node.args[0], on and value != 0)
            else:
                for i, option in enumerate(node.args[1:], start=1):
                    visit(option, on and (value is None or round(value) == i))
            return
        for child in ast.iter_child_nodes(node):
            if not (isinstance(node, ast.Call) and child is node.func):
                visit(child, on)

    visit(tree.body, True)
    return every - active


@lru_cache(maxsize=16384)
def calls(formula: str, func: str) -> bool:
    """公式裡有沒有用到 func。結果記住：算一次報告要問上萬次（頻率推導、缺輸入判斷），每次都走一遍語法樹很慢。"""
    return any(isinstance(n, ast.Call) and _func(n) == func for n in ast.walk(parse(formula)))


def calls_anywhere(cfg, code: str, func: str, _seen: set[str] | None = None) -> bool:
    """指標 code 或它引用的任何一層指標的公式裡有沒有用到 func。"""
    seen = _seen if _seen is not None else set()
    if code in seen or code not in cfg.indicators:
        return False
    seen.add(code)
    formula = cfg.indicators[code].formula
    return calls(formula, func) or any(calls_anywhere(cfg, name, func, seen) for name in names(formula))


def uses_window(formula: str) -> bool:
    return any(isinstance(n, ast.Call) and _func(n) in WINDOW_FUNCTIONS for n in ast.walk(parse(formula)))


def infer_unit(formula: str, unit_of: Callable[[str], Dim]) -> Dim:
    """推導公式結果的量綱。加減兩邊量綱必須相同；乘除則量綱相乘除。"""

    def visit(node: ast.AST) -> Dim:
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Constant):
            return DIMENSIONLESS
        if isinstance(node, ast.Name):
            return unit_of(node.id)
        if isinstance(node, ast.UnaryOp):
            return visit(node.operand)
        if isinstance(node, ast.Call) and _func(node) in SELECTORS:
            if visit(node.args[0]) != DIMENSIONLESS:
                raise FormulaError(f"{_func(node)}() 的第一個參數是序號，不能帶單位（{ast.unparse(node)}）")
            found = [visit(arg) for arg in node.args[1:]]
            if any(unit != found[0] for unit in found):
                raise FormulaError(f"{_func(node)}() 裡幾個可選的數單位不同（{ast.unparse(node)}）")
            return found[0]
        if isinstance(node, ast.Call):
            inner = visit(node.args[0])
            if _func(node) == "before_start" and not isinstance(node.args[1], ast.Constant):
                other = visit(node.args[1])
                if other != inner:
                    raise FormulaError(f"before_start 的兩個參數單位不同：{units.format_dim(inner)} 與 "
                                       f"{units.format_dim(other)}（{ast.unparse(node)}）")
            return units.divide(inner, (("d", 1),)) if _func(node) == "per_day" else inner   # 其餘函數不改變單位
        assert isinstance(node, ast.BinOp)
        left = visit(node.left)
        if isinstance(node.op, ast.Pow):
            exponent = node.right
            if isinstance(exponent, ast.UnaryOp) and isinstance(exponent.operand, ast.Constant):
                value = -_number(exponent.operand) if isinstance(exponent.op, ast.USub) else _number(exponent.operand)
            elif isinstance(exponent, ast.Constant):
                value = _number(exponent)
            else:
                raise FormulaError("** 的指數必須是整數常數")
            if value != int(value):
                raise FormulaError("** 的指數必須是整數常數")
            return units.power(left, int(value))
        right = visit(node.right)
        if isinstance(node.op, (ast.Add, ast.Sub)):
            if left != right:
                raise FormulaError(f"相加減的兩邊單位不同：{units.format_dim(left)} 與 {units.format_dim(right)}"
                                   f"（{ast.unparse(node)}）")
            return left
        return units.multiply(left, right) if isinstance(node.op, ast.Mult) else units.divide(left, right)

    return visit(parse(formula))


def evaluate(formula: str, env: dict):
    """env：名字 → pandas Series（已對齊到同一個日期索引）或 float。"""

    def visit(node: ast.AST):
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Constant):
            return _number(node)
        if isinstance(node, ast.Name):
            return env[node.id]
        if isinstance(node, ast.UnaryOp):
            value = visit(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp):
            return _BINOPS[type(node.op)](visit(node.left), visit(node.right))
        assert isinstance(node, ast.Call)
        args = [visit(a) for a in node.args]
        name = _func(node)
        if name in WINDOW_FUNCTIONS | SERIES_ONLY and not isinstance(args[0], pd.Series):
            raise FormulaError(f"{name}() 的第一個參數必須是序列或指標")
        return FUNCTIONS[name](*args)

    return visit(parse(formula))
