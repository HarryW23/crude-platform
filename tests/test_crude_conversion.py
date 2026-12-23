"""分油種的桶/噸（#28）：每個係數都和它寫明的 API 度一致，用到原油桶噸換算的公式都用了對應油種的係數。
2026-12-23 起每個涉及的油種都有（config/parameters/crude_grades.yaml），Kpler 到港表裡的名字都對得上一個參數。"""
import re

import pytest

LITRES_PER_BBL = 158.987


def bbl_per_t(api: float) -> float:
    """1 公噸的桶數：比重 = 141.5 / (API + 131.5)，1 桶的質量 = 比重 × 158.987 千克。"""
    return 1000 / (141.5 / (api + 131.5) * LITRES_PER_BBL)


@pytest.mark.parametrize("key", ["BBL_PER_T_ESPO", "BBL_PER_T_ARAB_MEDIUM", "BBL_PER_T_ARAB_LIGHT",
                                 "BBL_PER_T_BONNY_LIGHT", "BBL_PER_T_WTI_MIDLAND"])
def test_factor_matches_its_api(cfg, key):
    p = cfg.parameters[key]
    api = float(re.match(r"API (\d+(?:\.\d+)?)", p.description).group(1))
    value = p.value if p.value is not None else p.versions[-1].value
    assert value == pytest.approx(bbl_per_t(api), abs=0.006)
    assert "來源" in p.description


def test_formula_uses_grade_specific_factor(cfg):
    expect = {"FRT_TD3C_BBL": "BBL_PER_T_ARAB_LIGHT", "FRT_TD20_BBL": "BBL_PER_T_BONNY_LIGHT",
              "FRT_TD25_BBL": "BBL_PER_T_WTI_MIDLAND",
              "CN_CRUDE_ESPO_CNY_T": "BBL_PER_T_ESPO", "CN_CRUDE_ARAB_MEDIUM_CNY_T": "BBL_PER_T_ARAB_MEDIUM"}
    for code, factor in expect.items():
        assert factor in cfg.indicators[code].formula and "BBL_PER_T_CRUDE" not in cfg.indicators[code].formula


def test_generic_factor_is_close_to_medium_crude():
    assert bbl_per_t(33.0) == pytest.approx(7.31, abs=0.01)          # 通用 7.33 約等於 API 33 的中質原油


GROUP = "油種 桶/噸"


def test_every_grade_factor_matches_its_api_and_says_where_it_came_from(cfg):
    factors = {k: p for k, p in cfg.parameters.items() if p.group == GROUP}
    assert len(factors) >= 170
    for key, p in factors.items():
        api = float(re.match(r"API (\d+(?:\.\d+)?)", p.description).group(1))
        assert p.value == pytest.approx(bbl_per_t(api), abs=0.006), key
        assert p.unit == "bbl/t" and "來源：" in p.description, key
        if p.verified:                  # 已核對的要有真的出處，不能是推算的
            assert "推算" not in p.description and "待核對" not in p.description, key
        else:                           # 沒核對的要寫明為什麼
            assert "推算" in p.description or "待核對" in p.description, key
    assert sum(p.verified for p in factors.values()) >= 120


def test_factors_already_in_use_did_not_change(cfg):
    """原來就有的 12 個（公式和進料配比在用）數值照舊：這次只是補別的油種，不能動已有的結果。"""
    old = {"ESPO": 7.39, "ARAB_MEDIUM": 7.19, "ARAB_LIGHT": 7.31, "BONNY_LIGHT": 7.40, "WTI_MIDLAND": 7.71,
           "IRAN_LIGHT": 7.34, "IRAN_HEAVY": 7.16, "OMAN": 7.32, "TUPI": 7.20, "DJENO": 7.02, "JOHAN_SVERDRUP": 7.12,
           "MEREY": 6.56}
    for name, value in old.items():
        p = cfg.parameters[f"BBL_PER_T_{name}"]
        assert p.value == value and p.verified, name
    assert cfg.parameters["BBL_PER_T_CRUDE"].value == 7.33


def test_every_kpler_grade_has_a_factor(cfg):
    from crudelab.arrivals import GENERIC_GRADES, GRADE_BBL_PER_T, bbl_per_t_key
    for grade in GRADE_BBL_PER_T:
        assert bbl_per_t_key(grade) in cfg.parameters, grade
    assert len(GRADE_BBL_PER_T) >= 174
    for generic in GENERIC_GRADES:                  # 泛稱（頁面上的 unspec-）用推算的參數，都是待核對
        p = cfg.parameters[bbl_per_t_key(generic)]
        assert "UNSPEC_" in p.key and not p.verified, generic
    assert bbl_per_t_key("Arab Lt.") == "BBL_PER_T_ARAB_LIGHT" and bbl_per_t_key("Zakum") == "BBL_PER_T_UPPER_ZAKUM"
    assert bbl_per_t_key("CPC Russia") == bbl_per_t_key("CPC Kazakhstan") == "BBL_PER_T_CPC"
    assert bbl_per_t_key("以後新出現的油種") == "BBL_PER_T_CRUDE"         # 沒有單獨係數的用通用的
    # 泛稱的數在它所屬那一類油的範圍裡（按到港量加權推算的）
    value = {k: p.value for k, p in cfg.parameters.items()}
    assert value["BBL_PER_T_ARAB_HEAVY"] < value["BBL_PER_T_UNSPEC_ARAB"] < value["BBL_PER_T_ARAB_EXTRA_LIGHT"]
    assert value["BBL_PER_T_BASRAH_HEAVY"] < value["BBL_PER_T_UNSPEC_BASRAH"] < value["BBL_PER_T_BASRAH_LIGHT"]
    assert value["BBL_PER_T_UNSPEC_CONDENSATE"] > 8 > value["BBL_PER_T_UNSPEC_CRUDE"] > 7
