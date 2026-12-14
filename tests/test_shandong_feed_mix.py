"""山東地煉模型 2026-12 加的四樣：Brent M+2 當日口徑、進料配比（按油種、貼水或價格）、汽柴油裂差、到岸實貨升水。

都是手算對照：Brent 近月 100、第三個合約 96、匯率 5，數字湊得好心算。"""
from datetime import date, timedelta

import pandas as pd
import pytest

from crudelab import formula as fx
from crudelab.indicators import IndicatorEngine, Scenario
from crudelab.ingest import Obs, write_observations
from crudelab.landed import basis_table, implied_contract
from crudelab.refinery import breakdown, check_feed_mix, crack_table

DAY = date(2026, 9, 1)
PRICES = {"BRENT_M1": 100, "BRENT_M3": 96, "USDCNY": 5, "SD_GASOLINE_92": 8200, "SD_DIESEL_0_BZ": 7000, "SD_LPG": 4800,
          "PROPYLENE_CFR_CHINA": 900, "SD_PETCOKE": 2400, "SD_BITUMEN_HAIYUN": 3600, "SD_RESID_HS": 3200}
REVENUE = 0.30 * 8200 + 0.40 * 7000 + 0.05 * 4800 + 0.04 * 5085 + 0.07 * 2400 + 0.06 * 3600 + 0.04 * 3200
CT = 0.30 * 2109.76 + 0.40 * 1411.2
P = "RM_CN_FUEL_SD"


def put(session, values: dict[str, float], day: date = DAY):
    write_observations(session, [Obs(code, day, v) for code, v in values.items()], "manual")
    session.commit()


def landed(usd: float, bbl_per_t: float = 7.33) -> float:
    """美元/桶的到岸價 → 含稅的元/噸（匯率 5、關稅 0、增值稅 13%、雜費 40）。"""
    return usd * 5 * bbl_per_t * 1.13 + 40


def margin(feed: float) -> float:
    vat = (REVENUE - feed) / 1.13 * 0.13
    return REVENUE - feed - CT - vat - (CT + vat) * 0.12 - 200


def test_default_mix_leaves_the_existing_margin_untouched(session, cfg):
    """配比預設全在「按 Brent 估算」那一行：加了九個油種之後，當天口徑的毛利和以前一分不差，
    而且那九個油種一條數據都沒有也照算。"""
    put(session, PRICES)
    engine = IndicatorEngine(session, cfg)
    spec = cfg.refineries["CN_FUEL_SD"]
    assert engine.value_at(spec.margin, DAY) == pytest.approx(margin(landed(100)))
    summary = engine.summary(spec.margin)
    assert summary["status"] == "ok" and summary["missing_series"] == [] and summary["missing_parameters"] == []
    result = breakdown(engine, spec, DAY)
    assert [f["code"] for f in result["feeds"]][:2] == ["CRUDE", "ESPO"] and result["problems"] == []
    espo = result["feeds"][1]
    assert espo["weight"] == 0 and espo["value"] == 0 and espo["grade"]["mode"] == 4      # 配比 0：成本 0
    assert [m["value"] for m in espo["grade"]["modes"]] == [1, 2, 3, 4]
    iran = next(f for f in result["feeds"] if f["code"] == "IRAN_LIGHT")
    assert [m["value"] for m in iran["grade"]["modes"]] == [1, 2]                         # 沒有評估價：只能手填
    assert iran["price"] == pytest.approx(landed(100, 7.34))                              # 貼水 0 = Brent 平價


def test_m_plus_2_basis_uses_the_third_brent_contract(session, cfg):
    """Brent M+2 當日：原料成本換成當天的第三個合約，稅跟著重算；另外兩個口徑不變。"""
    put(session, PRICES)
    engine = IndicatorEngine(session, cfg)
    spec = cfg.refineries["CN_FUEL_SD"]
    assert [v.code for v in spec.variants] == ["LAGGED", "M3"]
    m3 = next(v for v in spec.variants if v.code == "M3")
    assert engine.value_at(m3.feed, DAY) == pytest.approx(landed(96))
    assert engine.value_at(m3.margin, DAY) == pytest.approx(margin(landed(96)))
    assert engine.value_at(spec.margin, DAY) == pytest.approx(margin(landed(100)))
    assert spec.margin_lagged == f"{P}_MARGIN_LAGGED"
    assert cfg.indicators[f"{P}_FEED_LAGGED"].formula == f"lag({P}_FEED, 22)"             # 原來的口徑原樣保留
    assert cfg.refineries["SG_COMPLEX"].variants == ()


