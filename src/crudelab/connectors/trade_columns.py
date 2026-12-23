"""赴華逐筆船貨清單的表頭：按表頭的名字認出每一列是什麼，再把一行原始數據整理成 China Trades 模板的那幾列。

只按表頭認。貨號和桶數不從匯總數、船名、行號或噸數去猜：認不準的整份拒收（拋 ArrivalFileError），不湊。
表頭的寫法是按 Kpler 逐筆導出常見的叫法列的，還沒有拿真實的 Trades 導出文件核對過（見 docs/china-cargo.md）。
"""
from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path

from .kpler_arrivals import ArrivalFileError

Header = tuple[int, dict[str, int]]   # (表頭在第幾行（從 1 數）, {模板裡的列名: 在文件的第幾列（從 0 數）})
SEARCH_ROWS = 20                      # 表頭只在每張表的前這麼多行裡找
CRUDE = {"crude", "crudeoil", "crude/co", "crudeco", "原油"}       # 商品那一列（有的話）只認這幾種寫法，寫法已經過 norm
CHINA = {"cn", "chn", "中國", "中国"}                   # 目的國的這幾種寫法當成 China
# 模板裡的列名 → 別的叫法。比較前先過 norm：不分大小寫，空格、下劃線、括號、句點、連字號都不算
ALIASES = {
    "Snapshot UTC": ("Snapshot Time UTC", "As of UTC", "Exported at UTC", "快照時間 UTC"),
    "Cargo ID": ("Cargo Identifier", "分貨編號", "分货编号"),
    "Trade ID": ("Trade Identifier", "Trade UUID", "交易編號", "交易编号"),
    "Vessel": ("Vessel Name", "Ship Name", "船名"),
    "IMO": ("Vessel IMO", "IMO Number", "IMO No", "Vessel IMO Number"),
    "Trade Status": ("Status", "船貨狀態", "船货状态", "交易状态", "交易狀態"),
    "Volume (bbl)": ("Volume (bbls)", "Quantity (bbl)", "Quantity (bbls)", "Volume (barrels)",
                     "數量（桶）", "数量（桶）"),
    "Volume (kbbl)": ("Quantity (kbbl)", "Volume (kbbls)", "Volume (thousand barrels)", "數量（千桶）", "数量（千桶）"),
    "Grade": ("Crude Grade", "Grade Name", "油種", "油种"),
    "Crude Quality": ("Quality", "品質", "品质"),
    "Origin Country": ("Country (origin)", "來源國", "来源国"),
    "Destination Country": ("Country (destination)", "目的國", "目的国", "卸貨國", "卸货国"),
    "Destination Port": ("Port (destination)", "目的港", "卸貨港", "卸货港"),
    "Destination Installation": ("Installation (destination)", "Destination Terminal", "卸貨碼頭", "卸货码头"),
    "Date (destination)": ("Destination Date", "目的地日期"),
    "ETA (destination)": ("Destination ETA", "ETA", "預計到港日", "预计到港日"),
    "Start (destination)": ("Actual Arrival Date", "實際到港日", "实际到港日"),
    "Refinery": ("Receiving Refinery", "收貨煉廠", "收货炼厂"),
    "Product": ("Commodity", "商品"),
}


def norm(raw: object) -> str:
    """表頭和取值比較前的寫法：小寫，去掉空格、下劃線、括號、句點、連字號。"""
    return re.sub(r"[\s_().（）-]+", "", str(raw or "").casefold())


LOOKUP = {norm(h): k for k, names in ALIASES.items() for h in (k, *names)}


def detect(rows: Iterable[Sequence]) -> Header | None:
    """在前 SEARCH_ROWS 行裡找逐筆清單的表頭。找到就回傳（行號, 各列的位置）；不是逐筆清單回傳 None。
    看得出是逐筆清單、但缺貨號 / 狀態 / 目的國 / 帶單位的數量，或者兩列是同一個意思的，拋 ArrivalFileError。
    rows 可以是只能讀一遍的迭代器：讀到表頭那一行就停，後面的行留給調用方接着讀。"""
    for line, raw in enumerate(islice(rows, SEARCH_ROWS), 1):
        matched = [(LOOKUP[norm(v)], i) for i, v in enumerate(raw) if norm(v) in LOOKUP]
        cols = dict(matched)
        # 船名、狀態這些表頭，普通的表和備註裡也會有：要有船（船名或 IMO）、有目的國或狀態才往下看；
        # 沒有貨號的，要目的國、狀態、帶單位的數量都在，才當它是逐筆清單並提示缺貨號，不然就不是
        if not {"Vessel", "IMO"}.intersection(cols) or not {"Destination Country", "Trade Status"}.intersection(cols):
            continue
        if not {"Cargo ID", "Trade ID"}.intersection(cols) and not (
            {"Destination Country", "Trade Status"} <= cols.keys()
            and {"Volume (bbl)", "Volume (kbbl)"}.intersection(cols)
        ):
            continue
        if len(cols) != len(matched) or {"Volume (bbl)", "Volume (kbbl)"} <= cols.keys():
            raise ArrivalFileError("船貨明細裡有兩列是同一個意思（表頭重複，或者桶和千桶兩列都有），"
                                    "認不準用哪一列。這個文件沒有導入")
        missing = [k for k in ("Trade Status", "Destination Country") if k not in cols]
        if not {"Cargo ID", "Trade ID"}.intersection(cols):
            missing.append("穩定的 Cargo ID 或 Trade ID")
        if not {"Volume (bbl)", "Volume (kbbl)"}.intersection(cols):
            missing.append("寫明 bbl 或 kbbl 的數量列（噸數及日均量不換算）")
        if missing:
            raise ArrivalFileError("看得出是船貨明細，但找不到 " + "、".join(missing) + "。這個文件沒有導入")
        return line, cols
    return None


