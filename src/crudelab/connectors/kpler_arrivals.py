"""Kpler「赴華到港」的表：某個卸貨地（中國、某個省）按日的原油到港量，已到的和 Kpler 預測在途的在同一張表裡。

在 Kpler 終端 Cargo analytics → Flows：To 選卸貨地（China），Imports，Crude/Co，Predictive，粒度 D（按日），
Split 選一種拆分（Trade status 船貨狀態、Crude quality 品質、Grades 油種、Origin countries 來源國、
Destination installations 卸貨碼頭），下載成 Excel。
下載的文件：工作表名「China daily imports (Crude-Co, 」，
文件名「China daily imports Crude_Co, by grade - 2026-12-14 02h13.xlsx」；
第一列 date（一行一天），其餘每列是一個油種 / 品質 / 港口，數值是千桶/日（按日就是當天到港多少千桶）。

單位另選 kt 下載的是千噸版：文件名、工作表名和千桶版一模一樣，文件裡也沒有任何地方寫單位，只能按量級認
（中國的日均到港：千桶版幾千到一萬多，千噸版一千上下，差七倍，中間留了一段兩邊都不認的空檔）。
千噸版和千桶版各存各的（ArrivalFile.unit），頁面上用「桶 / 萬噸」切換着看。

和平時的四張表（connectors/kpler.py）是兩回事：那四張是全球的月度 / 周度合計、Actual 口徑、進序列；
這張是某個卸貨地的日度明細、Predictive 口徑（才有未來的日子），不進序列，每次下載另存一份（見 arrivals.py）。

文件裡不區分哪些日子是實際、哪些是預測（圖上的斜紋沒有帶出來），用文件名裡的下載日當分界：
下載日之前是已到港，下載日當天和之後是還沒到的（當天還沒過完）。文件名裡的時間是下載那台電腦的當地時間。
只有按船貨狀態（Trade status）拆的那份分得出已到、已裝船在途、排期未裝，當月預判用它（見 arrivals.py）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from openpyxl import load_workbook

from .. import clock
from .excel import BROKEN_CONTENT, parse_date, parse_number
from .kpler import SHEET

STAMP = re.compile(r"(\d{4})_(\d{2})_(\d{2})_(\d{2})h(\d{2})")            # 文件名裡的下載時間：2026-12-14 02h13
SPLIT = re.compile(r"_by_([a-z0-9_]+?)_+\d{4}_\d{2}_\d{2}_\d{2}h\d{2}")
SPLIT_NAMES = {               # 文件名裡的拆分方式 → 頁面上的叫法；不在這裡的照文件名顯示
    "trade_status": "船貨狀態",
    "grade": "油種", "crude_quality": "品質", "destination_port": "卸貨港", "destination_installation": "卸貨碼頭",
    "destination_country": "卸貨國", "origin_country": "來源國", "origin_port": "裝貨港",
    "origin_trading_region": "來源地區", "origin_continent": "來源大洲", "origin_subcontinent": "來源次大洲",
    "origin_installation": "裝貨碼頭",
}
# 中國原油到港日均的合理範圍：千桶版、千噸版各一段，中間（2,400–3,000）兩邊都不認。差得遠多半是單位或商品選錯了。
# 兩年裡千桶版最低的一個月是 6,200、最高 12,500，折成千噸是 860–1,750
CHINA_KBD = (3000.0, 30000.0)
CHINA_KTD = (400.0, 2400.0)
UNITS = {"kb": "千桶", "kt": "千噸"}
MIN_PAST_DAYS = 7                     # 下載日之前至少要有這麼多天，才看得出已到港的量級
HOW = ("Kpler 終端 Cargo analytics → Flows：To 選卸貨地（例如 China），From 留空，Imports，Crude/Co，Predictive，"
       "粒度 D（按日），日期 3 months，單位 kbd，Include intra-country flows 關着，Split 選 Trade status"
       "（日常只要這一種，其餘的拆分和噸數由逐筆清單算；Crude quality、Grades、Origin countries、"
       "Destination installations 的表和千噸版也收），下載 Excel，文件名不要改")


# 批次上記拆分方式的地方，逐筆清單記的是這兩個名字（現在的 connectors/kpler_trades.py，和已經不用的舊模板），
# 到港表的拆分方式不能叫這個
RESERVED = ("kpler_trades", "china_trades")
OLD_TRADES = "china_trades"


# Excel 算不出來時格子裡的字（後面幾個是新版 Excel 才有的）
EXCEL_ERRORS = {"#NAME?", "#N/A", "#REF!", "#VALUE!", "#DIV/0!", "#NUM!", "#NULL!",
                "#SPILL!", "#CALC!", "#GETTING_DATA", "#FIELD!", "#BLOCKED!", "#CONNECT!", "#BUSY!", "#UNKNOWN!"}


class ArrivalFileError(ValueError):
    """認出是到港表或赴華逐筆清單，但內容不能用（下載時選錯了、缺關鍵的列……）。說明照原樣給用戶看。"""


@dataclass
class ArrivalFile:
    zone: str                 # 卸貨地，照 Kpler 的寫法（China、Shandong……）
    split: str                # 拆分方式（grade / crude_quality / destination_port……）
    as_of: date               # 下載日：這一天之前算已到港，當天和之後算在途
    downloaded: str           # 文件名裡的下載時間（下載那台電腦的當地時間），例如 2026-12-14 02:13
    first_date: date
    last_date: date
    keys: list[str]           # 表頭（油種名、品質分類……），照文件裡的順序
    points: list[tuple[date, str, float]]      # (到港日, 表頭, 數量)；0 的不存。數量的單位見 unit
    unit: str = "kb"          # kb 千桶 / kt 千噸（按量級認的，見文件開頭）
    doubt: str | None = None  # 單位沒法確定時的說明（預覽時列為「入庫前要先核對的問題」，收件夾不自動收）

    @property
    def split_name(self) -> str:
        return SPLIT_NAMES.get(self.split, self.split.replace("_", " "))

    def total(self, start: date | None = None, end: date | None = None) -> float:
        return sum(v for d, _, v in self.points if (start is None or d >= start) and (end is None or d < end))


NAME_MAX, KEY_MAX = 64, 128          # 數據庫裡卸貨地 / 拆分方式、油種名能存的長度


def _normalize(filename: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", Path(filename).name.lower())


def read(path: Path, filename: str, today: date | None = None) -> ArrivalFile | None:
    """是赴華到港的表就讀出來；不是（別的 Kpler 表、別的文件）回傳 None。是、但下載時選錯了的拋 ArrivalFileError。"""
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        return None
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception:                 # 打不開的文件交給一般的導入流程去報錯
        return None
    try:
        if not wb.worksheets:
            return None
        ws = wb.worksheets[0]
        m = SHEET.match(ws.title.strip())
        if m is None or m.group("zone").strip().lower() == "world" or m.group("kind").lower() != "imports":
            return None
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    except BROKEN_CONTENT:            # 打得開、表的內容是壞的：和打不開一樣，交給一般的導入流程去報錯
        return None
    finally:
        wb.close()
    zone, title = m.group("zone").strip(), ws.title.strip()
    if not rows or not rows[0] or str(rows[0][0] or "").strip().lower() != "date":
        return None
    if m.group("granularity").lower() != "daily":      # 不是按日的：多半是平時那四張表選錯了區域，照那邊的說法拒收
        return None
    name = _normalize(filename)
    if "crude" not in name:
        raise ArrivalFileError(f"Kpler 的表「{title}」：文件名裡看不出是原油（Crude）。"
                               "下載時商品選 Crude/Co，文件名不要改")
    found = SPLIT.search(name)
    stamp = STAMP.search(name)
    if stamp is None:
        raise ArrivalFileError(f"Kpler 的表「{title}」：文件名裡沒有下載時間（像 2026-12-14 02h13），"
                               "平台靠它分已到港和在途。文件名不要改，重新下載")
    if found is None:
        raise ArrivalFileError(f"Kpler 的表「{title}」：文件名裡看不出拆分方式（像 by grade、by crude quality）。"
                               f"Split 不能選 Total，文件名不要改。要的是：{HOW}")
    split = re.sub(r"s$", "", found.group(1).strip("_"))            # grades / grade、ports / port 當成一樣
    split = {"destination_countrie": "destination_country", "origin_countrie": "origin_country",
             "trade_statu": "trade_status", "cargo_statu": "cargo_status"}.get(split, split)
    if split in RESERVED:
        raise ArrivalFileError(f"Kpler 的表「{title}」：這是按日匯總的表，不能當逐筆清單用"
                               "（逐筆清單是在 Flows 裡點柱子、從側欄 Trades 導出的 export.xlsx）")
    year, month, day, hour, minute = map(int, stamp.groups())
    try:
        as_of = date(year, month, day)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
    except ValueError:
        raise ArrivalFileError(f"Kpler 的表「{title}」：文件名裡的下載日期 {stamp.group(0)} 不是一個日子") from None
    today = today or clock.fixed_day() or date.today()              # 照台賬重做時是當時那一天（見 clock.py）
    if as_of > today + timedelta(days=1):                           # 差一天以內是時區
        raise ArrivalFileError(f"Kpler 的表「{title}」：文件名裡的下載日期 {as_of} 晚於今天，文件名被改過？")

    if len(zone) > NAME_MAX or len(split) > NAME_MAX:
        raise ArrivalFileError(f"Kpler 的表「{title}」：卸貨地或拆分方式的名字太長，文件名被改過？這個文件沒有導入")
    # 記下每個表頭在第幾列，取數時按列號取：中間有空白列時，後面的列不能往前錯一格。名字超長的截到數據庫能存的長度
    columns = [(i, str(h).strip()[:KEY_MAX]) for i, h in enumerate(rows[0]) if i and h is not None and str(h).strip()]
    keys = [key for _, key in columns]
    if len(set(keys)) != len(keys):
        raise ArrivalFileError(f"Kpler 的表「{title}」：表頭有重複的名字，認不準哪一列是哪個。這個文件沒有導入")
    points: list[tuple[date, str, float]] = []
    days: list[date] = []
    for row in rows[1:]:
        day_ = parse_date(row[0]) if row else None
        if day_ is None:
            continue
        days.append(day_)
        for i, key in columns:
            cell = row[i] if i < len(row) else None
            if isinstance(cell, str) and cell.strip().startswith("#"):          # 到港量的格子裡 # 開頭的只會是錯誤值
                # Excel 的錯誤值（文件被打開改過、公式壞了）：不能當成那天沒有到港
                raise ArrivalFileError(f"Kpler 的表「{title}」：{day_} 的 {key} 是 Excel 的錯誤值（{cell.strip()}），"
                                       "不是數。重新下載一份，文件不要改。這個文件沒有導入")
            value = parse_number(cell)
            if value is None or value == 0:
                continue
            if value < 0:
                raise ArrivalFileError(f"Kpler 的表「{title}」：{day_} 的 {key} 是負數（{value:g}），到港量不該是負的。"
                                       "這個文件沒有導入")
            points.append((day_, key, value))
    if not days or not keys:
        raise ArrivalFileError(f"Kpler 的表「{title}」裡沒有數據。這個文件沒有導入")
    if len(set(days)) != len(days):
        raise ArrivalFileError(f"Kpler 的表「{title}」：有重複的日期。這個文件沒有導入")
    gaps = sorted(set(min(days) + timedelta(days=i) for i in range((max(days) - min(days)).days + 1)) - set(days))
    if gaps:
        # 只看這一份文件裡面的日期連不連續（和隔幾天導一次無關）。缺的那天不能當成零到港：存進去就分不出是零還是缺
        listed = "、".join(str(d) for d in gaps[:5]) + ("……" if len(gaps) > 5 else "")
        raise ArrivalFileError(f"Kpler 的表「{title}」：中間缺 {len(gaps)} 天（{listed}），不能把缺的日子當成零到港。"
                               "下載的表應該一天一行不斷開：重新下載一份，文件不要改。這個文件沒有導入")
    out = ArrivalFile(zone=zone, split=split, as_of=as_of, downloaded=f"{as_of} {hour:02d}:{minute:02d}",
                      first_date=min(days), last_date=max(days), keys=keys, points=points)
    if not out.first_date <= as_of <= out.last_date:
        raise ArrivalFileError(f"Kpler 的表「{title}」：日期範圍 {out.first_date} 至 {out.last_date} "
                               f"不包含下載日 {as_of}，分不出已到港和在途。日期選 3 months（含未來）。要的是：{HOW}")
    if out.total(start=as_of + timedelta(days=1)) <= 0:
        raise ArrivalFileError(f"Kpler 的表「{title}」：下載日 {as_of} 之後一個數都沒有，多半是選了 Actual。"
                               "在途的船只有 Predictive 才有：把 Actual / Predictive 切到 Predictive 重新下載"
                               "（下完記得切回 Actual，平時那四個文件用的是 Actual）")
    past = (as_of - out.first_date).days
    # 單位只有中國的表、而且下載日之前的天數夠多才認得出來；別的卸貨地（或日子太少）照千桶算
    if zone.lower() == "china" and 0 < past < MIN_PAST_DAYS and out.total(end=as_of) / past < CHINA_KBD[0]:
        out.doubt = (f"下載日之前只有 {past} 天，日均 {out.total(end=as_of) / past:,.0f}：天數太少，"
                     "分不清是千桶版偏低、千噸版，還是留着別的篩選條件，先照千桶存。"
                     "拿不準就把日期選成 3 months 重新下載")
    if zone.lower() == "china" and past >= MIN_PAST_DAYS:
        average = out.total(end=as_of) / past
        if CHINA_KTD[0] <= average <= CHINA_KTD[1]:
            out.unit = "kt"
        elif not CHINA_KBD[0] <= average <= CHINA_KBD[1]:
            raise ArrivalFileError(
                f"Kpler 的表「{title}」：下載日之前 {past} 天日均 {average:,.0f}，中國的原油到港應該在 "
                f"{CHINA_KBD[0]:,.0f}–{CHINA_KBD[1]:,.0f} 千桶/日之間（單位選 kt 的千噸版是 "
                f"{CHINA_KTD[0]:,.0f}–{CHINA_KTD[1]:,.0f} 千噸/日）。多半是單位不是 kbd 也不是 kt、商品不是 Crude/Co，"
                "或者 From / Vessels 留着別的篩選（點 Reset all 重新設）。這個文件沒有導入")
    return out
