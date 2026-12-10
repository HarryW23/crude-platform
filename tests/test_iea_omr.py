"""IEA 月報官網頁（存成 HTML）：讀 OPEC+ 表，按報告期入庫；可持續產能變了就給參數加新版本。
數字是 2026-11-13 那期的真實值；網頁是照真實頁面的結構拼的（表格前的標題、上標的註腳、表頭裡的 <br>）。"""
import pytest
from sqlalchemy import select

from crudelab.connectors import iea_omr
from crudelab.imports import ImportFlowError, commit_batch, preview_file
from crudelab.models import ParameterVersion

ROWS = [("Algeria", "0.98", "0.98", "-0.03", "1.01", "1.01", "0.03"),
        ("Congo", "0.29", "0.26", "-0.02", "0.28", "0.29", "0.03"),
        ("Equatorial Guinea", "0.03", "0.03", "-0.04", "0.07", "0.04", "0.01"),
        ("Gabon", "0.19", "0.22", "0.04", "0.18", "0.23", "0.01"),
        ("Iraq", "4.06", "4.6", "0.17", "4.43", "4.87", ""),
        ("Kuwait", "1.58", "2.03", "-0.65", "2.68", "2.88", ""),
        ("Nigeria", "1.48", "1.44", "-0.06", "1.5", "1.52", "0.08"),
        ("Saudi Arabia", "8.93", "9.99", "-0.48", "10.48", "12.11", ""),
        ("Total OPEC-8", "17.54", "19.55", "-1.07", "20.62", "22.94", "0.16"),
        ("Iran<sup>4</sup>", "1.94", "1.86", "", "", "3.8", ""),
        ("Libya<sup>4</sup>", "1.26", "1.28", "", "", "1.34", "0.06"),
        ("Venezuela<sup>4</sup>", "1.16", "1.14", "", "", "1.12", "0"),
        ("Total OPEC", "21.89", "23.83", "", "", "29.21", "0.22"),
        ("Azerbaijan", "0.44", "0.43", "-0.12", "0.55", "0.44", "0.01"),
        ("Kazakhstan", "1.88", "1.76", "0.13", "1.63", "1.94", "0.18"),
        ("Mexico<sup>5</sup>", "1.38", "1.37", "", "", "1.41", "0.04"),
        ("Oman", "0.89", "0.88", "0.04", "0.84", "0.9", ""),
        ("Russia", "8.52", "8.73", "-1.22", "9.95", "9.3", ""),
        ("Others <sup>6</sup>", "0.7", "0.72", "-0.15", "0.87", "0.86", ""),
        ("Total Non-OPEC", "13.81", "13.89", "-1.32", "13.84", "14.85", "0.23"),
        ("OPEC+ 18 in Nov 2022 deal<sup>5</sup>", "29.97", "32.07", "-2.39", "34.45", "36.38", "0.35"),
        ("Total OPEC+", "35.71", "37.72", "", "", "44.05", "0.45")]


def page(rows=ROWS, published="13 November 2026", caption="OPEC+ crude oil production"):
    cells = ["Sep 2026<br>Supply", "Oct 2026<br>Supply", "Oct 2026<br>vs Target",
             "Oct 2026<br>Implied Target<sup>1</sup>", "Sustainable Capacity<sup>2</sup>",
             "Eff Spare Cap vs Oct<sup>3</sup>"]
    head = "<tr><th></th>" + "".join(f"<th><strong>{c}</strong></th>" for c in cells) + "</tr>"
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return ("<html><head><title>Oil Market Report - November 2026</title>"
            "<script>var x='<table>';</script></head><body>"
            f"<h1>Oil Market Report - November 2026</h1><div>Published</div><div>{published}</div>"
            f"<h2>Highlights</h2><p>World oil demand is forecast to fall by 2.7 mb/d in 2026.</p>"
            f"<p><strong>{caption}</strong></p><p><em>million barrels per day</em></p>"
            f"<table><thead>{head}</thead><tbody>{body}</tbody></table>"
            "<table class='m-datatable-table'><tr><td>Oil Market Report - October 2026</td></tr></table>"
            "</body></html>")


