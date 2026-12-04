"""月度數據的發佈日曆和「正式值 + 暫估值」：最新一個月有的數出了、有的還沒出時，指標怎麼顯示。"""
import shutil
from datetime import date, datetime

import pytest
import yaml
from sqlalchemy import delete

from crudelab import freshness, releases, reports
from crudelab.config import ConfigError, load_config
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, write_observations
from crudelab.models import Observation
from crudelab.settings import PROJECT_ROOT

TODAY = date(2026, 12, 4)
SHARE = "CN_CRUDE_IMP_RUSSIA_SHARE"
# 鋼聯終端 2026-12-03 導出的真實數字：海關總量（千克）到 10 月，分國別（噸）這裡只放到 9 月
IMPORTS = {"2026-08": 37928411949, "2026-09": 37095537406, "2026-10": 41937864741}
RUSSIA = {"2026-08": 11223379.0, "2026-09": 9940931.6}


def put(session, code, months: dict[str, float], received: datetime | None = None) -> None:
    obs = [Obs(code, date.fromisoformat(m + "-01"), v) for m, v in months.items()]
    write_observations(session, obs, "manual", now=received or datetime(2026, 12, 3, 8, 0))
    session.commit()


@pytest.fixture()
def on(monkeypatch):
    """把「今天」定在某一天（引擎和發佈日曆都按它算）。"""
    def fix(day: date) -> None:
        monkeypatch.setattr(IndicatorEngine, "_today", lambda self: day)
        monkeypatch.setattr(freshness, "today_in", lambda cfg, now=None: day)
    fix(TODAY)
    return fix


def test_when_a_month_is_expected_and_how_late_it_is(cfg):
    by_country = releases.rule_for(cfg, "CN_CRUDE_IMP_RUSSIA")
    assert (by_country.day, by_country.tolerance_days) == (20, 10)
    october = date(2026, 10, 1)
    assert releases.expected(by_country, october) == date(2026, 11, 20)
    states = {d: releases.status(cfg, "CN_CRUDE_IMP_RUSSIA", october, date.fromisoformat(d)) for d in
              ("2026-11-19", "2026-11-20", "2026-11-30", "2026-12-01", "2026-12-04")}
    assert [s.state for s in states.values()] == ["not_due", "due", "due", "late", "late"]
    assert [s.days_late for s in states.values()] == [0, 0, 0, 1, 4]
    assert "還沒到發佈時間：通常 11 月 20 日前後發佈（海關總署（分國別））" in states["2026-11-19"].text
    assert states["2026-12-04"].text.endswith("已經過了 14 天")

    # 1 月的海關數據和 2 月的一起在 3 月發；統計局不單獨公佈 1、2 月的加工量
    assert releases.expected(by_country, date(2027, 1, 1)) == date(2027, 3, 20)
    assert releases.expected(by_country, date(2026, 12, 1)) == date(2027, 1, 20)    # 跨年
    nbs = releases.status(cfg, "CN_CRUDE_RUNS_NBS", date(2027, 2, 1), date(2027, 6, 1))
    assert nbs.state == "skipped" and "不單獨公佈" in nbs.text
    assert releases.status(cfg, "BRENT_M1", october, TODAY).state == "unknown"    # 沒登記的序列
    # 發佈日寫 31 日、那個月沒有 31 日：取月末
    rule = by_country.model_copy(update={"day": 31, "late_months": {}})
    assert releases.expected(rule, date(2027, 1, 1)) == date(2027, 2, 28)