def test_feed_mix_by_differential_price_and_assessment(session, cfg):
    """一半 ESPO（跟隆眾的到岸升貼水 +3）、三成伊朗輕質（手填貼水 −8）、兩成其他（手填價格 90）。
    貼水加在各口徑自己的基準上；手填價格和評估到岸價不隨基準變。"""
    put(session, {**PRICES, "ESPO_DES_SD": 104, "ESPO_DES_SD_DIFF": 3})
    mix = {f"{P}_S_CRUDE": 0, f"{P}_S_ESPO": 0.5, f"{P}_S_IRAN_LIGHT": 0.3, f"{P}_D_IRAN_LIGHT": -8,
           f"{P}_S_OTHER": 0.2, f"{P}_Q_OTHER": 2, f"{P}_P_OTHER": 90}
    engine = IndicatorEngine(session, cfg, scenario=Scenario(mix, {}))
    spec = cfg.refineries["CN_FUEL_SD"]

    def feed(base: float) -> float:
        return 0.5 * landed(base + 3, 7.39) + 0.3 * landed(base - 8, 7.34) + 0.2 * landed(90)

    assert engine.value_at(spec.feed, DAY) == pytest.approx(feed(100))
    assert engine.value_at(spec.margin, DAY) == pytest.approx(margin(feed(100)))
    m3 = next(v for v in spec.variants if v.code == "M3")
    assert engine.value_at(m3.margin, DAY) == pytest.approx(margin(feed(96)))
    result = breakdown(engine, spec, DAY)
    assert result["problems"] == [] and sum(f["value"] for f in result["feeds"]) == pytest.approx(feed(100))
    assert next(v for v in result["variants"] if v["code"] == "M3")["feed"] == pytest.approx(feed(96))
    # ESPO 改成跟評估到岸價（104）：不管哪個基準都是 104
    fixed = IndicatorEngine(session, cfg, scenario=Scenario({**mix, f"{P}_Q_ESPO": 3}, {}))
    assert fixed.value_at(f"{P}_PRICE_ESPO", DAY) == fixed.value_at(f"{P}_PRICE_ESPO_M3", DAY) \
        == pytest.approx(landed(104, 7.39))


def test_a_grade_in_use_without_a_price_gives_no_margin(session, cfg):
    """缺就是缺：配了比例的油種那天沒有價格，毛利不出數（不會當成 0 成本算進去）；缺什麼說得出來。"""
    put(session, PRICES)
    mix = {f"{P}_S_CRUDE": 0.5, f"{P}_S_TUPI": 0.5}
    engine = IndicatorEngine(session, cfg, scenario=Scenario(mix, {}))
    spec = cfg.refineries["CN_FUEL_SD"]
    assert engine.value_at(spec.margin, DAY) is None
    manual = IndicatorEngine(session, cfg, scenario=Scenario({**mix, f"{P}_Q_TUPI": 2}, {}))    # 手填價格但沒填
    assert manual.value_at(spec.margin, DAY) is None


def test_feed_mix_check(cfg):
    spec = cfg.refineries["CN_FUEL_SD"]
    current: dict[str, float | None] = {key: cfg.parameters[key].value for key in spec.feed_params}
    assert check_feed_mix(spec, current, {}) == []
    assert "要正好是 100%" in check_feed_mix(spec, current, {f"{P}_S_ESPO": 0.3})[0]
    ok = {f"{P}_S_CRUDE": 0.7, f"{P}_S_ESPO": 0.3}
    assert check_feed_mix(spec, current, ok) == []
    assert "口徑只能選" in check_feed_mix(spec, current, {**ok, f"{P}_Q_IRAN_LIGHT": 4})[0]      # 伊朗油沒有評估價
    assert "要先填到岸價" in check_feed_mix(spec, current, {f"{P}_S_CRUDE": 0.7, f"{P}_S_OTHER": 0.3,
                                                            f"{P}_Q_OTHER": 2})[0]
    assert "不是這個模型的進料參數" in check_feed_mix(spec, current, {f"{P}_Y_GASOLINE": 0.5})[0]