def csv_rows(path: Path) -> Iterator[list[str]]:
    """把 CSV 一行行讀出來（UTF-8 或帶 BOM 的 UTF-16；逗號、分號、Tab 分隔的都認）。
    開頭 SEARCH_ROWS 行裡一個認得的表頭都沒有，或者哪種分隔符都拆不出逐筆清單的表頭：什麼都不給（不是逐筆清單）。"""
    with path.open("rb") as f:
        head = f.read(32768)
    encoding = "utf-16" if head.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    sample = head.decode(encoding, errors="ignore")
    if not any(norm(token) in LOOKUP for row in sample.splitlines()[:SEARCH_ROWS]
               for token in re.split(r"[,;\t]", row.replace('"', "")) if len(token.strip()) > 2):
        return
    for sep in (",", ";", "\t"):
        if sep not in sample:
            continue
        try:
            if not detect(csv.reader(io.StringIO(sample), delimiter=sep)):
                continue
            with path.open(encoding=encoding, newline="") as f:
                yield from csv.reader(f, delimiter=sep, strict=True)
            return
        except (UnicodeError, csv.Error) as exc:
            raise ArrivalFileError("船貨明細的 CSV 讀到一半讀不下去（編碼或引號有問題）。這個文件沒有導入") from exc


def utc(text: str) -> str:
    """帶時區的時間換成 UTC、去掉時區；不帶時區的、認不出的照原樣（留給後面的檢查去報錯）。"""
    if not text:
        return ""
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return text
    if dt.tzinfo:
        return dt.astimezone(UTC).replace(tzinfo=None).isoformat()
    return text


def project(raw: Sequence, cols: dict[str, int], headers: Sequence[str], default_stamp: str, where: str) -> list[str]:
    """把一行原始數據整理成模板那幾列（headers）的文字，順序照 headers。
    沒有貨號列的用交易號；千桶換成桶；目的地日期沒填的，已到港用實際到港日、其餘用 ETA；
    文件裡沒有快照時間的用 default_stamp。商品不是原油、桶數認不出的拋 ArrivalFileError
    （where 是「哪張表第幾行：」，寫在說明開頭）。"""
    def get(field: str) -> str:
        i = cols.get(field)
        return "" if i is None or i >= len(raw) or raw[i] is None else str(raw[i]).strip()

    values = {k: get(k) for k in headers}
    if "Product" in cols and norm(get("Product")) not in CRUDE:
        raise ArrivalFileError(where + "商品那一列不是原油，不能混進赴華原油清單。這個文件沒有導入")
    values["Snapshot UTC"] = utc(get("Snapshot UTC")) if "Snapshot UTC" in cols else default_stamp
    if "Cargo ID" not in cols:
        values["Cargo ID"] = get("Trade ID")
    country = norm(get("Destination Country"))
    if country in CHINA:
        values["Destination Country"] = "China"
    state = get("Trade Status").replace("_", " ").title()
    values["Trade Status"] = state
    day = get("Date (destination)") or get("Start (destination)" if state == "Delivered" else "ETA (destination)")
    values["Date (destination)"] = utc(day)
    factor = 1 if "Volume (bbl)" in cols else 1000
    amount = get("Volume (bbl)" if factor == 1 else "Volume (kbbl)")
    if re.fullmatch(r"[0-9]{1,3}(,[0-9]{3})+(\.[0-9]+)?", amount):
        amount = amount.replace(",", "")
    try:
        values["Volume (bbl)"] = str(float(amount) * factor)
    except ValueError:
        raise ArrivalFileError(where + "桶數認不出來。這個文件沒有導入") from None
    return list(values.values())


def checked_rows(originals: Iterable[Sequence], values: Iterable[Sequence], header: Header) -> Iterator[Sequence]:
    """Excel 的數據行：originals 是單元格裡原本寫的（公式照公式），values 是 Excel 存下的計算結果，一行對一行。
    要用的列裡有公式、又沒存下結果的（文件不是 Excel 存的），不能當成空白悄悄放過：拋 ArrivalFileError。"""
    line_no, columns = header
    for line, (raw, cached) in enumerate(zip(originals, values, strict=True), line_no + 1):
        # 新版 Excel 的陣列公式讀出來是一個對象（公式在它的 text 裡），不是「=」開頭的字
        if any(i < len(raw) and str(getattr(raw[i], "text", raw[i])).startswith("=")
               and (i >= len(cached) or cached[i] is None) for i in columns.values()):
            raise ArrivalFileError(f"船貨明細第 {line} 行有公式，但文件裡沒存計算結果。"
                                    "用 Excel 打開存一次，或貼上為數值再導入")
        yield cached