def test_official_value_uses_the_latest_complete_month_and_the_estimate_is_shown_beside_it(session, cfg, on):
    put(session, "CN_CRUDE_IMPORTS", IMPORTS)
    put(session, "CN_CRUDE_IMP_RUSSIA", RUSSIA)
    engine = IndicatorEngine(session, cfg)
    official = engine.compute(SHARE)
    assert [str(d.date()) for d in official.index] == ["2026-08-01", "2026-09-01"]    # 10 月不拿 9 月的分國數去除
    summary = engine.summary(SHARE)
    assert summary["last_date"] == "2026-09-01" and round(summary["last_value"], 2) == 26.80
    pending = summary["pending"]
    assert pending["period"] == "2026-10-01" and pending["label"] == "2026 年 10 月"
    # 暫估：9 月的日均量沿用到 10 月（994.09 萬噸 × 31 / 30），除以 10 月的總進口
    assert round(pending["estimate"], 2) == round(994.09316 * 31 / 30 / 4193.7864741 * 100, 2) == 24.49
    assert pending["how"] == "中國自俄羅斯進口原油沿用 2026-09 的日均量"
    assert pending["late"] is True    # 11 月 20 日該出，已過寬限
    assert pending["text"].startswith("2026 年 10 月還不能完整計算，缺：中國自俄羅斯進口原油（比平時晚了，通常 11 月")
    missing = pending["missing"][0]
    assert (missing["code"], missing["last_period"]) == ("CN_CRUDE_IMP_RUSSIA", "2026-09")
    assert missing["release"]["state"] == "late"
    # 算過暫估之後，正式值、歷史曲線都不變；暫估視圖是另一個引擎
    assert engine.compute(SHARE).equals(official) and engine.estimating() is not engine
    assert str(engine.estimating().compute(SHARE).index[-1].date()) == "2026-10-01"
    assert engine.trace(SHARE, date(2026, 10, 1))["value"] is None

    on(date(2026, 11, 10))    # 還沒到發佈時間：不算晚
    early = IndicatorEngine(session, cfg).summary(SHARE)["pending"]
    assert early["late"] is False and "還沒到發佈時間" in early["text"] and round(early["estimate"], 2) == 24.49
    on(date(2026, 10, 20))    # 10 月還沒過完：一樣給暫估
    assert IndicatorEngine(session, cfg).summary(SHARE)["pending"]["period"] == "2026-10-01"
    on(date(2026, 9, 20))    # 站在 9 月看：10 月是未來，不提
    assert IndicatorEngine(session, cfg).summary(SHARE)["pending"] is None


def test_nothing_pending_when_every_input_has_the_month(session, cfg, on):
    put(session, "CN_CRUDE_IMPORTS", IMPORTS)
    put(session, "CN_CRUDE_IMP_RUSSIA", {**RUSSIA, "2026-10": 10031379.3})
    engine = IndicatorEngine(session, cfg)
    summary = engine.summary(SHARE)
    assert summary["last_date"] == "2026-10-01" and round(summary["last_value"], 1) == 23.9
    assert summary["pending"] is None and engine.estimate_info(SHARE) is None    # 11 月誰都還沒有：不提
    assert engine.summary("SPR_BRENT_WTI")["pending"] is None    # 日度指標沒有這回事


def test_an_input_missing_for_more_than_one_period_is_not_estimated(session, cfg, on):
    put(session, "CN_CRUDE_IMPORTS", IMPORTS)
    put(session, "CN_CRUDE_IMP_RUSSIA", {"2026-08": RUSSIA["2026-08"]})
    assert cfg.releases.max_carry == 1
    info = IndicatorEngine(session, cfg).estimate_info(SHARE)
    assert list(info["periods"]) == ["2026-09-01"]    # 9 月：沿用 8 月。10 月要沿用兩期之前的，不給
    pending = info["pending"]    # 提示的是有真數的最新一期：10 月，只說缺什麼
    assert pending["period"] == "2026-10-01" and pending["estimate"] is None and pending["how"] is None
    assert pending["missing"][0]["last_period"] == "2026-08"
    assert info["periods"]["2026-09-01"]["how"] == "中國自俄羅斯進口原油沿用 2026-08 的日均量"


