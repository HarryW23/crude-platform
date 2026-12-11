"""導入的邊角情況：重複導入時替換手填值再撤銷、當期報價的衝突、普通表裡的 =NA()、鋼聯導出的各種版式。"""
import re
import zipfile
from datetime import date, datetime

import pytest
from openpyxl import Workbook

from crudelab.import_revert import revert_batch
from crudelab.imports import ImportFlowError, commit_batch, nothing_importable, preview_file
from crudelab.ingest import IngestError, Obs, load_points, write_observations
from crudelab.models import Series


def used(session, code):
    return {str(r.obs_date): (r.value, r.source_code) for r in load_points(session, [code]).itertuples()}


def test_replacing_manual_on_reimport_can_be_reverted(session, settings):
    lines = ["Date,BRENT_M1", "2026-09-01,70", "2026-09-02,71", "2026-09-03,72"]
    body = "\n".join(lines).encode()
    write_observations(session, [Obs("BRENT_M1", date(2026, 9, 2), 75.5)], "manual")
    session.commit()
    first = commit_batch(session, preview_file(session, settings, body, "a.csv", "reuters_xls")["batch_id"])
    again = preview_file(session, settings, body, "b.csv", "reuters_xls")
    second = commit_batch(session, again["batch_id"], replace_manual=["BRENT_M1"])
    assert (second["inserted"], second["updated"], second["manual_replaced"]) == (0, 0, 1)
    assert used(session, "BRENT_M1")["2026-09-02"] == (71.0, "reuters_xls")
    plan = revert_batch(session, second["batch_id"], dry_run=True)
    assert (plan["removed"], plan["restored"], plan["manual_restored"]) == (0, 0, 1)
    revert_batch(session, second["batch_id"])
    assert used(session, "BRENT_M1")["2026-09-02"] == (75.5, "manual")
    revert_batch(session, first["batch_id"])                       # 第一批還能撤
    assert used(session, "BRENT_M1") == {"2026-09-02": (75.5, "manual")}


def test_the_first_batch_cannot_go_while_a_later_one_swapped_manual_for_its_values(session, settings):
    """同一個文件再傳一次、選「改用文件裡的」：數據點還算第一批的，手填的記在第二批的撤銷記錄裡。
    這時先撤第一批，文件的數刪了、手填的又不在，那幾天就沒有數了：要先撤第二批。"""
    body = b"Date,BRENT_M1\n2026-09-01,70\n2026-09-02,71"
    write_observations(session, [Obs("BRENT_M1", date(2026, 9, 2), 75.5)], "manual")
    session.commit()
    first = commit_batch(session, preview_file(session, settings, body, "a.csv", "reuters_xls")["batch_id"])
    again = preview_file(session, settings, body, "b.csv", "reuters_xls")
    second = commit_batch(session, again["batch_id"], replace_manual=["BRENT_M1"])
    why = r"#\d+（b.csv）（例如 BRENT_M1 2026-09-02：那一批用這裡的數換掉了手動錄入的）"
    with pytest.raises(ImportFlowError, match=why):
        revert_batch(session, first["batch_id"], dry_run=True)
    assert used(session, "BRENT_M1")["2026-09-02"] == (71.0, "reuters_xls")
    revert_batch(session, second["batch_id"])
    revert_batch(session, first["batch_id"])
    assert used(session, "BRENT_M1") == {"2026-09-02": (75.5, "manual")}


def test_conflict_on_current_period_quotes(session, settings):
    session.get(Series, "BASRAH_MEDIUM_OSP_ASIA").external_ids = {"lseg_period": "current"}
    session.flush()
    write_observations(session, [Obs("BASRAH_MEDIUM_OSP_ASIA", date(2026, 11, 1), 1.20)], "manual")
    session.commit()
    lines = ["Date,BASRAH_MEDIUM_OSP_ASIA", "2026-11-02,1.35", "2026-11-03,1.35", "2026-11-20,1.45"]
    p = preview_file(session, settings, "\n".join(lines).encode(), "r.csv", "reuters_xls")
    c, = p["manual_conflicts"]
    point, = c["points"]
    assert (point["date"], point["manual"], point["file"]) == ("2026-11-01", 1.2, 1.45)
    r = commit_batch(session, p["batch_id"], replace_manual=["BASRAH_MEDIUM_OSP_ASIA"])
    assert r["manual_replaced"] == 1
    assert used(session, "BASRAH_MEDIUM_OSP_ASIA") == {"2026-11-01": (1.45, "reuters_xls")}


