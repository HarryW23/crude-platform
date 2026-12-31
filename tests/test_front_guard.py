"""前台防批量取數（2026-12-31，倉庫主人要求：平台給同事用以後，不能讓人在前台把數據庫扒走）。

四件事：① 原始序列的歷史接口只在後台；② 接口說明頁關掉；③ 不是只聽本機時不開登錄就不啟動；
④ 開了登錄以後前台按帳號限速、限每天看多少個不同的指標，並記下每個帳號取了多少，後台看得到。
登錄的人在頁面上看得到的數總能一條條抄走，這個擋不住；測的是「沒有一次全拿的口子、取得慢、有記錄」。
"""
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from crudelab import access, auth, cli
from crudelab.api.app import create_app
from crudelab.ingest import Obs, write_observations
from crudelab.models import AuditLog, FrontUsage
from crudelab.schema import AccessSettings

PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def fast_hash(monkeypatch):
    monkeypatch.setattr(auth, "SCRYPT_N", 2 ** 8)          # 測試裡用弱參數，否則每次哈希要 0.1 秒
    monkeypatch.setattr(auth, "_DUMMY_HASH", None)


@pytest.fixture()
def secured(settings, session):
    """開了登錄的兩個站點（各一個已登錄的客戶端），三種角色各一個帳號。"""
    for name, role in (("alice", "admin"), ("bob", "analyst"), ("carol", "viewer")):
        auth.create_user(session, name, PASSWORD, role, actor="setup")
    session.commit()
    on = replace(settings, auth_enabled=True)

    def client(site: str, name: str | None) -> TestClient:
        c = TestClient(create_app(on, site))
        if name is not None:
            assert c.post("/api/auth/login", json={"username": name, "password": PASSWORD}).status_code == 200
        return c
    return client


class Small(access.Tracker):
    """上限調得很小的一份，測試裡好碰到。"""
    limits = AccessSettings(requests_per_minute=6, histories_per_day=3)

    def check(self, actor, path, limits, limited=True):
        return super().check(actor, path, self.limits, limited)


class Clock:
    def __init__(self):
        self.now, self.day = 1000.0, date(2026, 12, 31)

    def __call__(self):
        return self.now


# ------------------------------ ① 原始序列的歷史只在後台 ------------------------------

def test_front_does_not_hand_out_the_history_of_raw_series(sites, session):
    write_observations(session, [Obs("BRENT_M1", date(2026, 12, 1) + timedelta(days=i), 80.0 + i) for i in range(5)]
                       + [Obs("EIA_CRUDE_STOCKS", date(2026, 12, 4), 420000.0)], "manual")
    session.commit()
    front, admin = sites["front"], sites["admin"]
    assert front.get("/api/series/BRENT_M1/data").status_code == 404
    assert front.get("/api/series/BRENT_M1/revisions").status_code == 404
    assert len(admin.get("/api/series/BRENT_M1/data").json()) == 5           # 後台的「序列」頁照常
    assert admin.get("/api/series/BRENT_M1/revisions").status_code == 200
    # 前台的序列字典只列庫存類（平衡表頁的同期圖要選）；別的原始序列前台連清單都沒有
    listed = {s["code"]: s["kind"] for s in front.get("/api/series").json()}
    assert "EIA_CRUDE_STOCKS" in listed and set(listed.values()) == {"stock"} and "BRENT_M1" not in listed
    assert len(admin.get("/api/series").json()) > len(listed) and "BRENT_M1" in {
        s["code"] for s in admin.get("/api/series").json()}
    # 同期圖：庫存類序列和指標照常，別的原始序列不給
    assert front.get("/api/seasonal/EIA_CRUDE_STOCKS").status_code == 200
    assert front.get("/api/seasonal/SPR_BRENT_WTI").status_code == 200
    assert front.get("/api/seasonal/BRENT_M1").status_code == 404


# ------------------------------ ② 接口說明頁 ------------------------------

@pytest.mark.parametrize("site", ["front", "admin"])
def test_api_docs_are_closed(sites, site):
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert sites[site].get(path).status_code == 404, path
    assert sites[site].get("/api/health").status_code == 200                 # 健康檢查照常不用登錄


