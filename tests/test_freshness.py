"""數據斷更提醒。"""
import shutil
from datetime import date, datetime, timedelta

import httpx
import pytest
import yaml

from crudelab import db, freshness, jobs, notifications, scheduler
from crudelab.config import ConfigError, load_config
from crudelab.ingest import Obs, write_observations
from crudelab.models import Observation
from crudelab.schema import FreshnessRule
from crudelab.settings import PROJECT_ROOT

TODAY = date(2026, 11, 18)                               # 周三
NOW = datetime(2026, 11, 18, 1, 15)                      # 上海 09:15 = UTC 01:15


def put(session, code, day, value=1.0, received=None):
    write_observations(session, [Obs(code, day, value)], "manual", now=received or NOW - timedelta(hours=1))
    session.commit()


def rows(session, cfg, now=NOW):
    return {r["code"]: r for r in freshness.check(session, cfg, now)["rows"]}


def test_lag_counting():
    weekdays, calendar = FreshnessRule(max_days=3, count="weekdays"), FreshnessRule(max_days=14)
    friday = date(2026, 11, 13)
    assert [freshness.lag(weekdays, friday, friday + timedelta(days=d)) for d in range(0, 6)] == [0, 0, 0, 1, 2, 3]
    assert freshness.lag(weekdays, friday, date(2026, 11, 19)) == 4                  # 周四：超過 3 個工作日
    assert freshness.lag(calendar, friday, TODAY) == 5 and freshness.lag(calendar, TODAY, friday) == 0


def test_daily_weekly_and_monthly_rules(session, cfg):
    put(session, "BRENT_M1", date(2026, 11, 13))          # 上周五：到周三是 3 個工作日，還在期限內
    put(session, "WTI_M1", date(2026, 11, 12))            # 上周四：4 個工作日 → 斷更
    put(session, "EIA_CRUDE_STOCKS", date(2026, 11, 6))   # 周度：12 天，在 14 天內
    put(session, "EIA_CUSHING_STOCKS", date(2026, 10, 30))  # 19 天 → 斷更
    # 月度帶預測期：最新日期在未來，看的是收到的時間
    put(session, "STEO_OPEC_SUPPLY", date(2027, 6, 1), received=NOW - timedelta(days=10))
    put(session, "STEO_OECD_DEMAND", date(2027, 6, 1), received=NOW - timedelta(days=50))
    # 官價：override 用 received
    put(session, "ARAB_LIGHT_OSP_ASIA", date(2026, 11, 1), received=NOW - timedelta(days=30))
    r = rows(session, cfg)
    assert r["BRENT_M1"]["status"] == "fresh" and r["BRENT_M1"]["lag"] == 3
    assert r["WTI_M1"]["status"] == "stale" and r["WTI_M1"]["lag"] == 4
    assert r["EIA_CRUDE_STOCKS"]["status"] == "fresh" and r["EIA_CUSHING_STOCKS"]["status"] == "stale"
    assert r["STEO_OPEC_SUPPLY"]["status"] == "fresh" and r["STEO_OPEC_SUPPLY"]["last"] == "2026-11-08"
    assert r["STEO_OECD_DEMAND"]["status"] == "stale" and r["STEO_OECD_DEMAND"]["lag"] == 50
    assert r["ARAB_LIGHT_OSP_ASIA"]["basis"] == "received" and r["ARAB_LIGHT_OSP_ASIA"]["status"] == "fresh"
    assert "SC_M1" not in r                                # 從沒導入過、也沒要求的序列：不打擾
    result = freshness.check(session, cfg, NOW)
    assert (result["stale"], result["fresh"], result["problems"]) == (3, 4, 3)
    worst_first = ["STEO_OECD_DEMAND", "EIA_CUSHING_STOCKS", "WTI_M1"]
    assert [x["code"] for x in result["rows"][:3]] == worst_first
    assert freshness.summary_line(r["WTI_M1"]) == "WTI 期貨 M1：最新數據 2026-11-12，已 4 個工作日（期限 3）"