def test_january_and_february_runs_fall_back_to_longzhong(session, cfg, on):
    """統計局不單獨公佈 1、2 月的加工量：平衡表那兩個月的正式值留空，暫估改用隆眾的加工量。"""
    months = ["2025-12", "2026-01", "2026-02", "2026-03"]
    put(session, "CN_CRUDE_PRODUCTION", dict(zip(months, [1830.0, 1850.0, 1680.0, 1860.0], strict=True)))
    put(session, "CN_CRUDE_APPARENT", dict(zip(months, [6500.0, 6600.0, 5900.0, 6700.0], strict=True)))
    put(session, "CN_CRUDE_RUNS_NBS", {"2025-12": 6200.0, "2026-03": 6300.0})
    put(session, "CN_CRUDE_RUNS_LZ", dict(zip(months, [6320.0, 6328.0, 5873.0, 6420.0], strict=True)))
    on(date(2026, 4, 28))
    engine = IndicatorEngine(session, cfg)
    assert [str(d.date()) for d in engine.compute("BAL_CN_CRUDE_BALANCE").index] == ["2025-12-01", "2026-03-01"]
    info = engine.estimate_info("BAL_CN_CRUDE_D_RUNS")
    assert list(info["periods"]) == ["2026-01-01", "2026-02-01"]
    january = info["periods"]["2026-01-01"]
    assert round(january["value"]) == round(6328.0 / 31 * 73.3)    # 萬噸 ÷ 天 × 千桶/萬噸
    assert january["how"] == "中國原油加工量（統計局）改用「中國原油加工量（隆眾）」"
    assert january["missing"][0]["release"]["state"] == "skipped"
    assert info["pending"] is None    # 3 月是完整的，4 月誰都還沒有
    balance = engine.estimate_info("BAL_CN_CRUDE_BALANCE")
    assert list(balance["periods"]) == ["2026-01-01", "2026-02-01"]

    # 3 月的統計局數據還沒導進來之前（3 月底、4 月初）也一樣：1、2 月都有暫估，提示停在 2 月，不會卡在 1 月
    session.execute(delete(Observation).where(Observation.series_code == "CN_CRUDE_RUNS_NBS",
                                               Observation.obs_date == date(2026, 3, 1)))
    session.commit()
    for day in (date(2026, 2, 27), date(2026, 3, 25), date(2026, 4, 10)):
        on(day)
        early = IndicatorEngine(session, cfg)
        assert list(early.estimate_info("BAL_CN_CRUDE_BALANCE")["periods"])[:2] == ["2026-01-01", "2026-02-01"]
    on(date(2026, 2, 27))
    stuck = IndicatorEngine(session, cfg).summary("BAL_CN_CRUDE_D_RUNS")["pending"]
    assert stuck["period"] == "2026-02-01" and stuck["final"] is True and stuck["late"] is False
    assert stuck["text"].startswith("2026 年 2 月沒有正式值，缺：中國原油加工量（統計局）（統計局不單獨公佈")
    on(date(2026, 4, 28))    # 3 月其他數都有了，統計局的過了寬限還沒有：提醒
    late = IndicatorEngine(session, cfg).summary("BAL_CN_CRUDE_BALANCE")["pending"]
    assert late["period"] == "2026-03-01" and late["late"] is True and late["final"] is False
    put(session, "CN_CRUDE_RUNS_NBS", {"2026-03": 6300.0})

    # 4 月：隆眾的加工量月初就有，統計局的要到 5 月中。加工量這一項可以用隆眾的先頂上；
    # 平衡還不行：產量、表觀消費都只能沿用 3 月的，沒有一項是 4 月的正式數
    put(session, "CN_CRUDE_RUNS_LZ", {"2026-04": 6100.0})
    on(date(2026, 5, 6))
    engine = IndicatorEngine(session, cfg)
    runs = engine.summary("BAL_CN_CRUDE_D_RUNS")["pending"]
    assert runs["period"] == "2026-04-01" and round(runs["estimate"]) == round(6100.0 / 30 * 73.3)
    assert runs["late"] is False and "還沒到發佈時間，通常 5 月 17 日前後" in runs["text"]
    assert engine.summary("BAL_CN_CRUDE_BALANCE")["pending"] is None
    assert "2026-04-01" not in engine.estimate_info("BAL_CN_CRUDE_BALANCE")["periods"]
    # 1、2 月本來就不發：不算斷更；3 月的數過了平時的日子（4 月 17 日 + 7 天）還沒有才算
    assert releases.overdue(cfg, "CN_CRUDE_RUNS_NBS", date(2025, 12, 1), date(2026, 4, 10)) is None
    period, st = releases.overdue(cfg, "CN_CRUDE_RUNS_NBS", date(2025, 12, 1), date(2026, 4, 28))
    assert period == date(2026, 3, 1) and st.state == "late" and st.days_late == 4


