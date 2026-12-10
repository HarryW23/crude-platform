"""IEA 月報（Oil Market Report）官網公開頁：讀頁面下方的「OPEC+ crude oil production」表。

IEA 官網有人機驗證，平台抓不了；每期發佈後在瀏覽器裡打開那一期的報告頁（不用訂閱），
右鍵「另存為」→「網頁，僅 HTML」，在後台導入頁上傳。表的樣子（2026-11 那期；表頭各列從左到右）：

    Sep 2026 Supply | Oct 2026 Supply | Oct 2026 vs Target | Oct 2026 Implied Target¹ | Sustainable Capacity² |
    Eff Spare Cap vs Oct³
    沙特那一行：8.93 | 9.99 | -0.48 | 10.48 | 12.11 | （空）

單位百萬桶/日，讀出來換成千桶/日（和 OPEC 月報、平台的配額參數一致）。讀成一張表（行名帶前綴區分三組），每一行一條序列：
    IEA 產量    兩個月的產量（IEA 自己的估計；和 OPEC 月報的「二手來源」口徑不同，分開存）
    IEA 目標    Implied Target：IEA 算的實際目標，含自願減產和補償減產（和 OPEC+ 新聞稿的配額表口徑不同）
    IEA 產能    Sustainable Capacity：90 天內能達到並維持的產能，記在表裡最新的那個月
「vs Target」「Eff Spare Cap」是前面幾列算出來的，不存。
報告期取頁面上的「Published 13 November 2026」。表的各級合計要和分項對得上（各項四捨五入到 0.01，留誤差），
對不上就整個不導入：多半是頁面沒存全，或者 IEA 改了表的樣子。
"""
from __future__ import annotations

import re
from datetime import date
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

SOURCE = "iea_omr"
CAPTION = re.compile(r"OPEC\+\s+crude\s+oil\s+production", re.I)
PUBLISHED = re.compile(r"Published\s+(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})")
MONTH_COLUMN = re.compile(r"^([A-Za-z]{3,9})\s+(\d{4})\s+(.*)$")
FOOTNOTE = re.compile(r"\s+\d+$")                      # 註腳編號（前面有空格）：「Iran 4」；「Total OPEC-8」的 8 不是
LABEL = {"supply": "iea:supply:", "target": "iea:target:", "capacity": "iea:capacity:"}
SHEET = "IEA OPEC+ 表"
MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"), 1)}
TOLERANCE = 0.065                                      # 百萬桶/日：最多七八項各差 0.005


class IeaOmrError(ValueError):
    pass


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
    found = [rows for caption, rows in parser.tables if CAPTION.search(caption)]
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
    for row in body:
        if not row or not row[0].strip():
            continue
        name = FOOTNOTE.sub("", row[0]).strip()
        values = [_number(cell) for cell in row]
        if name in rows:
            raise IeaOmrError(f"OPEC+ 表裡「{name}」出現了兩次，這個文件沒有導入")
        rows[name] = values
        order.append(name)
    _check(rows, kinds, order)
    months = sorted({month or latest for _, month in kinds.values()})
    grid: list[list] = [[None, *[f"{m:%Y-%m}" for m in months]]]
    for kind in ("supply", "target", "capacity"):
        cols = {(month or latest): i for i, (k, month) in kinds.items() if k == kind}
        for name in order:
            values = [rows[name][cols[m]] if m in cols and cols[m] < len(rows[name]) else None for m in months]
            if all(v is None for v in values):
                continue
            grid.append([LABEL[kind] + name, *[None if v is None else round(v * 1000, 3) for v in values]])
    return {SHEET: grid}


# ------------------------------ 可持續產能 → 參數 ------------------------------

CAPACITY_PARAMS = {"IEA_CAPACITY_SAUDI": "OPEC_CAPACITY_SAUDI", "IEA_CAPACITY_IRAQ": "OPEC_CAPACITY_IRAQ",
                   "IEA_CAPACITY_KUWAIT": "OPEC_CAPACITY_KUWAIT", "IEA_CAPACITY_UAE": "OPEC_CAPACITY_UAE"}
SAME = 0.5                                            # 千桶/日：差這麼一點算沒變（表裡是 0.01 百萬桶/日 = 10 千桶/日）


def capacity_changes(session, observations) -> list[tuple[str, date, float | None, float]]:
    """這一批裡的可持續產能和參數在那個月的值不一樣的：[(參數, 月份, 參數現在的值, IEA 的值)]。沒填過的參數也算。"""
    from ..parameters import effective_versions
    out = []
    latest: dict[str, tuple[date, float]] = {}
    for o in observations:
        if o.series_code in CAPACITY_PARAMS and (o.series_code not in latest or o.obs_date > latest[o.series_code][0]):
            latest[o.series_code] = (o.obs_date, float(o.value))
    for code, (month, value) in sorted(latest.items()):
        key = CAPACITY_PARAMS[code]
        current = [v for v in effective_versions(session, key) if v.valid_from <= month]
        now = current[-1].value if current else None
        if now is None or abs(now - value) >= SAME:
            out.append((key, month, now, value))
    return out


def apply_capacity(session, observations, vintage: date | None, actor: str) -> list[str]:
    """把變了的可持續產能寫成參數的新版本（生效日 = 表裡最新的那個月），回傳給人看的說明。
    撤銷這一批導入不會撤回參數：要在後台參數頁改。"""
    from ..parameters import set_value
    notes = []
    for key, month, now, value in capacity_changes(session, observations):
        set_value(session, key, value, valid_from=month, actor=actor,
                  note=f"IEA 月報 {vintage or ''}（官網公開頁 OPEC+ 表的 Sustainable Capacity）".replace("  ", " "))
        was = "沒有值" if now is None else f"{now:g}"
        notes.append(f"參數 {key}：從 {month:%Y-%m} 起由 {was} 改為 {value:g} 千桶/日"
                     "（撤銷這批導入不會撤回，要在參數頁改）")
    return notes
