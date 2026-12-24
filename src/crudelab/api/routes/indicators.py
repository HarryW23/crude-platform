"""指標：列表、數據、計算追溯。"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException

from ...config import MENU_MORE
from ...indicators import IndicatorEngine
from ..deps import get_engine

router = APIRouter(tags=["indicators"])


def _require(engine: IndicatorEngine, code: str) -> None:
    if code not in engine.cfg.indicators:
        raise HTTPException(404, f"沒有名為 {code} 的指標")


@router.get("/indicators")
def list_indicators(module: str | None = None, include_hidden: bool = False, codes: str | None = None,
                    engine: IndicatorEngine = Depends(get_engine)):
    """codes：逗號分隔的指標代碼，只要這幾個（看板上「也放在這裡」的指標在別的 module 裡，按代碼另取）。"""
    if codes is not None:
        wanted = [c for c in dict.fromkeys(codes.split(",")) if c in engine.cfg.indicators]
        return [engine.summary(code) for code in wanted]
    return [engine.summary(code) for code, ind in engine.cfg.indicators.items()
            if (include_hidden or not ind.hidden) and (module is None or ind.module == module)]


@router.get("/menu")
def menu(engine: IndicatorEngine = Depends(get_engine)):
    """前台的標題欄和子菜單（config/menu.yaml）。also 帶上主位置，頁面上標出來用。
    children 是菜單的第三級：menu.yaml 裡寫的那幾項在前；放指標的子菜單再接上它常顯的指標（kind=indicator，
    代號就是指標代碼），收起的那些合成一項「其餘 N 個」（kind=more）。"""
    cfg = engine.cfg
    home = {code: f"{page.title} › {s.title}"
            for page in cfg.menu.pages for s in page.sections for code in (*s.core, *s.more)}

    def children(page, s) -> list[dict]:
        def item(key: str, title: str, kind: str, hint: str = "", write: bool = False) -> dict:
            return {"key": key, "title": title, "hint": hint, "write": write, "kind": kind}

        out = [item(c.key, c.title, "block", c.hint, c.write) for c in s.children]
        if page.module and not s.block:
            out += [item(code, cfg.indicators[code].name_zh, "indicator") for code in s.core if code in cfg.indicators]
            if s.more:
                out.append(item(MENU_MORE, f"其餘 {len(s.more)} 個", "more"))
        return out

    return [{"key": page.key, "title": page.title, "hint": page.hint, "board": page.module is not None,
             "sections": [{"key": s.key, "title": s.title, "hint": s.hint, "block": s.block, "write": s.write,
                           "core": s.core, "more": s.more,
                           "also": [{"code": c, "home": home.get(c, "")} for c in s.also],
                           "children": children(page, s)} for s in page.sections]}
            for page in cfg.menu.pages]


@router.get("/indicators/{code}/data")
def indicator_data(code: str, engine: IndicatorEngine = Depends(get_engine)):
    _require(engine, code)
    return [{"date": ts.date(), "value": float(v)} for ts, v in engine.compute(code).items()]


@router.get("/indicators/{code}/rolls")
def indicator_rolls(code: str, engine: IndicatorEngine = Depends(get_engine)):
    """指標依賴的期貨曲線在它的數據區間裡的換月日。走勢圖用來標出換月。"""
    _require(engine, code)
    from ...contracts import roll_dates, roll_of, view_switch_dates
    values = engine.compute(code)
    if values.empty:
        return []
    start, end = values.index[0].date(), values.index[-1].date()
    out = [{"date": d, "curve": c, "curve_name": engine.cfg.curves[c].name_zh}
           for c in engine.rolled_curves(code) for d in roll_dates(roll_of(engine.cfg.curves[c]), start, end)]
    out += [{"date": d, "curve": v, "curve_name": engine.cfg.views[v].name_zh}     # 計價月份切換
            for v in engine.views_used(code) for d in view_switch_dates(engine.cfg.views[v], start, end)]
    return sorted(out, key=lambda r: r["date"])


@router.get("/indicators/{code}/trace")
def indicator_trace(code: str, on: date | None = None, engine: IndicatorEngine = Depends(get_engine)):
    _require(engine, code)
    if on is None:
        values = engine.compute(code)
        if values.empty:
            raise HTTPException(400, "這個指標目前沒有任何結果可以追溯")
        on = values.index[-1].date()
    return {"date": on, "tree": engine.trace(code, on)}
