"""Kpler「赴華到港」的表：某個卸貨地（中國、某個省）按日的原油到港量，已到的和 Kpler 預測在途的在同一張表裡。

在 Kpler 終端 Cargo analytics → Flows：To 選卸貨地（China），Imports，Crude/Co，Predictive，粒度 D（按日），
Split 選一種拆分（Trade status 船貨狀態、Crude quality 品質、Grades 油種、Origin countries 來源國、
Destination installations 卸貨碼頭），下載成 Excel。
下載的文件：工作表名「China daily imports (Crude-Co, 」，
文件名「China daily imports Crude_Co, by grade - 2026-12-14 02h13.xlsx」；
第一列 date（一行一天），其餘每列是一個油種 / 品質 / 港口，數值是千桶/日（按日就是當天到港多少千桶）。

和平時的四張表（connectors/kpler.py）是兩回事：那四張是全球的月度 / 周度合計、Actual 口徑、進序列；
這張是某個卸貨地的日度明細、Predictive 口徑（才有未來的日子），不進序列，每次下載另存一份（見 arrivals.py）。

文件裡不區分哪些日子是實際、哪些是預測（圖上的斜紋沒有帶出來），用文件名裡的下載日當分界：
下載日之前是已到港，下載日當天和之後是還沒到的（當天還沒過完）。文件名裡的時間是下載那台電腦的當地時間。
只有按船貨狀態（Trade status）拆的那份分得出已到、已裝船在途、排期未裝，當月預判用它（見 arrivals.py）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .china_trades import TradeFile

from openpyxl import load_workbook

from .excel import parse_date, parse_number
from .kpler import ON_WATER, SHEET

STAMP = re.compile(r"(\d{4})_(\d{2})_(\d{2})_(\d{2})h(\d{2})")            # 文件名裡的下載時間：2026-12-14 02h13
SPLIT = re.compile(r"_by_([a-z0-9_]+?)_+\d{4}_\d{2}_\d{2}_\d{2}h\d{2}")
SPLIT_NAMES = {               # 文件名裡的拆分方式 → 頁面上的叫法；不在這裡的照文件名顯示
    "trade_status": "船貨狀態",
    "grade": "油種", "crude_quality": "品質", "destination_port": "卸貨港", "destination_installation": "卸貨碼頭",
    "destination_country": "卸貨國", "origin_country": "來源國", "origin_port": "裝貨港",
    "origin_trading_region": "來源地區", "origin_continent": "來源大洲", "origin_subcontinent": "來源次大洲",
    "origin_installation": "裝貨碼頭",
}
CHINA_KBD = (2000.0, 30000.0)         # 中國原油到港日均的合理範圍（千桶/日）：差得遠多半是單位或商品選錯了
MIN_PAST_DAYS = 7                     # 下載日之前至少要有這麼多天，才看得出已到港的量級
HOW = ("Kpler 終端 Cargo analytics → Flows：To 選卸貨地（例如 China），From 留空，Imports，Crude/Co，Predictive，"
       "粒度 D（按日），日期 3 months，單位 kbd，Include intra-country flows 關着，Split 選一種拆分"
       "（Trade status、Crude quality、Grades、Origin countries、Destination installations），下載 Excel，文件名不要改")


class ArrivalFileError(ValueError):
    pass


@dataclass
class ArrivalFile:
    zone: str                 # 卸貨地，照 Kpler 的寫法（China、Shandong……）
    split: str                # 拆分方式（grade / crude_quality / destination_port……）
    as_of: date               # 下載日：這一天之前算已到港，當天和之後算在途
    downloaded: str           # 文件名裡的下載時間（下載那台電腦的當地時間），例如 2026-12-14 02:13
    first_date: date
    last_date: date
    keys: list[str]           # 表頭（油種名、品質分類……），照文件裡的順序
    points: list[tuple[date, str, float]]      # (到港日, 表頭, 千桶)；0 的不存

    @property
    def split_name(self) -> str:
        return SPLIT_NAMES.get(self.split, self.split.replace("_", " "))

    def total(self, start: date | None = None, end: date | None = None) -> float:
        return sum(v for d, _, v in self.points if (start is None or d >= start) and (end is None or d < end))


NAME_MAX, KEY_MAX = 64, 128          # 數據庫裡卸貨地 / 拆分方式、油種名能存的長度


def _normalize(filename: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", Path(filename).name.lower())


def read(path: Path, filename: str, today: date | None = None,
         received: datetime | None = None) -> ArrivalFile | TradeFile | None:
    """是赴華到港的表就讀出來；不是（別的 Kpler 表、別的文件）回傳 None。是、但下載時選錯了的拋 ArrivalFileError。"""
    from . import china_trades, trade_columns
    if path.suffix.lower() == ".csv":
        csv_rows = trade_columns.csv_rows(path)
        header = trade_columns.detect(csv_rows)
        return china_trades.parse_rows(csv_rows, header, received, "CSV") if header else None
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
        # 先按原有規則處理已知來源，附表或備註裡的船貨欄名不能改變整份文件的用途。
        titles = {tab.title.strip() for tab in wb.worksheets}
        legacy = (any(SHEET.match(t) or ON_WATER.match(t) for t in titles)
                  or {"貼上", "手填"} <= titles)
        if not legacy:
            from . import mysteel
            legacy = mysteel._text(ws["A1"].value) == mysteel.MARK
        if not legacy:
            candidates = []
            for tab in wb.worksheets:
                header = trade_columns.detect(tab.iter_rows(values_only=True, max_row=20))
                if header:
                    candidates.append((tab, header))
            if len(candidates) > 1:
                raise ArrivalFileError("多張表都含船貨明細，無法確認是否重複，未合併入庫")
            if candidates:
                tab, header = candidates[0]
                # 沒有快取結果的公式不能悄悄當成空白欄。
                raw_book = load_workbook(path, read_only=True, data_only=False)
                try:
                    originals = raw_book[tab.title].iter_rows(min_row=header[0] + 1, values_only=True)
                    values = tab.iter_rows(min_row=header[0] + 1, values_only=True)
                    records = trade_columns.checked_rows(originals, values, header)
                    return china_trades.parse_rows(records, header, received, tab.title)
                finally:
                    raw_book.close()
            if ws.title == china_trades.SHEET:
                raise ArrivalFileError("China Trades 缺少可辨認的逐筆欄位，未入庫")
        m = SHEET.match(ws.title.strip())
        if m is None or m.group("zone").strip().lower() == "world" or m.group("kind").lower() != "imports":
            return None
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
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
    if split == "china_trades":
        raise ArrivalFileError("船貨明細請使用 China Trades 模板，不能用彙總表代替")
    year, month, day, hour, minute = map(int, stamp.groups())
    try:
        as_of = date(year, month, day)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
    except ValueError:
        raise ArrivalFileError(f"Kpler 的表「{title}」：文件名裡的下載日期 {stamp.group(0)} 不是一個日子") from None
    today = today or date.today()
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
            value = parse_number(row[i]) if i < len(row) else None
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
    if (max(days) - min(days)).days + 1 != len(days):
        raise ArrivalFileError(f"Kpler 的表「{title}」中間缺日期，不能把缺失日當零到港，請重新下載完整日表")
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
    if zone.lower() == "china" and past >= MIN_PAST_DAYS:
        average = out.total(end=as_of) / past
        if not CHINA_KBD[0] <= average <= CHINA_KBD[1]:
            raise ArrivalFileError(
                f"Kpler 的表「{title}」：下載日之前 {past} 天日均 {average:,.0f}，中國的原油到港應該在 "
                f"{CHINA_KBD[0]:,.0f}–{CHINA_KBD[1]:,.0f} 千桶/日之間。多半是單位不是 kbd、商品不是 Crude/Co，"
                "或者 From / Vessels 留着別的篩選（點 Reset all 重新設）。這個文件沒有導入")
    return out
