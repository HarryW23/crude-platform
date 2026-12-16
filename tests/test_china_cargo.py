"""逐筆、彙總、周度觀測分開核對。只用合成的分貨。"""
import io
from datetime import date

import pytest
from openpyxl import load_workbook

from crudelab import arrivals, cargo
from crudelab.connectors.china_trades import template
from crudelab.import_revert import revert_batch
from crudelab.imports import ImportFlowError, commit_batch, preview_file
from crudelab.models import Observation

BASE = ["2025-01-04 03:00", "C-1", "Ship", "1234567", "In Transit", 720000, "ESPO", "Light Sweet",
        "Russia", "China", "Port A", "Rizhao", "2025-01-09", ""]


def workbook(*rows, data=None):
    book = load_workbook(io.BytesIO(data or template()))
    for row in rows:
        book.active.append(row)
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def add(session, settings, *rows):
    result = preview_file(session, settings, workbook(*rows), "trades.xlsx", "auto")
    assert result["source_code"] == "kpler_xls" and result["importable"] == len(rows)
    return commit_batch(session, result["batch_id"])["batch_id"]


def test_full_snapshots_revisions_and_revert(session, settings):
    original = add(session, settings, BASE, [BASE[0], "C-2", *BASE[2:]])
    revised = BASE.copy()
    revised[0], revised[10], revised[11], revised[12] = "2025-01-05 01:00", "Port B", "Dalian", "2025-01-11"
    latest = add(session, settings, revised, [revised[0], "C-3", *revised[2:]])
    add(session, settings, BASE)  # 晚導入的舊表不能蓋掉新表
    data = cargo.summary(session)
    assert data["batch"] == latest and [r["id"] for r in data["rows"]] == ["C-1", "C-3"]
    assert data["rows"][0]["province"] == "遼寧"
    assert data["rows"][0]["before"] == {"port": "Port A", "terminal": "Rizhao", "day": "2025-01-09"}
    assert data["rows"][1]["new"] and data["missing"] == []
    assert revert_batch(session, latest, "test", dry_run=True)["arrival_cells"] == 2
    assert cargo.summary(session)["batch"] == latest
    revert_batch(session, latest, "test")
    assert cargo.summary(session)["rows"][0]["province"] == "山東"
    assert original != latest and arrivals.purge(session) == 2
    assert cargo.summary(session) is None


def test_trade_template_api_and_missing(admin, client, session, settings):
    data = admin.get("/api/imports/templates/china_trades.xlsx").content
    row = BASE.copy()
    row[1], row[4], row[12] = "C-2", "Scheduled", None
    add(session, settings, BASE, row)
    session.commit()
    newer = ["2025-01-10 10:00", *BASE[1:]]
    newer[4] = "Delivered"
    result = admin.post("/api/imports/preview", files={"file": ("a.xlsx", workbook(newer, data=data))}).json()
    assert result["arrivals"]["barrels"]["Delivered"] == 720000
    assert admin.post(f"/api/imports/{result['batch_id']}/commit", json={}).status_code == 200
    payload = client.get("/api/arrivals").json()
    assert payload["overview"] is None and payload["zones"] == []
    assert payload["cargo"]["rows"][0]["before"] == {"status": "In Transit"}
    assert payload["cargo"]["missing"][0]["id"] == "C-2"


@pytest.mark.parametrize("column,value", [(0, "bad"), (1, ""), (3, "123"), (4, "Delivered"), (5, -1), (5, "nan"),
                                          (5, "=10*20"), (9, "Japan"), (4, "Other"), (12, "bad")])
def test_reject_invalid_trade(session, settings, column, value):
    row = BASE.copy()
    row[column] = value
    with pytest.raises(ImportFlowError, match="第 2 行"):
        add(session, settings, row)


def test_duplicate_and_mixed_snapshots(session, settings):
    with pytest.raises(ImportFlowError, match="重複"):
        add(session, settings, BASE, BASE)
    with pytest.raises(ImportFlowError, match="不同快照"):
        add(session, settings, BASE, ["2025-01-02 04:00", "C-2", *BASE[2:]])
    with pytest.raises(ImportFlowError, match="沒有明細"):
        add(session, settings)


def test_shandong_only_compares_seven_days(session):
    for day, value in [(1, 15), (3, 20), (10, 30)]:
        session.add(Observation(series_code="CN_SD_TEAPOT_RUNS", obs_date=date(2025, 1, day),
                                value=value, source_code="manual"))
    session.add(Observation(series_code="CN_PORT_CRUDE_SD", obs_date=date(2025, 1, 9),
                            value=99, source_code="manual"))
    metrics = cargo.shandong(session)["metrics"]
    assert metrics["CN_SD_TEAPOT_RUNS"] == {"date": "2025-01-10", "value": 30, "prior": 20}
    assert metrics["CN_PORT_CRUDE_SD"]["prior"] is None


def test_migration_preserves_existing_tables(settings):
    from alembic import command
    from sqlalchemy import inspect

    from crudelab import db
    engine = db.init_engine(settings)
    cfg = db.alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0031")
        tables = set(inspect(conn).get_table_names()) - {"alembic_version"}
        before = {t: conn.exec_driver_sql(f'SELECT * FROM "{t}"').all() for t in tables}
    db.migrate(engine)
    with engine.connect() as conn:
        assert set(inspect(conn).get_table_names()) - tables == {"kpler_cargo", "alembic_version"}
        assert before["series"]
        for name, rows in before.items():
            assert conn.exec_driver_sql(f'SELECT * FROM "{name}"').all() == rows
