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

出口另收周度的（2026-12-16 加）：同一個頁面把粒度從 Monthly 切到 Weekly 再下一份，工作表名「World weekly exports…」，
日期是那一周的周一。表頭前面加的是「kpler:exports_weekly:」，進周度的序列（KPLER_EXPW_*），和月度的分開：
周度攤到每天再按月平均，和月度比平均不偏，但單月會差 1%–4%（一周跨兩個月切不準），所以月度仍以月度的表為準。
剛過完的那一周 Kpler 還沒統計全（2026-12-15 的樣本裡全球合計只有前 13 周中位數的 85%），照樣讀入，頁面標「未齊」。

另外收兩種周度的表，給前台「赴華到港」頁配套看（2026-12-15 加）：
  - 中國、伊朗的原油庫存（Oil Inventories，Locations 選 China 或 Iran，其餘和全球那張一樣）：
    表頭前面加的是「kpler:inventories:China:」，和全球的分開。
  - 伊朗原油在水上的量（Cargo → Fleet metrics，Origins 選 Iran，Crude/Co，Metric 選 Commodities on water，W）：
    工作表名「Weekly Commodities on water fro」，只有 date、Total 兩列。Kpler 的日期是周日，當作那一周的最後一天
    （推斷：最後一行是下載當天、倒數第二行是剛過的周日），記在那一周的周一，和庫存一樣。
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

PREFIX = "kpler:"
# Kpler 下載的工作表名：「區域 粒度 種類 (商品…」，例如 World monthly exports (Crude-Co…
SHEET = re.compile(r"^(?P<zone>.+?)\s+(?P<granularity>daily|weekly|monthly|quarterly|yearly)\s+"
                   r"(?P<kind>exports|imports|inventories|flows)\b", re.I)
# 每種表收哪些粒度。出口月度、周度都收（各進各的序列，2026-12-16 加周度）：月度是定論，周度看最近幾周的趨勢
GRANULARITY = {"exports": ("monthly", "weekly"), "imports": ("monthly",), "inventories": ("weekly",)}
TOTAL = "World total"         # 出口表另加一列全部國家的合計（含平台沒單獨設序列的小國和 Unknown），進「全球合計」序列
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
    "exports": "Flows → Crude → Exports，按 Origin（裝貨國）的 Country 拆分（粒度 Monthly 和 Weekly 各下一份）",
    "imports": "Flows → Crude → Imports，按 Destination（卸貨國）的 Country 或 Continent 拆分",
    "inventories": "Inventories → Crude，勾選含海上（commodities on water），按 onshore/offshore status 拆分",
}


class KplerFileError(ValueError):
    pass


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
    today = today or date.today()
    notes: dict[str, str] = {}
    name = path.name.lower()
    for title, grid in grids.items():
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
        if granularity not in GRANULARITY[kind]:
            want = " 或 ".join({"monthly": "Monthly（月度）", "weekly": "Weekly（周度）"}[g] for g in GRANULARITY[kind])
            raise KplerFileError(f"Kpler 的表「{title}」是 {granularity}：{kind} 要選 {want} 下載。這個文件沒有導入")
        if kind in ("exports", "imports") and "crude" not in name:
            raise KplerFileError(f"Kpler 的表「{title}」：文件名裡看不出是原油（Crude）。平台目前只收原油的流量，"
                                 f"下載時商品選 Crude；文件名不要改")
        if not any(split in name for split in SPLITS[kind]):
            raise KplerFileError(f"Kpler 的表「{title}」的拆分方式不對（或文件名被改過，看不出拆分方式）："
                                 f"平台要的是 {HOW[kind]}。這個文件沒有導入")
        header = grid[0]
        tag = f"{kind}:{zone.title()}" if local else kind
        if kind == "exports" and granularity == "weekly":
            tag = "exports_weekly"
        if kind == "exports":                  # 全球合計：把每一行所有國家加起來，放在最後一列
            from .excel import parse_number
            width = len(header)
            for row in grid[1:]:
                cells = [parse_number(c) for c in row[1:width]]
                row[width:] = [sum(c for c in cells if c is not None)] if any(c is not None for c in cells) else [None]
            header = [*header, TOTAL]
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