def _xlsx(path, rows, patch=None):
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    wb.save(path)
    if patch:
        with zipfile.ZipFile(path) as z:
            members = {n: z.read(n) for n in z.namelist()}
        sheet = "xl/worksheets/sheet1.xml"
        members[sheet] = patch(members[sheet].decode()).encode()
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for n, d in members.items():
                z.writestr(n, d)
    return path.read_bytes()


def test_na_formula_in_an_ordinary_workbook_is_missing(session, settings, tmp_path):
    """不是鋼聯的表裡寫 =NA()（自己整理的表常這樣標缺值）：也按空值讀；其他公式的計算結果照常讀。"""
    rows = [["Date", "BRENT_M1", "WTI_M1"]] + [[datetime(2026, 9, d), "=NA()" if d == 2 else 70 + d, f"=B{d + 1}-4"]
                                                for d in range(1, 6)]

    def patch(xml):
        xml = re.sub(r"<f>NA\(\)</f>(<v\s*/>|<v></v>)?", "<f>NA()</f><v>0</v>", xml)
        return re.sub(r"<f>(B\d+-4)</f>(<v\s*/>|<v></v>)?", lambda m: f"<f>{m.group(1)}</f><v>66.5</v>", xml)
    body = _xlsx(tmp_path / "own.xlsx", rows, patch)
    p = preview_file(session, settings, body, "own.xlsx", "excel_other")
    cols = {c["series_code"]: c["n_values"] for c in p["sheets"][0]["columns"]}
    assert cols == {"BRENT_M1": 4, "WTI_M1": 5}, (cols, p["warnings"])


def test_mysteel_odd_layouts(session, settings, tmp_path):
    head = "ESPO原油：中质：国际市场：FOB价：俄罗斯（日）"
    only_header = _xlsx(tmp_path / "h.xlsx", [["钢联数据"], ["指标名称", head], ["单位", "美元/桶"]])
    p = preview_file(session, settings, only_header, "h.xlsx", "mysteel_xls")
    assert nothing_importable(p) is not None, p
    shifted = _xlsx(tmp_path / "s.xlsx", [["钢联数据"], [], ["指标名称", head], ["频度", "日"], ["单位", "美元/桶"],
                                          [datetime(2026, 11, 27), 95.55], [datetime(2026, 11, 30), 94.52],
                                          [datetime(2026, 12, 1), 92.15]])
    p = preview_file(session, settings, shifted, "s.xlsx", "mysteel_xls")
    assert [(c["series_code"], c["n_values"]) for c in p["sheets"][0]["columns"]] == [("ESPO_FOB", 3)], p
    text_dates = _xlsx(tmp_path / "t.xlsx", [["钢联数据"], ["指标名称", head], ["2026-11-27", 95.55],
                                             ["2026-11-30", 94.52], ["2026-12-01", 92.15]])
    p = preview_file(session, settings, text_dates, "t.xlsx", "mysteel_xls")
    assert [(c["series_code"], c["n_values"]) for c in p["sheets"][0]["columns"]] == [("ESPO_FOB", 3)], p


def test_mysteel_export_with_a_notes_sheet(session, settings, tmp_path):
    wb = Workbook()
    a = wb.active
    a.title = "导出数据"
    for row in [["钢联数据"], ["指标名称", "ESPO原油：中质：国际市场：FOB价：俄罗斯（日）"], ["单位", "美元/桶"],
                [datetime(2026, 11, 27), 95.55], [datetime(2026, 11, 30), 94.52], [datetime(2026, 12, 1), 92.15]]:
        a.append(row)
    b = wb.create_sheet("备注")
    b.append(["这一页是说明"])
    path = tmp_path / "two.xlsx"
    wb.save(path)
    p = preview_file(session, settings, path.read_bytes(), "two.xlsx", "mysteel_xls")
    assert sum(c["n_values"] for s in p["sheets"] for c in s["columns"] if c["series_code"]) == 3, p


