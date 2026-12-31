"""鋼聯數據（Mysteel，隆眾資訊是它旗下的）終端導出的 Excel。

導出的表長這樣：第 1 行是「钢联数据」，接着一行「指标名称」加各指標的全名（幾個指標並排），
導出時勾了選項的話再跟幾行說明（单位、频率、指标ID、来源、更新时间……），之後每行一個日期。
這裡做三件事：
  is_export  認出「這是鋼聯導出的文件」：導入時據此核對數據源，收件夾據此自動記到鋼聯名下
  adapt      去掉說明行，只留指標名稱那一行當表頭：不管導出時勾了哪些選項，表頭都只是指標全名，
             序列的別名寫全名就能認出來（否則通用的表格識別會把幾行說明拼進表頭，認不出來）
  metadata   把說明行讀出來（每個指標的單位、頻率、指標 ID），導入時拿單位和頻率跟平台裡的序列核對
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

SOURCE = "mysteel_xls"
MARK = "钢联数据"          # 導出文件第一張表左上角的字樣
NAME_ROW = "指标名称"
HEAD_ROWS = 12             # 指標名稱和說明行都在最前面這幾行裡
# 說明行的行首 → 含義。沒列在這裡的說明行照樣去掉，只是不拿來核對
META = {"单位": "unit", "频率": "frequency", "频度": "frequency", "指标ID": "id", "指标编码": "id",
        "来源": "source", "数据来源": "source",
        "更新时间": "updated", "最新日期": "updated", "描述": "description", "指标描述": "description"}
# 終端裡的單位寫法 → 平台的單位代碼（config/master/units.yaml）。沒列的單位不核對，預覽裡會說明
UNITS = {"美元/桶": "USD/bbl", "元/吨": "CNY/t", "美元/吨": "USD/t", "元/桶": "CNY/bbl", "%": "pct", "千桶/日": "kb/d",
         "千桶": "kb", "百万桶": "mb", "百万桶/日": "mb/d", "百分比": "pct", "万吨": "wt", "吨": "t", "千克": "kg",
         "桶": "bbl", "座": "rig"}
FREQUENCIES = {"日": "daily", "日度": "daily", "周": "weekly", "周度": "weekly", "月": "monthly", "月度": "monthly",
               "季": "quarterly", "季度": "quarterly"}


def _text(cell) -> str:
    from ..zh import to_simplified
    return to_simplified(str(cell if cell is not None else "")).strip()


def _is_day(cell) -> bool:
    if isinstance(cell, (datetime, date)):
        return True
    from .excel import parse_date  # 文字日期（含 2026-09、2026年9月、2026Q3）和一般表格同一套認法
    return parse_date(cell) is not None


def _layout(grid: list[list]) -> tuple[int, int] | None:
    """鋼聯導出的表裡（指標名稱那一行的行號, 第一行數據的行號）；不是鋼聯的表回傳 None。"""
    if not grid or not grid[0] or _text(grid[0][0]) != MARK:
        return None
    head = next((i for i, row in enumerate(grid[:HEAD_ROWS]) if row and _text(row[0]) == NAME_ROW), None)
    if head is None:
        return None
    first = next((i for i in range(head + 1, len(grid)) if grid[i] and _is_day(grid[i][0])), len(grid))
    return head, first


def adapt(grids: dict[str, list[list]]) -> None:
    """把鋼聯導出的表改成一般的寬表（就地改 grids）：表頭只留指標名稱那一行，說明行去掉。別的表不動。"""
    for title, grid in grids.items():
        where = _layout(grid)
        if where is not None:
            grids[title] = [grid[where[0]], *grid[where[1]:]]


def _first_rows(path: Path) -> list[list]:
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        return []
    from openpyxl import load_workbook

    from .excel import BROKEN_CONTENT, BROKEN_FILE
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except BROKEN_FILE:
        return []
    try:
        if not wb.worksheets:
            return []
        return [list(row) for row in wb.worksheets[0].iter_rows(min_row=1, max_row=HEAD_ROWS + 1, values_only=True)]
    except BROKEN_CONTENT:            # 打得開、裡面的表是壞的：不是鋼聯的表，交給一般的導入流程去報錯
        return []
    finally:
        wb.close()


def is_export(path: Path) -> bool:
    """是不是鋼聯數據終端導出的表（看第一張表的左上角）。打不開、不是 Excel 的都算不是。"""
    rows = _first_rows(path)
    return bool(rows and rows[0] and _text(rows[0][0]) == MARK)


def metadata(path: Path) -> dict[str, dict[str, str]]:
    """{指標全名: {unit, frequency, id, …}}：導出時勾了哪些說明行就有哪些，沒勾的就沒有。"""
    rows = _first_rows(path)
    where = _layout(rows)
    if where is None:
        return {}
    head, first = where
    out: dict[str, dict[str, str]] = {}
    for col, name in enumerate(rows[head]):
        if col == 0 or name in (None, ""):
            continue
        info = {}
        for row in rows[head + 1:first]:
            key = META.get(_text(row[0])) if row else None
            if key and col < len(row) and row[col] not in (None, ""):
                info[key] = str(row[col]).strip()
        out[str(name).strip()] = info
    return out
