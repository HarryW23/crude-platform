"""Kpler 終端下載的表（#25）：在 Kpler 網頁上把流量、庫存圖下載成 Excel，原樣上傳就能導入。

認法：工作表名是「World monthly exports (Crude-Co…」這種（Kpler 下載的固定寫法，按表的標題截到 31 個字），
拆分方式從文件名看（Kpler 的文件名是「World_monthly_exports_Crude_Co_by_origin_country_…」）。
表頭（國家名、庫存分類）前面加上「kpler:表的種類:」再交給一般的表頭識別，例如 kpler:exports:Saudi Arabia；
序列配置裡的別名寫的就是這種名字（config/master/series/kpler.yaml），所以國家名不會和別的序列撞上
（「Saudi Arabia」本來是 OPEC 月報產量的名字）。
平台裡沒有對應序列的國家（一百多個）不列出來，只在說明裡記一個數。

只收平台要的拆分方式：出口按裝貨國（origin country）、進口按卸貨國 / 地區（destination country / continent）、
庫存按陸上 / 海上（onshore/offshore status）。進口按來源國拆分的表，「United States」那一列是從美國運出的量，
不是美國的進口，混進來會悄悄錯，所以整個文件拒收並說明要怎麼下載。
最後一期（這個月、這一周）還沒結束，數字不完整（裝貨還沒被跟蹤到），不讀。

另外收兩種周度的表，給前台「赴華到港」頁配套看（2026-12-15 加）：
  - 中國、伊朗的原油庫存（Oil Inventories，Locations 選 China 或 Iran，其餘和全球那張一樣）：
    表頭前面加的是「kpler:inventories:China:」，和全球的分開。
  - 伊朗原油在水上的量（Cargo → Fleet metrics，Origins 選 Iran，Crude/Co，Metric 選 Commodities on water，W）：
    工作表名「Weekly Commodities on water fro」，只有 date、Total 兩列。Kpler 的日期是周日，當作那一周的最後一天
    （推斷：最後一行是下載當天、倒數第二行是剛過的周日），記在那一周的周一，和庫存一樣。

霍爾木茲海峽的過船記錄（工作表「SoH Crossing」，一行一次過船）按天匯總成序列，見 connectors/kpler_hormuz.py。
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from .. import clock

PREFIX = "kpler:"
# Kpler 下載的工作表名：「區域 粒度 種類 (商品…」，例如 World monthly exports (Crude-Co…
SHEET = re.compile(r"^(?P<zone>.+?)\s+(?P<granularity>daily|weekly|monthly|quarterly|yearly)\s+"
                   r"(?P<kind>exports|imports|inventories|flows)\b", re.I)
GRANULARITY = {"exports": "monthly", "imports": "monthly", "inventories": "weekly"}    # 序列是什麼頻率
SPLITS = {                    # 表的種類 → 文件名裡允許的拆分方式
    "exports": ("by_origin_country",),
    "imports": ("by_destination_country", "by_destination_continent"),
    "inventories": ("by_onshore_offshore_status",),
}
STOCK_ZONES = ("china", "iran")          # 除了 World，庫存還收這幾個區域（各有自己的序列）
ON_WATER = re.compile(r"^weekly commodities on water\b", re.I)     # Fleet metrics 下載的工作表名
ON_WATER_ORIGINS = {"iran": "Iran"}      # 文件名裡的「from_xxx」→ 表頭裡用的名字
HOW_ON_WATER = ("Cargo → Fleet metrics：Origins 選 Iran，Products 選 Crude/Co，Metric 選 Commodities on water，"
                "Split 選 Total，粒度 W，單位 Kb，下載 Excel，文件名不要改")
HOW = {
    "exports": "Flows → Crude → Exports，按 Origin（裝貨國）的 Country 拆分",
    "imports": "Flows → Crude → Imports，按 Destination（卸貨國）的 Country 或 Continent 拆分",
    "inventories": "Inventories → Crude，勾選含海上（commodities on water），按 onshore/offshore status 拆分",
}


class KplerFileError(ValueError):
    pass


def is_sheet(title: str) -> bool:
    """工作表名是不是 Kpler 終端下載的表（流量 / 庫存圖、水上原油、霍爾木茲過船記錄）。"""
    from .kpler_hormuz import SHEET as HORMUZ
    title = title.strip()
    return bool(SHEET.match(title) or ON_WATER.match(title) or HORMUZ.match(title))


# Kpler 給下載的文件起的名字裡帶下載時間：…___2026-12-13_18h15、… - 2026-12-14 02h13、2026-12-20_23_20_soh_crossing
DOWNLOADED = re.compile(r"(\d{4})[-_](\d{2})[-_](\d{2})[ _](?:\d{2}h\d{2}|\d{2}_\d{2}_soh_crossing)", re.I)


def downloaded_on(name: str, today: date | None = None) -> date | None:
    """文件名裡的下載日期。名字被改過、沒有日期的（周度庫存那份本來就沒有）回傳 None；
    日期不成立、或者晚於今天的（差一天以內是時區）也當沒有。
    用處有兩個：哪些期「還沒結束」按下載那天算，不按導入那天（下載後隔了幾天才導，月底那份殘缺的數不能當成整月）；
    按期保存時記成下載那天，晚下載的蓋早下載的，補導舊文件不會把新的數蓋回去。"""
    m = DOWNLOADED.search(name)
    if not m:
        return None
    try:
        day = date(*map(int, m.groups()))
    except ValueError:
        return None
    return day if day <= (today or clock.fixed_day() or date.today()) + timedelta(days=1) else None


def _current(period: date, granularity: str, today: date) -> bool:
    if granularity == "monthly":
        return (period.year, period.month) >= (today.year, today.month)
    return period >= date.fromisocalendar(*today.isocalendar()[:2], 1)


def _on_water(title: str, grid: list[list], name: str, today: date) -> str | None:
    """Fleet metrics 的「水上原油」表：改成一列「kpler:afloat:Iran」，日期改成 ISO 周；這一周的不讀。"""
    from .excel import parse_date
    flat = re.sub(r"[^a-z0-9]+", "_", name)
    origin = next((label for key, label in ON_WATER_ORIGINS.items() if f"from_{key}_" in flat), None)
    header = [str(h or "").strip() for h in grid[0][1:]]
    while header and not header[-1]:                    # 表尾多出來的空列不算
        header.pop()
    if origin is None or "crude" not in flat or "_by_" in flat or header != ["Total"]:
        raise KplerFileError(f"Kpler 的表「{title}」：平台只收伊朗原油在水上的合計。"
                             f"要的是：{HOW_ON_WATER}。這個文件沒有導入")
    grid[0] = [grid[0][0], f"{PREFIX}afloat:{origin}"]
    this_week = today.isocalendar()[:2]
    kept, dropped = [grid[0]], []
    for row in grid[1:]:
        day = parse_date(row[0]) if row else None
        if day is None:
            continue
        iso = day.isocalendar()
        if iso[:2] >= this_week:
            dropped.append(str(row[0])[:10])
            continue
        kept.append([f"{iso[0]}-W{iso[1]:02d}", *row[1:2]])
    grid[:] = kept
    return f"{'、'.join(dropped)} 是這一周，還沒結束，沒有讀入" if dropped else None


def adapt(path: Path, grids: dict[str, list[list]], today: date | None = None) -> dict[str, str]:
    """把 Kpler 下載的表改成一般的寬表（就地改 grids），回傳 {工作表名: 說明}。不是 Kpler 的表不動。"""
    today = today or clock.fixed_day() or date.today()      # 照台賬重做時是當時那一天：哪些期「還沒結束」和當時一樣
    notes: dict[str, str] = {}
    name = path.name.lower()
    today = min(downloaded_on(name, today) or today, today)      # 文件名裡有下載日期就按那一天算「還沒結束」
    from . import kpler_hormuz
    for title, grid in grids.items():
        if kpler_hormuz.SHEET.match(title.strip()):
            notes[title] = kpler_hormuz.adapt(title, grid, today, KplerFileError, PREFIX)
            continue
        dated = bool(grid and grid[0] and str(grid[0][0] or "").strip().lower() == "date")
        if dated and ON_WATER.match(title.strip()):
            note = _on_water(title, grid, name, today)
            if note:
                notes[title] = note
            continue
        m = SHEET.match(title.strip())
        if not m or not dated:
            continue
        zone, granularity, kind = m.group("zone").strip(), m.group("granularity").lower(), m.group("kind").lower()
        local = zone.lower() in STOCK_ZONES and kind == "inventories"      # 中國、伊朗的庫存：另有序列
        # 區域不是 World 的表一定要攔下：不攔的話它不按 Kpler 的表處理，「Saudi Arabia」那一列會被當成別的序列
        if zone.lower() != "world" and not local:
            raise KplerFileError(f"Kpler 的表「{title}」的區域是 {zone}：平台只收全球（World）的表，"
                                 "下載時起點、終點（或庫存的區域）都選 World。這個文件沒有導入"
                                 "（要導某個卸貨地的到港表：Imports、按日、Predictive，"
                                 "見 docs/kpler數據獲取流程.txt 第八節）")
        if kind not in GRANULARITY:
            raise KplerFileError(f"Kpler 的表「{title}」不是平台要的出口、進口或庫存表。這個文件沒有導入")
        if granularity != GRANULARITY[kind]:
            want = "Monthly（月度）" if GRANULARITY[kind] == "monthly" else "Weekly（周度）"
            raise KplerFileError(f"Kpler 的表「{title}」是 {granularity}：{kind} 要選 {want} 下載。這個文件沒有導入")
        if kind in ("exports", "imports") and "crude" not in name:
            raise KplerFileError(f"Kpler 的表「{title}」：文件名裡看不出是原油（Crude）。平台目前只收原油的流量，"
                                 f"下載時商品選 Crude；文件名不要改")
        if not any(split in name for split in SPLITS[kind]):
            raise KplerFileError(f"Kpler 的表「{title}」的拆分方式不對（或文件名被改過，看不出拆分方式）："
                                 f"平台要的是 {HOW[kind]}。這個文件沒有導入")
        header = grid[0]
        tag = f"{kind}:{zone.title()}" if local else kind
        grid[0] = [header[0]] + [f"{PREFIX}{tag}:{str(h).strip()}" if h not in (None, "") else h for h in header[1:]]
        kept = [grid[0]]
        dropped = []
        for row in grid[1:]:
            from .excel import parse_date
            period = parse_date(row[0]) if row else None           # 文字（2026-11、2026-W48、2026-11-01）和日期格都認
            if period is not None and _current(period, granularity, today):
                dropped.append(str(row[0]))
                continue
            kept.append(row)
        grid[:] = kept
        if dropped:
            what = "這個月" if granularity == "monthly" else "這一周"
            notes[title] = (f"{'、'.join(dropped)} 是{what}，還沒結束，Kpler 的數字不完整（還有裝貨沒跟蹤到），"
                            "沒有讀入；過了這一期再導入就有")
    return notes
