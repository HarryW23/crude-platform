"""問答的兩個工具：查赴華到港（get_arrivals）、讓系統算（calc）。
起因（2026-12-23）：問「從赴華到港取數，2026 年 1–11 月中國原油總進口量、金額、均價」，查了 8 步沒有回答。
到港表不進序列和指標，原有的工具查不到；問答又不許模型自己加總、相乘，也沒有工具替它算。"""
from datetime import date, timedelta

import pytest
from test_kpler_arrivals import QUALITIES, QUALITY_NAME, STATUS_NAME, _store, table

from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, write_observations
from crudelab.llm import chat


def ctx_of(session, cfg):
    return chat._Ctx(session, cfg, IndicatorEngine(session, cfg))


def test_arrivals_by_month_with_a_rough_value(session, settings, cfg):
    """按自然月的到港量、這段時間的合計和日均；給了美元/桶的價格就粗算金額和按量加權的均價。數都由系統算好。"""
    daily = {d: [6000.0, 3000.0, 1000.0] for d in range(-75, 57)}                  # 2026-12-14 下載，每天 1 萬千桶
    _store(session, settings, table(QUALITIES, daily, days=(-75, 56)), QUALITY_NAME)
    prices = [Obs("BRENT_M1", date(2026, 10, 1) + timedelta(days=n), 80.0) for n in range(31)]
    prices += [Obs("BRENT_M1", date(2026, 11, 1) + timedelta(days=n), 90.0) for n in range(30)]
    write_observations(session, prices, "manual")
    session.commit()
    ctx = ctx_of(session, cfg)
    out = chat._run_tool(ctx, "get_arrivals", {"month_from": "2026-10", "month_to": "2026-11", "price": "BRENT_M1"})
    period = out["period"]
    assert (period["months"], period["days"], period["wan_bbl"], period["kbd"]) == (2, 61, 61000.0, 10000.0)
    assert period["yi_bbl"] == 6.1 and not period["includes_not_arrived"]
    # 10 月 3.1 億桶 × 80 + 11 月 3.0 億桶 × 90 = 248 + 270 = 518 億美元；均價按量加權
    assert [m["value_yi_usd"] for m in out["months"]] == [248.0, 270.0] and period["value_yi_usd"] == 518.0
    assert period["avg_price_usd_bbl"] == pytest.approx(518 / 6.1, abs=1e-4) and period["months_without_price"] == []
    assert "不是海關統計的進口金額" in period["how"] and "不含管道" in out["note"]
    # 不給範圍：排滿整月的都給；下載日所在的月、之後的月標出來
    everything = chat._run_tool(ctx, "get_arrivals", {})
    assert [(m["month"], m["status"]) for m in everything["months"]] == [
        ("2026-10", "已到"), ("2026-11", "已到"), ("2026-12", "部分還沒到"), ("2027-01", "整月還沒到")]
    assert everything["months"][2]["not_arrived_wan_bbl"] == 18000.0 and everything["period"]["includes_not_arrived"]
    assert "avg_price_usd_bbl" not in everything["months"][0]
    # 按品質拆：各月和整段最大的幾項，帶佔比
    by = chat._run_tool(ctx, "get_arrivals", {"by": "quality", "month_to": "2026-11", "top": 2})
    assert [(i["name"], i["share_pct"]) for i in by["period"]["items"]] == [("Medium Sour", 60.0), ("Light Sour", 30.0)]
    assert len(by["months"][0]["items"]) == 2
    # 用法不對：把話說清楚交還給模型
    assert "YYYY-MM" in chat._run_tool(ctx, "get_arrivals", {"month_from": "2026/10"})["error"]
    assert "現有的月份：2026-10 至 2027-01" in chat._run_tool(ctx, "get_arrivals", {"month_to": "2025-01"})["error"]
    assert "現在可以用的 by" in chat._run_tool(ctx, "get_arrivals", {"by": "grade"})["error"]
    assert "美元/桶的價格" in chat._run_tool(ctx, "get_arrivals", {"price": "KPLER_IMP_CHINA"})["error"]


