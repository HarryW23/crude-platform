"""手填的參數到期提醒：按每個參數的 review 規則（多少天 / 每年哪一天），到期沒更新也沒確認就提醒。"""
from datetime import date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from crudelab import jobs, notifications, parameters, scheduler
from crudelab.models import ParameterVersion
from crudelab.schema import ReviewRule

TODAY = date(2026, 12, 1)


def backdate(session, key: str, when: date) -> None:
    """把這個參數所有版本的錄入時間改到 when（模擬很久以前填的）。"""
    for v in session.scalars(select(ParameterVersion).where(ParameterVersion.key == key)):
        v.created_at = datetime(when.year, when.month, when.day, 9)
    session.flush()


def status(session, cfg, today=TODAY) -> dict[str, dict]:
    return {r["key"]: r for r in parameters.review_status(session, cfg.parameters, today)["rows"]}


def test_rules_are_on_what_people_type_in_and_not_on_constants(cfg):
    p = cfg.parameters
    assert p["OPEC_QUOTA_SAUDI"].review.days == 35 and p["CN_CRUDE_TARIFF"].review.yearly == "01-01"
    assert p["CN_CT_GASOLINE"].review.days == 365 and p["RM_CN_FUEL_SD_Y_GASOLINE"].review.days == 365
    assert p["GAL_PER_BBL"].review is None and p["BBL_PER_T_ESPO"].review is None       # 換算係數不會變
    assert p["SIG_WEIGHT_SPREAD"].review is None                                          # 權重由回測校準，不按日子催
    for bad in ({}, {"days": 30, "yearly": "01-01"}, {"yearly": "02-30"}, {"yearly": "1-1"}):
        with pytest.raises(ValueError):
            ReviewRule(**bad)


def test_days_rule_counts_from_the_last_change_or_confirmation(session, cfg):
    parameters.set_value(session, "OPEC_QUOTA_SAUDI", 10478, date(2026, 9, 1))
    assert status(session, cfg)["OPEC_QUOTA_SAUDI"]["status"] == "ok"
    backdate(session, "OPEC_QUOTA_SAUDI", TODAY - timedelta(days=36))
    row = status(session, cfg)["OPEC_QUOTA_SAUDI"]
    assert row["status"] == "due" and row["text"] == "上次更新或確認是 36 天前（2026-10-26），期限 35 天"
    assert "opec.org" in row["why"]
    assert status(session, cfg, TODAY - timedelta(days=1))["OPEC_QUOTA_SAUDI"]["status"] == "ok"   # 正好 35 天：還不算

    confirmed = parameters.confirm(session, "OPEC_QUOTA_SAUDI", "analyst")          # 看過了，沒有變
    assert (confirmed.value, confirmed.valid_from, confirmed.note) == (10478, date(2026, 9, 1), "確認沒有變化")
    assert status(session, cfg, date.today())["OPEC_QUOTA_SAUDI"]["status"] == "ok"
    assert [v.value for v in parameters.effective_versions(session, "OPEC_QUOTA_SAUDI")] == [10478]   # 數值、生效日不變
    assert status(session, cfg)["OPEC_QUOTA_IRAQ"]["status"] == "missing"            # 從沒填過
    with pytest.raises(parameters.ParameterError, match="還沒有數值"):
        parameters.confirm(session, "OPEC_QUOTA_IRAQ")


