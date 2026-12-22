"""前台菜單（config/menu.yaml）：每個看板上的指標有且只有一個主位置；接口給出子菜單和「也放在這裡」的指標。"""
import re
import shutil

import pytest
import yaml

from crudelab.config import ConfigError, board_indicators, load_config
from crudelab.settings import PROJECT_ROOT

CONFIG_DIR = PROJECT_ROOT / "config"


def test_every_board_indicator_has_exactly_one_home():
    cfg = load_config(CONFIG_DIR)
    boards = [p for p in cfg.menu.pages if p.module]
    assert {p.module for p in boards} == {"spread", "balance", "refinery", "positioning"}
    for page in boards:
        placed = [c for s in page.sections for c in (*s.core, *s.more)]
        assert sorted(placed) == sorted(board_indicators(cfg, page.module)), page.key
        assert all(s.core or s.block for s in page.sections), page.key       # 每個放指標的子菜單至少有一個常顯的


def test_menu_pages_match_the_front_navigation():
    """標題欄現在寫在 app.js 裡；menu.yaml 的頁面要和它一一對應、順序相同（以後導航改成讀菜單時不會對不上）。"""
    source = (PROJECT_ROOT / "src/crudelab/web/js/app.js").read_text(encoding="utf-8")
    front = source[source.index("front: ["):source.index("admin: [")]
    cfg = load_config(CONFIG_DIR)
    assert [(p.key, p.title) for p in cfg.menu.pages] == re.findall(r'\["(\w+)", "([^"]+)"\]', front)


def _edit(tmp_path, mutate):
    target = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, target)
    path = target / "menu.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    mutate({p["key"]: {s["key"]: s for s in p["sections"]} for p in doc["pages"]})
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    return target


@pytest.mark.parametrize("mutate, expected", [
    (lambda m: m["balance"]["flows"]["more"].append("STK_US_CRUDE_VS_5Y"), "STK_US_CRUDE_VS_5Y 放了兩次"),
    (lambda m: m["balance"]["flows"]["more"].append("SPR_BRENT_WTI"), "SPR_BRENT_WTI 不是這個頁面的指標"),
    (lambda m: m["balance"]["flows"]["also"].append("NOPE"), "also 裡的 NOPE 不是看板上的指標"),
    (lambda m: m["balance"]["flows"]["also"].append("RM_SG_COMPLEX_MARGIN"),
     "also 裡的 RM_SG_COMPLEX_MARGIN 不是看板上的指標"),
    (lambda m: m["balance"]["tables"].update(core=["GLB_SUPPLY"]), "這個子菜單不放指標"),
    (lambda m: m["events"]["library"].update(more=["GLB_SUPPLY"]), "這個子菜單不放指標"),
    (lambda m: m["balance"]["flows"].update(key="stocks"), "子菜單 stocks 寫了兩次"),
])
def test_a_wrong_menu_is_refused(tmp_path, mutate, expected):
    with pytest.raises(ConfigError) as excinfo:
        load_config(_edit(tmp_path, mutate))
    assert expected in str(excinfo.value)


def test_an_indicator_without_a_home_does_not_break_the_config(tmp_path):
    """位置只管顯示：剛加的指標還沒放進菜單時配置照樣生效（頁面把它排在最後的「未歸類」）。"""
    cfg = load_config(_edit(tmp_path, lambda m: m["balance"]["stocks"]["core"].remove("STK_US_CRUDE_VS_5Y")))
    assert "STK_US_CRUDE_VS_5Y" in board_indicators(cfg, "balance")


def test_config_without_a_menu_still_loads(tmp_path):
    """沒有 menu.yaml 的配置照樣能用：看板退回按指標自己的 group 分組。"""
    target = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, target)
    (target / "menu.yaml").unlink()
    assert load_config(target).menu.pages == []


def test_menu_api_and_indicators_by_code(client):
    menu = client.get("/api/menu").json()
    assert [p["key"] for p in menu][:3] == ["overview", "spreads", "balance"]
    balance = next(p for p in menu if p["key"] == "balance")
    assert balance["hint"] == "供應、需求、庫存、貿易流" and all(p["hint"] for p in menu)    # 下拉菜單裡頁面名下的小字
    assert balance["board"] and [s["key"] for s in balance["sections"] if s["block"]] == ["tables", "seasonal"]
    flows = next(s for s in balance["sections"] if s["key"] == "flows")
    assert "HORMUZ_CRUDE_OUT_7D" in flows["core"] and "HORMUZ_CRUDE_OUT_QATAR_30D" in flows["more"]
    assert {"code": "FRT_TD3C_BBL", "home": "地域價差 › 運費與套利"} in flows["also"]
    got = client.get("/api/indicators?codes=FRT_TD3C_BBL,NOPE,CN_EXPORTS_PRODUCT").json()
    assert [(i["code"], i["module"]) for i in got] == [("FRT_TD3C_BBL", "spread"), ("CN_EXPORTS_PRODUCT", "refinery")]