def test_staleness_follows_the_release_calendar(session, cfg, on):
    long_ago = datetime(2026, 9, 25, 8, 0)    # 70 天前收到的
    put(session, "CN_CRUDE_PRODUCTION", {"2026-10": 1845.4}, received=long_ago)    # 11 月的 12 月 17 日才出
    put(session, "CN_CRUDE_IMP_RUSSIA", RUSSIA, received=long_ago)    # 10 月的 11 月 20 日就該出
    put(session, "CN_CRUDE_RUNS_NBS", {"2025-12": 6200.0}, received=long_ago)
    put(session, "STEO_OPEC_SUPPLY", {"2026-10": 104.0}, received=long_ago)    # 沒登記的：照舊按 40 天
    rows = {r["code"]: r for r in freshness.check(session, cfg, datetime(2026, 12, 4, 1, 0))["rows"]}
    production, russia = rows["CN_CRUDE_PRODUCTION"], rows["CN_CRUDE_IMP_RUSSIA"]
    assert production["status"] == "fresh" and production["basis"] == "release" and "按發佈日曆" in production["rule"]
    assert russia["status"] == "stale" and russia["release"]["period"] == "2026-10-01"
    assert freshness.summary_line(russia).startswith("中國自俄羅斯進口原油：2026 年 10 月的數比平時晚了：通常 11 月")
    assert rows["CN_CRUDE_RUNS_NBS"]["status"] == "stale"    # 3 月起的都沒有
    assert rows["STEO_OPEC_SUPPLY"]["status"] == "stale" and rows["STEO_OPEC_SUPPLY"]["basis"] == "received"