# ------------------------------ ③ 對外開放必須開登錄 ------------------------------

def test_serve_refuses_to_listen_beyond_this_machine_without_login(monkeypatch, capsys):
    monkeypatch.delenv("CRUDELAB_AUTH", raising=False)
    monkeypatch.setattr(cli, "_port_in_use", lambda host, port: False)
    started = []
    monkeypatch.setattr("uvicorn.Server", lambda *a, **k: started.append(1))
    args = SimpleNamespace(host="0.0.0.0", port=18000, admin_port=None, site="both", open=False)
    assert cli.cmd_serve(args) == 1 and not started
    message = capsys.readouterr().err
    assert "沒有啟動" in message and "CRUDELAB_AUTH" in message and "--host 0.0.0.0" in message
    assert set(cli.LOCAL_HOSTS) == {"127.0.0.1", "localhost", "::1"}        # 只聽本機的照常能不開登錄啟動


# ------------------------------ ④ 限速、每日上限、記錄 ------------------------------

def test_tracker_limits_requests_per_minute_and_recovers(session):
    clock = Clock()
    tracker = access.Tracker(clock=clock, today=lambda: clock.day)
    limits = AccessSettings(requests_per_minute=5, histories_per_day=0)
    for _ in range(5):
        tracker.check("carol", "/api/menu", limits)
    with pytest.raises(access.Limited) as refused:
        tracker.check("carol", "/api/menu", limits)
    assert refused.value.kind == "minute" and "一分鐘最多 5 個" in refused.value.message
    tracker.check("dave", "/api/menu", limits)                               # 各算各的
    tracker.check("carol", "/api/menu", limits, limited=False)               # 管理員只記不限
    clock.now += 30
    with pytest.raises(access.Limited):
        tracker.check("carol", "/api/menu", limits)                          # 被拒絕的不算數，但這一分鐘還沒過
    clock.now += 31
    tracker.check("carol", "/api/menu", limits)                              # 過了一分鐘：恢復
    row = session.scalar(select(FrontUsage).where(FrontUsage.actor == "carol"))
    assert row.day == clock.day and row.limited == 2                         # 被拒絕時馬上記進庫裡
    logged = session.scalars(select(AuditLog).where(AuditLog.action == "front_limit")).all()
    assert [(a.actor, a.entity_id) for a in logged] == [("carol", "minute")]   # 一種上限一天只記一條操作日誌


def test_tracker_limits_distinct_histories_per_day_and_survives_a_restart(session):
    clock = Clock()
    tracker = access.Tracker(clock=clock, today=lambda: clock.day)
    limits = AccessSettings(requests_per_minute=0, histories_per_day=3)
    for path in ("/api/indicators/A/data", "/api/indicators/B/data", "/api/seasonal/C", "/api/indicators/A/data",
                 "/api/indicators/A/trace", "/api/menu"):
        tracker.check("carol", path, limits)                                 # 同一個再看、不是取歷史的接口：都不佔名額
    with pytest.raises(access.Limited) as refused:
        tracker.check("carol", "/api/indicators/D/data", limits)
    assert refused.value.kind == "day" and "3 個不同指標" in refused.value.message
    tracker.check("carol", "/api/seasonal/B", limits)                        # 看過的照樣能看
    tracker.flush()
    row = session.scalar(select(FrontUsage).where(FrontUsage.actor == "carol"))
    assert row.histories == ["A", "B", "C"] and row.requests == 7 and row.limited == 1
    # 重啟以後（換一份新的計數器）當天的名額從庫裡接上，不是從頭算
    restarted = access.Tracker(clock=clock, today=lambda: clock.day)
    with pytest.raises(access.Limited):
        restarted.check("carol", "/api/indicators/D/data", limits)
    restarted.check("carol", "/api/indicators/C/data", limits)
    # 第二天重新算，前一天的記錄留着
    clock.day += timedelta(days=1)
    restarted.check("carol", "/api/indicators/D/data", limits)
    restarted.flush()
    days = {r.day: r.histories for r in session.scalars(select(FrontUsage).where(FrontUsage.actor == "carol"))}
    assert days == {date(2026, 12, 31): ["A", "B", "C"], date(2027, 1, 1): ["D"]}
    assert AccessSettings().requests_per_minute == 240 and AccessSettings().histories_per_day == 150


