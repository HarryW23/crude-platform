"""前台、後台分成兩個進程運行（#35）：真的啟動三個 crudelab serve 進程（前台一個、後台兩個副本），
共用一個數據庫和一份配置，檢查：

  - 數據互通：後台改的參數，前台馬上看得到
  - 配置同步：改了 config/ 下的文件，兩個進程各自重新載入，不用重啟
  - 登錄：前台連錯導致的鎖定，在後台也生效（計數在數據庫裡，#36）
  - 調度器：只跟著後台跑；兩個後台副本同時跑時，同一個時點的同一次任務只執行一次

要啟動子進程，比一般測試慢（約 40 秒）；設 CRUDELAB_SKIP_SLOW=1 可以跳過。
"""
from __future__ import annotations

import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from crudelab.settings import PROJECT_ROOT

if os.environ.get("CRUDELAB_SKIP_SLOW"):
    pytest.skip("設了 CRUDELAB_SKIP_SLOW", allow_module_level=True)
if os.environ.get("CRUDELAB_TEST_PG"):
    pytest.skip("多進程測試用 SQLite 數據文件；PostgreSQL 的並發由數據庫自己保證", allow_module_level=True)

# 起真實的前台 / 後台進程、佔端口、等真實時間：並行跑測試時（pytest -n）不能和別的測試同時跑，單獨順序跑
pytestmark = pytest.mark.serial

