"""現在是什麼時候。平時就是系統時鐘；只有按台賬重做導入（ledger.replay）時固定在當時入庫的那一刻。

為什麼要固定：導入的結果和「什麼時候導的」有關——數據點的入庫時間、撤銷記錄裡的寫入時刻、按期保存的序列
沒給報告期時記成哪一天、Kpler 的表哪些期算「還沒結束」。數據庫恢復之後重做，要的是和當時一樣的結果，
不是「今天才導入」的結果。

用法只有一處：ledger.replay 用 at() 把時間固定住；models.utcnow 和幾處取「今天」的地方先問這裡。
平時 fixed()、fixed_day() 都回 None，各處照舊讀系統時鐘。
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime

_FIXED: ContextVar[datetime | None] = ContextVar("crudelab_clock", default=None)


def fixed() -> datetime | None:
    """重做導入時固定的那一刻（UTC，不帶時區）；平時是 None。"""
    return _FIXED.get()


def fixed_day() -> date | None:
    """那一刻在這台機器上是哪一天（和 date.today() 同一個口徑：本機日期）；平時是 None。"""
    moment = _FIXED.get()
    return None if moment is None else moment.replace(tzinfo=UTC).astimezone().date()


@contextmanager
def at(moment: datetime) -> Iterator[None]:
    """在這一段裡，時間固定在 moment（UTC，不帶時區）。"""
    token = _FIXED.set(moment)
    try:
        yield
    finally:
        _FIXED.reset(token)
