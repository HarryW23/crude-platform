"""赴華到港：Kpler 到港表的最新一份快照（到了多少、路上多少、各是什麼油、卸在哪）和配套的庫存，見 arrivals.py。"""
from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy.orm import Session

from ... import arrivals, export_flows
from ..deps import DB

router = APIRouter(tags=["arrivals"])


@router.get("/arrivals")
def arrival_summary(zone: str | None = None, session: Session = DB):
    """zone：卸貨地（照 Kpler 的寫法，例如 China）；不給就看第一個（有 China 時是 China）。
    overview：到港和在途的總量、當月預判（已到 + 已裝船在途，要有按船貨狀態的表）、下載日起每周已裝船的佔比。
    splits：每種拆分（品質、油種、來源國、卸貨碼頭）各給最新一份：已到港是下載日之前 past_days 天，
    還沒到的按周分 weeks 周。
    stocks：配套的周度序列（中國岸上庫存、伊朗水上原油）。數量單位千桶。還沒導入過到港表時 zones 是空的。"""
    return arrivals.summary(session, zone)


@router.get("/export-flows")
def export_flow_summary(session: Session = DB):
    """全球出口（Kpler，按裝貨國）：每個國家上一個完整月、近 4 周平均（不含最新一周）、最新一周（未齊），
    按地區小計，另有全球合計。單位千桶/日。口徑見 export_flows.py。"""
    return export_flows.summary(session)