def test_yearly_rule_wants_this_years_value_once_the_day_has_passed(session, cfg):
    """進口關稅每年 1 月 1 日換：過了這天，要麼有當年生效的新版本，要麼這天之後確認過。"""
    parameters.set_value(session, "CN_CRUDE_TARIFF", 0.0, date(2026, 1, 1))
    backdate(session, "CN_CRUDE_TARIFF", date(2026, 1, 5))
    assert status(session, cfg, date(2026, 12, 31))["CN_CRUDE_TARIFF"]["status"] == "ok"    # 2026 年的已經填了
    row = status(session, cfg, date(2027, 1, 1))["CN_CRUDE_TARIFF"]
    assert row["status"] == "due" and row["text"] == "2027 年的新值（每年 01-01 更新）還沒有填"
    parameters.set_value(session, "CN_CRUDE_TARIFF", 0.01, date(2027, 1, 1))
    assert status(session, cfg, date(2027, 1, 2))["CN_CRUDE_TARIFF"]["status"] == "ok"

    parameters.set_value(session, "CN_PX_TARIFF", 0.02)                              # 關稅：年初看過沒變，確認即可
    backdate(session, "CN_PX_TARIFF", date(2026, 6, 1))
    assert status(session, cfg, date(2027, 1, 3))["CN_PX_TARIFF"]["status"] == "due"
    backdate(session, "CN_PX_TARIFF", date(2027, 1, 3))                              # 相當於 1 月 3 日點了確認
    assert status(session, cfg, date(2027, 1, 3))["CN_PX_TARIFF"]["status"] == "ok"


def test_job_notifies_and_recovers(session, cfg, settings, monkeypatch):
    sent = []
    monkeypatch.setattr(httpx, "post", lambda url, json=None, timeout=None: sent.append(json) or httpx.Response(
        200, json={"errcode": 0}, request=httpx.Request("POST", url)))
    monkeypatch.setenv("NOTIFY_WECOM_WEBHOOK", "https://example.com/hook")
    job = jobs.find_job(cfg, "CHECK_PARAMETERS")
    now = datetime(2026, 12, 1, 1, 20)

    def run(at):
        run_id = jobs.claim(job.code, at, "schedule")
        result = jobs.execute(cfg, settings, job, run_id)
        return result, notifications.after_run(cfg, job, run_id)

    result, event = run(now)
    assert result["status"] == "ok" and event is None                # 從沒填過的（配額、基準費率……）不發通知，只提一句
    assert "填過的都在期限內" in result["message"] and "個還沒有填過值" in result["message"]

    for key in ("OPEC_QUOTA_SAUDI", "OPEC_QUOTA_IRAQ"):              # 填過、之後過期了：這才提醒
        parameters.set_value(session, key, 1000.0)
        backdate(session, key, date.today() - timedelta(days=60))
    session.commit()
    result, event = run(now + timedelta(days=1))
    assert result["status"] == "failed" and event == "failure"
    assert result["message"].startswith("2 個手填的參數該更新了：\n") and "期限 35 天" in result["message"]
    assert result["message"].count("沙特配額") == 1 and "還沒有填過值" in result["message"].splitlines()[-1]
    assert sent[0]["text"]["content"].startswith("【crudelab】參數該更新了\n")
    assert "沒有變化，確認" in sent[0]["text"]["content"]

    for key in ("OPEC_QUOTA_SAUDI", "OPEC_QUOTA_IRAQ"):              # 看過沒變，確認：恢復
        parameters.confirm(session, key, "analyst")
    session.commit()
    result, event = run(now + timedelta(days=2))
    assert result["status"] == "ok" and event == "recovery"
    assert sent[-1]["text"]["content"].startswith("【crudelab】參數已更新")


def test_long_lists_are_truncated(session, cfg, settings):
    keys = [k for k, d in cfg.parameters.items() if d.review and d.review.days and not d.review.until]
    for key in keys[:12]:
        if not parameters.effective_versions(session, key):
            parameters.set_value(session, key, 1.0 if "_Y_" not in key else 0.01)
        backdate(session, key, date.today() - timedelta(days=4000))
    session.commit()
    result = jobs.run_now(cfg, settings, "CHECK_PARAMETERS")
    assert result["status"] == "failed" and f"……另有 {12 - jobs.MAX_LISTED} 個" in result["message"]


