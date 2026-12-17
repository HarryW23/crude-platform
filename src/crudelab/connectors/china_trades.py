"""赴華原油的逐筆船貨清單：一行是一筆分貨（哪條船、什麼油、多少桶、卸在哪、到了沒有），一份文件是某一刻的完整清單。

兩種來源都收，都按表頭認（connectors/trade_columns.py）：平台給的 China Trades 模板（後台導入頁下載），
和表頭叫法對得上的逐筆 Excel / CSV。不進序列，每份另存一份快照（cargo.py），在前台「赴華到港」頁的「逐筆船貨」看。

和到港表（connectors/kpler_arrivals.py）是兩回事：那個是 Kpler Flows 按日匯總的量，這個是一筆一筆的貨，兩邊的數不相加。
哪些文件根本不該拿來認（鋼聯、Kpler 的表、OPEC 模板、路透導出）由 imports.preview_file 先擋掉，這裡不管別的數據源。
"""
from __future__ import annotations

import io
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import ClassVar

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from . import trade_columns
from .kpler_arrivals import EXCEL_ERRORS, TRADES, ArrivalFileError

SHEET = "China Trades"        # 模板第一張表的名字
MAX_ROWS = 20000              # 一份清單最多這麼多行
TEXT_MAX = 128                # 每一格最多這麼多字（數據庫裡各列的長度）
MAX_BARRELS = 10_000_000      # 一筆分貨的桶數上限：超過多半是單位錯了
HEADERS = ("Snapshot UTC", "Cargo ID", "Vessel", "IMO", "Trade Status", "Volume (bbl)",
           "Grade", "Crude Quality", "Origin Country", "Destination Country", "Destination Port",
           "Destination Installation", "Date (destination)", "Refinery")
STATES = ("Delivered", "In Transit", "Loading", "Scheduled")
GUIDE = (
    "赴華原油船貨明細 • 每份文件為同一時刻的完整清單，請勿分批上傳或混入成品油。",
    "從逐筆來源複製值，不能從 Flows 合計表拼湊。首張表保持原名與表頭，空白列也保留。日期均用 UTC。",
    "Snapshot UTC：每行填同一個快照時間 YYYY-MM-DD HH:MM。新清單取代舊清單的展示，舊批次保留。",
    "Cargo ID：每筆分貨的穩定唯一識別碼，改港時沿用。一船分卸多港請分行、分配桶數，不能重複填整船量。",
    "過駁只記最終赴華的分貨。Vessel / IMO 至少一項；編號請貼文字，IMO 為七位數。",
    "Trade Status：Delivered、In Transit、Loading、Scheduled。Volume (bbl) 是該筆桶數，不是千桶或噸。",
    "Grade、Crude Quality、Origin Country 可留空。Destination Country 必填 China。港口、碼頭按來源填。",
    "Date (destination)：YYYY-MM-DD。Delivered 填來源的實際目的地日期，其餘填 ETA，未知 ETA 留空。",
    "Refinery 只填來源已確認的收貨煉廠，不能從港口推定。未確認留空。運抵不等於已入廠加工。",
)


def template() -> bytes:
    """China Trades 導入模板（Excel）：第一張表是表頭，第二張表是填寫說明。"""
    book = Workbook()
    sheet = book.active
    sheet.title = SHEET
    sheet.append(HEADERS)
    sheet.freeze_panes = "C2"
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="18565C")
        column = sheet.column_dimensions[cell.column_letter]
        column.width = max(21, len(cell.value) + 5)
        if cell.column_letter in ("B", "D"):
            column.number_format = "@"
    validation = DataValidation(type="list", formula1='"' + ",".join(STATES) + '"', showErrorMessage=True)
    sheet.add_data_validation(validation)
    validation.add(f"E2:E{MAX_ROWS + 1}")
    guide = book.create_sheet("填寫說明")
    guide.column_dimensions["A"].width = 136
    for line in GUIDE:
        guide.append([line])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@dataclass
class TradeFile:
    captured: datetime            # 快照時間（UTC，不帶時區）
    points: list[dict]            # 一筆分貨一個，鍵和 models.KplerCargo 的列同名
    platform_time: bool = False   # True：文件裡沒有快照時間，captured 是平台第一次收到這個文件的時間
    source: str = ""              # 怎麼認出來的（哪張表、表頭在第幾行、用的哪個編號、單位），預覽時給用戶看
    split: ClassVar[str] = TRADES            # 批次上的記號，和到港表的拆分方式放在同一個位置（arrivals.MARK）