def test_arrivals_tool_groups_terminals_by_province_and_says_when_empty(session, settings, cfg):
    empty = chat._run_tool(ctx_of(session, cfg), "get_arrivals", {})["error"]
    assert "還沒有導入卸貨地是 China 的 Kpler 到港表" in empty
    name = STATUS_NAME.replace("trade status", "destination installation")
    daily = {d: [5000.0, 3000.0, 2000.0] for d in range(-75, 57)}
    _store(session, settings, table(["Rizhao", "Yantai", "Dalian"], daily, days=(-75, 56)), name)
    out = chat._run_tool(ctx_of(session, cfg), "get_arrivals", {"by": "province", "month_to": "2026-11"})
    assert [(i["name"], i["share_pct"]) for i in out["period"]["items"]] == [("山東", 80.0), ("遼寧", 20.0)]


def test_calc_lets_the_system_do_the_arithmetic(session, cfg):
    """一段時間的合計、平均，幾條序列相乘相除：模型給公式，引擎算。"""
    points = [Obs("KPLER_IMP_CHINA", date(2026, 10, 1), 9000.0), Obs("KPLER_IMP_CHINA", date(2026, 11, 1), 11000.0)]
    points += [Obs("BRENT_M1", date(2026, 10, 1) + timedelta(days=n), 80.0) for n in range(31)]
    points += [Obs("BRENT_M1", date(2026, 11, 1) + timedelta(days=n), 90.0) for n in range(30)]
    points.append(Obs("BRENT_M1", date(2026, 12, 1), 85.0))            # month_avg 要等下個月有數才出上個月的
    points += [Obs("WTI_M1", date(2026, 10, 1) + timedelta(days=n), 76.0 + n % 2) for n in range(61)]
    write_observations(session, points, "manual")
    session.commit()
    ctx = ctx_of(session, cfg)
    span = {"date_from": "2026-10-01", "date_to": "2026-11-30"}
    total = chat._run_tool(ctx, "calc", {"formula": "KPLER_IMP_CHINA", "how": "total", **span})
    assert total["value"] == 9000 * 31 + 11000 * 30 and total["days"] == 61 and total["frequency"] == "monthly"
    assert total["inputs"] == {"KPLER_IMP_CHINA": "kb/d"}
    # 金額：千桶/日 × 當月均價 × 天數，除以 10 萬折成億美元
    amount = "KPLER_IMP_CHINA * month_avg(BRENT_M1) / 100000"
    value = chat._run_tool(ctx, "calc", {"formula": amount, "how": "total", **span})
    assert value["value"] == pytest.approx((9000 * 31 * 80 + 11000 * 30 * 90) / 1e5)
    mean = chat._run_tool(ctx, "calc", {"formula": "BRENT_M1 - WTI_M1", "how": "mean", "date_to": "2026-10-31"})
    assert mean["n"] == 31 and mean["value"] == pytest.approx(80 - (76 * 16 + 77 * 15) / 31, abs=1e-4)
    listed = chat._run_tool(ctx, "calc", {"formula": "BRENT_M1 / WTI_M1"})
    assert len(listed["points"]) == 60 and "只列最近 60 個" in listed["note"]
    assert chat._run_tool(ctx, "calc", {"formula": "CN_VAT_RATE * 100"})["frequency"] == "參數"
    # 用法不對
    assert "不是序列、指標或參數的代碼" in chat._run_tool(ctx, "calc", {"formula": "NOPE * 2"})["error"]
    assert "公式寫法不對" in chat._run_tool(ctx, "calc", {"formula": "BRENT_M1 +* 2"})["error"]
    assert "how 只能是" in chat._run_tool(ctx, "calc", {"formula": "BRENT_M1", "how": "median"})["error"]
    assert "YYYY-MM-DD" in chat._run_tool(ctx, "calc", {"formula": "BRENT_M1", "date_from": "十月"})["error"]
    empty = chat._run_tool(ctx, "calc", {"formula": "BRENT_M1", "how": "mean", "date_from": "2030-01-01"})
    assert empty["n"] == 0 and "沒有結果" in empty["status"]


