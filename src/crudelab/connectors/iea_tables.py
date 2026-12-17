"""IEA 月報完整 PDF 後面的統計表：通用的「行名 + 一排數字」讀法（connectors/iea_omr.py 的 read_pdf 用）。

每張表在 TABLES 裡登記：怎麼認出那一頁、要哪些行、對應哪條序列、拿什麼核對。讀出來按頻率分成幾張工作表
（季度列的表頭是 1Q26，月度列是 2026-05；年度列不讀），行名直接寫序列代碼，導入時按代碼認。

PDF 抽出來的文字有這些毛病，這裡統一處理：
  - 表頭的期間被拆開（1Q 26、Fe b 26、Jun2026³）：去掉空格再按樣子切
  - 數字被拆開（25. 1、0 .4、- 0.01）：接回去
  - 行名後面貼著註腳編號（Total5、Americas1、Europe 52）：比對行名時去掉全部數字和空格
同名的行靠它上面最近的一個小標題分辨（OECD DEMAND 下的 Americas 和 NON-OECD DEMAND 下的 Americas）；
同一個小標題下又重名的（Table 4 的商業庫存和政府庫存都分 OECD Americas / Crude），第二次出現的記成「行名#2」。

數字個數和表頭對不上的行：partial="left" 的表（Table 1：以後的季度沒有 OPEC 的數）靠左對齊，其餘的表跳過那一行
（Table 3 的 OPEC 各國只有幾個數，分不清是哪幾列）。
表找不到、表頭認不出：跳過那張表（舊報告和刪節版本來就沒有）。找到了但合計對不上：報錯，整個文件不導入。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MON = "|".join(m.capitalize() for m in MONTHS)
# 順序要緊：四位年份的季度（3Q2025，Table 4 的庫存變化列）先於兩位的；月份先於單獨的年份
PERIOD = re.compile(rf"([1-4]Q20\d\d)|([1-4]Q\d\d)|((?:{_MON})[a-z]*-?(?:20)?\d\d)|(20\d\d)")
NUMBER = re.compile(r"-?\d+(?:\.\d+)?%?")


class TableError(ValueError):
    pass


@dataclass
class Table:
    key: str  # 工作表名的一部分
    caption: str  # 認出那一頁的正則（多行模式）
    rows: dict[tuple[str, str], str]  # (小標題, 行名) → 序列代碼；兩者都是歸一後的（見 norm）
    freq: str = "Q"  # 要哪種列：Q 季度 / M 月度
    partial: str = "skip"  # 數字比表頭少的行：left = 靠左對齊，skip = 不要
    scale: float = 1.0
    sections: bool = True  # 用不用小標題分辨同名的行
    exclude: str | None = None  # 頁面上有這個正則就不是這張表（Table 1a 的標題裡也有 Table 1 的字樣）
    stop: str | None = None  # 讀到這一行（歸一後以它開頭）就停：後面是同樣行名的另一塊（Table 2 的變化量）
    checks: list[tuple[str, tuple[str, ...], float]] = field(default_factory=list)  # 合計 = 幾項之和（誤差）


def norm(text: str) -> str:
    """行名、小標題的比對寫法：只留字母和少數符號，小寫。註腳編號、空格、冒號都去掉。"""
    return re.sub(r"[^a-z+&/()-]", "", text.lower().replace("ü", "u"))


def numbers(text: str) -> list[float | None] | None:
    """一段文字裡的數字；n/a、- 記成 None。夾著別的字就不是數據（回 None）。"""
    text = re.sub(r"(?<![\d.])-\s+(?=\d)", "-", text)  # 「- 0.01」
    text = re.sub(r"(\d)\s*\.\s+(\d)", r"\1.\2", text)  # 「25. 1」
    text = re.sub(r"(\d)\s+\.(\d)", r"\1.\2", text)  # 「0 .4」
    out: list[float | None] = []
    for token in text.replace(",", "").split():
        if token.lower() in ("n/a", "-", "na", ".."):
            out.append(None)
        elif NUMBER.fullmatch(token):
            out.append(float(token.rstrip("%")))
        else:
            return None
    return out


def _period_of(match: re.Match) -> tuple[str, str]:
    long_quarter, quarter, month, year = match.groups()
    if long_quarter:
        return ("X", long_quarter)
    if quarter:
        return ("Q", quarter)
    if month:
        name, digits = month[:3].lower(), re.sub(r"\D", "", month)
        return ("M", f"20{digits[-2:]}-{MONTHS.index(name) + 1:02d}")
    return ("Y", year)


def periods(line: str) -> list[tuple[str, str]] | None:
    """表頭那一行 → [(種類, 標準寫法)]：("Q", "1Q26")、("M", "2026-05")、("Y", "2025")、("X", …) 是不要的列。
    不是表頭回 None。前面可以有「$/bbl」「mb/d」這樣的單位。"""
    body = re.sub(r"^\s*(\$/bbl|mb/d)", "", line)
    tokens = [re.sub(r"[^A-Za-z0-9-]", "", t) for t in body.split()]
    if len(tokens) >= 5 and all(PERIOD.fullmatch(t) for t in tokens):
        # 每一格本來就分得開（2019 1Q20 … 4Q20 2020）：逐格認。擠在一起認的話「4Q20 2020」會被看成 4Q2020 + 20
        squeezed_tokens: list[str] | None = tokens
    else:
        squeezed_tokens = None
    squeezed = re.sub(r"[^A-Za-z0-9-]", "", body)
    out, pos = [], 0
    if squeezed_tokens is not None:
        for token in squeezed_tokens:
            match = PERIOD.fullmatch(token)
            assert match is not None
            out.append(_period_of(match))
        return out
    for match in PERIOD.finditer(squeezed):
        if match.start() != pos:
            return None
        pos = match.end()
        out.append(_period_of(match))
        if pos < len(squeezed) and squeezed[pos].isdigit() and not PERIOD.match(squeezed, pos):
            pos += 1  # 月份後面的註腳編號（Jun2026³ 抽成 Jun20263）
    return out if pos == len(squeezed) and len(out) >= 5 else None


def read_table(table: Table, pages: list[str]) -> dict[str, dict[str, float]] | None:
    """{序列代碼: {期間: 值}}。這份報告裡沒有這張表、表頭認不出來時回 None。"""
    for n, text in enumerate(pages, 1):
        if not re.search(table.caption, text, re.M) or (table.exclude and re.search(table.exclude, text, re.M)):
            continue
        lines = [line.strip() for line in text.splitlines()]
        # 表頭從表的標題那一行往後找：正文頁上標題前面還有圖的座標軸（Jan-21 Jan-22 …），樣子也像表頭
        top = next((i for i, line in enumerate(lines) if re.search(table.caption, line)), 0)
        start = next((i for i in range(top, len(lines)) if periods(lines[i])), None)
        if start is None:           # 2024 年初以前的版式：大寫的標題印在表的下面
            start = next((i for i in range(top) if periods(lines[i])), None)
        if start is None:
            continue
        header = periods(lines[start]) or []
        found: dict[str, dict[str, float]] = {}
        seen: dict[tuple[str, str], int] = {}
        section = ""
        for line in lines[start + 1 :]:
            match = re.match(r"^(.*?[A-Za-z)&:+.]\d?)\s+(-?\s*[\d.].*|(?i:n/a).*)$", line)
            values = numbers(match.group(2)) if match else None
            label = norm(match.group(1) if match and values is not None else line)
            if table.stop and label.startswith(table.stop):
                break
            if values is None:
                if label and table.sections:
                    section = label
                continue
            if len(values) == len(header) + 1 and values[0] is not None and values[0] == int(values[0]):
                values = values[1:]  # 「Europe 52」：5 是行名的一部分
            where = section if table.sections else ""
            seen[where, label] = seen.get((where, label), 0) + 1  # 同一個小標題下第二次出現的同名行記成「行名#2」
            if seen[where, label] > 1:
                label = f"{label}#{seen[where, label]}"
            code = table.rows.get((where, label))
            if code is None or code in found:
                continue
            if len(values) != len(header) and not (table.partial == "left" and 0 < len(values) < len(header)):
                continue
            found[code] = {
                period: round(value * table.scale, 6)
                for (kind, period), value in zip(header, values, strict=False)
                if kind == table.freq and value is not None
            }
        if not found:
            continue
        for total, parts, tolerance in table.checks:
            if total not in found or any(part not in found for part in parts):
                continue
            for period, want in found[total].items():
                got = [found[part].get(period) for part in parts]
                if any(v is None for v in got):
                    continue
                if abs(want - sum(v for v in got if v is not None)) > tolerance * table.scale:
                    raise TableError(
                        f"第 {n} 頁的 {table.key}：{period} 的 {total} 是 {want:g}，"
                        f"{' + '.join(parts)} 是 {sum(v for v in got if v is not None):g}，對不上。"
                        "這個文件沒有導入"
                    )
        return found
    return None


# ------------------------------ Table 18：俄羅斯石油出口（一行一個月，一列一個去向） ------------------------------

RUSSIA_COLUMNS = (
    "IEA_RU_EXP_EU",
    "IEA_RU_EXP_UKUS",
    "IEA_RU_EXP_TURKIYE",
    "IEA_RU_EXP_CHINA",
    "IEA_RU_EXP_INDIA",
    "IEA_RU_EXP_OECD_ASIA",
    "IEA_RU_EXP_MIDEAST",
    "IEA_RU_EXP_AFRICA",
    "IEA_RU_EXP_LATAM",
    "IEA_RU_EXP_OTHER",
    "IEA_RU_EXP_UNKNOWN",
    "IEA_RU_EXP_TOTAL",
    "IEA_RU_EXP_CRUDE",
    "IEA_RU_EXP_PRODUCTS",
    "IEA_RU_EXP_REVENUE",
)
RUSSIA_HEADER = re.compile(
    r"^EU\nUK\+US\nT.rkiye\nChina\nIndia\nOECD Asia\nMiddle East\nAfrica\n(?:L\.|Latin )America\nOther\nUnknown\n"
    r"Total\nCrude\nProducts$",
    re.M,
)
PAGE_DATE = re.compile(rf"(?i)page\s*\|\s*\d+\s+\d{{1,2}}\s+({_MON})[a-z]*\s+(20\d\d)")
RUSSIA_ROW = re.compile(rf"^({_MON})[a-z]*\s+(20\d\d)\s+(.*)$")


def read_russia(pages: list[str]) -> dict[str, dict[str, float]] | None:
    """Table 18 的月度行：去向 11 列 + 合計、原油、成品油（百萬桶/日）+ 出口收入（十億美元）。
    核對：合計 = 原油 + 成品油。表頭一格一行、次序固定；列數不是 15 就不讀（IEA 改了表）。"""
    for n, text in enumerate(pages, 1):
        # 2025 年起是後面的 Table 18；之前（2024 年起）同一張表印在正文的供應一章裡，沒有表號。
        # 認表頭：一格一行，次序固定（EU、UK+US、Türkiye、China、India … Unknown、Total、Crude、Products）
        cells = [line.strip() for line in text.splitlines()]
        if not RUSSIA_HEADER.search("\n".join(cells)):
            continue
        found: dict[str, dict[str, float]] = {code: {} for code in RUSSIA_COLUMNS}
        for line in text.splitlines():
            match = RUSSIA_ROW.match(line.strip())
            values = numbers(match.group(3)) if match else None
            if match is None or values is None or len(values) != len(RUSSIA_COLUMNS):
                continue
            period = f"{match.group(2)}-{MONTHS.index(match.group(1).lower()) + 1:02d}"
            total, crude, products = values[11], values[12], values[13]
            if None not in (total, crude, products) and abs(total - crude - products) > 0.16:  # type: ignore[operator]
                raise TableError(
                    f"第 {n} 頁的 Table 18：{period} 的合計 {total} ≠ 原油 {crude} + 成品油 {products}。"
                    "這個文件沒有導入"
                )
            for code, value in zip(RUSSIA_COLUMNS, values, strict=True):
                if value is not None and code in SERIES:
                    found[code][period] = value
        if any(found.values()):
            latest = max(period for points in found.values() for period in points)
            issued = PAGE_DATE.search(text)
            if issued:
                # 這張表到發佈月的前一個月為止。對不上就是月份標籤印錯了：2025-03 那期整張表的標籤早了一個月
                # （最後一行寫 Jan 2025，數字其實是 2 月的，和正文、和之後各期都對得上）。這一期的這張表不讀，
                # 那幾個月的數之後的報告裡還有
                year, month = int(issued.group(2)), MONTHS.index(issued.group(1)[:3].lower()) + 1
                expected = f"{year - (month == 1)}-{(month - 2) % 12 + 1:02d}"
                if latest != expected:
                    return None
            return {code: points for code, points in found.items() if points}
    return None


def grids(tables: dict[str, tuple[str, dict[str, dict[str, float]]]]) -> dict[str, list[list]]:
    """{表名: (頻率, {代碼: {期間: 值}})} → {工作表名: 格子}。季度的期間按年、季排，月度的按字面排。"""

    def order(period: str) -> tuple:
        return (period[2:], period[0]) if "Q" in period else (period,)

    out: dict[str, list[list]] = {}
    for name, (_, found) in tables.items():
        columns = sorted({p for points in found.values() for p in points}, key=order)
        if len(columns) < 2:
            continue  # 一般表格識別至少要兩個日期列
        out[name] = [[None, *columns], *[[code, *[points.get(c) for c in columns]] for code, points in found.items()]]
    return out


def month_start(period: str) -> date:
    return date(int(period[:4]), int(period[5:7]), 1)


# ------------------------------ 各張表：要哪些行 → 哪條序列 ------------------------------
# 序列的定義在 config/master/series/iea_tables.yaml（由 SERIES 生成，測試核對兩邊一致）。代碼前綴：
#   IEA_DEM_ 需求  IEA_SUP_ 供應（Table 1 口徑：OPEC / 非 OPEC）  IEA_STKCH_ 庫存變化
#   IEA_FC_CRUDE_ OPEC+ 各國原油（季度，含預測）
#   IEA_PROD_ 各國石油產量（月度，含凝析油和 NGL）  IEA_STK_ OECD 商業庫存  IEA_GSTK_ OECD 政府庫存
#   IEA_RUNS_ 煉廠原油加工量  IEA_MARGIN_ 煉油毛利指標  IEA_RU_EXP_ 俄羅斯石油出口

SERIES: dict[str, tuple[str, str, str, str]] = {}  # 代碼 → (中文名, 單位, 頻率, 類型)


def _add(code: str, name: str, unit: str = "mb/d", freq: str = "quarterly", kind: str = "flow") -> str:
    SERIES[code] = (name, unit, freq, kind)
    return code


_REGIONS = {"americas": ("AMERICAS", "美洲"), "europe": ("EUROPE", "歐洲"), "asiaoceania": ("ASIA", "亞洲大洋洲")}
_NON_OECD = {
    "eurasia": ("EURASIA", "歐亞（前蘇聯）"),
    "europe": ("NONOECD_EUROPE", "非 OECD 歐洲"),
    "china": ("CHINA", "中國"),
    "otherasia": ("OTHER_ASIA", "亞洲其他"),
    "latinamerica": ("LATAM", "拉丁美洲"),
    "middleeast": ("MIDEAST", "中東"),
    "africa": ("AFRICA", "非洲"),
}

_t1: dict[tuple[str, str], str] = {}
for _key, (_c, _n) in _REGIONS.items():
    _t1["oecddemand", _key] = _add(f"IEA_DEM_OECD_{_c}", f"OECD {_n}石油需求（IEA）")
    _t1["oecdsupply", _key] = _add(f"IEA_SUP_OECD_{_c}", f"OECD {_n}石油供應（IEA）")
_t1["oecddemand", "totaloecd"] = _add("IEA_DEM_OECD", "OECD 石油需求（IEA）")
_t1["oecdsupply", "totaloecd"] = _add("IEA_SUP_OECD", "OECD 石油供應（IEA）")
for _key, (_c, _n) in _NON_OECD.items():
    if _key != "china":  # 中國需求用 Table 2 的（兩位小數）
        _t1["non-oecddemand", _key] = _add(f"IEA_DEM_{_c}", f"{_n}石油需求（IEA）")
    _t1["non-oecdsupply", _key] = _add(f"IEA_SUP_{_c}", f"{_n}石油供應（IEA，不含 OPEC 成員）")
_t1["non-oecddemand", "totalnon-oecd"] = _add("IEA_DEM_NONOECD", "非 OECD 石油需求（IEA）")
_t1["non-oecdsupply", "totalnon-oecd"] = _add("IEA_SUP_NONOECD", "非 OECD 石油供應（IEA，不含 OPEC 成員）")
_t1["non-oecdsupply", "processinggains"] = _add("IEA_SUP_PROCESSING_GAINS", "煉廠加工增益（IEA）")
_t1["non-oecdsupply", "globalbiofuels"] = _add("IEA_SUP_BIOFUELS", "全球生物燃料產量（IEA）")
_t1["non-oecdsupply", "totalnon-opec"] = _add("IEA_SUP_NON_OPEC", "非 OPEC 石油供應（IEA）")
_t1["opec", "crude"] = _add("IEA_SUP_OPEC_CRUDE", "OPEC 原油產量（IEA，季度）")
_t1["opec", "ngls"] = _add("IEA_SUP_OPEC_NGL", "OPEC NGL 產量（IEA）")
_t1["opec", "totalopec"] = _add("IEA_SUP_OPEC", "OPEC 石油供應（IEA）")
# 2024 年初以前的行名：FSU（後來叫 Eurasia）、非 OECD 的 Americas（後來叫 Latin America）、Total Non-OPEC Supply
for _side in ("demand", "supply"):
    _t1[f"non-oecd{_side}", "fsu"] = _t1[f"non-oecd{_side}", "eurasia"]
    _t1[f"non-oecd{_side}", "americas"] = _t1[f"non-oecd{_side}", "latinamerica"]
_t1["non-oecdsupply", "totalnon-opecsupply"] = _t1["non-oecdsupply", "totalnon-opec"]
_t1["reportedoecd", "industry"] = _add("IEA_STKCH_OECD_INDUSTRY", "OECD 商業庫存變化（IEA，季度）")
_t1["reportedoecd", "government"] = _add("IEA_STKCH_OECD_GOVT", "OECD 政府庫存變化（IEA，季度）")
_t1["reportedoecd", "total"] = _add("IEA_STKCH_OECD", "OECD 庫存變化合計（IEA，季度）")
_t1["reportedoecd", "floatingstorage/oilintransit"] = _add("IEA_STKCH_FLOATING", "浮倉和在途原油變化（IEA）")
_t1["reportedoecd", "miscellaneoustobalance"] = _add("IEA_STKCH_MISC", "平衡項（IEA：未報告的庫存變化等）")
_t1["reportedoecd", "totalstockch&misc"] = _add("IEA_STKCH_TOTAL", "全球庫存變化和平衡項（IEA：供應 − 需求）")
_t1["memoitems", "callonopeccrude+stockch"] = _add(
    "IEA_CALL_OPEC", "對 OPEC 原油的需求（IEA：需求 − 非 OPEC 供應 − OPEC NGL）"
)
_t1["memoitems", "callonopeccrude&stockchanges"] = _t1["memoitems", "callonopeccrude+stockch"]

_OPEC_PLUS = {
    "algeria": ("ALGERIA", "阿爾及利亞"),
    "azerbaijan": ("AZERBAIJAN", "阿塞拜疆"),
    "bahrain": ("BAHRAIN", "巴林"),
    "brunei": ("BRUNEI", "文萊"),
    "congo": ("CONGO", "剛果（布）"),
    "equatorialguinea": ("EQ_GUINEA", "赤道幾內亞"),
    "gabon": ("GABON", "加蓬"),
    "iran": ("IRAN", "伊朗"),
    "iraq": ("IRAQ", "伊拉克"),
    "kazakhstan": ("KAZAKHSTAN", "哈薩克斯坦"),
    "kuwait": ("KUWAIT", "科威特"),
    "libya": ("LIBYA", "利比亞"),
    "malaysia": ("MALAYSIA", "馬來西亞"),
    "mexico": ("MEXICO", "墨西哥"),
    "nigeria": ("NIGERIA", "尼日利亞"),
    "oman": ("OMAN", "阿曼"),
    "russia": ("RUSSIA", "俄羅斯"),
    "saudiarabia": ("SAUDI", "沙特"),
    "southsudan": ("SOUTH_SUDAN", "南蘇丹"),
    "sudan": ("SUDAN", "蘇丹"),
    "uae": ("UAE", "阿聯酋"),
    "venezuela": ("VENEZUELA", "委內瑞拉"),
}
_t1b: dict[tuple[str, str], str] = {
    ("non-oecdsupply", "totalnon-opec+"): _add("IEA_SUP_NON_OPECPLUS", "非 OPEC+ 石油供應（IEA，含預測）"),
    ("opec+crude", "opec+crude"): _add("IEA_FC_CRUDE_OPECPLUS", "OPEC+ 原油產量合計（IEA，季度，含預測）"),
    ("opec+crude", "opec+ngls&condensate"): _add("IEA_SUP_OPECPLUS_NGL", "OPEC+ NGL 和凝析油（IEA，含預測）"),
    ("opec+crude", "totalopec+"): _add("IEA_SUP_OPECPLUS", "OPEC+ 石油供應（IEA，含預測）"),
    ("opec+crude", "totalsupply"): _add("IEA_WORLD_SUPPLY_FC", "全球供應（IEA，含預測；Table 1b）"),
    ("memoitems", "callonopec+crude&stockchanges"): _add("IEA_CALL_OPECPLUS", "對 OPEC+ 原油的需求（IEA，含預測）"),
}
for _key, (_c, _n) in _OPEC_PLUS.items():
    _t1b["opec+crude", _key] = _add(f"IEA_FC_CRUDE_{_c}", f"{_n}原油產量（IEA，季度，含預測）")

_COUNTRIES = {
    "unitedstates": ("US", "美國"),
    "europe": ("EUROPE5", "歐洲五國"),
    "china": ("CHINA", "中國"),
    "japan": ("JAPAN", "日本"),
    "india": ("INDIA", "印度"),
    "russia": ("RUSSIA", "俄羅斯"),
    "brazil": ("BRAZIL", "巴西"),
    "saudiarabia": ("SAUDI", "沙特"),
    "canada": ("CANADA", "加拿大"),
    "korea": ("KOREA", "韓國"),
    "mexico": ("MEXICO", "墨西哥"),
    "iran": ("IRAN", "伊朗"),
}
_t2 = {("ofwhich", _key): _add(f"IEA_DEM_{_c}", f"{_n}石油需求（IEA）") for _key, (_c, _n) in _COUNTRIES.items()}
_t2["ofwhich", "europefive"] = _t2["ofwhich", "europe"]  # 2022 年的寫法

_PRODUCERS = {
    ("oecd", "unitedstates"): ("US", "美國"),
    ("oecd", "canada"): ("CANADA", "加拿大"),
    ("oecd", "mexico"): ("MEXICO", "墨西哥"),
    ("oecd", "norway"): ("NORWAY", "挪威"),
    ("oecd", "uk"): ("UK", "英國"),
    ("oecd", "totaloecd"): ("OECD", "OECD"),
    ("non-oecd", "russia"): ("RUSSIA", "俄羅斯"),
    ("non-oecd", "kazakhstan"): ("KAZAKHSTAN", "哈薩克斯坦"),
    ("non-oecd", "china"): ("CHINA", "中國"),
    ("non-oecd", "india"): ("INDIA", "印度"),
    ("non-oecd", "brazil"): ("BRAZIL", "巴西"),
    ("non-oecd", "argentina"): ("ARGENTINA", "阿根廷"),
    ("non-oecd", "guyana"): ("GUYANA", "圭亞那"),
    ("non-oecd", "qatar"): ("QATAR", "卡塔爾"),
    ("non-oecd", "totalnon-oecd"): ("NONOECD", "非 OECD（不含 OPEC 成員）"),
    ("non-oecd", "totalnon-opec"): ("NON_OPEC", "非 OPEC"),
}
_t3 = {
    _key: _add(f"IEA_PROD_{_c}", f"{_n}石油產量（IEA，月度，含凝析油和 NGL）", freq="monthly")
    for _key, (_c, _n) in _PRODUCERS.items()
}

_STOCK_REGIONS = {
    "oecdamericas": ("AMERICAS", "OECD 美洲"),
    "oecdeurope": ("EUROPE", "OECD 歐洲"),
    "oecdasiaoceania": ("ASIA", "OECD 亞洲大洋洲"),
    "totaloecd": ("OECD", "OECD"),
}
_STOCK_KINDS = {
    "crude": ("CRUDE", "原油"),
    "motorgasoline": ("GASOLINE", "汽油"),
    "middledistillate": ("DISTILLATE", "中間餾分油"),
    "residualfueloil": ("RESID", "燃料油"),
    "totalproducts": ("PRODUCTS", "成品油合計"),
    "total": ("TOTAL", "原油和成品油合計"),
}
_t4: dict[tuple[str, str], str] = {}
for _rk, (_rc, _rn) in _STOCK_REGIONS.items():
    for _kk, (_kc, _kn) in _STOCK_KINDS.items():
        _t4[_rk, _kk] = _add(f"IEA_STK_{_rc}_{_kc}", f"{_rn}商業庫存：{_kn}（IEA）", "mb", "monthly", "stock")
    _t4[_rk, "crude#2"] = _add(f"IEA_GSTK_{_rc}_CRUDE", f"{_rn}政府庫存：原油（IEA）", "mb", "monthly", "stock")
    _t4[_rk, "products"] = _add(f"IEA_GSTK_{_rc}_PRODUCTS", f"{_rn}政府庫存：成品油（IEA）", "mb", "monthly", "stock")
_t4["totaloecd", "total#2"] = _add("IEA_GSTK_OECD_TOTAL", "OECD 政府庫存合計（IEA）", "mb", "monthly", "stock")

_RUNS = {
    "americas": ("OECD_AMERICAS", "OECD 美洲"),
    "europe": ("OECD_EUROPE", "OECD 歐洲"),
    "asiaoceania": ("OECD_ASIA", "OECD 亞洲大洋洲"),
    "totaloecd": ("OECD", "OECD"),
    "eurasia": ("EURASIA", "歐亞（前蘇聯）"),
    "non-oecdeurope": ("NONOECD_EUROPE", "非 OECD 歐洲"),
    "china": ("CHINA", "中國"),
    "otherasia": ("OTHER_ASIA", "亞洲其他"),
    "latinamerica": ("LATAM", "拉丁美洲"),
    "middleeast": ("MIDEAST", "中東"),
    "africa": ("AFRICA", "非洲"),
    "totalnon-oecd": ("NONOECD", "非 OECD"),
    "total": ("WORLD", "全球"),
}
_runs = {
    ("", _key): _add(f"IEA_RUNS_{_c}", f"{_n}煉廠原油加工量（IEA，含未來幾個月的預估）", freq="monthly")
    for _key, (_c, _n) in _RUNS.items()
}
_runs["", "fsu"] = _runs["", "eurasia"]  # 2025 年初以前的行名

_HUBS = {
    "nweurope": ("NWE", "西北歐"),
    "mediterranean": ("MED", "地中海"),
    "usgulfcoast": ("USGC", "美灣"),
    "usmidwest": ("USMW", "美國中西部"),
    "singapore": ("SGP", "新加坡"),
}
_CONFIGS = {
    "lightsweethydroskimming": ("LS_HSK", "輕質低硫簡單型"),
    "lightsweetcracking": ("LS_CRK", "輕質低硫裂化"),
    "lightsweetcracking+petchem": ("LS_CRK_PC", "輕質低硫裂化 + 石化"),
    "mediumsourcracking": ("MS_CRK", "中質含硫裂化"),
    "mediumsourcracking+petchem": ("MS_CRK_PC", "中質含硫裂化 + 石化"),
    "heavysourcoking": ("HS_COK", "重質含硫焦化"),
}
# 每個地區只有適用的幾種裝置：西北歐 5 種，地中海 3 種，美灣 3 種，美國中西部 2 種，新加坡 4 種
_MARGINS = {
    "nweurope": (
        "lightsweethydroskimming",
        "lightsweetcracking",
        "lightsweetcracking+petchem",
        "mediumsourcracking",
        "mediumsourcracking+petchem",
    ),
    "mediterranean": ("lightsweethydroskimming", "lightsweetcracking", "mediumsourcracking"),
    "usgulfcoast": ("lightsweetcracking", "mediumsourcracking", "heavysourcoking"),
    "usmidwest": ("lightsweetcracking", "heavysourcoking"),
    "singapore": (
        "lightsweetcracking",
        "lightsweetcracking+petchem",
        "mediumsourcracking",
        "mediumsourcracking+petchem",
    ),
}
_t15 = {
    (_hk, _ck): _add(
        f"IEA_MARGIN_{_HUBS[_hk][0]}_{_CONFIGS[_ck][0]}",
        f"IEA 煉油毛利指標：{_HUBS[_hk][1]} {_CONFIGS[_ck][1]}",
        "USD/bbl",
        "monthly",
        "diff",
    )
    for _hk, _cks in _MARGINS.items()
    for _ck in _cks
}

_RU_NAMES = (
    "歐盟",
    "英美",
    "土耳其",
    "中國",
    "印度",
    "OECD 亞洲",
    "中東",
    "非洲",
    "拉丁美洲",
    "其他",
    "去向不明",
    "合計",
    "原油",
    "成品油",
    "出口收入",
)
for _code, _n in zip(RUSSIA_COLUMNS, _RU_NAMES, strict=True):
    if not _code.endswith("REVENUE"):  # 出口收入（十億美元/月）不存：平台的單位字典裡沒有這種單位
        _add(_code, f"俄羅斯石油出口：{_n}（IEA）", "mb/d", "monthly", "flow")

TABLES = [
    Table(
        "Table 1 分項",
        r"^WORLD OIL SUPPLY AND DEMAND\s*$",
        _t1,
        partial="left",
        exclude=r"CHANGES FROM LAST MONTH",
        checks=[
            ("IEA_DEM_OECD", ("IEA_DEM_OECD_AMERICAS", "IEA_DEM_OECD_EUROPE", "IEA_DEM_OECD_ASIA"), 0.16),
            ("IEA_SUP_OPEC", ("IEA_SUP_OPEC_CRUDE", "IEA_SUP_OPEC_NGL"), 0.16),
        ],
    ),
    Table(
        "Table 1b",
        r"^\s*Table\s+1b: World Oil Production",
        _t1b,
        checks=[("IEA_WORLD_SUPPLY_FC", ("IEA_SUP_NON_OPECPLUS", "IEA_SUP_OPECPLUS"), 0.16)],
    ),
    Table("Table 2", r"^\s*Table\s+2: Summary of Global Oil Demand", _t2, stop="annualchange"),
    Table("Table 3", r"^\s*Table\s+3: World Oil Production", _t3, freq="M"),
    Table(
        "Table 4",
        r"^\s*Table\s+4: OECD Industry Stocks",
        _t4,
        freq="M",
        checks=[
            ("IEA_STK_OECD_TOTAL", ("IEA_STK_AMERICAS_TOTAL", "IEA_STK_EUROPE_TOTAL", "IEA_STK_ASIA_TOTAL"), 0.6),
            ("IEA_STK_OECD_CRUDE", ("IEA_STK_AMERICAS_CRUDE", "IEA_STK_EUROPE_CRUDE", "IEA_STK_ASIA_CRUDE"), 0.6),
        ],
    ),
    Table(
        "煉廠加工量",
        r"^Global Refinery Crude Throughput",
        _runs,
        freq="M",
        sections=False,
        checks=[("IEA_RUNS_WORLD", ("IEA_RUNS_OECD", "IEA_RUNS_NONOECD"), 0.16)],
    ),
    Table("Table 15", r"^\s*Table\s+15: IEA Global Indicator Refining Margins", _t15, freq="M"),
]


def read_all(pages: list[str]) -> dict[str, list[list]]:
    """這份月報裡讀得出來的各張表 → {工作表名: 格子}。"""
    found: dict[str, tuple[str, dict[str, dict[str, float]]]] = {}
    for table in TABLES:
        rows = read_table(table, pages)
        if rows:
            found[f"IEA {table.key}"] = (table.freq, rows)
    russia = read_russia(pages)
    if russia:
        found["IEA Table 18"] = ("M", russia)
    return grids(found)


def series_yaml() -> str:
    """config/master/series/iea_tables.yaml 的內容：由 SERIES 生成，不要手改那個文件（測試會核對）。
    重新生成：python -c "from crudelab.connectors.iea_tables import series_yaml; print(series_yaml(), end='')"
    > config/master/series/iea_tables.yaml"""
    lines = [
        "# IEA 月報完整 PDF 後面的統計表（connectors/iea_tables.py）。這個文件是生成的，不要手改：",
        "# 要加減序列，改 connectors/iea_tables.py 裡各張表的登記，再照 series_yaml 的說明重新生成。",
        "# PDF 在發佈三個月後公開（報告頁上的 Download PDF），在後台導入頁上傳。全部按報告期保存：每期都會修訂。",
        "# 季度序列記在季度第一天；月度序列每期只帶最近幾個月，歷史靠一期一期攢。",
        "",
        "series:",
    ]
    for code, (name, unit, freq, kind) in SERIES.items():
        module = "refinery" if code.startswith(("IEA_RUNS_", "IEA_MARGIN_")) else "balance"
        lines.append(
            f'  - {{code: {code}, name_zh: "{name}", commodity: GLOBAL_FUNDAMENTAL, location: GLOBAL, kind: {kind},'
        )
        lines.append(f"     unit: {unit}, frequency: {freq}, module: {module}, provider: agency, vintaged: true}}")
    return "\n".join(lines) + "\n"