def test_saving_a_feed_mix_is_all_or_nothing(sites, session, cfg):
    put(session, {**PRICES, "ESPO_DES_SD": 104, "ESPO_DES_SD_DIFF": 3})
    front, admin = sites["front"], sites["admin"]
    assert front.post("/api/feed-mix/CN_FUEL_SD", json={"values": {}}).status_code == 404      # 前台不能改
    models = admin.get("/api/feed-mix").json()
    assert [m["code"] for m in models] == ["CN_FUEL_SD"] and models[0]["margin"] == pytest.approx(margin(landed(100)))

    bad = admin.post("/api/feed-mix/CN_FUEL_SD", json={"values": {f"{P}_S_ESPO": 0.5}})
    assert bad.status_code == 400 and "100%" in bad.json()["detail"]
    mix = {f"{P}_S_CRUDE": 0.5, f"{P}_S_ESPO": 0.5, f"{P}_Q_ESPO": 4}
    feed = 0.5 * landed(100) + 0.5 * landed(103, 7.39)
    preview = admin.post("/api/feed-mix/CN_FUEL_SD/preview", json={"values": mix}).json()
    assert preview["problems"] == [] and preview["scenario"]["margin"] == pytest.approx(margin(feed))
    assert preview["base"]["margin"] == pytest.approx(margin(landed(100)))                      # 試算不保存
    saved = admin.post("/api/feed-mix/CN_FUEL_SD", json={"values": mix, "valid_from": str(DAY)}).json()
    assert saved["changed"] == [f"{P}_S_CRUDE", f"{P}_S_ESPO"]                                  # 沒變的口徑不重寫
    detail = front.get("/api/refineries/CN_FUEL_SD").json()
    assert detail["margin"]["last_value"] == pytest.approx(margin(feed))
    assert [v["code"] for v in detail["variants"]] == ["LAGGED", "M3"] and detail["has_grades"]


def test_cracks_deduct_consumption_tax_and_come_in_three_bases(session, cfg):
    """汽油裂差 = 汽油價 − 汽油消費稅 − 每噸原料成本；成品油裂差按汽、柴油的收率（3:4）加權。"""
    week_ago = DAY - timedelta(days=7)
    put(session, {**PRICES, "SD_GASOLINE_92": 8000}, week_ago)
    put(session, PRICES)
    engine = IndicatorEngine(session, cfg)
    spec = cfg.refineries["CN_FUEL_SD"]
    gasoline, diesel = 8200 - 2109.76 - landed(100), 7000 - 1411.2 - landed(100)
    assert engine.value_at(f"{P}_CRK_GASOLINE", DAY) == pytest.approx(gasoline)
    assert engine.value_at(f"{P}_CRK_DIESEL", DAY) == pytest.approx(diesel)
    assert engine.value_at(f"{P}_CRK", DAY) == pytest.approx((0.3 * gasoline + 0.4 * diesel) / 0.7)
    assert engine.value_at(f"{P}_CRK_GASOLINE_M3", DAY) == pytest.approx(gasoline + landed(100) - landed(96))
    table = crack_table(engine, spec)
    assert [t["code"] for t in table] == ["SPOT", "LAGGED", "M3"]
    row = table[0]["rows"][1]
    assert [r["name_zh"] for r in table[0]["rows"]] == ["成品油裂差", "汽油裂差", "柴油裂差"]
    assert (row["value"], row["prev"], row["change"]) == pytest.approx((gasoline, gasoline - 200, 200))
    assert row["pct"] == pytest.approx(200 / abs(gasoline - 200) * 100) and row["prev_date"] == str(week_ago)
    assert table[1]["rows"][0]["value"] is None                         # 按採購時點：歷史不夠 22 天，沒有數
    assert cfg.refineries["SG_COMPLEX"].cracks == ()
    # 原來那兩條（未扣消費稅、對京博柴油）原樣保留
    assert cfg.indicators["CRK_SD_GASOLINE"].formula == "SD_GASOLINE_92 - CN_CRUDE_BRENT_CNY_T"


