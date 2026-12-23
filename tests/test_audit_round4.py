"""第四輪外部審計（2026-12-17，HEAD 8bf34dd）復現得出來、修了的問題（後端部分；前端的在 tests/e2e）。
每個測試先寫清楚原來哪裡不對。"""
import dataclasses
import io
import json
import shutil
import tarfile
from datetime import date

import pytest
from test_iea_revisions import Q, series
from test_kpler_arrivals import STATUS_NAME, _store, table

from crudelab import arrivals, backup, iea_revisions
from crudelab.config import ConfigError, load_config
from crudelab.connectors import iea_omr
from crudelab.data_sources import render as render_sources
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, write_observations
from crudelab.llm import chat


def test_month_end_correction_does_not_drop_the_month(session):
    """6 月中的月報之後月底又發了一份更正（只改了庫存）：上一輪改成「一個月合成一期」後，那個月的日期變成月底，
    和 5 月那期隔了 47 天，超過原來的 45 天，6 月的修訂整個沒了。現在按「緊挨着的上一個月」判斷。"""
    def issue(vintage, demand, supply):
        points = [Obs("IEA_WORLD_DEMAND", d, x, vintage=vintage) for d, x in zip(Q, demand, strict=True)]
        points += [Obs("IEA_WORLD_SUPPLY", d, x, vintage=vintage) for d, x in zip(Q, supply, strict=True)]
        write_observations(session, points, "iea_omr")
    issue(date(2026, 5, 13), [104.4, 101.3, 104.4, 105.7], [103.6, 97.0, 98.0, 99.0])
    issue(date(2026, 6, 12), [104.4, 98.7, 102.5, 106.6], [103.7, 96.5, 98.0, 99.0])
    write_observations(session, [Obs("IEA_STK_OECD_TOTAL", date(2026, 4, 1), 2800.0, vintage=date(2026, 6, 29))],
                       "iea_omr")
    iea_revisions.refresh(session)
    session.commit()
    assert series(session, "IEA_REV_DEMAND_CY") == {"2026-06": round((0 - 2.6 - 1.9 + 0.9) / 4, 4)}
    assert "2026-06" in series(session, "IEA_REV_BALANCE_CY")
    # 中間真的缺了一個月的報告：照舊不算
    issue(date(2026, 8, 12), [104.4, 98.7, 102.5, 106.0], [103.7, 96.5, 98.0, 99.0])
    iea_revisions.refresh(session)
    session.commit()
    assert "2026-08" not in series(session, "IEA_REV_DEMAND_CY")


def test_before_start_of_a_series_without_data_is_the_parameter(session, cfg):
    """before_start(x, 參數) 的 x 從來沒有數：應該整段按參數算。原來 x 仍被拿去定日期，日期集是空的，整條沒有數。"""
    base = cfg.indicators["TS_BRENT_M1_M3"]
    formula = "before_start(IEA_CRUDE_PROD_UAE, CN_VAT_RATE)"
    ind = base.model_copy(update={"code": "T_BS", "formula": formula, "unit": "1"})
    engine = IndicatorEngine(session, dataclasses.replace(cfg, indicators={**cfg.indicators, "T_BS": ind}))
    assert engine.value_at("T_BS", date(2026, 1, 5)) == engine.value_at("CN_VAT_RATE", date(2026, 1, 5))


def test_iea_numbers_join_split_decimals_before_dropping_the_footnote():
    """「Iran 4 2. 30 …」：先去註腳再接小數的話，4 認不出是註腳；2022 年那種執行率版式裡「0. 19」也會讓數錯格。"""
    assert iea_omr._numbers("4 2. 30 2.31 0.01") == [2.3, 2.31, 0.01]
    assert iea_omr._joined("0. 19 0.21 135% 0.17 0.21").split()[2] == "135%"


