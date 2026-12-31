"""IEA 月報（Oil Market Report）：官網公開頁的 HTML，和發佈三個月後公開的完整 PDF。

IEA 官網有人機驗證，平台抓不了，兩種文件都是人在瀏覽器裡存下來、在後台導入頁上傳：
  HTML  每期的報告頁（不用訂閱，發佈當天就有）：右鍵「另存為」→「網頁，僅 HTML」。只有 OPEC+ 表
  PDF   完整月報，發佈三個月後在同一個報告頁上公開（Download PDF）。有 Table 1（全球供需，分季度）和 OPEC+ 表

OPEC+ 表（OPEC+ crude oil production，百萬桶/日，讀出來換成千桶/日）每一行一條序列，行名帶前綴分三組：
    iea:supply:    兩個月的產量（IEA 自己的估計；和 OPEC 月報的「二手來源」口徑不同，分開存）
    iea:target:    Implied Target：IEA 算的實際目標，含自願減產和補償減產（和 OPEC+ 新聞稿的配額表口徑不同）
    iea:capacity:  Sustainable Capacity：90 天內能達到並維持的產能，記在表裡最新的那個月。只從 HTML 讀：
                   PDF 裡各國的產能只有一位小數（12.1，HTML 是 12.11），精度不夠，不存也不拿來改參數
「vs Target」「m-o-m change」「Eff Spare Cap」是前面幾列算出來的，不存；PDF 裡拿它們核對讀出來的數。
各級合計要和分項對得上（各項四捨五入到 0.01，留誤差），對不上就整個不導入。
「OPEC+ 18 in Nov 2022 deal」那一行的國家數各期不同（2026-08 是 17，2026-11 是 18），行名裡的數字去掉。

Table 1（World Oil Supply and Demand，百萬桶/日）只讀兩行：Total Demand、Total Supply，季度列記在季度第一天，
年度列不讀。Total Supply 只有已經過去的季度有數（IEA 不預測 OPEC 的原油產量），後面的季度留空。
核對：Total Demand = Total OECD + Total Non-OECD，Total Supply = Total Non-OPEC + Total OPEC（各差 0.15 以內）。

報告期：HTML 取頁面上的「Published 13 November 2026」，PDF 取第一頁的日期。
"""
from __future__ import annotations

import re
from datetime import date
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

from .. import clock

SOURCE = "iea_omr"
CAPTION = re.compile(r"OPEC\+\s+crude\s+oil\s+production", re.I)
PUBLISHED = re.compile(r"Published\s+(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})")
MONTH_COLUMN = re.compile(r"^([A-Za-z]{3,9})\s+(\d{4})\s+(.*)$")
FOOTNOTE = re.compile(r"\s+\d+$")                      # 註腳編號（前面有空格）：「Iran 4」；「Total OPEC-8」的 8 不是
LABEL = {"supply": "iea:supply:", "target": "iea:target:", "capacity": "iea:capacity:"}
SHEET = "IEA OPEC+ 表"
TABLE1_SHEET = "IEA Table 1"
# 「OPEC+ 18 in Nov 2022 deal」；2023 年以前是「OPEC+ 19 in cut deal」「OPEC+-19 in cut deal」
DEAL_ROW = re.compile(r"^OPEC\+[\s-]+\d+\s+in\s+(?:Nov\s+2022|cut)\s+deal$", re.I)
DEAL_NAME = "OPEC+ in Nov 2022 deal"                   # 行名裡的國家數各期不同，去掉
MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"), 1)}
TOLERANCE = 0.065                                      # 百萬桶/日：最多七八項各差 0.005


class IeaOmrError(ValueError):
    pass


class Table1Missing(IeaOmrError):
    """PDF 裡沒有讀得出來的 Table 1（不是完整月報，或者那一頁是圖片）。"""


def is_omr_page(path: Path) -> bool:
    if path.suffix.lower() not in (".html", ".htm"):
        return False
    try:
        head = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return "Oil Market Report" in head and bool(CAPTION.search(_text(head)))