def test_required_ignore_overrides_and_validation(session, cfg, tmp_path):
    target = tmp_path / "config"
    shutil.copytree(PROJECT_ROOT / "config", target)
    path = target / "freshness.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    strict = {"series": "BRENT_M1", "max_days": 1, "count": "weekdays"}
    doc.update(required=["SC_M1"], ignore=["WTI_M1"], overrides=[strict])
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    custom = load_config(target)
    put(session, "BRENT_M1", date(2026, 11, 13))
    put(session, "WTI_M1", date(2020, 1, 1))
    r = rows(session, custom)
    assert r["SC_M1"]["status"] == "never" and r["SC_M1"]["required"]
    assert r["WTI_M1"]["status"] == "ignored" and r["BRENT_M1"]["status"] == "stale"
    assert freshness.summary_line(r["SC_M1"]) == "上海原油期貨 M1：從沒有過數據"

    doc.update(required=["NOPE"], ignore=["ALSO_NOPE"], overrides=[])
    doc["defaults"].pop("weekly")
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(target)
    assert "required：NOPE 不是序列" in str(exc.value) and "ignore：ALSO_NOPE" in str(exc.value)
    assert "defaults 缺少：weekly" in str(exc.value)


def test_check_job_notifies_with_its_own_wording(session, cfg, settings, monkeypatch):
    sent = []
    monkeypatch.setattr(httpx, "post", lambda url, json=None, timeout=None: sent.append(json) or httpx.Response(
        200, json={"errcode": 0}, request=httpx.Request("POST", url)))
    monkeypatch.setenv("NOTIFY_WECOM_WEBHOOK", "https://example.com/hook")
    job = jobs.find_job(cfg, "CHECK_FRESHNESS")

    def run(at):
        run_id = jobs.claim(job.code, at, "schedule")
        result = jobs.execute(cfg, settings, job, run_id)
        return result, notifications.after_run(cfg, job, run_id)

    monkeypatch.setattr(freshness, "today_in", lambda cfg, now=None: TODAY)
    assert run(NOW)[0]["status"] == "skipped"              # 沒有任何數據：無從檢查
    put(session, "WTI_M1", date(2026, 11, 12))
    result, event = run(NOW + timedelta(days=1))
    assert result["status"] == "failed" and event == "failure"
    assert "1 條序列超過期限沒有更新" in result["message"] and "WTI 期貨 M1" in result["message"]
    assert sent[0]["text"]["content"].startswith("【crudelab】數據斷更\n1 條序列")
    put(session, "WTI_M1", date(2026, 11, 18))
    result, event = run(NOW + timedelta(days=2))
    assert result["status"] == "ok" and event == "recovery"
    assert sent[-1]["text"]["content"].startswith("【crudelab】數據已恢復更新")


def test_long_lists_are_truncated(session, cfg, settings, monkeypatch):
    monkeypatch.setattr(freshness, "today_in", lambda cfg, now=None: TODAY)
    for code in [c for c, s in cfg.series.items() if s.frequency == "daily"][:12]:
        put(session, code, date(2026, 10, 1))
    result = jobs.run_now(cfg, settings, "CHECK_FRESHNESS")
    assert result["message"].count("\n") == 1 + jobs.MAX_LISTED and "另有 4 條" in result["message"]


def test_scheduled_and_visible_on_both_sites(sites, session, cfg, settings):
    daily = next(j for j in scheduler.status(cfg)["jobs"] if j["code"] == "CHECK_FRESHNESS")
    assert daily["schedule"] == "周一至周五 09:15" and daily["enabled"]
    put(session, "WTI_M1", date(2020, 1, 2))
    for client in sites.values():
        body = client.get("/api/freshness").json()
        assert body["problems"] == 1 and body["rows"][0]["code"] == "WTI_M1"
    with db.session_scope() as s:
        assert s.query(Observation).count() == 1