def test_pick_and_curve_at_formulas():
    idx = pd.date_range("2026-01-01", periods=3)
    a, b = pd.Series([1.0, 2.0, 3.0], index=idx), pd.Series([10.0, 20.0, float("nan")], index=idx)
    k = pd.Series([1.0, 2.0, 3.0], index=idx)
    got = fx.evaluate("pick(K, A, B)", {"K": k, "A": a, "B": b})
    assert got.iloc[0] == 1 and got.iloc[1] == 20 and pd.isna(got.iloc[2])              # 序號超出範圍：沒有結果
    assert fx.evaluate("pick(2, A, B)", {"A": a, "B": b}).iloc[0] == 10
    m1, m2, m3 = (pd.Series([v, v], index=idx[:2]) for v in (100.0, 98.0, 94.0))
    env = {"M1": m1, "M2": m2, "M3": m3}
    assert fx.evaluate("curve_at(1, M1, M2, M3)", env).iloc[0] == 100
    assert fx.evaluate("curve_at(2.5, M1, M2, M3)", env).iloc[0] == pytest.approx(96)   # M2、M3 各一半
    assert fx.evaluate("curve_at(3, M1, M2, M3)", env).iloc[0] == 94
    assert fx.evaluate("curve_at(3.5, M1, M2, M3)", env).isna().all()                   # 超出曲線：沒有結果
    gone = {**env, "M3": pd.Series([float("nan")] * 2, index=idx[:2])}
    assert fx.evaluate("curve_at(2, M1, M2, M3)", gone).iloc[0] == 98                   # 正好在 M2 上：不看 M3
    usd = {"K": (), "A": (("USD", 1),), "B": (("USD", 1),), "C": (("CNY", 1),)}
    assert fx.infer_unit("pick(K, A, B)", usd.__getitem__) == usd["A"]
    with pytest.raises(fx.FormulaError, match="單位不同"):
        fx.infer_unit("pick(K, A, C)", usd.__getitem__)
    with pytest.raises(fx.FormulaError, match="序號"):
        fx.infer_unit("curve_at(A, A, B)", usd.__getitem__)
    assert fx.inactive_names("gate(S * X, S) + pick(Q, A + D, B)", {"S": 0, "Q": 1}.get) == {"X", "B"}
    assert fx.inactive_names("gate(S * X, S) + pick(Q, A + D, B)", {"S": 0.5, "Q": 2}.get) == {"A", "D"}


def test_landed_premium_is_measured_against_the_arrival_month(session, cfg):
    """ESPO 到得快，對第二個合約；Tupi 要幾個月，對第四個。Brent 近高遠低時，不對齊會把月差算成 Tupi 的升水。
    Brent 取前一個交易日的收盤（和隆眾一樣）。"""
    curve = {"BRENT_M1": 100, "BRENT_M2": 98, "BRENT_M3": 96, "BRENT_M4": 94, "BRENT_M5": 92, "BRENT_M6": 90}
    put(session, curve, DAY - timedelta(days=1))                         # 前一個交易日的收盤：到岸價評估時看到的
    put(session, {**{code: v + 7 for code, v in curve.items()},          # 當天的收盤（北京次日凌晨才有）不用
                  "ESPO_DES_SD": 101, "TUPI_DES_SD": 99, "OMAN_DES_SD": 100, "DJENO_DES_SD": 97, "JS_DES_SD": 98})
    engine = IndicatorEngine(session, cfg)
    assert engine.value_at("LANDED_PREM_ESPO", DAY) == pytest.approx(101 - 98)
    assert engine.value_at("LANDED_PREM_TUPI", DAY) == pytest.approx(99 - 94)
    each = [101 - 98, 100 - 96, 99 - 94, 97 - 96, 98 - 94]
    assert engine.value_at("LANDED_PREM_SD", DAY) == pytest.approx(sum(each) / 5)
    assert engine.value_at("LANDED_PREM_SD_M1", DAY) == pytest.approx((101 + 100 + 99 + 97 + 98) / 5 - 100)
    half = IndicatorEngine(session, cfg, scenario=Scenario({"CN_LAND_K_TUPI": 2.5}, {}))      # 第三、第四個合約各一半
    assert half.value_at("LANDED_PREM_TUPI", DAY) == pytest.approx(99 - 95)
    assert not any(s.input.startswith(("LANDED_PREM", "RM_CN_FUEL_SD")) for s in cfg.signals.values())   # 都不進信號


