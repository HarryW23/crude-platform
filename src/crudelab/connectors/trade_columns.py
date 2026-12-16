"""按欄名辨認逐筆原油清單。不能從彙總、船名、行號或噸數猜測貨號和桶數。"""
from __future__ import annotations

import csv
import io
import re
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path

from .kpler_arrivals import ArrivalFileError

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


def norm(raw) -> str:
    return re.sub(r"[\s_().（）-]+", "", str(raw or "").casefold())


LOOKUP = {norm(h): k for k, names in ALIASES.items() for h in (k, *names)}


def detect(rows):
    for line, raw in enumerate(islice(rows, 20), 1):
        matched = [(LOOKUP[norm(v)], i) for i, v in enumerate(raw) if norm(v) in LOOKUP]
        cols = dict(matched)
        # 船名和狀態也可能出現在普通表或附註。沒有貨號時，需另有目的國與明確的量欄才提示缺號。
        if not {"Vessel", "IMO"}.intersection(cols) or not {"Destination Country", "Trade Status"}.intersection(cols):
            continue
        if not {"Cargo ID", "Trade ID"}.intersection(cols) and not (
            {"Destination Country", "Trade Status"} <= cols.keys()
            and {"Volume (bbl)", "Volume (kbbl)"}.intersection(cols)
        ):
            continue
        if len(cols) != len(matched) or {"Volume (bbl)", "Volume (kbbl)"} <= cols.keys():
            raise ArrivalFileError("船貨明細出現重複含義的欄位，已停止導入以免對錯列")
        missing = [k for k in ("Trade Status", "Destination Country") if k not in cols]
        if not {"Cargo ID", "Trade ID"}.intersection(cols):
            missing.append("穩定的 Cargo ID 或 Trade ID")
        if not {"Volume (bbl)", "Volume (kbbl)"}.intersection(cols):
            missing.append("明確標示 bbl 或 kbbl 的數量欄（噸數及日均量不換算）")
        if missing:
            raise ArrivalFileError("已識別船貨表，但無法確認 " + "、".join(missing) + "，未入庫")
        return line, cols
    return None


def csv_rows(path: Path):
    with path.open("rb") as f:
        head = f.read(32768)
    encoding = "utf-16" if head.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    sample = head.decode(encoding, errors="ignore")
    if not any(norm(token) in LOOKUP for row in sample.splitlines()[:20]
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
            raise ArrivalFileError("船貨 CSV 無法完整解析，未入庫") from exc


def utc(text: str) -> str:
    if not text:
        return ""
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return text
    if dt.tzinfo:
        return dt.astimezone(UTC).replace(tzinfo=None).isoformat()
    return text


def project(raw, cols, headers, default_stamp, where):
    def get(field):
        i = cols.get(field)
        return "" if i is None or i >= len(raw) or raw[i] is None else str(raw[i]).strip()

    values = {k: get(k) for k in headers}
    if "Product" in cols and norm(get("Product")) not in {"crude", "crudeoil", "crude/co", "原油"}:
        raise ArrivalFileError(where + "商品不是可確認的原油，不能混入赴華原油清單")
    values["Snapshot UTC"] = utc(get("Snapshot UTC")) if "Snapshot UTC" in cols else default_stamp
    if "Cargo ID" not in cols:
        values["Cargo ID"] = get("Trade ID")
    country = norm(get("Destination Country"))
    if country in {"cn", "chn", "中國", "中国"}:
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
        raise ArrivalFileError(where + "無法辨認原油桶數，沒有入庫") from None
    return list(values.values())


def checked_rows(originals, values, header):
    line_no, columns = header
    for line, (raw, cached) in enumerate(zip(originals, values, strict=True), line_no + 1):
        if any(i < len(raw) and str(raw[i]).startswith("=") and (i >= len(cached) or cached[i] is None)
               for i in columns.values()):
            raise ArrivalFileError(f"船貨表第 {line} 行有未計算的公式，未入庫")
        yield cached
