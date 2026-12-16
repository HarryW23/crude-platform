"""Kpler 下載清單：每份要下的文件上次是哪天導入的、現在該不該下、下的時候選什麼（後台「數據導入」頁）。

節奏（2026-12-16 定）：每周一把全部下一遍，周四只補赴華到港五份。只有兩個節奏，免得記不住；
月度的出口、進口也每周下：和周度在同一個頁面，順手多點一次，還能記到 Kpler 對前幾個月的修訂。
上次導入按導入記錄裡的文件名認（文件名不要改）；撤銷了的不算。逐步操作在 docs/kpler數據獲取流程.txt。
"""
from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ImportBatch, utcnow

SOURCE = "kpler_xls"
FLOWS = "Cargo → Flows"
ARRIVAL = ("To 選 China、From 留空、Imports、Crude/Co、Predictive、粒度 D、日期 3 months、kbd，"
           "Include intra-country flows 關着；下完切回 Actual")
# (代號, 叫法, 幾天下一次, 文件名的樣子, 在哪下, 怎麼選)
FILES: list[tuple[str, str, int, str, str, str]] = [
    ("exports_monthly", "全球出口，月度", 7, r"^world_monthly_exports_.*by_origin_countr", FLOWS,
     "From、To 都選 World，Exports，Crude/Co，Actual，粒度 M，日期 All data，kbd，Split 選 Origin countries"),
    ("exports_weekly", "全球出口，周度", 7, r"^world_weekly_exports_.*by_origin_countr", FLOWS,
     "和上一份同一個頁面，只把粒度從 M 改成 W 再下一次；下完改回 M"),
    ("imports_country", "全球進口，按卸貨國", 7, r"^world_monthly_imports_.*by_destination_countr", FLOWS,
     "From、To 都選 World，Imports，Crude/Co，Actual，粒度 M，Split 選 Destination countries"),
    ("imports_continent", "全球進口，按大洲", 7, r"^world_monthly_imports_.*by_destination_continent", FLOWS,
     "同上，Split 改成 Destination continents"),
    ("inventories_world", "全球庫存", 7, r"^world_weekly_inventories_", "Oil Inventories",
     "Locations 選 World，Commodities-on-water 開着，Split by Onshore/Offshore status，粒度 W，單位 kb"),
    ("inventories_china", "中國庫存", 7, r"^china_weekly_inventories_", "Oil Inventories",
     "同上，只把 Locations 改成 China；下完改回 World"),
    ("afloat_iran", "伊朗原油水上存量", 7, r"^weekly_commodities_on_water_from_iran_", "Cargo → Fleet metrics",
     "Origins 選 Iran，Crude/Co，Metric 選 Commodities on water，Split Total，粒度 W，Kb；下完清掉 Origins"),
    ("arrivals_status", "赴華到港，船貨狀態", 4, r"^china_daily_imports_.*by_trade_status", FLOWS,
     f"{ARRIVAL}。Split 選 Trade status"),
    ("arrivals_quality", "赴華到港，品質", 4, r"^china_daily_imports_.*by_crude_quality", FLOWS,
     "同上，Split 選 Crude quality"),
    ("arrivals_grade", "赴華到港，油種", 4, r"^china_daily_imports_.*by_grades?_", FLOWS, "同上，Split 選 Grades"),
    ("arrivals_origin", "赴華到港，來源國", 4, r"^china_daily_imports_.*by_origin_countr", FLOWS,
     "同上，Split 選 Origin countries"),
    ("arrivals_terminal", "赴華到港，卸貨碼頭", 4, r"^china_daily_imports_.*by_destination_installation", FLOWS,
     "同上，Split 選 Destination installations"),
]


def _flat(filename: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", filename.lower()).strip("_") + "_"


def checklist(session: Session, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    batches = session.execute(select(ImportBatch.filename, ImportBatch.created_at).where(
        ImportBatch.source_code == SOURCE, ImportBatch.status == "committed",
        ImportBatch.reverted_at.is_(None)).order_by(ImportBatch.id.desc()).limit(2000)).all()
    flat = [(_flat(name), at) for name, at in batches]
    out = []
    for key, name, every, pattern, where, how in FILES:
        last = next((at for text, at in flat if re.search(pattern, text)), None)       # 最新的排在前面
        age = (now - last).total_seconds() / 86400 if last is not None else None
        out.append({"key": key, "name": name, "every_days": every, "where": where, "how": how,
                    "rhythm": "每周一" if every >= 7 else "每周一、周四",
                    "last_imported": last, "age_days": age, "due": age is None or age >= every})
    return out