def test_implied_contract_is_read_off_the_assessed_price_and_differential(session, cfg):
    """隆眾的到岸價 − 升貼水 = 它用的基準：和前一個交易日的 Brent 第二個合約一樣，表上就寫 M2、前一日。"""
    days = pd.bdate_range("2026-06-01", periods=30)
    obs = []
    for i, ts in enumerate(days):
        d = ts.date()
        obs += [Obs(f"BRENT_M{n}", d, 100 - 2 * n + (i * 7 % 5)) for n in range(1, 7)]
        if i:
            base = 100 - 2 * 2 + ((i - 1) * 7 % 5)                       # 前一個交易日的 M2
            obs += [Obs("ESPO_DES_SD", d, base + 3), Obs("ESPO_DES_SD_DIFF", d, 3)]
    write_observations(session, obs, "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    found = implied_contract(engine, "ESPO_DES_SD", "ESPO_DES_SD_DIFF")
    assert (found["month"], found["lag"]) == (2, 1) and found["error"] == pytest.approx(0)
    rows = {r["code"]: r for r in basis_table(engine)}
    assert set(rows) == {"ESPO", "OMAN", "TUPI", "DJENO", "JS"}
    assert rows["ESPO"]["setting_month"] == 2 and rows["ESPO"]["mismatch"] is False
    assert rows["TUPI"]["implied_month"] is None and rows["TUPI"]["mismatch"] is False          # 沒有數據：不下結論


# ------------------------------ 2026-12-14 審計跟進 ------------------------------

def _shares(session, cfg, on: date) -> dict[str, float]:
    engine = IndicatorEngine(session, cfg)
    spec = cfg.refineries["CN_FUEL_SD"]
    return {line.code: engine.value_at(line.weight_param, on) or 0.0 for line in spec.feeds}


def test_feed_mix_versions_take_effect_together_and_backfills_do_not_leak(sites, session, cfg):
    """一組配比是一起生效的。兩種以前會把合計弄成 130%–140% 的保存方式：
    - 不給生效日期（更正目前的版本）：整組改在同一個版本日，不能各參數改各自的最新版本
      （沒動過的油種會被寫回 1900 年，之前的歷史整段多出它那一份）
    - 補錄更早的一組：只管到下一組生效的那天為止，不能把新值帶進後面已經設好的那一組"""
    put(session, {**PRICES, "ESPO_DES_SD": 104, "ESPO_DES_SD_DIFF": 3})
    admin = sites["admin"]
    first, second = date(2026, 6, 1), date(2026, 8, 1)
    ok = admin.post("/api/feed-mix/CN_FUEL_SD", json={"valid_from": str(second), "values": {
        f"{P}_S_CRUDE": 0.5, f"{P}_S_ESPO": 0.5}})
    assert ok.status_code == 200
    # 清空生效日期，加進伊朗輕質
    fixed = admin.post("/api/feed-mix/CN_FUEL_SD", json={"values": {
        f"{P}_S_CRUDE": 0.4, f"{P}_S_ESPO": 0.3, f"{P}_S_IRAN_LIGHT": 0.3, f"{P}_D_IRAN_LIGHT": -8}})
    assert fixed.status_code == 200 and fixed.json()["effective_from"] == str(second)
    session.expire_all()
    before, after = _shares(session, cfg, second - timedelta(days=1)), _shares(session, cfg, second)
    assert sum(before.values()) == pytest.approx(1) and before["CRUDE"] == 1 and before["IRAN_LIGHT"] == 0
    assert (after["CRUDE"], after["ESPO"], after["IRAN_LIGHT"]) == (0.4, 0.3, 0.3)
    # 補錄更早的一組：60% 按 Brent、40% 伊朗重質。頁面把整組都送過來（包括今天已經是 0.3 的 ESPO 改成 0）
    back = admin.post("/api/feed-mix/CN_FUEL_SD", json={"valid_from": str(first), "values": {
        f"{P}_S_CRUDE": 0.6, f"{P}_S_ESPO": 0, f"{P}_S_IRAN_LIGHT": 0, f"{P}_S_IRAN_HEAVY": 0.4,
        f"{P}_D_IRAN_HEAVY": -10}})
    assert back.status_code == 200, back.text
    session.expire_all()
    middle, later = _shares(session, cfg, first), _shares(session, cfg, second)
    assert (middle["CRUDE"], middle["IRAN_HEAVY"], middle["ESPO"]) == (0.6, 0.4, 0)
    assert sum(later.values()) == pytest.approx(1) and later["IRAN_HEAVY"] == 0                 # 後面那一組原樣
    assert (later["CRUDE"], later["ESPO"], later["IRAN_LIGHT"]) == (0.4, 0.3, 0.3)
    assert sum(_shares(session, cfg, first - timedelta(days=1)).values()) == pytest.approx(1)


def test_feed_mix_page_lists_the_grades_even_without_a_margin(sites, session, cfg):
    """缺價格數據、算不出毛利時，配比頁仍要列出各原料和現在的設定（頁面上寫的是「可以先設配比」）。"""
    model = sites["admin"].get("/api/feed-mix").json()[0]
    assert model["date"] is None and model["margin"] is None
    assert len(model["feeds"]) == len(cfg.refineries["CN_FUEL_SD"].feeds)
    assert model["feeds"][0]["weight"] == 1 and model["feeds"][0]["value"] is None


def test_crude_at_zero_share_does_not_need_brent_and_unused_far_months_do_not_block(session, cfg):
    """「按 Brent 估算」那一項配比調成 0 之後，Brent 當天沒有數（歐美假日）不能把整條原料成本拖空。
    到岸升水只用到第二個合約時，更遠的合約沒有數據也照算。"""
    prices = {k: v for k, v in PRICES.items() if not k.startswith("BRENT")}
    put(session, prices)
    mix = {f"{P}_S_CRUDE": 0, f"{P}_S_OTHER": 1, f"{P}_Q_OTHER": 2, f"{P}_P_OTHER": 90}
    engine = IndicatorEngine(session, cfg, scenario=Scenario(mix, {}))
    spec = cfg.refineries["CN_FUEL_SD"]
    assert engine.value_at(spec.feed, DAY) == pytest.approx(landed(90))
    assert engine.value_at(spec.margin, DAY) == pytest.approx(margin(landed(90)))

    put(session, {"BRENT_M1": 100, "BRENT_M2": 98}, DAY - timedelta(days=1))
    put(session, {"ESPO_DES_SD": 101})
    assert IndicatorEngine(session, cfg).value_at("LANDED_PREM_ESPO", DAY) == pytest.approx(101 - 98)


def test_landed_premium_uses_the_last_close_before_the_assessment_day(session, cfg):
    """到岸價是北京下午評估的：減的是評估日之前最近的一個 Brent 收盤。當天的 Brent 還沒入庫（每天下午導入鋼聯時）、
    或者那天歐美休市時，不能退到再往前一天；Brent 收盤入庫之後，那一天的數也不變。"""
    thursday, friday, monday = date(2026, 12, 10), date(2026, 12, 11), date(2026, 12, 14)
    for day, m2 in ((thursday, 69), (friday, 71)):
        put(session, {f"BRENT_M{n}": m2 + 2 - n for n in range(1, 7)}, day)
    put(session, {"ESPO_DES_SD": 76}, monday)
    assert IndicatorEngine(session, cfg).value_at("LANDED_PREM_ESPO", monday) == pytest.approx(76 - 71)
    put(session, {f"BRENT_M{n}": 80 - n for n in range(1, 7)}, monday)            # 周一的收盤入庫了：周一的數不變
    assert IndicatorEngine(session, cfg).value_at("LANDED_PREM_ESPO", monday) == pytest.approx(76 - 71)
    assert IndicatorEngine(session, cfg).value_at("LANDED_PREM_SD_M1", monday) is None       # 其他四個油種沒有數


def test_contract_table_ignores_parameter_versions_not_yet_in_force(session, cfg):
    """到岸合約對照表、「現在用不到的輸入」都按今天生效的參數值看：錄了一個以後才生效的版本，今天不變。"""
    from crudelab.models import ParameterVersion
    before = {r["code"]: r["setting"] for r in basis_table(IndicatorEngine(session, cfg))}
    session.add(ParameterVersion(key="CN_LAND_K_ESPO", valid_from=date.today() + timedelta(days=400), value=5.0,
                                 created_by="t"))
    session.add(ParameterVersion(key=f"{P}_S_ESPO", valid_from=date.today() + timedelta(days=400), value=0.5,
                                 created_by="t"))
    session.commit()
    engine = IndicatorEngine(session, cfg)
    assert {r["code"]: r["setting"] for r in basis_table(engine)} == before
    assert "ESPO_DES_SD" not in engine.missing_series(cfg.refineries["CN_FUEL_SD"].margin)   # ESPO 現在配比還是 0
