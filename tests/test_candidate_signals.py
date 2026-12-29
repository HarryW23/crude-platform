"""候選信號（2026-12-29）：12 月新接的數據裡歷史夠長的三個庫存口徑，先按權重 0 加進來看回測。
權重 0 的信號只計算、不參與合成：綜合分數和推演不受影響。數據是測試裡編的。"""
from datetime import date, timedelta

import pytest

from crudelab import signals
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, write_observations

CANDIDATES = {"SIG_KPLER_ONSHORE_STOCKS": "STK_KPLER_ONSHORE_VS_5Y_KNOWN",
              "SIG_KPLER_FLOATING": "STK_KPLER_FLOATING_KNOWN", "SIG_IEA_OECD_STOCKS": "IEA_OECD_STK_VS_3Y"}


def mondays(end: date, weeks: int) -> list[date]:
    last = end - timedelta(days=end.weekday())
    return [last - timedelta(weeks=n) for n in range(weeks)][::-1]


def test_candidates_start_at_zero_weight(cfg):
    for code, source in CANDIDATES.items():
        s = cfg.signals[code]
        assert (s.weight, s.module, s.direction, s.input) == (0, "balance", -1, source)
    # 原有的信號一個沒動：權重 0 的只有這三個和公允價值那一個
    assert {c for c, s in cfg.signals.items() if s.weight == 0} == {*CANDIDATES, "SIG_BRENT_FAIR_VALUE"}
    for code in ("STK_KPLER_ONSHORE_VS_5Y_KNOWN", "STK_KPLER_FLOATING_KNOWN"):
        assert cfg.indicators[code].hidden                       # 給信號用的中間量，不在指標頁上顯示
    assert not cfg.indicators["STK_KPLER_ONSHORE_VS_5Y"].hidden and not cfg.indicators["STK_KPLER_FLOATING"].hidden


def test_kpler_candidates_read_last_weeks_number_and_do_not_move_the_composite(session, cfg):
    """Kpler 的周度庫存日期記的是周一，那一周的數要等過完才有：信號用的是晚一周的數
    （不然回測等於偷看了還沒過完的一周）。
    有了分數也不進供需模組的合成。"""
    today = date.today()
    weeks = mondays(today - timedelta(days=7), 9 * 52)           # 偏離要先有五年的同期均值，再攢夠三年裡的 52 個點
    points = []
    for n, day in enumerate(weeks):
        points += [Obs("KPLER_FLOATING_WORLD", day, 80000 + 500 * (n % 9), vintage=today),
                   Obs("KPLER_ONSHORE_WORLD", day, 3_300_000 + 1000 * (n % 13), vintage=today)]
    points[-2] = Obs("KPLER_FLOATING_WORLD", weeks[-1], 150000, vintage=today)          # 最新一周浮倉突然多了很多
    write_observations(session, points, "kpler_xls")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    floating = engine.values("STK_KPLER_FLOATING").dropna()
    known = engine.values("STK_KPLER_FLOATING_KNOWN").dropna()
    assert floating.iloc[-1] == 150000 and known.iloc[-1] == floating.iloc[-2]            # 信號看到的還是上一周的
    assert known.index[-1] == floating.index[-1]
    onshore = engine.values("STK_KPLER_ONSHORE_VS_5Y").dropna()
    assert engine.values("STK_KPLER_ONSHORE_VS_5Y_KNOWN").dropna().iloc[-1] == pytest.approx(onshore.iloc[-2])
    result = signals.compute(session, engine)
    balance = next(m for m in result["modules"] if m["module"] == "balance")
    got = {s["code"]: s for s in balance["signals"] if s["code"] in CANDIDATES}
    assert got["SIG_KPLER_FLOATING"]["score"] is not None and got["SIG_KPLER_FLOATING"]["weight"] == 0
    assert got["SIG_KPLER_ONSHORE_STOCKS"]["score"] is not None
    assert balance["score"] is None                              # 供需模組別的信號沒有數據；權重 0 的不算數
