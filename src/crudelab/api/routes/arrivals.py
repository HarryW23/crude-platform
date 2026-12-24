"""赴華到港：Kpler 到港表的最新一份快照（到了多少、路上多少、各是什麼油、卸在哪）和配套的庫存，見 arrivals.py。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from sqlalchemy.orm import Session

from ... import arrivals, cargo
from ..deps import DB

router = APIRouter(tags=["arrivals"])
admin_router = APIRouter(tags=["arrivals"])


@router.get("/arrivals")
def arrival_summary(zone: str | None = None, unit: Literal["kb", "kt"] = "kb", session: Session = DB):
    """zone：卸貨地（照 Kpler 的寫法，例如 China）；不給就看第一個（有 China 時是 China）。
    overview：到港和在途的總量、當月預判（已到 + 已裝船在途，要有按船貨狀態的表）、下載日起每周已裝船的佔比。
    splits：每種拆分（品質、油種、來源國、卸貨碼頭）各給最新一份：已到港是下載日之前 past_days 天，
    還沒到的按周分 weeks 周。
    stocks：配套的周度序列（中國岸上庫存、伊朗水上原油）。數量單位千桶。還沒導入過到港表時 zones 是空的。
    unit：kb 看千桶版的表（預設），kt 看千噸版的（下載時單位選 kt 另下的那一份）。返回裡的 unit 是實際用的單位
    （還沒導入過千噸版時退回 kb），overview 和 splits 裡名字帶 kb、kbd 的數都是這個單位；zones 裡每個卸貨地的
    units 是它有哪幾種單位的表。"""
    return arrivals.summary(session, zone, unit)


@admin_router.get("/arrivals/kpler-factors")
def kpler_factors(zone: str = "China", session: Session = DB):
    """Kpler 自己用的換算，從庫裡的逐筆清單推出來（只在後台看，不另存、不進倉庫）：
    每個油種的密度（公斤/立方米）、折合的桶/噸、推出來的品質分類、依據了多少筆貨。
    還沒導入過逐筆清單時 grades 是空的。"""
    kinds = cargo.classes(session, zone)
    return {"bbl_per_m3": cargo.BBL_PER_M3,
            "grades": [{**entry, "quality": kinds.get(entry["grade"])} for entry in cargo.densities(session, zone)]}
