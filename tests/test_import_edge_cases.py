"""導入的邊角情況：重複導入時替換手填值再撤銷、當期報價的衝突、普通表裡的 =NA()、鋼聯導出的各種版式。"""
import re
import zipfile
from datetime import date, datetime

import pytest
from openpyxl import Workbook

from crudelab.import_revert import revert_batch
from crudelab.imports import ImportFlowError, commit_batch, nothing_importable, preview_file
from crudelab.ingest import Obs, load_points, write_observations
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
    assert main(["import", str(path)]) == 1                         # 預設數據源是路透：要說清楚該選什麼
    assert "鋼聯數據（Excel 導出）" in capsys.readouterr().err
    assert main(["import", str(path), "--source", "mysteel_xls"]) == 0
    capsys.readouterr()
    assert main(["coverage", "mysteel_xls"]) == 0
    out = capsys.readouterr().out
    assert "ESPO_FOB" in out and "92.15" in out, out