def read(path: Path, received: datetime | None = None) -> TradeFile | None:
    """是赴華逐筆清單（Excel 或 CSV，按表頭認）就讀出來；不是回傳 None。看得出是、但對不準的拋 ArrivalFileError。
    received：文件裡沒有快照時間時當快照時間用（平台第一次收到這個文件的時間）；不給就用現在。"""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        rows = trade_columns.csv_rows(path)
        header = trade_columns.detect(rows)          # 只讀到表頭那一行，數據行留給 parse_rows 接着讀
        return parse_rows(rows, header, received, "CSV") if header else None
    if suffix not in (".xlsx", ".xlsm"):
        return None
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception:                 # 打不開的文件交給一般的導入流程去報錯
        return None
    try:
        if not wb.worksheets:
            return None
        candidates = []
        for tab in wb.worksheets:
            header = trade_columns.detect(tab.iter_rows(values_only=True, max_row=trade_columns.SEARCH_ROWS))
            if header:
                candidates.append((tab, header))
        if len(candidates) > 1:
            raise ArrivalFileError("文件裡不止一張表像船貨明細，分不清是不是同一批貨重複列了，沒有合併。"
                                   "只留一張再導入")
        if not candidates:
            if wb.worksheets[0].title == SHEET:
                raise ArrivalFileError("China Trades 表裡找不到認得的表頭（模板的表頭不要改）。這個文件沒有導入")
            return None
        tab, header = candidates[0]
        formulas = load_workbook(path, read_only=True, data_only=False)      # 同一張表再讀一遍，這次公式照公式
        try:
            originals = formulas[tab.title].iter_rows(min_row=header[0] + 1, values_only=True)
            values = tab.iter_rows(min_row=header[0] + 1, values_only=True)
            return parse_rows(trade_columns.checked_rows(originals, values, header), header, received, tab.title)
        finally:
            formulas.close()
    finally:
        wb.close()


def parse_rows(rows: Iterable[Sequence], header: trade_columns.Header, received: datetime | None,
               title: str) -> TradeFile:
    """表頭之後的數據行 → 一份清單。逐行檢查，有一行不對整份拒收（拋 ArrivalFileError，說明裡寫第幾行）：
    快照時間每行一樣且不在未來；貨號有、不重複；船名或七位 IMO 至少一個；目的國是 China；狀態是四種之一；
    已到港的要有不晚於快照日的日期；桶數是正數且不超過 MAX_BARRELS。title：哪張表，寫在說明裡。"""
    line_no, cols = header
    fallback = (received or datetime.now(UTC).replace(tzinfo=None)).isoformat()
    points: list[dict] = []
    seen: set[str] = set()
    captured = None
    for line, raw in enumerate(rows, line_no + 1):
        if not any(x is not None and str(x).strip() for x in raw):
            continue
        where = f"{title} 第 {line} 行："
        cells = trade_columns.project(raw, cols, HEADERS, fallback, where)
        if line - line_no > MAX_ROWS:
            raise ArrivalFileError(where + f"一份清單最多 {MAX_ROWS:,} 行，超了。看看是不是把幾份拼在一起了")
        if any(len(v) > TEXT_MAX or "\x00" in v or v.startswith("=") for v in cells):
            raise ArrivalFileError(where + f"每一格最多 {TEXT_MAX} 個字，也不能是公式。這個文件沒有導入")
        if broken := next((v for v in cells if v.upper() in EXCEL_ERRORS), None):
            raise ArrivalFileError(where + f"有一格是 Excel 的錯誤值（{broken}），不是數據。"
                                   "在原來的電腦上把公式貼上為數值再導入")
        stamp, key, vessel, imo, state, volume, grade, quality, origin, country, port, terminal, day, plant = (
            cells[:len(HEADERS)])
        try:
            at = datetime.fromisoformat(stamp)
            if at.tzinfo or len(stamp) < 16 or at > datetime.now(UTC).replace(tzinfo=None):
                raise ValueError
            arrival = datetime.fromisoformat(day) if day else None
            if arrival and arrival.tzinfo:
                raise ValueError
        except ValueError:
            raise ArrivalFileError(where + "日期認不出來，或者快照時間在未來。這個文件沒有導入") from None
        if captured is not None and captured != at:
            raise ArrivalFileError(where + "快照時間和前面的行不一樣。一份文件只能是同一刻的清單，不同快照分開導入")
        captured = at
        if not key or key.lower() == "unknown" or key in seen:
            raise ArrivalFileError(where + "貨號沒填或者和前面的行重複，分不清是不是同一筆貨算了兩次。這個文件沒有導入")
        seen.add(key)
        if (not vessel and not imo) or (imo and not (imo.isascii() and imo.isdigit() and len(imo) == 7)):
            raise ArrivalFileError(where + "船名和 IMO 至少要有一個，IMO 是七位數字。這個文件沒有導入")
        if country.lower() != "china" or state not in STATES:
            raise ArrivalFileError(where + "目的國不是 China，或者船貨狀態不是 " + "、".join(STATES)
                                   + " 之一。這個文件沒有導入")
        dest: date | None = arrival.date() if arrival else None
        if state == "Delivered" and (dest is None or dest > at.date()):
            raise ArrivalFileError(where + "已到港（Delivered）的要有目的地日期，而且不能晚於快照日。這個文件沒有導入")
        try:
            barrels = float(volume)
            if not math.isfinite(barrels) or not 0 < barrels <= MAX_BARRELS:
                raise ValueError
        except ValueError:
            raise ArrivalFileError(where + f"桶數要是正數，而且不超過 {MAX_BARRELS:,}。"
                                   "核對單位是不是桶（bbl）") from None
        points.append(dict(cargo_id=key, vessel=vessel, imo=imo, status=state, barrels=barrels,
                           grade=grade, quality=quality, origin=origin, port=port, terminal=terminal,
                           destination_date=dest, refinery=plant, source_row=line))
    if not captured:
        raise ArrivalFileError("船貨明細的表頭下面沒有明細。這個文件沒有導入")
    source = f"{title} 第 {line_no} 行表頭，" + ("Cargo ID" if "Cargo ID" in cols else "Trade ID")
    source += "，桶" if "Volume (bbl)" in cols else "，千桶已換算成桶"
    return TradeFile(captured, points, platform_time="Snapshot UTC" not in cols, source=source)