def test_rules_tell_the_model_about_the_two_tools():
    for prompt in (chat._system_prompt(), chat._native_system_prompt()):
        assert "get_arrivals" in prompt and "calc" in prompt and f"最多 {chat.MAX_STEPS} 次" in prompt


def test_arrivals_in_tonnes_come_from_the_kt_tables_only(session, settings, cfg):
    """和海關這些按噸報的數比時按噸查：給的是千噸版表裡 Kpler 自己的噸數。沒有千噸版就照實說，不拿桶數折；
    金額只能按桶算。不指定單位時和原來一樣是桶。"""
    daily = {d: [6000.0, 3000.0, 1000.0] for d in range(-75, 57)}                  # 每天 1 萬千桶
    _store(session, settings, table(QUALITIES, daily, days=(-75, 56)), QUALITY_NAME)
    ctx = ctx_of(session, cfg)
    asked = {"month_from": "2026-10", "month_to": "2026-11"}
    error = chat._run_tool(ctx, "get_arrivals", {**asked, "unit": "t"})["error"]
    assert "還沒有按噸的到港量" in error and "不要拿桶數" in error
    light = {d: [840.0, 400.0, 160.0] for d in range(-75, 57)}                     # 千噸版：每天 1,400 千噸
    _store(session, settings, table(QUALITIES, light, days=(-75, 56)), QUALITY_NAME.replace("02h13", "02h20"))
    out = chat._run_tool(ctx_of(session, cfg), "get_arrivals", {**asked, "unit": "t", "by": "quality", "top": 1})
    period = out["period"]
    assert out["unit"] == "t" and "Kpler 按它自己的密度折好的噸" in out["units"]
    assert (period["wan_t"], period["kt_per_day"], period["yi_t"]) == (8540.0, 1400.0, pytest.approx(0.854))
    assert "wan_bbl" not in period and "kbd" not in period
    assert out["months"][0]["wan_t"] == 4340.0 and period["items"] == [
        {"name": "Medium Sour", "wan_t": 5124.0, "share_pct": 60.0}]
    whole = chat._run_tool(ctx_of(session, cfg), "get_arrivals", {"unit": "t"})
    assert whole["months"][2]["not_arrived_wan_t"] == pytest.approx(2520.0)
    barrels = chat._run_tool(ctx_of(session, cfg), "get_arrivals", asked)           # 不指定：照舊是桶
    assert barrels["unit"] == "bbl" and barrels["period"]["wan_bbl"] == 61000.0 and "wan_t" not in barrels["period"]
    assert "price 只能和" in chat._run_tool(ctx, "get_arrivals", {**asked, "unit": "t", "price": "BRENT_M1"})["error"]
    assert "unit 只能是" in chat._run_tool(ctx, "get_arrivals", {**asked, "unit": "kt"})["error"]
    for prompt in (chat._system_prompt(), chat._native_system_prompt()):          # 規則裡告訴模型什麼時候按噸查
        assert 'unit="t"' in prompt and "按噸報" in prompt


def test_arrivals_tool_only_answers_for_china_and_says_which_unit_exists(session, settings, cfg):
    """只有別的卸貨地的表（例如 Shandong）時不能把它當成全國的量給出去；只有千噸版時按桶查要說清楚。"""
    shandong = table(QUALITIES, {d: [600.0, 300.0, 100.0] for d in range(-75, 57)}, days=(-75, 56),
                     title="Shandong daily imports (")
    _store(session, settings, shandong, QUALITY_NAME.replace("China", "Shandong"))
    assert "卸貨地是 China" in chat._run_tool(ctx_of(session, cfg), "get_arrivals", {})["error"]
    light = {d: [840.0, 400.0, 160.0] for d in range(-75, 57)}
    _store(session, settings, table(QUALITIES, light, days=(-75, 56)), QUALITY_NAME.replace("02h13", "02h20"),
           accept_hold=True)
    assert "只有按噸的到港表" in chat._run_tool(ctx_of(session, cfg), "get_arrivals", {})["error"]
    out = chat._run_tool(ctx_of(session, cfg), "get_arrivals", {"unit": "t", "month_to": "2026-11"})
    assert out["zone"] == "China" and out["period"]["kt_per_day"] == 1400.0