def test_cli_imports_a_mysteel_export(tmp_path, capsys):
    from crudelab.cli import main
    path = tmp_path / "e.xlsx"
    _xlsx(path, [["钢联数据"], ["指标名称", "ESPO原油：中质：国际市场：FOB价：俄罗斯（日）"],
                 [datetime(2026, 11, 27), 95.55], [datetime(2026, 11, 30), 94.52], [datetime(2026, 12, 1), 92.15]])
    assert main(["import", str(path), "--source", "reuters_xls"]) == 1   # 選錯了數據源：拒絕，並說清楚該選什麼
    assert "鋼聯數據（Excel 導出）" in capsys.readouterr().err
    assert main(["import", str(path)]) == 0                         # 不寫數據源：按文件內容認出是鋼聯的
    capsys.readouterr()
    assert main(["coverage", "mysteel_xls"]) == 0
    out = capsys.readouterr().out
    assert "ESPO_FOB" in out and "92.15" in out, out


LSEG_CSV = ("\ufeff日期,BRENT_M1,WTI_M1\n2026-12-01,95.1,90.2\n2026-12-02,96.3,91.0\n2026-12-03,94.8,89.7\n"
            ).encode()                                                   # 路透導出腳本寫的樣子（帶 BOM）


def test_reuters_export_cannot_be_filed_under_another_source(session, settings):
    """路透導出腳本寫的文件（表頭「日期」+ 序列代碼）選了鋼聯或其他數據源：拒絕。不選數據源時按內容認出是路透的。"""
    for wrong in ("mysteel_xls", "kpler_xls", "opec_momr"):
        with pytest.raises(ImportFlowError, match="這是路透導出腳本寫的文件"):
            preview_file(session, settings, LSEG_CSV, "reuters_20261203.csv", wrong)
    # 表頭是「日期」加代碼的 CSV 也可能是自己整理的：明確選「其他 Excel」不攔（真是路透的文件，另有一關，見下面）
    assert preview_file(session, settings, LSEG_CSV, "mine.csv", "excel_other")["source_code"] == "excel_other"
    preview = preview_file(session, settings, LSEG_CSV, "reuters_20261203.csv", "auto")
    assert (preview["source_code"], preview["source_detected"], preview["hold"]) == ("reuters_xls", True, [])
    assert commit_batch(session, preview["batch_id"])["inserted"] == 6
    assert {s for _, s in used(session, "BRENT_M1").values()} == {"reuters_xls"}


def test_a_file_the_platform_cannot_place_needs_a_source(session, settings):
    own = b"Date,BRENT_M1\n2026-12-01,95.1\n2026-12-02,96.3\n"           # 自己整理的表：看不出來自哪裡
    with pytest.raises(ImportFlowError, match="認不出這個文件來自哪個數據源"):
        preview_file(session, settings, own, "mine.csv", "auto")
    preview = preview_file(session, settings, own, "mine.csv", "excel_other")
    assert (preview["source_code"], preview["source_detected"]) == ("excel_other", False)