def _days(n, end=TODAY):
    """end 之前（含）的 n 個工作日，按時間順序。"""
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def test_repeated_quotes_count_as_stale(session, cfg):
    """升貼水、現貨連續 5 天以上同一個數：數據商在沿用舊值，日期每天都是新的，原來的斷更檢查看不出來。"""
    days = _days(12)
    for i, d in enumerate(days):
        put(session, "WTI_MEH_DIFF", d, 1.55 if i >= 4 else 1.0 + i / 10)      # 最後 8 天都是 1.55
        put(session, "MARS_DIFF", d, 0.3 if i >= 8 else 0.1 * i)               # 最後 4 天相同：還不算
        put(session, "BRENT_M1", d, 80.0)                                          # 期貨：不查重複
    r = rows(session, cfg)
    meh = r["WTI_MEH_DIFF"]
    assert meh["status"] == "stale" and meh["lag"] == 0
    assert meh["repeat"] == {"since": days[4].isoformat(), "n": 8, "value": 1.55,
                               "text": f"從 {days[4]} 起連續 8 個數據點都是 1.55"}
    assert freshness.summary_line(meh) == (f"WTI 休斯頓升貼水：從 {days[4]} 起連續 8 個數據點都是 1.55，"
                                             "多半是數據商在沿用舊值，不是新報價")
    assert r["MARS_DIFF"]["status"] == "fresh" and "repeat" not in r["MARS_DIFF"]
    assert r["BRENT_M1"]["status"] == "fresh" and "repeat" not in r["BRENT_M1"]

    # 規則可以改：max_run、加查某條期貨、忽略某條升貼水
    rule = cfg.freshness.repeats
    cfg.freshness.repeats = rule.model_copy(update={"max_run": 4, "series": ["BRENT_M1"],
                                                    "ignore": ["WTI_MEH_DIFF"]})
    try:
        r = rows(session, cfg)
        assert r["MARS_DIFF"]["repeat"]["n"] == 4 and r["BRENT_M1"]["repeat"]["n"] == 12
        assert r["WTI_MEH_DIFF"]["status"] == "fresh"
    finally:
        cfg.freshness.repeats = rule


def test_repeat_rule_is_validated(tmp_path):
    root = tmp_path / "config"
    shutil.copytree(PROJECT_ROOT / "config", root)
    data = yaml.safe_load((root / "freshness.yaml").read_text(encoding="utf-8"))
    data["repeats"] = {"max_run": 5, "series": ["NOPE"]}
    (root / "freshness.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ConfigError, match="repeats.series：NOPE 不是序列"):
        load_config(root)


def test_weekend_copies_and_posted_prices_do_not_trip_the_repeat_check(session, cfg):
    """周末照抄周五的點不算；掛牌價（slow）幾天不動是常態，連續 15 個工作日不變才報。"""
    from crudelab import repeats
    friday = date(2026, 11, 6)
    points = [(friday + timedelta(days=i), 8459.0) for i in range(5)]             # 周五到下周二：5 個點，3 個工作日
    assert repeats.trailing(points).n == 3 and repeats.runs(points, 5) == []
    monday = date(2026, 11, 2)
    weeks = [(monday + timedelta(days=i), 7000.0) for i in range(26) if (monday + timedelta(days=i)).weekday() < 5]
    raised = weeks + [(date(2026, 11, 28), 7150.0), (date(2026, 11, 29), 7150.0)]   # 周末調了價：重複段斷了
    assert repeats.trailing(weeks).n == 20
    assert (repeats.trailing(raised).n, repeats.trailing(raised).value) == (1, 7150.0)
    same = weeks + [(date(2026, 11, 28), 7000.0)]                                    # 周末照抄：還是那一段
    assert repeats.trailing(same).n == 20
    rule = cfg.freshness.repeats
    assert (rule.limit("SD_GASOLINE_92"), rule.limit("DATED_BRENT")) == (15, 5)
    assert "SD_GASOLINE_92" in rule.slow and "CPC_DIFF" in rule.ignore
    days = _days(16)
    for i, d in enumerate(days):
        put(session, "SD_GASOLINE_92", d, 8459.0 if i >= 2 else 8400.0 + i)       # 最後 14 個工作日不變：掛牌價，還不算
        put(session, "SD_PETCOKE", d, 2400.0)                                      # 16 個工作日不變：報
    r = rows(session, cfg)
    assert r["SD_GASOLINE_92"]["status"] == "fresh" and "repeat" not in r["SD_GASOLINE_92"]
    assert r["SD_PETCOKE"]["status"] == "stale" and r["SD_PETCOKE"]["repeat"]["n"] == 16
