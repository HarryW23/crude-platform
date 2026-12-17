"""數字核對：大模型寫的文字裡，每一個數字都必須能在給它的事實裡找到。

這是「大模型不產生數字」這條規矩的執行手段。核對不過的解讀照樣保存，但會標記並列出對不上的數字，
由人決定用不用。
"""
from __future__ import annotations

import math
import re

# 數字前面不能緊貼英文字母、數字、底線或小數點（CRK_US_321、M1 這類代碼裡的數字不算）；緊貼中文字的要算：
# 中文行文不加空格（「漲至85.5美元」），用 \w 會把中文字也當成「字母」，整句的數字都漏掉。
# 逗號只當千分位（後面正好三位數字）：「81,66和1.5」是三個數，「430,000」是一個數。
# 千分位後面不能再跟數字（「81,1000」是 81 和 1000，不是 81,100）；「.85」「1.5e6」這兩種寫法也要認，否則繞過核對。
_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])[-−+]?(?:\d+(?:,\d{3}(?!\d))*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?")
_ALWAYS_ALLOWED = {float(n) for n in range(0, 13)} | {100.0}     # 序數、月份、「三大機構」「100%」這類


def _values(text: str) -> set[float]:
    out = set()
    for token in _NUMBER.findall(text):
        try:
            value = abs(float(token.replace(",", "").replace("−", "-")))
        except ValueError:
            continue
        if math.isfinite(value):             # 1e309 這種寫法會變成無窮大：不是能核對的數，也不能拿去取整
            out.add(value)
    return out


def _half_up(value: float, digits: int) -> float:
    """四捨五入（逢五進一）。先按 10 位小數取整，消掉 0.145 * 100 = 14.499999… 這類浮點誤差。"""
    scale = 10 ** digits
    if not math.isfinite(value * scale) or value >= 1e15:      # 大到乘不動、或者已經沒有小數位可言：原樣
        return value
    return float(int(round(value * scale, 8) + 0.5)) / scale


def unknown_numbers(text: str, reference: str) -> list[str]:
    """text 裡出現、但 reference 裡找不到的數字（按絕對值比較，容許四捨五入到更少的小數位）。"""
    allowed = _values(reference) | _ALWAYS_ALLOWED
    allowed |= {v * 100 for v in allowed if 0 < v < 1}          # 0.25 可以寫成 25%
    rounded = {round(v, d) for v in allowed for d in (0, 1, 2)}
    rounded |= {_half_up(v, d) for v in allowed for d in (0, 1, 2)}      # 人寫 14.5% 會進成 15%，round() 是 14
    unknown = []
    for token in _NUMBER.findall(text):
        try:
            value = abs(float(token.replace(",", "").replace("−", "-")))
        except ValueError:
            continue
        if (not math.isfinite(value) or (value not in allowed and value not in rounded)) and token not in unknown:
            unknown.append(token)
    return unknown
