"""外部審計（2026-12）核實後修的連接器問題：日期和表頭的認法、共享公式、屏蔽值、合約文件。"""
import io
import zipfile
from datetime import date, datetime

import httpx
import pytest
from openpyxl import Workbook

from crudelab.connectors import excel
from crudelab.connectors.eia import EIAConnector
from crudelab.connectors.mysteel import _is_day
from crudelab.models import Series
from crudelab.periods import parse_period
from crudelab.rollcheck import read_contracts
from crudelab.schema import RollRule


def test_only_real_month_names_are_periods():
    assert [parse_period(t) for t in ("Octane 92", "Mars 20", "Maya 22", "Marlim 24")] == [None] * 4    # 表頭，不是日期
    assert parse_period("Sep-26") == parse_period("Sept'26") == parse_period("September 2026") == date(2026, 9, 1)
    assert parse_period("Sep-98") == date(1998, 9, 1) and parse_period("3Q98") == date(1998, 7, 1)        # 不是 2098
    assert parse_period("2026-W48") == date(2026, 11, 23) and parse_period("0001-W01") is None
    assert excel.tokens("WTI 75 76") == ["WTI", "75", "76"] and excel.tokens("Sep 25 1, 000") == ["Sep 25", "1,000"]


def test_date_cells():
    assert excel.parse_date(20260115.0) == date(2026, 1, 15)             # .xls 的數字格是浮點
    assert excel.parse_date(80.5) is None and excel.parse_date(75.0) is None
    assert all(_is_day(c) for c in (datetime(2026, 9, 30), "2026-09-30", "2026-09", "2026年9月", "2026Q3"))
    assert not _is_day("指标名称") and not _is_day(None) and not _is_day(53.2)


def test_american_dates_are_refused_not_misread(tmp_path):
    rows = [["Date", "Brent"], ["11/02/2026", 70.0], ["11/13/2026", 71.0], ["11/25/2026", 72.0]]
    path = tmp_path / "us.csv"
    path.write_text("\n".join(",".join(map(str, r)) for r in rows), encoding="utf-8")
    with pytest.raises(ValueError, match="美式的「月/日/年」寫法（例如 11/13/2026）"):
        excel.parse_workbook(path, lambda label: None)
    path.write_text("Date,Brent\n11/02/2026 00:00:00,70\n11/13/2026 00:00:00,71\n", encoding="utf-8")  # 帶時間也攔
    with pytest.raises(ValueError, match="美式的「月/日/年」寫法"):
        excel.parse_workbook(path, lambda label: None)
    assert excel.parse_date("2026-12-05T00:00:00Z") == date(2026, 12, 5)
    assert excel.parse_date("2026-12-05 08:00:00+08:00") == date(2026, 12, 5)
    path.write_text("Date,Brent\n02/11/2026,70\n13/11/2026,71\n25/11/2026,72\n", encoding="utf-8")   # 日/月/年：照常
    sheets, _ = excel.parse_workbook(path, lambda label: None)
    assert sheets[0].columns[0].first_date == "2026-11-02" and sheets[0].columns[0].n_values == 3


def _with_sheet_xml(path, edit):
    """把 openpyxl 存出來的文件裡 sheet1.xml 換成改過的內容。"""
    source = zipfile.ZipFile(path)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for item in source.infolist():
            body = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                body = edit(body.decode("utf-8")).encode("utf-8")
            z.writestr(item, body)
    path.write_bytes(out.getvalue())


def test_shared_na_formulas_are_blank_not_zero(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(["Date", "X"])
    for day in range(1, 6):
        ws.append([datetime(2026, 11, day), 1.5])
    path = tmp_path / "shared.xlsx"
    wb.save(path)

    def edit(xml: str) -> str:
        # B3 是共享公式的第一格（帶公式文字），B4、B5 只帶編號；文件裡存的計算結果都是 0
        for ref, f in (("B3", '<f t="shared" ref="B3:B5" si="0">NA()</f>'), ("B4", '<f t="shared" si="0"/>'),
                       ("B5", '<f t="shared" si="0"/>')):
            start = xml.index(f'<c r="{ref}"')
            end = xml.index("</c>", start) + 4
            xml = xml[:start] + f'<c r="{ref}">{f}<v>0</v></c>' + xml[end:]
        return xml

    _with_sheet_xml(path, edit)
    grids, _ = excel.read_grids(path)
    assert [row[1] for row in next(iter(grids.values()))[1:]] == [1.5, None, None, None, 1.5]   # 不是 0


def test_eia_masked_values_do_not_sink_the_pull():
    def reply(request):
        return httpx.Response(200, json={"response": {"total": "4", "data": [
            {"period": "2026-11-06", "value": "431.2"}, {"period": "2026-11-13", "value": "W"},
            {"period": "2026-11-20", "value": None}, {"period": "2026-11-27", "value": "NaN"}]}})
    series = [Series(code="EIA_CRUDE_STOCKS", external_ids={"eia": "petroleum/x"})]
    got = EIAConnector(api_key="k", client=httpx.Client(transport=httpx.MockTransport(reply))).fetch(series, None, None)
    assert [(o.obs_date, o.value) for o in got] == [(date(2026, 11, 6), 431.2)]
    from crudelab.connectors.base import ConnectorError
    cut = {"response": {"total": 12000, "data": [{"period": "2026-11-06", "value": 1}]}}       # 被截斷的
    for body in (cut, [], {"response": None}):
        client = httpx.Client(transport=httpx.MockTransport(lambda request, body=body: httpx.Response(200, json=body)))
        with pytest.raises(ConnectorError):
            EIAConnector(api_key="k", client=client).fetch(series, None, None)


def test_contract_file_and_roll_rule_edges(tmp_path):
    path = tmp_path / "c.csv"
    path.write_text("日期,序列代碼,RIC,到期日,合約月\n2026-11-02,BRENT_M1,LCOc1,2026-11-30,JAN7\n"
                    "2026-11-02,BRENT_M1,LCOc1,2026-11-30,JAN7\n2026-11-03,BRENT_M1,LCOc1,2026-11-30,JAN7\n",
                    encoding="utf-8")
    assert [d for d, _, _ in read_contracts(path)["BRENT_M1"]] == [date(2026, 11, 2), date(2026, 11, 3)]
    path.write_text("日期,序列代碼,RIC,到期日,合約月\n2026-11-02,BRENT_M1,LCOc1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="只有 3 列"):
        read_contracts(path)
    for bad in ({"not_eve_of": ["+1-01"]}, {"overrides": {"2026-+1": date(2026, 1, 2)}}):
        with pytest.raises(ValueError):
            RollRule(day=1, **bad)
