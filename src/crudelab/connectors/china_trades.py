"""赴華原油明細的顯式交換格式。每列是一個欄位，每行是一筆分貨後的數量。"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from .kpler_arrivals import ArrivalFileError

SHEET = "China Trades"
HEADERS = ("Snapshot UTC", "Cargo ID", "Vessel", "IMO", "Trade Status", "Volume (bbl)",
           "Grade", "Crude Quality", "Origin Country", "Destination Country", "Destination Port",
           "Destination Installation", "Date (destination)", "Refinery")
STATES = ("Delivered", "In Transit", "Loading", "Scheduled")
GUIDE = (
    "赴華原油船貨明細 • 每份文件為同一時刻的完整清單，請勿分批上傳或混入成品油。",
    "從逐筆來源複製值，不能從 Flows 合計表拼湊。首張表保持原名與表頭，空白欄也保留。日期均用 UTC。",
    "Snapshot UTC：每行填同一個快照時間 YYYY-MM-DD HH:MM。新清單取代舊清單的展示，舊批次保留。",
    "Cargo ID：每筆分貨的穩定唯一識別碼，改港時沿用。一船分卸多港請分行、分配桶數，不能重複填整船量。",
    "過駁只記最終赴華的分貨。Vessel / IMO 至少一項；編號請貼文字，IMO 為七位數。",
    "Trade Status：Delivered、In Transit、Loading、Scheduled。Volume (bbl) 是該筆桶數，不是千桶或噸。",
    "Grade、Crude Quality、Origin Country 可留空。Destination Country 必填 China。港口、碼頭按來源填。",
    "Date (destination)：YYYY-MM-DD。Delivered 填來源的實際目的地日期，其餘填 ETA，未知 ETA 留空。",
    "Refinery 只填來源已確認的收貨煉廠，不能從港口推定。未確認留空。運抵不等於已入廠加工。",
)


def template() -> bytes:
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
    validation.add("E2:E20001")
    guide = book.create_sheet("填寫說明")
    guide.column_dimensions["A"].width = 136
    for line in GUIDE:
        guide.append([line])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@dataclass
class TradeFile:
    captured: datetime
    points: list[dict]
    split = "china_trades"


def parse(sheet) -> TradeFile:
    rows = sheet.iter_rows(values_only=True)
    header = tuple(str(x or "").strip() for x in next(rows, ()))
    if header[:len(HEADERS)] != HEADERS or any(header[len(HEADERS):]):
        raise ArrivalFileError("China Trades 表頭不符，請使用後台的赴華船貨模板，保留原欄序和桶數單位")
    points: list[dict] = []
    seen: set[str] = set()
    captured = None
    for line, raw in enumerate(rows, 2):
        cells = [str(x).strip() if x is not None else "" for x in raw]
        if not any(cells):
            continue
        where = f"China Trades 第 {line} 行："
        if line > 20001 or any(cells[len(HEADERS):]):
            raise ArrivalFileError(where + "超出模板範圍（最多兩萬行），請核對")
        if any(len(v) > 128 or "\x00" in v or v.startswith("=") for v in cells):
            raise ArrivalFileError(where + "只接受不超過 128 字的值，請勿貼公式")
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
            raise ArrivalFileError(where + "請按模板填 UTC 快照時間和目的地日期，快照不得晚於現在") from None
        if captured is not None and captured != at:
            raise ArrivalFileError(where + "同一文件不能混入不同快照時間")
        captured = at
        if not key or key.lower() == "unknown" or key in seen:
            raise ArrivalFileError(where + "Cargo ID 缺失或重複，分貨請分配獨立編號和數量")
        seen.add(key)
        if (not vessel and not imo) or (imo and not (imo.isascii() and imo.isdigit() and len(imo) == 7)):
            raise ArrivalFileError(where + "請核對船名或七位 IMO")
        if country.lower() != "china" or state not in STATES:
            raise ArrivalFileError(where + "僅接受目的地 China 及模板列出的四種狀態")
        dest: date | None = arrival.date() if arrival else None
        if state == "Delivered" and (dest is None or dest > at.date()):
            raise ArrivalFileError(where + "已到港須有不晚於快照日的目的地日期")
        try:
            barrels = float(volume)
            if not math.isfinite(barrels) or not 0 < barrels <= 10_000_000:
                raise ValueError
        except ValueError:
            raise ArrivalFileError(where + "分貨桶數須為正數且不超過一千萬，核對單位 bbl") from None
        points.append(dict(cargo_id=key, vessel=vessel, imo=imo, status=state, barrels=barrels,
                           grade=grade, quality=quality, origin=origin, port=port, terminal=terminal,
                           destination_date=dest, refinery=plant, source_row=line))
    if not captured:
        raise ArrivalFileError("China Trades 沒有明細，請先填寫模板")
    return TradeFile(captured, points)