def _text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
    return " ".join(unescape(re.sub(r"(?s)<[^>]+>", " ", raw)).split())


def publication_date(path: Path) -> date | None:
    """頁面上的「Published 13 November 2026」。"""
    try:
        match = PUBLISHED.search(_text(path.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return None
    if not match or match.group(2).lower() not in MONTHS:
        return None
    try:
        return date(int(match.group(3)), MONTHS[match.group(2).lower()], int(match.group(1)))
    except ValueError:
        return None


class _Tables(HTMLParser):
    """頁面裡的每張表：[[格子文字, …], …]。表格前面最近的一段文字記成表的標題。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[tuple[str, list[list[str]]]] = []
        self._recent: list[str] = []
        self._rows: list[list[str]] | None = None
        self._cell: list[str] | None = None
        self._skip = 0
        self._sup = 0                                  # 上標裡是註腳編號（Iran<sup>4</sup>）：不要

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        elif tag == "sup":
            self._sup += 1
        elif tag == "table":
            self._rows = []
        elif tag == "tr" and self._rows is not None:
            self._rows.append([])
        elif tag in ("td", "th") and self._rows is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip = max(0, self._skip - 1)
        elif tag == "sup":
            self._sup = max(0, self._sup - 1)
        elif tag in ("td", "th") and self._cell is not None and self._rows:
            self._rows[-1].append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "table" and self._rows is not None:
            self.tables.append((" ".join(self._recent[-3:]), [r for r in self._rows if r]))
            self._rows = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._cell is not None:
            if not self._sup:
                self._cell.append(data)
        elif self._rows is None and data.strip():
            self._recent.append(" ".join(data.split()))
            del self._recent[:-6]


def _number(text: str) -> float | None:
    text = text.replace("−", "-").replace(",", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


def _columns(header: list[str]) -> dict[int, tuple[str, date | None]]:
    """表頭 → {列號: (哪一種, 哪個月)}。產能那一列沒寫月份，記成 None（之後放在最新的產量月）。"""
    from .excel import parse_date
    out: dict[int, tuple[str, date | None]] = {}
    for i, cell in enumerate(header):
        text = FOOTNOTE.sub("", cell).strip()
        low = text.lower()
        if low.startswith("sustainable capacity"):
            out[i] = ("capacity", None)
            continue
        match = MONTH_COLUMN.match(text)
        if not match:
            continue
        month = parse_date(f"{match.group(1)} {match.group(2)}")
        rest = match.group(3).strip().lower()
        if month is None:
            continue
        if rest == "supply":
            out[i] = ("supply", month)
        elif rest == "implied target":
            out[i] = ("target", month)
    return out


def _check(rows: dict[str, list[float | None]], kinds: dict[int, tuple[str, date | None]], order: list[str]) -> None:
    """產量各列的合計要和分項對得上：Total OPEC-8 = 上面的國家（阿聯酋在的時候是 OPEC-9，所以按位置取），
    Total OPEC = 它 + 伊朗、利比亞、委內瑞拉，Total Non-OPEC = 中間的國家，Total OPEC+ = 兩個合計。"""
    supply = [i for i, (kind, _) in kinds.items() if kind == "supply"]
    if "Total OPEC-8" not in rows and not any(k.startswith("Total OPEC-") for k in rows):
        raise IeaOmrError("表裡沒有 Total OPEC-8 這一行：IEA 可能改了表的樣子，這個文件沒有導入")
    eight = next(k for k in order if k.startswith("Total OPEC-"))
    if "Total OPEC" not in rows:
        raise IeaOmrError("表裡沒有 Total OPEC 這一行：頁面可能沒存全，或者 IEA 改了表的樣子。這個文件沒有導入")
    members = order[:order.index(eight)]
    non_opec = order[order.index("Total OPEC") + 1:order.index("Total Non-OPEC")] if "Total Non-OPEC" in rows else []
    sums = {eight: members, "Total OPEC": [eight, "Iran", "Libya", "Venezuela"],
            "Total Non-OPEC": non_opec, "Total OPEC+": ["Total OPEC", "Total Non-OPEC"]}
    for total, parts in sums.items():
        if total not in rows or not parts or any(p not in rows for p in parts):
            continue
        for i in supply:
            want, cells = rows[total][i], [rows[p][i] for p in parts]
            got = [v for v in cells if v is not None]
            if want is None or len(got) < len(cells):
                continue
            if abs(want - sum(got)) > TOLERANCE:
                raise IeaOmrError(f"「{total}」對不上：表裡是 {want}，{len(parts)} 項加起來是 {sum(got):.2f}"
                                  f"（{'、'.join(parts[:4])}…）。頁面可能沒存全，這個文件沒有導入")


def read_html(path: Path) -> dict[str, list[list]]:
    """{工作表名: 格子}：一張，第一列是 iea:supply: / iea:target: / iea:capacity: 開頭的行名（序列的別名），
    第一行是月份。只有一個月份的組（目標、產能）在其他月份留空。"""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise IeaOmrError(f"文件打不開：{exc}") from None
    parser = _Tables()
    parser.feed(raw)
    found = [rows for caption, rows in parser.tables if CAPTION.search(caption) and rows]
    if not found:
        raise IeaOmrError("這個網頁裡沒有找到「OPEC+ crude oil production」表。要存的是 IEA 月報某一期的報告頁"
                          "（等表格加載出來再存，保存類型選「網頁，僅 HTML」；存下來沒有表就改選「網頁，全部」）")
    header, *body = found[0]
    kinds = _columns(header)
    if not any(kind == "supply" for kind, _ in kinds.values()):
        raise IeaOmrError("OPEC+ 表的表頭認不出產量那幾列（應該像「Oct 2026 Supply」）："
                          "IEA 可能改了表的樣子，這個文件沒有導入")
    latest = max(m for kind, m in kinds.values() if kind == "supply" and m is not None)
    rows: dict[str, list[float | None]] = {}
    order: list[str] = []
    width = len(header)
    for row in body:
        if not row or not row[0].strip():
            continue
        name = _name(row[0])
        values = [_number(cell) for cell in row]
        if name in rows:
            raise IeaOmrError(f"OPEC+ 表裡「{name}」出現了兩次，這個文件沒有導入")
        rows[name] = values + [None] * (width - len(values))     # 少了幾格的行補空，後面按列號取才不會越界
        order.append(name)
    _check(rows, kinds, order)
    return {SHEET: _grid(rows, order, kinds, latest)}


def _name(label: str) -> str:
    name = FOOTNOTE.sub("", label).strip()
    return DEAL_NAME if DEAL_ROW.match(name) else name


def _grid(rows: dict[str, list[float | None]], order: list[str], kinds: dict[int, tuple[str, date | None]],
          latest: date) -> list[list]:
    months = sorted({month or latest for _, month in kinds.values()})
    grid: list[list] = [[None, *[f"{m:%Y-%m}" for m in months]]]
    for kind in ("supply", "target", "capacity"):
        cols = {(month or latest): i for i, (k, month) in kinds.items() if k == kind}
        if not cols:
            continue
        for name in order:
            values = [rows[name][cols[m]] if m in cols and cols[m] < len(rows[name]) else None for m in months]
            if all(v is None for v in values):
                continue
            grid.append([LABEL[kind] + name, *[None if v is None else round(v * 1000, 3) for v in values]])
    return grid


# ------------------------------ 完整月報 PDF ------------------------------

PDF_MARK = "IEA. All rights reserved"
TABLE1_CAPTION = re.compile(r"^WORLD OIL SUPPLY AND DEMAND\s*$", re.M)
PERIOD = re.compile(r"\d{4}|[1-4]Q\d{2}")
NUM = re.compile(r"-?\d+(?:\.\d+)?")
OPEC_PLUS_PDF = re.compile(r"OPEC\+\s+Crude\s+Oil\s+Production", re.I)
MONTH_YEAR = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s*(\d{4})\b")
TABLE1_TOLERANCE = 0.15
# OPEC+ 表的一行：行名 + 數字。行名可能貼著一位註腳編號（Iran4）；
# 「Total OPEC-8」「OPEC+ 17 in Nov 2022 deal」裡的數字是行名的一部分
ROW_PDF = re.compile(r"^(OPEC\+[\s-]+\d+\s+in\s+(?:Nov\s+2022|cut)\s+deal|[A-Za-z][A-Za-z+\- ]*?(?:-(?:1\d|\d))?)\d?\s+"
                     r"(-?\s*\d.*)$")


def _rejoin(text: str) -> str:
    """抽字有時把行名的首字母單獨拆成一行（2023-11 那期的「A」「zerbaijan 0.49 …」）：接回去。
    只接「單獨一個大寫字母」後面跟著小寫開頭的行，別的不動。"""
    return re.sub(r"(?m)^[ \t]*([A-Z])[ \t]*\n[ \t]*(?=[a-z])", r"\1", text)


def _pdf_pages(path: Path) -> list[str]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    try:
        return [_rejoin(page.extract_text() or "") for page in PdfReader(path).pages]
    except (PdfReadError, OSError, ValueError) as exc:
        raise IeaOmrError(f"PDF 打不開：{exc}") from None


def is_omr_pdf(path: Path) -> bool:
    """IEA 月報的 PDF：前幾頁的頁眉寫著 Oil Market Report 和 IEA. All rights reserved。"""
    if path.suffix.lower() != ".pdf":
        return False
    from pypdf import PdfReader
    try:
        head = " ".join((page.extract_text() or "") for page in PdfReader(path).pages[:4])
    except Exception:                                  # 打不開的 PDF 不是這裡要管的：交給後面報錯
        return False
    return "Oil Market Report" in head and PDF_MARK in head


# 行名後面隔着空格的一位註腳編號（「Iran 4 2.30 …」）：後面跟着帶小數的數。
# 名字不能叫 FOOTNOTE：文件開頭已經有一個（HTML 版去掉表頭、行名末尾註腳用的），同名會把它蓋掉
PDF_FOOTNOTE = re.compile(r"^\d\s+(?=-?\s*\d+\.\d)")


def _joined(text: str) -> str:
    """PDF 抽字會把負號、小數拆開（「- 0.01」「1. 95」「0 .4」）：先接回去，再去掉開頭的註腳編號
    （順序不能反：「4 2. 30」要先把 2. 30 接成 2.30，才認得出前面的 4 是註腳）。"""
    text = re.sub(r"(?<![\d.])-\s+(?=\d)", "-", text.strip())
    text = re.sub(r"(\d)\.\s+(\d)", r"\1.\2", text)
    text = re.sub(r"(\d)\s+\.(\d)", r"\1.\2", text)
    return PDF_FOOTNOTE.sub("", text)


def _numbers(text: str) -> list[float | None]:
    """一行裡的數字（見 _joined）；n/a 記成 None。開頭單獨一位、不帶小數的數字是行名的註腳編號，不是數據：去掉。"""
    text = _joined(text)
    out: list[float | None] = []
    for token in text.split():
        if token.lower() == "n/a":
            out.append(None)
        elif NUM.fullmatch(token):
            out.append(float(token))
        else:
            return []                                  # 夾著別的字：不是數據行
    return out


def _table1(pages: list[str]) -> list[list]:
    for n, text in enumerate(pages, 1):
        if not TABLE1_CAPTION.search(text) or "CHANGES FROM LAST MONTH" in text.upper():
            continue
        where = f"第 {n} 頁的 Table 1"
        lines = [line.strip() for line in text.splitlines()]
        # 抽字會把季度拆開（2026-05 那期的表頭是「1Q 24」）：先接回去
        heads = (re.sub(r"\b([1-4]Q)\s+(\d{2})\b", r"\1\2", line).split() for line in lines)
        header = next((h for h in heads if len(h) >= 8 and all(PERIOD.fullmatch(t) for t in h)), None)
        if header is None:
            raise IeaOmrError(f"{where}：找不到年度 / 季度的表頭（2025、1Q26 …）。這個文件沒有導入")
        found: dict[str, list[float | None]] = {}
        section = ""
        for line in lines:
            if re.sub(r"\d$", "", line) in ("OECD DEMAND", "NON-OECD DEMAND", "OECD SUPPLY", "NON-OECD SUPPLY", "OPEC"):
                section = line
                continue
            # 2024 年初以前「Total Non-OPEC」寫成「Total Non-OPEC Supply」，「OPEC」小標題後面貼著註腳編號
            match = re.match(r"^(Total (?:Demand|Supply|OECD|Non-OECD|Non-OPEC|OPEC))(?: Supply| Crude)?\d?\s+(.*)$",
                             line)                     # 2024-03 那期抽出來是「Total Supply Crude 94.1 …」
            if not match:
                continue
            values = _numbers(match.group(2))
            if not values:
                continue
            key = match.group(1)
            if key in ("Total OECD", "Total Non-OECD"):
                key += " demand" if "DEMAND" in section else " supply"
            found.setdefault(key, values)
        for key in ("Total Demand", "Total Supply"):
            if key not in found:
                raise IeaOmrError(f"{where}：沒找到 {key} 這一行。這個文件沒有導入")
        demand, supply = found["Total Demand"], found["Total Supply"]
        if len(demand) != len(header):
            raise IeaOmrError(f"{where}：Total Demand 有 {len(demand)} 個數，表頭有 {len(header)} 列，對不上。"
                              "這個文件沒有導入")
        if not 0 < len(supply) <= len(header):
            raise IeaOmrError(f"{where}：Total Supply 有 {len(supply)} 個數，表頭有 {len(header)} 列，對不上。"
                              "這個文件沒有導入")
        for total, parts in (("Total Demand", ("Total OECD demand", "Total Non-OECD demand")),
                             ("Total Supply", ("Total Non-OPEC", "Total OPEC"))):
            if any(part not in found for part in parts):
                raise IeaOmrError(f"{where}：沒找到 {'、'.join(parts)}，{total} 沒法核對。這個文件沒有導入")
            for i, want in enumerate(found[total]):
                got = [found[part][i] if i < len(found[part]) else None for part in parts]
                if want is None or any(v is None for v in got):
                    continue
                if abs(want - sum(v for v in got if v is not None)) > TABLE1_TOLERANCE:
                    raise IeaOmrError(f"{where}：{header[i]} 的 {total} 是 {want}，{' + '.join(parts)} 是 "
                                      f"{sum(v for v in got if v is not None):.1f}，對不上。這個文件沒有導入")
        pad: list[float | None] = [None] * (len(header) - len(supply))
        return [[None, *header], ["iea:table1:Total Demand", *demand], ["iea:table1:Total Supply", *supply, *pad]]
    raise Table1Missing("這個 PDF 裡沒有找到 Table 1（WORLD OIL SUPPLY AND DEMAND）。要的是 IEA 月報的完整 PDF"
                      "（報告頁上的 Download PDF，發佈三個月後公開）")


def _opec_plus_pdf(pages: list[str]) -> list[list] | None:
    """正文裡的 OPEC+ 表。每行前兩個數是兩個月的產量；數夠多的行（產量、產量、環比、比目標、目標、產能…）還有目標。
    用表裡自己的列核對：後一個月 − 前一個月 = 環比，產量 − 目標 = 比目標。這一期沒有這張表回 None。"""
    from .excel import parse_date
    for n, text in enumerate(pages, 1):
        if not OPEC_PLUS_PDF.search(text) or "Sustainable" not in text:
            continue
        where = f"第 {n} 頁的 OPEC+ 表"
        lines = [line.strip() for line in text.splitlines()]
        start = next((i for i, line in enumerate(lines)
                      if "Sustainable" in line and len(MONTH_YEAR.findall(line)) >= 2), None)
        if start is None:
            # 這一頁只是提到了 OPEC+ 產量、另有一張帶 Sustainable 的小表（2022-02 那期第 19 頁的閒置產能表）：
            # 不是要找的那張，往後翻
            continue
        months = [parse_date(f"{m} {y}") for m, y in MONTH_YEAR.findall(lines[start])[:2]]
        if months[0] is None or months[1] is None or months[0] >= months[1]:
            raise IeaOmrError(f"{where}：表頭裡的兩個月份認不出來。這個文件沒有導入")
        # 2026-02 那期起多了一列環比（m-o-m change）：產量、產量、[環比、] 比目標、目標、產能、閒置產能
        with_mom = "m-o-m" in "".join(lines[start:start + 2]).replace(" ", "").lower()
        extra = 1 if with_mom else 0
        # 2022 年的版式：產量、產量、執行率（%）、目標、產能、閒置產能、年均、同比。沒有「比目標」那一列
        with_compliance = "compliance" in "".join(lines[start:start + 2]).lower()
        rows: dict[str, list[float | None]] = {}
        order: list[str] = []
        odd: list[str] = []
        for line in lines[start + 1:]:
            match = ROW_PDF.match(line)
            if not match:
                if order and "Total OPEC+" in rows:
                    break
                continue
            # 執行率那一格也可能被拆成「- 135%」、前面的數拆成「0. 19」：和數字一樣先接回去、去掉註腳，再數第幾格帶 %
            raw = _joined(match.group(2)).split()
            values = _numbers(match.group(2).replace("%", ""))
            name = _name(match.group(1))
            if len(values) < 3 or values[0] is None or values[1] is None or name in rows:
                continue
            if with_mom and values[2] is not None and abs(values[1] - values[0] - values[2]) > 0.0151:
                raise IeaOmrError(f"{where}：「{name}」兩個月的產量差和表裡的環比對不上（{values[0]}、{values[1]}、"
                                  f"{values[2]}）。這個文件沒有導入")
            # 合計行的「vs Target」只算有目標的國家（不含墨西哥等），產能的小數位也不一樣：合計行只讀產量和目標
            single = not name.startswith("Total") and name != DEAL_NAME
            target = capacity = None
            if with_compliance:
                if len(raw) > 2 and raw[2].endswith("%") and len(values) >= 5:     # 有執行率的行才有目標
                    target, capacity = values[3], values[4] if single else None
            elif len(values) >= 5 + extra:               # 有目標的行至少還有產能一列；沒目標的行（伊朗等）數少
                versus, goal = values[2 + extra:4 + extra]
                if versus is not None and goal is not None:
                    if single and abs(values[1] - goal - versus) > 0.0151:
                        if len(values) >= 6 + extra:     # 各列都在的行對不上：表讀錯了
                            raise IeaOmrError(f"{where}：「{name}」的產量 − 目標和表裡的「vs Target」對不上。"
                                              "這個文件沒有導入")
                        # 少一格的行：墨西哥有名義目標但不考核，「比目標」那一格是空的，後面的數往前挪了。只讀產量
                        odd.append(name)
                    else:
                        # 可持續產能：PDF 上只有一位小數，報告頁 HTML 是兩位；同一期兩個都傳時以 HTML 的為準
                        # （見 drop_known_capacity）。阿聯酋退出前的產能只有這裡有
                        target, capacity = goal, values[4 + extra] if single else None
            rows[name] = [None, values[0], values[1], target, capacity]
            order.append(name)
        if len(odd) > 2:                                 # 一兩行是墨西哥那種情況；多了就是表的列變了
            raise IeaOmrError(f"{where}：{'、'.join(odd[:4])} 等 {len(odd)} 行的產量 − 目標"
                              "和表裡的「vs Target」對不上，"
                              "IEA 可能改了表的列。這個文件沒有導入")
        if "Total OPEC+" not in rows or len(order) < 15:
            raise IeaOmrError(f"{where}：只讀出 {len(order)} 行，表不完整。這個文件沒有導入")
        kinds: dict[int, tuple[str, date | None]] = {1: ("supply", months[0]), 2: ("supply", months[1]),
                                                     3: ("target", months[1]), 4: ("capacity", months[1])}
        _check(rows, kinds, order)
        return _grid(rows, order, kinds, months[1])
    return None


def read_pdf(path: Path) -> dict[str, list[list]]:
    """{工作表名: 格子}：Table 1（全球需求、供應，分季度）和 OPEC+ 表（產量、目標）。"""
    from . import iea_tables
    pages = _pdf_pages(path)
    out: dict[str, list[list]] = {}
    table1: list[list] | None = None
    missing: Table1Missing | None = None
    try:
        table1 = _table1(pages)
        out[TABLE1_SHEET] = table1
    except Table1Missing as exc:
        # 2022-08 那期的更正版（Corrigendum）：Table 1 那一頁是貼上去的圖片，沒有文字。別的表照常讀，
        # 這一期沒有全球需求、供應（導入預覽裡會說明）；一張表都讀不出來才算不是完整月報
        missing = exc
    opec_plus = _opec_plus_pdf(pages)
    if opec_plus is not None:
        out[SHEET] = opec_plus
    try:
        more = iea_tables.read_all(pages)              # 後面的統計表：有哪張讀哪張
    except iea_tables.TableError as exc:
        raise IeaOmrError(str(exc)) from None
    # Table 1 的全球供應只到已經過去的季度；Table 1b（2026-05 那期起）有以後各季度的：補上
    if missing is not None and opec_plus is None and not more:
        raise missing
    forecast = next((row for row in more.get("IEA Table 1b", [])[1:] if row[0] == "IEA_WORLD_SUPPLY_FC"), None)
    if forecast is not None and table1 is not None:
        by_period = dict(zip(more["IEA Table 1b"][0][1:], forecast[1:], strict=True))
        supply = table1[2]
        for i, period in enumerate(table1[0][1:], 1):
            if supply[i] is None and by_period.get(period) is not None:
                supply[i] = by_period[period]
    return {**out, **more}


# ------------------------------ 可持續產能 → 參數 ------------------------------

CAPACITY_PARAMS = {"IEA_CAPACITY_SAUDI": "OPEC_CAPACITY_SAUDI", "IEA_CAPACITY_IRAQ": "OPEC_CAPACITY_IRAQ",
                   "IEA_CAPACITY_KUWAIT": "OPEC_CAPACITY_KUWAIT", "IEA_CAPACITY_UAE": "OPEC_CAPACITY_UAE"}
SAME = 0.5                # 千桶/日：差這麼一點算沒變（表裡是 0.01 百萬桶/日 = 10 千桶/日）
PDF_STEP = 100.0          # 千桶/日：PDF 上的產能只印一位小數（百萬桶/日）


def date_from_filename(name: str) -> date | None:
    """IEA 自己起的文件名裡的發佈日期（12AUG2026_OilMarketReport.pdf、11SEPT2025_…）：封面讀不出日期時用。"""
    match = re.search(r"(?<!\d)(\d{1,2})[\s_-]*([A-Za-z]{3,9})[\s_-]*(20\d{2})(?!\d)", name)
    if not match:
        return None
    month = next((n for m, n in MONTHS.items() if m.startswith(match.group(2).lower()[:3])), None)
    try:
        return date(int(match.group(3)), month, int(match.group(1))) if month else None
    except ValueError:
        return None


def _capacity_points(session, observations=(),
                     vintage: date | None = None) -> dict[str, dict[date, tuple[date, float]]]:
    """四條可持續產能序列每個月該取的值和它出自哪一期報告：{序列: {月份: (報告期, 值)}}，取報告期最新的那一期。
    observations 是還沒入庫的一批（預覽用）：它的報告期不比庫裡那個月最新的一期舊，才用它的。"""
    from sqlalchemy import select

    from ..models import ObservationVintage
    newest: dict[str, dict[date, tuple[date, float]]] = {}
    # 只看 IEA 月報這個數據源記下的：演示數據、手動錄入的同名序列不能拿來改產能參數
    for row in session.scalars(select(ObservationVintage).where(
            ObservationVintage.series_code.in_(CAPACITY_PARAMS), ObservationVintage.source_code == SOURCE)):
        months = newest.setdefault(row.series_code, {})
        if row.obs_date not in months or row.vintage > months[row.obs_date][0]:
            months[row.obs_date] = (row.vintage, row.value)
    for o in observations:
        if o.series_code not in CAPACITY_PARAMS:
            continue
        issue = o.vintage or vintage or clock.fixed_day() or date.today()
        months = newest.setdefault(o.series_code, {})
        if o.obs_date not in months or issue >= months[o.obs_date][0]:
            months[o.obs_date] = (issue, float(o.value))
    return newest


def drop_known_capacity(session, observations: list, vintage: date | None) -> list:
    """PDF 裡的可持續產能只有一位小數：同一期的報告頁 HTML 已經導過（兩位小數）時，不拿 PDF 的去蓋。
    反過來先傳 PDF 再傳 HTML，HTML 會更正同一期的數。所以兩種順序最後留下的都是 HTML 的。"""
    from sqlalchemy import select

    from ..models import ObservationVintage
    known = set(session.execute(select(ObservationVintage.series_code, ObservationVintage.obs_date).where(
        ObservationVintage.series_code.like("IEA_CAPACITY_%"), ObservationVintage.vintage == vintage,
        ObservationVintage.source_code == SOURCE)).all())
    return [o for o in observations if (o.series_code, o.obs_date) not in known]


def capacity_plan(session, observations=(),
                  vintage: date | None = None) -> list[tuple[str, date, float | None, float, date]]:
    """參數要怎麼改才和 IEA 各月的可持續產能一致：[(參數, 從哪個月起, 現在的值, IEA 的值, 出自哪一期報告)]。

    每次都把有數的月份從早到晚全部對一遍，不是只看這一批：所以結果和報告的上傳順序無關。
    後補一期舊報告、它那個月的產能和當時生效的參數不一樣，就從那個月起加一個版本；
    之後的月份接著對，已經按更新的報告設過的版本照舊生效，不會被舊報告的數蓋掉。
    """
    from ..parameters import effective_versions
    plan = []
    for code, months in sorted(_capacity_points(session, observations, vintage).items()):
        key = CAPACITY_PARAMS[code]
        versions = {v.valid_from: v.value for v in effective_versions(session, key)}
        # 起點是有 IEA 數據之前就生效的值（配置裡的初值或人手填的），沒有就從第一個月的數開始
        before = [versions[d] for d in sorted(versions) if d < min(months)]
        target: float | None = before[-1] if before else None
        for month in sorted(months):
            issue, value = months[month]
            # 參數該是多少只由這條產能序列決定（target），和庫裡已有哪些版本無關：這樣和上傳順序無關。
            # 整百的數可能來自 PDF（只印一位小數，12.11 印成 12.1）：和前一個月的取值差不到一個刻度就沿用前一個月的，
            # 否則真值在 4.85 上下的會在 4.8、4.9 之間來回跳，參數跟著改，都是四捨五入，不是 IEA 改了估計
            if target is None or abs(target - value) >= (PDF_STEP if value % PDF_STEP == 0 else SAME):
                target = value
            current = [versions[d] for d in sorted(versions) if d <= month]
            now = current[-1] if current else None
            if now is None or abs(now - target) >= SAME:
                plan.append((key, month, now, target, issue))
                versions[month] = target
    return plan


def apply_capacity(session, actor: str) -> list[str]:
    """入庫之後，把參數改到和 IEA 各月的可持續產能一致（見 capacity_plan），回傳給人看的說明。
    撤銷這一批導入不會撤回參數：要在後台參數頁改。"""
    from ..parameters import set_value
    session.flush()
    notes = []
    for key, month, now, value, issue in capacity_plan(session):
        set_value(session, key, value, valid_from=month, actor=actor,
                  note=f"IEA 月報 {issue}（官網公開頁 OPEC+ 表的 Sustainable Capacity）")
        was = "沒有值" if now is None else f"{now:g}"
        notes.append(f"參數 {key}：從 {month:%Y-%m} 起由 {was} 改為 {value:g} 千桶/日"
                     f"（IEA {issue} 那期的可持續產能；撤銷這批導入不會撤回，要在參數頁改）")
    return notes
