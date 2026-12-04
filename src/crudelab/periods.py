"""期間型數據的日期約定。

月度、季度、年度的值代表整個期間，一律記在**期間的第一天**：
    2026 年 9 月 → 2026-09-01        2026 年三季度 → 2026-07-01        2026 年 → 2026-01-01
周度數據記在數據源給的日期（EIA 周報是周五）。
這個約定讓不同來源的同期數據能直接對齊。Excel 導入和各 connector 都用這裡的函數解析期間。
"""
from __future__ import annotations

import re
from datetime import date

_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
_YEAR_MONTH = re.compile(r"^(\d{4})\s*[-/年]\s*(\d{1,2})\s*月?$")            # 2026-09  2026/9  2026年9月
# Sep-26  Sep 2026  September 2026。只認真的月份名：「Octane 92」「Mars 20」「Maya 22」是表頭，不是日期
_MON_YEAR = re.compile(r"^(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
                       r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?[-\s']?(\d{4}|\d{2})$", re.I)
_YEAR_Q = re.compile(r"^(\d{4})\s*-?\s*Q([1-4])$", re.I)                       # 2026Q3  2026-Q3
_ISO_WEEK = re.compile(r"^(\d{4})-?W(\d{1,2})$", re.I)                         # 2026-W48（ISO 周，Kpler 的周度數據）
_Q_YEAR = re.compile(r"^([1-4])Q\s*'?(\d{4}|\d{2})$|^Q([1-4])\s*'?(\d{4}|\d{2})$", re.I)   # 3Q26  Q3 2026


def is_quarter(text: str) -> bool:
    """「2026Q3」「3Q26」「Q3 2026」這類季度寫法。"""
    text = text.strip()
    return bool(_YEAR_Q.match(text) or _Q_YEAR.match(text))


def _year(text: str) -> int:
    value = int(text)
    if value >= 100:
        return value
    return value + (1900 if value >= 70 else 2000)       # 兩位數年份：98 是 1998，不是 2098（和 strptime 的 %y 一致）


def parse_period(text: str) -> date | None:
    """把「2026-09」「Sep-26」「2026Q3」「3Q26」「2026-W48」這類期間寫法轉成期間第一天。認不出回 None。"""
    text = text.strip()
    if m := _ISO_WEEK.match(text):                     # ISO 周 → 那一周的周一（期間第一天）
        try:
            year = int(m.group(1))
            return date.fromisocalendar(year, int(m.group(2)), 1) if 1980 <= year <= 2100 else None
        except ValueError:
            return None
    if m := _YEAR_MONTH.match(text):
        year, month = int(m.group(1)), int(m.group(2))
    elif m := _MON_YEAR.match(text):
        year, month = _year(m.group(2)), _MONTHS[m.group(1).lower()[:3]]
    elif m := _YEAR_Q.match(text):
        year, month = int(m.group(1)), 3 * int(m.group(2)) - 2
    elif m := _Q_YEAR.match(text):
        quarter, yy = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        year, month = _year(yy), 3 * int(quarter) - 2
    else:
        return None
    return date(year, month, 1) if 1 <= month <= 12 and 1980 <= year <= 2100 else None