def test_pages_and_reports_get_the_estimate(session, cfg, client, on):
    put(session, "CN_CRUDE_IMPORTS", IMPORTS)
    put(session, "CN_CRUDE_IMP_RUSSIA", RUSSIA)
    months = ["2026-08", "2026-09", "2026-10"]
    put(session, "CN_CRUDE_PRODUCTION", dict(zip(months, [1843.3, 1821.0, 1845.4], strict=True)))
    put(session, "CN_CRUDE_APPARENT", dict(zip(months[:2], [5610.1, 5527.9], strict=True)))
    put(session, "CN_CRUDE_RUNS_NBS", dict(zip(months, [5907.3, 5747.7, 5830.2], strict=True)))

    listed = {i["code"]: i for i in client.get("/api/indicators?module=balance").json()}
    assert listed[SHARE]["last_date"] == "2026-09-01" and round(listed[SHARE]["pending"]["estimate"], 2) == 24.49

    table = client.get("/api/balances/CN_CRUDE?past=3&future=0").json()
    assert [p["date"] for p in table["periods"]] == ["2026-08-01", "2026-09-01", "2026-10-01"]
    assert table["balance"]["last_date"] == "2026-09-01" and table["balance"]["pending"]["period"] == "2026-10-01"
    row = {r["indicator"].removeprefix("BAL_CN_CRUDE_"): r for r in table["rows"]}
    # 10 月：產量、加工量有正式值（沒有暫估）；淨進口缺表觀消費，沿用 9 月的日均量算出暫估；平衡跟著是暫估
    assert row["S_PRODUCTION"]["values"][2] is not None and row["S_PRODUCTION"]["estimates"] == [None, None, None]
    assert row["S_NET_IMPORTS"]["values"][2] is None and row["BALANCE"]["values"][2] is None
    net = (5527.9 * 31 / 30 - 1845.4) / 31 * 73.3
    assert round(row["S_NET_IMPORTS"]["estimates"][2]) == round(net)
    assert round(row["BALANCE"]["estimates"][2]) == round(net + 1845.4 / 31 * 73.3 - 5830.2 / 31 * 73.3)
    assert all(v is None for r in table["rows"] for v in r["estimates"][:2])    # 有正式值的月份沒有暫估
    assert table["estimate_notes"] == {"2026-10-01": "中國原油表觀消費量沿用 2026-09 的日均量"}

    calendar = client.get("/api/releases").json()
    by_code = {r["code"]: r for r in calendar["rows"]}
    assert calendar["today"] == "2026-12-04" and calendar["max_carry"] == 1
    assert calendar["rows"][0]["state"] == "late"    # 晚了的排最前
    russia = by_code["CN_CRUDE_IMP_RUSSIA"]
    assert (russia["last_period"], russia["next_period"], russia["expected"], russia["state"]) == \
        ("2026-09", "2026-10", "2026-11-20", "late")
    production, saudi = by_code["CN_CRUDE_PRODUCTION"], by_code["CRUDE_PROD_SAUDI"]
    assert production["state"] == "not_due" and production["expected"] == "2026-12-17"
    assert saudi["last_period"] is None and saudi["text"] == "還沒有導入過數據"
    assert "CN_CRUDE_EXPORTS" not in by_code    # 有些月份海關不公佈，沒有固定的日子：不登記
    assert not any(r["verified"] for r in calendar["rows"])    # 初稿，都還沒核對

    facts = reports.build_facts(session, cfg, "monthly")
    text = reports.render_markdown(facts)
    assert "自俄羅斯進口佔比：2026 年 10 月還不能完整計算，缺：中國自俄羅斯進口原油" in text
    assert "暫估 24.49 pct（中國自俄羅斯進口原油沿用 2026-09 的日均量；真數出來後以真數為準）" in text
    assert "表裡是最新的完整月份。" in text


def test_estimates_never_reach_signals_or_backtests(session, cfg, on):
    """暫估只用來顯示。信號、回測拿的是 compute() 的結果，裡面沒有暫估的期間。"""
    put(session, "CN_CRUDE_IMPORTS", IMPORTS)
    put(session, "CN_CRUDE_IMP_RUSSIA", RUSSIA)
    engine = IndicatorEngine(session, cfg)
    before = engine.compute(SHARE).copy()
    engine.summary(SHARE)
    engine.estimate_info(SHARE)
    assert engine.compute(SHARE).equals(before) and SHARE in engine._computed
    assert not engine._estimating and engine.estimating()._estimating
    assert engine.series_values("CN_CRUDE_IMP_RUSSIA").index.max() == before.index.max()    # 原始序列沒被補過


def test_the_calendar_is_validated(tmp_path):
    target = tmp_path / "config"
    shutil.copytree(PROJECT_ROOT / "config", target)
    path = target / "releases.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["rules"] += [{"series": ["NOPE", "BRENT_M1", "CN_CRUDE_IMPORTS"], "publisher": "測試", "day": 10},
                     {"series": ["STEO_OPEC_SUPPLY"], "publisher": "測試二", "day": 10, "fallback": "CN_CRUDE_RUNS_LZ"}]
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(target)
    message = str(exc.value)
    assert "NOPE 不是序列" in message and "BRENT_M1 不是月度序列" in message
    assert "CN_CRUDE_IMPORTS 已經在第 1 條規則裡了" in message
    assert "fallback CN_CRUDE_RUNS_LZ 的單位或頻率和 STEO_OPEC_SUPPLY 不一樣" in message

    path.unlink()    # 沒有這個文件：沒有日曆，月度指標照舊對齊
    assert load_config(target).releases.rules == []
    for bad in ({"day": 0}, {"day": 10, "months_after": 7}, {"day": 10, "typo": 1}):
        path.write_text(yaml.safe_dump({"rules": [{"series": ["CN_CRUDE_IMPORTS"], "publisher": "x", **bad}]}),
                        encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(target)