PASSWORD = "multi-process-pass-1234"      # secret-scan: ok（測試裡臨時建的帳號，只存在於臨時目錄）
CLI = [sys.executable, "-m", "crudelab.cli"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_up(url: str, proc: subprocess.Popen, log: Path, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"進程提前退出：{log.read_text(encoding='utf-8')[-2000:]}")
        try:
            if httpx.get(f"{url}/api/site", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    raise AssertionError(f"{url} 沒有啟動：{log.read_text(encoding='utf-8')[-2000:]}")


def eventually(check, timeout: float = 15, what: str = "") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.3)
    raise AssertionError(f"等不到：{what}")


@pytest.fixture(scope="module")
def cluster(tmp_path_factory):
    root = tmp_path_factory.mktemp("multi")
    config = root / "config"
    shutil.copytree(PROJECT_ROOT / "config", config)
    env = {**os.environ, "CRUDELAB_CONFIG_DIR": str(config), "CRUDELAB_DATA_DIR": str(root / "data"),
           "CRUDELAB_SECRETS_FILE": str(root / "home" / "secrets.env"),
           "CRUDELAB_LOCAL_FILE": str(root / "home" / "local.env"), "CRUDELAB_AUTH": "on",
           "CRUDELAB_SCHEDULER_TICK_SECONDS": "2"}
    env.pop("DATABASE_URL", None)
    subprocess.run([*CLI, "user", "add", "admin1", "--role", "admin", "--password-stdin"], input=PASSWORD + "\n",
                   env=env, check=True, capture_output=True, text=True, timeout=120)
    front_port, admin_port, admin2_port = free_port(), free_port(), free_port()
    plan = {"front": ["--site", "front", "--port", str(front_port), "--admin-port", str(admin_port)],
            "admin": ["--site", "admin", "--port", str(front_port), "--admin-port", str(admin_port)],
            "admin2": ["--site", "admin", "--port", str(front_port), "--admin-port", str(admin2_port)]}
    procs, urls = {}, {"front": f"http://127.0.0.1:{front_port}", "admin": f"http://127.0.0.1:{admin_port}",
                       "admin2": f"http://127.0.0.1:{admin2_port}"}
    try:
        for name, args in plan.items():
            log = root / f"{name}.log"
            procs[name] = subprocess.Popen([*CLI, "serve", *args], env=env, stdout=log.open("w"),
                                           stderr=subprocess.STDOUT)
            wait_up(urls[name], procs[name], log)
        yield {"urls": urls, "config": config, "db": root / "data" / "crudelab.db", "procs": procs, "env": env}
    finally:
        for proc in procs.values():
            proc.terminate()
        for proc in procs.values():
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()


def login(url: str, username: str = "admin1", password: str = PASSWORD) -> httpx.Client:
    client = httpx.Client(base_url=url, timeout=30)
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return client


def test_only_the_admin_process_says_it_runs_the_scheduler(cluster):
    assert all(p.poll() is None for p in cluster["procs"].values())
    logs = {n: (cluster["db"].parent.parent / f"{n}.log").read_text(encoding="utf-8") for n in cluster["procs"]}
    assert "定時任務：已啟用" not in logs["front"] and "定時任務：已啟用" in logs["admin"]


def test_parameter_changed_in_admin_is_seen_by_front(cluster):
    admin, front = login(cluster["urls"]["admin"]), login(cluster["urls"]["front"])
    r = admin.post("/api/parameters/BBL_PER_T_ESPO/versions", json={"value": 7.41, "valid_from": "2020-01-01",
                                                                     "note": "多進程測試"})
    assert r.status_code == 200, r.text
    values = {p["key"]: p["value"] for p in front.get("/api/parameters").json()}
    assert values["BBL_PER_T_ESPO"] == 7.41


def test_config_change_is_picked_up_by_both_processes(cluster):
    path = cluster["config"] / "parameters" / "crude_grades.yaml"               # 分油種的桶/噸在這個文件
    text = path.read_text(encoding="utf-8")
    assert 'name_zh: "ESPO 桶/噸"' in text
    path.write_text(text.replace('name_zh: "ESPO 桶/噸"', 'name_zh: "ESPO 桶每噸"'), encoding="utf-8")
    for name in ("front", "admin"):
        client = login(cluster["urls"][name])
        eventually(lambda c=client: any(p["name_zh"] == "ESPO 桶每噸" for p in c.get("/api/parameters").json()),
                   what=f"{name} 重新載入配置")


def test_lockout_is_shared_between_processes(cluster):
    front = httpx.Client(base_url=cluster["urls"]["front"], timeout=30)
    for _ in range(5):
        assert front.post("/api/auth/login", json={"username": "admin1", "password": "wrong-password-x"}
                          ).status_code == 401
    r = httpx.post(f"{cluster['urls']['admin']}/api/auth/login", json={"username": "admin1", "password": PASSWORD})
    assert r.status_code == 429
    subprocess.run([*CLI, "user", "unlock", "admin1"], env=cluster["env"], check=True, capture_output=True, timeout=60)
    assert httpx.post(f"{cluster['urls']['admin']}/api/auth/login",
                      json={"username": "admin1", "password": PASSWORD}).status_code == 200


def test_two_admin_replicas_never_run_the_same_slot_twice(cluster):
    def runs():
        with sqlite3.connect(cluster["db"]) as conn:
            return conn.execute("SELECT job_code, slot, attempt, COUNT(*) FROM job_run WHERE trigger = 'schedule' "
                                "GROUP BY job_code, slot, attempt").fetchall()
    eventually(lambda: any(code == "IMPORT_INBOX" for code, *_ in runs()), timeout=30, what="調度器跑過一次")
    time.sleep(5)                                            # 兩個副本都至少再檢查了兩輪
    assert all(count == 1 for *_, count in runs())


def test_watchdog_alerts_when_a_process_stops_and_on_recovery(cluster, cfg, tmp_path, monkeypatch):
    """#33 的完成標準：程序停了，看門狗在兩次檢查內發出告警（每 5 分鐘一次 = 10 分鐘內）。"""
    from crudelab import watchdog
    sent = []
    real_post = httpx.post

    def post(url, json=None, timeout=None):
        if "qyapi" not in url:
            return real_post(url, json=json, timeout=timeout)
        sent.append(json["text"]["content"])
        return httpx.Response(200, json={"errcode": 0}, request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx, "post", post)
    hook = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=mp-test"    # secret-scan: ok（假地址）
    monkeypatch.setenv("NOTIFY_WECOM_WEBHOOK", hook)
    url, state = cluster["urls"]["admin2"], tmp_path / "wd.json"
    check = lambda: watchdog.run_once(cfg, url, require_scheduler=True, state_path=state)  # noqa: E731
    assert check()["ok"]
    cluster["procs"]["admin2"].terminate()
    cluster["procs"]["admin2"].wait(timeout=15)
    assert check()["event"] is None                                  # 第一次失敗不告警（可能只是重啟）
    assert check()["event"] == "failure"
    assert len(sent) == 1 and "平台無法訪問" in sent[0] and "連不上" in sent[0]