def test_front_accounts_are_limited_and_the_admin_can_see_who_took_how_much(secured, session, monkeypatch):
    monkeypatch.setattr(access, "tracker", Small())
    carol = secured("front", "carol")
    codes = [i["code"] for i in carol.get("/api/indicators").json()][:5]
    seen = [carol.get(f"/api/indicators/{code}/data").status_code for code in codes]
    assert seen == [200, 200, 200, 429, 429]                                # 一天 3 個不同的指標
    assert "到了每天的上限" in carol.get(f"/api/indicators/{codes[4]}/data").json()["detail"]
    assert carol.get(f"/api/indicators/{codes[0]}/data").status_code == 200  # 看過的照樣能看（這一分鐘的第 5 個請求）
    assert carol.get("/api/meta").status_code == 200                         # 第 6 個
    refused = carol.get("/api/meta")                                         # 第 7 個：一分鐘 6 個用完了
    assert refused.status_code == 429 and "操作太頻繁" in refused.json()["detail"]
    # 管理員在前台不受限，但照樣記
    alice = secured("front", "alice")
    assert all(alice.get("/api/meta").status_code == 200 for _ in range(12))
    # 沒登錄的人被登錄擋住，不進記錄
    assert secured("front", None).get("/api/indicators").status_code == 401
    # 後台看得到：誰、哪天、多少請求、看了幾個指標、被拒絕幾次
    usage = secured("admin", "alice").get("/api/access/usage").json()
    assert usage["enabled"] is True
    rows = {r["actor"]: r for r in usage["rows"]}
    assert rows["carol"]["histories"] == 3 and rows["carol"]["limited"] >= 3 and rows["carol"]["requests"] == 6
    assert rows["alice"]["requests"] == 12 and rows["alice"]["limited"] == 0 and set(rows) == {"alice", "carol"}
    assert rows["carol"]["day"] == date.today().isoformat()
    kinds = {a.entity_id for a in session.scalars(select(AuditLog).where(AuditLog.action == "front_limit"))}
    assert kinds == {"day", "minute"}
    # 前台沒有這個接口；只讀、研究員帳號進不了後台
    assert carol.get("/api/access/usage").status_code in (404, 429)
    assert secured("admin", "bob").get("/api/access/usage").status_code == 403


def test_default_limits_stop_one_account_from_taking_everything_in_a_day(secured, session):
    """照正式的上限（一分鐘 240 個請求、一天 150 個不同的指標）模擬一個只讀帳號用腳本逐個取：
    原始序列一條都拿不到；指標的歷史拿到 150 個就停。前台看得到的指標有三百多個。"""
    carol = secured("front", "carol")
    everything = [i["code"] for i in carol.get("/api/indicators").json()]
    assert len(everything) > 300                                             # 前台看得到的指標
    taken = sum(carol.get(f"/api/indicators/{code}/data").status_code == 200 for code in everything[:165])
    assert taken == 150
    assert carol.get("/api/series/BRENT_M1/data").status_code in (404, 429)
    access.tracker.flush()
    row = session.scalar(select(FrontUsage).where(FrontUsage.actor == "carol"))
    assert len(row.histories) == 150 and row.limited >= 1


def test_without_login_nothing_is_limited_or_recorded(sites, session):
    """沒開登錄只能本機自己用（對外開放不讓啟動）：不限也不記，免得自己用着用着被擋。"""
    front = sites["front"]
    assert all(front.get("/api/meta").status_code == 200 for _ in range(260))
    access.tracker.flush()
    assert session.scalars(select(FrontUsage)).all() == []
    usage = sites["admin"].get("/api/access/usage").json()
    assert usage == {"enabled": False, "requests_per_minute": 240, "histories_per_day": 150, "rows": []}
