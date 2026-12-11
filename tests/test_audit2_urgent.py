"""第二份審計報告（2026-12-11）的回歸測試：最急的三條。

#1 金十快訊提醒記通知時 event='news' 被數據庫約束拒絕；沒寫 notify 的規則會發到非預設群。
#7 財經日曆的佔位文字（「---」「待公布」）被當成已公佈，提前把預期鎖死。
（#2 路透 watch-news 在 test_lseg_export.py。）
"""
import dataclasses

import pytest
from sqlalchemy import select
from test_jin10 import FakeServer, calendar_rows, client_for

from crudelab import jin10, jobs, notifications
from crudelab.models import CalendarEvent, Notification


def test_flash_alert_is_recorded_as_news_and_only_goes_to_default_channels(session, cfg, monkeypatch):
    """用真的 notifications.send（只把往外發的那一步換掉）：記錄要寫得進去，default: false 的群不發。"""
    channels = [c.model_copy(update={"code": code, "default": default, "enabled": True})
                for c, (code, default) in zip([cfg.notifications.channels[0]] * 2,
                                              [("MAIN", True), ("SIDE", False)], strict=True)]
    cfg = dataclasses.replace(cfg, notifications=cfg.notifications.model_copy(update={"channels": channels}))
    monkeypatch.setattr(notifications, "is_configured", lambda channel: True)
    delivered = []
    monkeypatch.setattr(notifications, "_deliver_one",
                        lambda channel, title, body, extra: delivered.append((channel.code, extra["event"])) or "ok")
    job = jobs.find_job(cfg, "SYNC_JIN10_FLASH")
    message = jobs._flash_alerts(cfg, job, {"IEA_OMR": [["12-11 17:00", "IEA月报：需求下调"]]})
    assert "IEA 月報 1 條已通知（1/1 個渠道成功）" in message
    assert delivered == [("MAIN", "news")]
    session.expire_all()
    row = session.scalars(select(Notification)).one()
    assert row.event == "news" and row.job_code == "SYNC_JIN10_FLASH" and row.results == {"MAIN": "ok"}


def test_calendar_placeholder_actual_does_not_freeze_consensus(session, cfg):
    state = {"rows": calendar_rows(consensus="-100", actual="---")}
    jin = jin10.Jin10(cfg, client_for(FakeServer({"list_calendar": lambda args: {"data": state["rows"]}})))
    first = jin10.sync_calendar(session, cfg, jin)
    session.commit()
    assert first["released"] == 0
    state["rows"] = calendar_rows(consensus="-120", actual="待公布")
    assert jin10.sync_calendar(session, cfg, jin)["released"] == 0
    session.commit()
    state["rows"] = calendar_rows(consensus="-120", actual="-50")
    released = jin10.sync_calendar(session, cfg, jin)
    session.commit()
    assert released["released"] == 1 and released["observations"] == 1
    session.expire_all()
    eia = session.scalars(select(CalendarEvent).where(CalendarEvent.title.contains("EIA"))).one()
    assert eia.consensus_at_release == "-120" and jin10.surprise(eia) == pytest.approx(70)


def test_number_reads_leading_dot_decimals():
    assert jin10.number(".5") == 0.5 and jin10.number("-.5") == -0.5 and jin10.number("-1.2万") == -1.2
    assert jin10.number(float("nan")) is None and jin10.number("---") is None