def test_reads_the_opec_plus_table_in_kbd_with_footnotes_dropped(tmp_path):
    path = tmp_path / "omr.html"
    path.write_text(page(), encoding="utf-8")
    assert iea_omr.is_omr_page(path) and iea_omr.publication_date(path).isoformat() == "2026-11-13"
    (name, grid), = iea_omr.read_html(path).items()
    assert name == "IEA OPEC+ 表" and grid[0] == [None, "2026-09", "2026-10"]
    rows = {r[0]: r[1:] for r in grid[1:]}
    assert rows["iea:supply:Saudi Arabia"] == [8930.0, 9990.0] and rows["iea:supply:Iran"] == [1940.0, 1860.0]
    assert rows["iea:supply:Total OPEC-8"] == [17540.0, 19550.0]                 # 「-8」不是註腳
    assert rows["iea:target:Saudi Arabia"] == [None, 10480.0] and "iea:target:Iran" not in rows
    assert rows["iea:capacity:Saudi Arabia"] == [None, 12110.0]                   # 產能記在最新的產量月
    assert rows["iea:capacity:OPEC+ 18 in Nov 2022 deal"] == [None, 36380.0]
    assert not any("vs Target" in k or "Spare" in k for k in rows)                 # 算出來的列不存
    assert len(grid) - 1 == 22 + 16 + 22


@pytest.mark.parametrize("change, message", [
    (lambda rows: [r if r[0] != "Saudi Arabia" else ("Saudi Arabia", "8.93", "8.99", *r[3:]) for r in rows],
     "「Total OPEC-8」對不上"),                                                    # 頁面沒存全 / 改了數
    (lambda rows: [r for r in rows if r[0] != "Total OPEC-8"], "Total OPEC-8"),
])
def test_refuses_a_table_whose_totals_do_not_add_up(tmp_path, change, message):
    path = tmp_path / "omr.html"
    path.write_text(page(change(ROWS)), encoding="utf-8")
    with pytest.raises(iea_omr.IeaOmrError, match=message):
        iea_omr.read_html(path)


def test_a_page_without_the_table_says_how_to_save_it(tmp_path):
    path = tmp_path / "omr.html"
    path.write_text(page(caption="Something else"), encoding="utf-8")
    assert not iea_omr.is_omr_page(path)
    with pytest.raises(iea_omr.IeaOmrError, match="網頁，僅 HTML"):
        iea_omr.read_html(path)


def test_import_detects_the_page_and_updates_capacity_parameters_that_changed(session, settings, tmp_path):
    """上傳就認得出是 IEA 月報頁，報告期取頁面上的 Published。可持續產能和參數不一樣的才加新版本
    （生效日 = 最新的產量月），預覽先說會改什麼；一樣的不動；同一頁再導一次不會再加。"""
    changed = [r if r[0] != "Saudi Arabia" else (*r[:5], "12.3", "") for r in ROWS]
    changed = [r if r[0] != "Total OPEC-8" else (*r[:5], "23.13", "0.16") for r in changed]
    body = page(changed).encode()
    with pytest.raises(ImportFlowError, match="IEA 月報（官網公開頁）"):
        preview_file(session, settings, body, "omr.html", "reuters_xls")         # 選錯數據源
    preview = preview_file(session, settings, body, "Oil Market Report.html", "auto")
    assert preview["source_code"] == "iea_omr" and preview["vintage"] == "2026-11-13"
    assert preview["importable"] == 82
    notes = [w for w in preview["warnings"] if "入庫時會更新參數" in w]
    assert notes == ["入庫時會更新參數 OPEC_CAPACITY_SAUDI：從 2026-10 起由 12110 改為 12300 千桶/日"
                     "（IEA 的可持續產能）"]

    result = commit_batch(session, preview["batch_id"])
    assert result["inserted"] == 82
    assert any("OPEC_CAPACITY_SAUDI：從 2026-10 起由 12110 改為 12300" in w for w in result["warnings"])
    versions = session.scalars(select(ParameterVersion).where(ParameterVersion.key == "OPEC_CAPACITY_SAUDI")
                               .order_by(ParameterVersion.valid_from)).all()
    assert [(str(v.valid_from), v.value) for v in versions] == [("1900-01-01", 12110.0), ("2026-10-01", 12300.0)]
    assert "IEA 月報 2026-11-13" in versions[-1].note
    assert session.scalars(select(ParameterVersion).where(ParameterVersion.key == "OPEC_CAPACITY_IRAQ")).all()[-1] \
        .valid_from.isoformat() == "1900-01-01"                                  # 伊拉克沒變：不動

    again = preview_file(session, settings, body, "Oil Market Report (1).html", "auto")
    assert not [w for w in again["warnings"] if "入庫時會更新參數" in w]
    commit_batch(session, again["batch_id"])
    saudi = select(ParameterVersion).where(ParameterVersion.key == "OPEC_CAPACITY_SAUDI")
    assert len(session.scalars(saudi).all()) == 2
