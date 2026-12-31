"""Kpler 的逐筆清單：一行是一筆到港的貨（哪條船、什麼油、多少立方米、多少噸、卸在哪、到了沒有）。

在 Kpler 終端 Cargo analytics → Flows 的圖上點一根柱子，側欄出現 Trades，滾到底（清單每次只載入 40 行，
導出的就是已經載入的那些），再導出成 Excel。文件名一律是 export.xlsx，文件名和內容裡都沒有下載時間。
導出的文件：工作表名 export，表頭在第一行，178 列；數字是數字、空格子是空的、日期是「2026-12-31 16:01」這樣的字。

拿真實文件驗過的（2026-12-24，同一次下載的三份清單對五張到港表，3,107 格一致到個位）：
  - 到港表的每一格 = 那一天的幾筆貨加起來：立方米（Volume (origin m3)）乘 BBL_PER_M3 是桶，Cargo (tons) 是噸；
    歸到哪一天看 Date (destination) 的日期部分。
  - 只算 Group 是 Crude/Co 的行：同一條船順帶的燃料油也會出現在清單裡，到港表不含。
  - 一筆交易裝兩種油時是兩行，Id (Trade) 相同、Id (Shipment) 不同；也有兩筆交易共用一個 Id (Shipment) 的
    （過駁後併到一條船上）。兩個編號合起來在一份清單裡唯一，兩次下載之間不變，拿它當貨號。
  - Volume (destination m3) 在一筆交易的每一行上都是整筆的量，不能加總；每一行自己的量是 Volume (origin m3)。
  - Cargo (tons) 這一列出現兩次，數相同。
  - 油種沒填的行（約 3%）在到港表裡按 Product 歸（Crude、Condensate），再沒有就按 Group。
    來源國、卸貨碼頭沒填的在到港表裡叫 Unknown。
  - 清單裡沒有品質分類（只有 Grade API、Grade Sulfur，按閾值推不出 Kpler 的分類）；
    也沒有到港表裡那一列「Unidentified discharges (adjustment)」（Kpler 自上而下補的量，沒有對應的船）。

這裡只管把文件讀成一行一筆貨。和哪一份到港表是同一次下載、怎麼由它算出五種拆分，見 cargo.py。
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import ClassVar

from openpyxl import load_workbook

from .excel import BROKEN_CONTENT
from .kpler_arrivals import EXCEL_ERRORS, ArrivalFileError

MARK = "kpler_trades"         # 批次上的記號，和到港表的拆分方式放在同一個位置（arrivals.MARK）
# Kpler 每筆貨存的是整數立方米，桶數是乘這個數得來的（它把 1 桶取成 0.1589873 立方米，倒數取 7 位）。
# 寫死在這裡、不讀參數：到港表是 Kpler 用這個數折的，換一個數就對不上了，重導入舊文件也要得到同樣的結果。
# 公開的定義是 1 桶 = 0.158987294928 立方米，參數表裡的 M3_PER_BBL 是給人看和給公式用的
BBL_PER_M3 = 6.2898106
STATES = ("Delivered", "In Transit", "Loading", "Scheduled")
CRUDE = "Crude/Co"
SEARCH_ROWS = 5               # 表頭在前幾行裡找（導出的在第一行；有人在上面加過一兩行說明也認）
MAX_ROWS = 20000              # 一份清單最多這麼多行（中國一個季度九百多行）
MAX_M3 = 1_000_000            # 一筆貨的立方米上限（最大的油輪裝五十萬立方米上下）：超過多半不是這種表
TEXT_MAX = 128                # 庫裡各列的長度
PLAIN = (type(None), str, int, float, bool, date, datetime)      # 一格裡該有的東西；別的（公式物件）一律不收
LONG_MAX = 2000               # 買家、賣家是一串公司名，最長見過五百多字
YEARS = (2000, 2100)          # 日期的年份要在這個範圍裡：出了範圍是錄錯的，不是船期
# 認這種表靠這三列：別的表不會同時有
SIGNATURE = ("Id (Trade)", "Id (Shipment)", "Volume (origin m3)")
# 表頭原名 → 庫裡的列（models.KplerCargo）。前一半必須有，後一半沒有就留空
REQUIRED = {
    "Vessel": "vessel", "IMO (vessel)": "imo", "Id (Trade)": "trade_id", "Id (Shipment)": "shipment_id",
    "Trade status": "status", "Group": "group", "Product": "product", "Grade": "grade",
    "Country (origin)": "origin", "Country (destination)": "country", "Zone Destination": "port",
    "Installation Destination": "terminal", "Date (destination)": "destination_at",
    "Volume (origin m3)": "m3", "Cargo (tons)": "tonnes",
}
OPTIONAL = {
    "Grade API": "api", "Grade Sulfur": "sulfur", "Zone Origin": "origin_port",
    "Installation origin": "origin_terminal",
    "Eta (destination)": "eta", "Start (destination)": "start", "Cargo Sources": "sources",
    "Buyer (destination)": "buyer", "Seller (origin)": "seller", "Forecasted confidence": "forecast_confidence",
}
TEXTS = ("vessel", "product", "grade", "origin", "port", "terminal", "origin_port", "origin_terminal", "sources")
HOW = ("Kpler 終端 Cargo analytics → Flows：To 選卸貨地（China），Imports，Crude/Co，Predictive，Split 選 Total，"
       "粒度 Q（按季度）；點一根柱子，側欄的 Trades 滾到最底下，再導出 Excel。文件不要用 Excel 打開再存")


@dataclass
class TradeList:
    zone: str                     # 卸貨地：清單裡每一行的目的國（China）
    rows: list[dict]              # 一筆貨一個，鍵和 models.KplerCargo 的列同名
    dropped: int                  # 不是原油 / 凝析油、沒有算進來的行數（同船順帶的燃料油）
    first_day: date               # 清單裡最早的到港日
    last_day: date                # 清單裡最晚的到港日
    split: ClassVar[str] = MARK

    @property
    def points(self) -> list[dict]:
        return self.rows

    def months(self) -> tuple[date, date]:
        """這份清單自稱管的日子：從最早一筆所在的月初到最晚一筆所在的月底（按季度、按月、按年導出的都是整月）。
        是不是真的排滿了這些日子，要和到港表逐日對過才知道（cargo.match）。"""
        first = self.first_day.replace(day=1)
        following = date(self.last_day.year + self.last_day.month // 12, self.last_day.month % 12 + 1, 1)
        return first, following - timedelta(days=1)


def label(row: dict) -> str:
    """這筆貨在按油種的到港表裡歸哪一列：油種，沒有就按 Product，再沒有按 Group。"""
    return row["grade"] or row["product"] or CRUDE


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def _whole(value) -> str:
    """編號：整數、寫成 1234567.0 的浮點數（用 Excel 存過一次）、數字字串都認成同一個字。"""
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, float) and math.isfinite(value) and value == int(value):
        return str(int(value))
    return str(value).strip()


def _number(value) -> float | None:
    if value is None or isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError from None
    if not math.isfinite(number):
        raise ValueError
    return number


def _moment(value) -> datetime | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, datetime):
        at = value
    elif isinstance(value, date):
        at = datetime(value.year, value.month, value.day)
    else:
        at = datetime.fromisoformat(str(value).strip())
    if at.tzinfo is not None or not YEARS[0] <= at.year <= YEARS[1]:
        raise ValueError
    return at


def _header(rows: Sequence[Sequence]) -> tuple[int, list[str]] | None:
    for index, raw in enumerate(rows):
        names = [_text(cell) for cell in raw]
        if all(name in names for name in SIGNATURE):
            return index, names
    return None


def read(path: Path) -> TradeList | None:
    """是 Kpler 的逐筆清單就讀出來；不是回傳 None。認出是、但缺列或者有一行不對的拋 ArrivalFileError
    （說明裡寫第幾行；有一行不對整份拒收，不猜）。"""
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        return None
    try:
        # 公式照公式讀（不取算好的值）：Kpler 導出的文件裡沒有公式，有的話是被別的程序改寫過，_parse 會拒收。
        # 取算好的值的話，沒存算好的值的公式會被讀成空的，油種、來源國就悄悄變成「沒填」了
        wb = load_workbook(path, read_only=True, data_only=False)
    except Exception:                 # 打不開的文件交給一般的導入流程去報錯
        return None
    try:
        if not wb.worksheets:
            return None
        sheet = wb.worksheets[0]
        found = _header(list(sheet.iter_rows(values_only=True, max_row=SEARCH_ROWS)))
        if found is None:
            return None
        line_no, names = found
        return _parse(sheet.iter_rows(min_row=line_no + 2, values_only=True), names, line_no + 1)
    except BROKEN_CONTENT:            # 打得開、表的內容是壞的：和打不開一樣，交給一般的導入流程去報錯
        return None
    finally:
        wb.close()


def _parse(rows, names: list[str], header_line: int) -> TradeList:
    missing = [name for name in REQUIRED if name not in names]
    if missing:
        raise ArrivalFileError("這是 Kpler 的逐筆清單，但少了這幾列：" + "、".join(missing)
                               + "。導出時不要刪列。這個文件沒有導入")
    places: dict[str, list[int]] = {}
    for index, name in enumerate(names):
        if name in REQUIRED or name in OPTIONAL:
            places.setdefault(name, []).append(index)
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    countries: set[str] = set()
    dropped = 0
    for line, raw in enumerate(rows, header_line + 1):
        if not any(cell is not None and str(cell).strip() for cell in raw):
            continue
        where = f"第 {line} 行："
        if line - header_line > MAX_ROWS:
            raise ArrivalFileError(where + f"一份清單最多 {MAX_ROWS:,} 行，超了。看看是不是把幾份拼在一起了")
        cells: dict[str, object] = {}
        for name, indexes in places.items():
            values = [raw[i] if i < len(raw) else None for i in indexes]
            if any(v != values[0] for v in values[1:]):
                raise ArrivalFileError(where + f"「{name}」這一列出現了 {len(values)} 次，數不一樣，不知道該用哪個。"
                                       "這個文件沒有導入")
            cells[(REQUIRED | OPTIONAL)[name]] = values[0]
        broken = next((v for v in cells.values() if isinstance(v, str) and v.strip().upper() in EXCEL_ERRORS), None)
        if broken:
            raise ArrivalFileError(where + f"有一格是 Excel 的錯誤值（{broken}），不是數據。請重新導出")
        # 公式有兩種樣子：普通的是「=」開頭的字串；陣列公式、數據表公式讀出來是 openpyxl 自己的物件（不是字串），
        # 放過去的話會被當成文字，把「<openpyxl…ArrayFormula object at 0x…>」寫進油種、船號裡
        if any((isinstance(v, str) and v.startswith("=")) or not isinstance(v, PLAIN) for v in cells.values()):
            raise ArrivalFileError(where + "有一格是公式，不是數據：Kpler 導出的清單裡沒有公式，"
                                   "這個文件被別的程序改寫過。請重新導出，不要改動")
        if _text(cells["group"]) != CRUDE:
            dropped += 1
            continue
        row: dict = {key: _text(cells.get(key)) for key in TEXTS}
        too_long = next((key for key in TEXTS if len(row[key]) > TEXT_MAX), None)
        if too_long:
            raise ArrivalFileError(where + f"有一格超過 {TEXT_MAX} 個字，不像 Kpler 導出的。這個文件沒有導入")
        row["buyer"], row["seller"] = _text(cells.get("buyer"))[:LONG_MAX], _text(cells.get("seller"))[:LONG_MAX]
        row["trade_id"], row["shipment_id"] = _whole(cells["trade_id"]), _whole(cells["shipment_id"])
        row["imo"] = _whole(cells["imo"])[:16]
        key = (row["trade_id"], row["shipment_id"])
        if not all(key) or any(len(part) > 32 for part in key) or key in seen:
            raise ArrivalFileError(where + "Id (Trade) 和 Id (Shipment) 沒填，或者和前面的行重複，"
                                   "分不清是不是同一筆貨算了兩次。這個文件沒有導入")
        seen.add(key)
        row["status"] = _text(cells["status"])
        if row["status"] not in STATES:
            raise ArrivalFileError(where + f"船貨狀態是「{row['status']}」，不是 " + "、".join(STATES)
                                   + " 之一。這個文件沒有導入")
        countries.add(_text(cells["country"]))
        try:
            at = _moment(cells["destination_at"])
            row["eta"], row["start"] = _moment(cells.get("eta")), _moment(cells.get("start"))
        except ValueError:
            raise ArrivalFileError(where + "日期認不出來。這個文件沒有導入") from None
        if at is None:
            raise ArrivalFileError(where + "Date (destination) 是空的，不知道這筆貨歸哪一天。這個文件沒有導入")
        row["destination_at"], row["destination_date"] = at, at.date()
        try:
            m3, tonnes = _number(cells["m3"]), _number(cells["tonnes"])
            row["api"], row["sulfur"] = _number(cells.get("api")), _number(cells.get("sulfur"))
            row["forecast_confidence"] = _number(cells.get("forecast_confidence"))
        except ValueError:
            raise ArrivalFileError(where + "有一格應該是數字的不是數字。這個文件沒有導入") from None
        if m3 is None or tonnes is None or not 0 < m3 <= MAX_M3 or not 0 < tonnes <= MAX_M3:
            raise ArrivalFileError(where + f"立方米和噸數要是正數，而且一筆不超過 {MAX_M3:,}。這個文件沒有導入")
        row["m3"], row["tonnes"], row["source_row"] = m3, tonnes, line
        out.append(row)
    if not out:
        raise ArrivalFileError("逐筆清單裡沒有原油的貨" + (f"（{dropped} 行都不是 {CRUDE}）" if dropped else "")
                               + "。這個文件沒有導入")
    if len(countries) != 1 or not next(iter(countries)):
        found = "、".join(sorted(c or "空" for c in countries)[:5])
        raise ArrivalFileError(f"清單裡的目的國不止一個，或者沒填（{found}）。"
                               "Flows 的 To 只選一個卸貨國再導出。這個文件沒有導入")
    days = [row["destination_date"] for row in out]
    return TradeList(zone=next(iter(countries)), rows=out, dropped=dropped, first_day=min(days), last_day=max(days))