def test_chat_history_keeps_one_question_and_one_answer_alternating(session, cfg):
    """歷史裡夾着一條沒等到回答的問題（之後又問了別的、答了）：原來連着兩條使用者的話照原樣發出去，每次都報錯。"""
    seen = {}

    class Fake:
        name, model, supports_tools = "fake", "m", False

        def complete(self, system, user, *, json=False, max_tokens=4000):
            seen["user"] = user
            return '{"answer": "好"}'
    chat.answer(Fake(), session, cfg, "Q3", history=[
        {"role": "user", "content": "Q1 沒等到回答"}, {"role": "user", "content": "Q2"},
        {"role": "assistant", "content": "A2"}], protocol="json")
    assert "Q2" in seen["user"] and "A2" in seen["user"] and "Q1 沒等到回答" not in seen["user"]


def _manifest(folder, name, manifest):
    folder.mkdir(parents=True, exist_ok=True)
    with tarfile.open(folder / name, "w:gz") as tar:
        data = json.dumps(manifest).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))


@pytest.mark.parametrize("manifest", [
    {"app": "crudelab", "files": [], "format": "2"},
    {"app": "crudelab", "files": [], "format": None},
    {"app": "crudelab", "files": [{"path": "data/a.txt"}]},                            # 缺 size、sha256
    {"app": "crudelab", "files": [{"path": "data/a.txt", "size": "1", "sha256": "x"}]},
])
def test_malformed_backup_manifest_is_reported_not_crashed(settings, cfg, manifest):
    folder = backup.directory(settings, cfg)
    _manifest(folder, "crudelab-20261201-010101-manual.tar.gz", manifest)
    rows = backup.list_backups(settings, cfg)
    assert rows[0]["error"] and "不完整" in rows[0]["error"]


def test_backup_counts_of_the_wrong_type_do_not_crash_the_list(settings, cfg):
    folder = backup.directory(settings, cfg)
    _manifest(folder, "crudelab-20261201-010101-manual.tar.gz", {"app": "crudelab", "files": [], "counts": []})
    assert backup.list_backups(settings, cfg)[0]["observations"] is None


@pytest.mark.parametrize("name", ["data/", "data/."])
def test_bare_directory_entries_are_unsafe(name):
    with pytest.raises(backup.BackupError):
        backup._safe(name)


def test_misspelled_curve_of_a_pricing_view_is_a_config_error(settings, tmp_path):
    """計價視角的 curve 寫錯：原來先報一條配置錯誤，接着推單位時拋原生的 KeyError，後台看到的是 500。"""
    config = tmp_path / "config"
    shutil.copytree(settings.config_dir, config)
    crude = config / "master" / "series" / "crude.yaml"
    text = crude.read_text(encoding="utf-8")
    start = text.index("views:")
    text = text[:start] + text[start:].replace("curve: DUBAI_SWAP", "curve: DUBAI_SWAPX", 1)
    crude.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="DUBAI_SWAPX"):
        load_config(config)


def test_data_sources_doc_puts_continents_and_daily_osp_in_the_right_tables(cfg):
    doc = render_sources(cfg)
    continents = next(line for line in doc.splitlines() if line.startswith("| 進口（大洲）"))
    assert all(name in continents for name in ("亞洲", "歐洲", "美洲", "非洲", "大洋洲"))
    osp = next(line for line in doc.splitlines() if line.startswith("| 官方售價"))
    assert "折算價（按當日基準）" in osp


def test_terminal_chart_knows_the_province_of_terminals_seen_only_in_earlier_weeks(session, settings):
    """按省的周圖往回畫 13 周，表只有 30 天：只在更早幾周到過的碼頭（例如 Laizhou）原來查不到省，被算進「其他」。"""
    # 日均要在千桶版的範圍裡（3,000 以上；再低平台分不清是千桶還是千噸，不收）
    daily = {**{d: [0.0, 4000.0] for d in range(-30, 15)}, **{d: [3000.0, 4000.0] for d in range(-80, -40)}}
    name = STATUS_NAME.replace("trade status", "destination installation")
    _store(session, settings, table(["Laizhou", "Rizhao"], daily, days=(-90, 56)), name)
    split = next(s for s in arrivals.summary(session)["splits"] if s["split"] == "destination_installation")
    assert "Laizhou" not in {r["key"] for r in split["rows"]}
    assert split["group_of"]["Laizhou"] == "山東"
