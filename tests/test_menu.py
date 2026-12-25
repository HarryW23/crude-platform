"""前台菜單（config/menu.yaml）：每個看板上的指標有且只有一個主位置；接口給出子菜單、「也放在這裡」的指標，
和第三級（子菜單裡面的圖表、切換項；放指標的子菜單是它常顯的指標）。"""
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
    # 第三級的代號：一頁裡不能重、不能和這一頁的子菜單同名、不能佔用「其餘 N 個」的代號
    (lambda m: m["arrivals"]["cargo"]["children"].append({"key": "by_grade", "title": "重複"}),
     "第三級的代號 by_grade 寫了兩次"),
    (lambda m: m["arrivals"]["flows"]["children"].append({"key": "cargo", "title": "同名"}),
     "第三級的代號 cargo 和這一頁的子菜單同名"),
    (lambda m: m["arrivals"]["flows"]["children"].append({"key": "more", "title": "保留"}),
     "第三級的代號 more 是保留的"),
    (lambda m: m["arrivals"]["flows"]["children"].append({"key": "blank", "title": "  "}), "title"),   # 沒字的項
])
def test_a_wrong_menu_is_refused(tmp_path, mutate, expected):
    with pytest.raises(ConfigError) as excinfo:
        load_config(_edit(tmp_path, mutate))
    assert expected in str(excinfo.value)


def test_third_level_covers_what_the_config_defines():
    """期貨曲線、平衡表、煉廠模型是配置裡定義的，菜單的第三級是手寫的：加了新的而菜單沒補、或刪了而菜單還留着，這裡報出來。
    代號的寫法和頁面上的落點一致：前綴 + 配置裡的代碼小寫。"""
    cfg = load_config(CONFIG_DIR)
    menu = {p.key: {s.key: [c.key for c in s.children] for s in p.sections} for p in cfg.menu.pages}

    def listed(page, section, prefix):
        return sorted(k for k in menu[page][section] if k.startswith(prefix))

    assert listed("spreads", "curves", "curve_") == sorted(f"curve_{code.lower()}" for code in cfg.curves)
    assert listed("balance", "tables", "table_") == sorted(f"table_{code.lower()}" for code in cfg.balances)
    assert listed("refinery", "models", "model_") == sorted(f"model_{code.lower()}" for code in cfg.refineries)
    # 一頁裡的代號互不相同，也不和子菜單撞（撞了啟動時就報錯；這裡再把全部列一遍，防止校驗被改鬆）
    for page in cfg.menu.pages:
        kids = [c.key for s in page.sections for c in s.children]
        assert len(kids) == len(set(kids)) and not set(kids) & {s.key for s in page.sections}, page.key
        assert all(c.title for s in page.sections for c in s.children), page.key


def test_every_third_level_item_has_a_landing_spot_in_the_page_script():
    """第三級的代號要在那一頁的腳本裡有落點（data-anchor="代號"）。瀏覽器測試只查得到演示數據畫得出來的那些；
    到港、回測、報告、觀點這幾頁的落點要有數據才出現，在腳本裡改了名、在這裡打錯一個字，配置照樣載入、菜單項只會悄悄
    落回它所在的子菜單，只有對着源碼查才攔得住。代號是拼出來的那幾種（曲線、平衡表、模型、到港的拆分）按拼法查。"""
    from crudelab.connectors.kpler_arrivals import SPLIT_NAMES
    views = PROJECT_ROOT / "src/crudelab/web/js/views/front"
    scripts = {"arrivals": ["arrivals.js", "cargo.js"]}
    built = {"curve_": "curve_${x.code.toLowerCase()}", "table_": "table_${t.code.toLowerCase()}",
             "model_": "model_${m.code.toLowerCase()}", "by_": "by_${esc(s.split)}"}
    cfg = load_config(CONFIG_DIR)
    missing = []
    for page in cfg.menu.pages:
        names = scripts.get(page.key, [f"{page.key}.js"])
        source = "".join((views / name).read_text(encoding="utf-8") for name in names)
        for section in page.sections:
            for child in section.children:
                prefix = next((p for p, text in built.items()
                               if child.key.startswith(p) and f'data-anchor="{text}"' in source), None)
                if prefix == "by_":                                      # 拆分方式的名字要是導入時認的那幾個
                    found = child.key[3:] in SPLIT_NAMES
                elif prefix:
                    found = True
                else:                                # 直接寫的，或者推演頁用 mark(模型, "代號") 標在第一個模型上的
                    found = f'data-anchor="{child.key}"' in source or f', "{child.key}")' in source
                if not found:
                    missing.append(f"{page.key} › {section.key} › {child.key}")
    assert not missing, missing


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
    # 第三級：menu.yaml 寫的那幾項（kind=block）；放指標的子菜單接上它常顯的指標和一項「其餘 N 個」
    tables = next(s for s in balance["sections"] if s["key"] == "tables")["children"]
    assert [(c["key"], c["kind"]) for c in tables] == [
        ("table_cn_crude", "block"), ("table_global", "block"), ("table_us_crude", "block"), ("balance_bars", "block"),
        ("adjustments", "block")]
    kids = flows["children"]
    assert [c["key"] for c in kids[:-1]] == flows["core"]
    assert all(c["kind"] == "indicator" and c["title"] for c in kids[:-1])
    assert kids[-1] == {"key": "more", "title": f"其餘 {len(flows['more'])} 個", "hint": "", "write": False,
                        "kind": "more"}
    spreads = next(p for p in menu if p["key"] == "spreads")
    assert [s["key"] for s in spreads["sections"] if s["block"]] == ["curves", "landed_basis"]
    overview = next(p for p in menu if p["key"] == "overview")
    assert all(s["children"] == [] for s in overview["sections"])
    outlook = next(p for p in menu if p["key"] == "outlook")
    assert [c["key"] for s in outlook["sections"] for c in s["children"] if c["write"]] == ["sync_events", "add_case"]
    got = client.get("/api/indicators?codes=FRT_TD3C_BBL,NOPE,CN_EXPORTS_PRODUCT").json()
    assert [(i["code"], i["module"]) for i in got] == [("FRT_TD3C_BBL", "spread"), ("CN_EXPORTS_PRODUCT", "refinery")]