def test_series_that_always_came_from_another_source_need_a_second_look(session, settings):
    """這個文件裡的序列以前的數據都在路透名下，這次卻要記到「其他 Excel」名下：多半是數據源選錯了，要人確認。"""
    commit_batch(session, preview_file(session, settings, LSEG_CSV, "reuters_20261203.csv", "auto")["batch_id"])
    write_observations(session, [Obs("DUBAI_CASH", date(2026, 12, 1), 93.0)], "reuters_xls")
    session.commit()
    own = b"Date,BRENT_M1,WTI_M1,DUBAI_CASH\n2026-12-01,95.1,90.2,93.0\n2026-12-02,96.3,91.0,93.5\n"
    preview = preview_file(session, settings, own, "copy.xlsx.csv", "excel_other")
    hold, = preview["hold"]
    assert hold.startswith("數據源可能選錯了：這個文件裡有 3 條序列（BRENT_M1、DUBAI_CASH、WTI_M1）")
    assert "以前的數據都記在「路透（Excel 整理）」名下" in hold
    assert "這次要記到「其他 Excel 導入」名下" in hold
    with pytest.raises(ImportFlowError, match="這一批有要先核對的問題，沒有入庫：數據源可能選錯了"):
        commit_batch(session, preview["batch_id"])                  # 不管從頁面、接口還是命令行：沒確認就不入庫
    assert used(session, "DUBAI_CASH") == {"2026-12-01": (93.0, "reuters_xls")}
    assert commit_batch(session, preview["batch_id"], accept_hold=True)["inserted"] == 6
    again = preview_file(session, settings, own, "copy.xlsx.csv", "reuters_xls")       # 選對了：沒有這條
    assert again["hold"] == []
    one = b"Date,BRENT_M1,OMAN_M1,MURBAN_M1\n2026-12-01,95.1,90.2,93.0\n2026-12-02,96.3,91.0,93.5\n"
    assert preview_file(session, settings, one, "new.csv", "excel_other")["hold"] == []  # 只有一條重疊，其餘是新序列


def test_cli_refuses_a_held_batch_until_told_to_go_ahead(tmp_path, capsys):
    from crudelab.cli import main
    first, copy = tmp_path / "reuters_20261203.csv", tmp_path / "copy.csv"
    first.write_bytes(LSEG_CSV)
    copy.write_bytes(b"Date,BRENT_M1,WTI_M1\n2026-12-01,95.1,90.2\n2026-12-02,96.3,91.0\n2026-12-03,94.8,89.7\n")
    assert main(["import", str(first)]) == 0
    extra = tmp_path / "more.csv"
    extra.write_bytes("\ufeff日期,DUBAI_CASH\n2026-12-01,93.0\n2026-12-02,93.5\n".encode())
    assert main(["import", str(extra)]) == 0
    capsys.readouterr()
    copy.write_bytes(b"Date,BRENT_M1,WTI_M1,DUBAI_CASH\n2026-12-01,95.1,90.2,93.0\n2026-12-02,96.3,91.0,93.5\n")
    assert main(["import", str(copy), "--source", "excel_other"]) == 1
    assert "數據源可能選錯了" in capsys.readouterr().err
    assert main(["import", str(copy), "--source", "excel_other", "--accept-hold"]) == 0


def test_opec_template_is_recognised_as_the_monthly_report(session, settings, cfg):
    from crudelab import templates
    body = templates.opec_production(cfg)
    with pytest.raises(ImportFlowError, match="數據源要選「OPEC 月報（二手來源）」"):
        preview_file(session, settings, body, "opec_production.xlsx", "reuters_xls")
    for source in ("auto", "opec_momr"):
        try:
            assert preview_file(session, settings, body, "opec_production.xlsx", source)["source_code"] == "opec_momr"
        except ImportFlowError as exc:                               # 空模板沒有數：可以報「沒有數據」，不能報數據源
            assert "數據源" not in str(exc)


def test_export_made_with_an_old_series_list_is_called_out(session, settings):
    """導出那台機器上的 lseg_rics.txt 是舊的：文件裡有已經改名或刪掉的代碼。RIC 換過的序列平台看不出來，所以要提醒。"""
    old = ("\ufeff日期,BRENT_M1,ARAB_LIGHT_OSP_ASIA_PRICE,ESPO_DIFF\n"
           "2026-12-01,95.1,81.2,3\n2026-12-02,96.3,82.0,3\n").encode()
    preview = preview_file(session, settings, old, "reuters_20261202.csv", "auto")
    note = next(w for w in preview["warnings"] if "舊的序列清單" in w)
    assert "ARAB_LIGHT_OSP_ASIA_PRICE、ESPO_DIFF 在平台裡已經改名或刪掉了" in note and "lseg_rics.txt" in note
    cols = {c["label"]: c["series_code"] for c in preview["sheets"][0]["columns"]}
    assert cols["ARAB_LIGHT_OSP_ASIA_PRICE"] == "ARAB_LIGHT_OSP_ASIA_DAILY" and cols["ESPO_DIFF"] is None
    fresh = preview_file(session, settings, LSEG_CSV, "reuters_20261203.csv", "auto")
    assert not [w for w in fresh["warnings"] if "舊的序列清單" in w]