def test_api_and_schedule(sites, session, cfg):
    daily = next(j for j in scheduler.status(cfg)["jobs"] if j["code"] == "CHECK_PARAMETERS")
    assert daily["schedule"] == "周一至周五 09:20" and daily["enabled"]
    parameters.set_value(session, "OPEC_QUOTA_SAUDI", 10478)
    backdate(session, "OPEC_QUOTA_SAUDI", date.today() - timedelta(days=60))
    session.commit()
    front, admin = sites["front"], sites["admin"]
    for client in sites.values():
        body = client.get("/api/parameters/review").json()
        assert body["due"] == 1 and body["rows"][0]["key"] == "OPEC_QUOTA_SAUDI"
    listed = {p["key"]: p for p in admin.get("/api/parameters").json()}
    assert listed["OPEC_QUOTA_SAUDI"]["review"]["status"] == "due" and listed["GAL_PER_BBL"]["review"] is None
    assert front.post("/api/parameters/OPEC_QUOTA_SAUDI/confirm").status_code in (404, 405)   # 只有後台能確認
    assert admin.post("/api/parameters/OPEC_QUOTA_SAUDI/confirm").json()["value"] == 10478
    assert admin.get("/api/parameters/review").json()["due"] == 0
    versions = admin.get("/api/parameters/OPEC_QUOTA_SAUDI/versions").json()
    assert versions[0]["note"] == "確認沒有變化" and versions[0]["effective"]
    assert admin.post("/api/parameters/OPEC_QUOTA_IRAQ/confirm").status_code == 400            # 還沒有值


def test_yearly_rule_stays_due_across_new_year(session, cfg):
    """每年 7 月 1 日更新的參數拖到跨年還沒更新：1 月 1 日不會自己變回「在期限內」。"""
    definitions = {"CN_PX_TARIFF": cfg.parameters["CN_PX_TARIFF"].model_copy(
        update={"review": ReviewRule(yearly="07-01", why="測試用")})}
    parameters.set_value(session, "CN_PX_TARIFF", 0.02)
    backdate(session, "CN_PX_TARIFF", date(2025, 7, 2))

    def on(day):
        return parameters.review_status(session, definitions, day)["rows"][0]
    assert on(date(2026, 6, 30))["status"] == "ok"                       # 2025 年那次之後更新過
    assert on(date(2026, 7, 1))["status"] == "due"
    late = on(date(2027, 1, 1))
    assert late["status"] == "due" and late["text"] == "2026 年的新值（每年 07-01 更新）還沒有填"
    backdate(session, "CN_PX_TARIFF", date(2027, 1, 2))                  # 1 月 2 日補上了
    assert on(date(2027, 6, 30))["status"] == "ok" and on(date(2027, 7, 1))["status"] == "due"
    assert parameters._yearly_due("02-29", date(2028, 3, 1)) == date(2028, 2, 29)       # 閏年就是 29 日
    assert parameters._yearly_due("02-29", date(2027, 3, 1)) == date(2027, 2, 28)


def test_entry_time_is_read_in_the_schedule_timezone(session, cfg):
    """錄入時間在庫裡是 UTC：北京時間 1 月 1 日早上 7:30 確認的，按當地日子算是 1 月 1 日，不是前一天。"""
    parameters.set_value(session, "CN_PX_TARIFF", 0.02)
    for v in session.scalars(select(ParameterVersion).where(ParameterVersion.key == "CN_PX_TARIFF")):
        v.created_at = datetime(2026, 12, 31, 23, 30)                    # UTC = 北京時間 2027-01-01 07:30
    session.flush()
    day = date(2027, 1, 1)
    local = parameters.review_status(session, cfg.parameters, day, timezone="Asia/Shanghai")
    row = next(r for r in local["rows"] if r["key"] == "CN_PX_TARIFF")
    assert (row["status"], row["last"]) == ("ok", "2027-01-01")
    assert status(session, cfg, day)["CN_PX_TARIFF"]["status"] == "due"  # 不給時區：按 UTC 的日子，差一天


def test_confirming_does_not_mark_a_provisional_value_as_checked(session, cfg):
    """「沒有變化，確認」只是讓提醒重新計時；暫定值還是暫定值，煉廠頁的「N 項假設是暫定值」不能因此消失。"""
    from crudelab.models import Parameter
    key = "RM_CN_FUEL_SD_C_OPEX"
    param = session.get(Parameter, key)
    assert param.verified is False
    parameters.confirm(session, key, "analyst")
    assert param.verified is False
    parameters.set_verified(session, key, True)
    parameters.confirm(session, key, "analyst")
    assert param.verified is True
