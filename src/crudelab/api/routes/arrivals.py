"""赴華到港：Kpler 到港表的最新一份快照（已到港、在途、各是什麼油），見 arrivals.py。"""
from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy.orm import Session

from ... import arrivals
from ..deps import DB

router = APIRouter(tags=["arrivals"])


@router.get("/arrivals")
def arrival_summary(zone: str | None = None, session: Session = DB):
    """zone：卸貨地（照 Kpler 的寫法，例如 China）；不給就看第一個（有 China 時是 China）。
    每種拆分（品質、油種、卸貨港）各給最新一份：下載日之前是已到港，之後 transit_window_days 天是在途，更遠的另列。
    數量單位千桶。還沒導入過到港表時 zones 是空的。"""
    return arrivals.summary(session, zone)