def test_osp_differential_shares_ric_with_daily_outright(session, settings):
    """官價的升貼水和折算價在路透上是同一個代碼的兩個字段：兩條序列共用 RIC，表頭寫 RIC 時認的是日度折算價那條；
    升貼水每天一個數，歸到當月 1 日。數字是 2026-12 的官方價目表（沙輕對亞洲 −7.00）。"""
    from crudelab.config import load_config

    by_code = load_config(settings.config_dir).series
    for code, ric in (("ARAB_LIGHT", "ARL"), ("ARAB_MEDIUM", "ARM"), ("ARAB_HEAVY", "ARH"), ("BASRAH_MEDIUM", "BSM")):
        monthly, daily = by_code[f"{code}_OSP_ASIA"].lseg, by_code[f"{code}_OSP_ASIA_DAILY"].lseg
        assert (monthly.ric, monthly.field, monthly.period) == (f"{ric}-OSP-A", "FUT_BASIS", "current")
        assert monthly.alias is None
        assert (daily.ric, daily.field, daily.alias) == (f"{ric}-OSP-A", "TRDPRC_1", f"{ric}-OSP-A")
    assert session.get(Series, "ARAB_LIGHT_OSP_ASIA").external_ids["lseg_period"] == "current"
    lines = ["Date,ARAB_LIGHT_OSP_ASIA,ARL-OSP-A", "2026-11-27,-5,80.1", "2026-12-01,-7,78.9", "2026-12-07,-7,78.47"]
    p = preview_file(session, settings, "\n".join(lines).encode(), "r.csv", "reuters_xls")
    commit_batch(session, p["batch_id"])
    monthly = {d: v for d, (v, _) in used(session, "ARAB_LIGHT_OSP_ASIA").items()}
    assert monthly == {"2026-11-01": -5.0, "2026-12-01": -7.0}
    assert {d: v for d, (v, _) in used(session, "ARAB_LIGHT_OSP_ASIA_DAILY").items()} == {
        "2026-11-27": 80.1, "2026-12-01": 78.9, "2026-12-07": 78.47}


def test_current_period_alignment_is_only_for_reuters_and_filters_run_on_file_dates(session, settings):
    """「當期」官價每天一個數歸到月初：只對路透做。別的來源把公佈日寫進來的照舊拒絕，不會被悄悄歸到公佈日那個月。
    錯價、0 價按文件裡的日期先去掉再歸位：月內最後一天是 0 時留前一天的正常價。"""
    from crudelab.import_checks import screen
    osp = [Obs("ARAB_LIGHT_OSP_ASIA", date(2026, 11, 5), -5.0)]
    assert [o.obs_date for o in screen(session, osp, "reuters_xls")[0]] == [date(2026, 11, 1)]
    assert [o.obs_date for o in screen(session, osp, "excel_other")[0]] == [date(2026, 11, 5)]     # 不動，入庫時拒絕
    with pytest.raises(IngestError, match="ARAB_LIGHT_OSP_ASIA"):
        write_observations(session, screen(session, osp, "excel_other")[0], "excel_other")

    row = session.get(Series, "CN_CRUDE_IMPORTS")
    assert row.frequency == "monthly" and row.kind != "osp"
    row.bad_days = ["2026-10-31"]
    session.flush()
    points = [Obs("CN_CRUDE_IMPORTS", date(2026, 10, 30), 4800.0), Obs("CN_CRUDE_IMPORTS", date(2026, 10, 31), 1.0)]
    kept, notes = screen(session, points, "mysteel_xls")
    assert [(o.obs_date, o.value) for o in kept] == [(date(2026, 10, 1), 4800.0)]
    assert any("核對過是錯價" in n for n in notes)
