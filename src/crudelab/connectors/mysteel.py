"""鋼聯數據（Mysteel，隆眾資訊是它旗下的）終端導出的 Excel。

導出的表不用專門解析：第 1 行是「钢联数据」，第 2 行是「指标名称」加各指標的全名，之後每行一個日期，
通用的表格識別（connectors/excel.py）直接讀得了，指標全名寫進序列的別名就能認出來。
這裡只負責認出「這是鋼聯導出的文件」：導入時據此核對數據源，收件夾據此自動記到鋼聯名下。
"""
from __future__ import annotations

import zipfile
from pathlib import Path

SOURCE = "mysteel_xls"
MARK = "钢联数据"          # 導出文件第一張表左上角的字樣


def is_export(path: Path) -> bool:
    """是不是鋼聯數據終端導出的表（看第一張表的左上角）。打不開、不是 Excel 的都算不是。"""
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        return False
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except (zipfile.BadZipFile, InvalidFileException, KeyError, OSError):
        return False
    try:
        if not wb.worksheets:
            return False
        first = next(wb.worksheets[0].iter_rows(min_row=1, max_row=1, max_col=1, values_only=True), (None,))
        return str(first[0] or "").strip() == MARK
    finally:
        wb.close()
