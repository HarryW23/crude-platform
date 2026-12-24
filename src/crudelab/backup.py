"""備份與恢復。

一份備份是一個 .tar.gz 文件，名字是 crudelab-<UTC 時間>-<類型>.tar.gz，類型有 scheduled（定時）、manual（手動）、
pre-restore（恢復前自動做的）。裡面：

  manifest.json          第一個文件：格式版本、程序版本、數據庫類型、表結構版本（alembic revision）、
                         各表行數、每個文件的大小和 SHA-256
  database/crudelab.sqlite   SQLite：用 SQLite 的在線備份接口做的一致快照（服務開著也可以備份，含 WAL 裡的內容）
  database/postgres.dump     PostgreSQL：pg_dump -Fc 的輸出
  config/…               配置文件（YAML）
  data/…                 數據目錄裡除數據庫、原始文件和備份本身以外的文件：收件夾、導入台賬（data/ledger/）等

導入時保存的原始文件（data/raw/，PDF、Excel、CSV）不進每天的包：它們導入後永遠不變，每天再抄一遍只是白佔地方
（2026-12 補導歷年 IEA 月報後，每份備份從 30 多 MB 變成 200 MB）。它們在備份目錄下的 raw-store/ 裡只存一份，
每次備份只補上新增的；清單的 raw_store 記下這份備份對應哪些原始文件（大小和 SHA-256），
校驗和恢復時按它去 raw-store/ 找。
所以搬備份時要把整個備份目錄一起搬（.tar.gz 和 raw-store/）。raw-store/ 只增不刪：原始文件是數字追溯的依據。
格式 1 的舊備份（原始文件在包裡的 data/raw/）照樣能校驗和恢復。

不包含密鑰：密鑰在 ~/.crudelab/secrets.env，不在數據目錄；看起來像密鑰的文件名（secrets*、*.env、*.pem、*.key）
即使出現在配置或數據目錄裡也一律跳過。換機器恢復後用 crudelab secret set 重新錄入。
備份文件權限設為只有自己可讀（0600），目錄 0700：數據庫裡有帳號的密碼雜湊等內容。

做法：
  1. 先把要備份的東西全部複製到備份目錄下的臨時文件夾（數據庫做快照），之後只讀這份副本，
     所以打包期間文件被改動也不會造成清單和內容不一致。原始文件則和 raw-store/ 裡的那份逐個比對 SHA-256，
     沒有的補上，壞了的重抄。
  2. 算校驗碼、寫清單、打包成 .partial，寫完再改名：任何時候備份目錄裡要麼是完整的備份，要麼沒有。
  3. 立刻完整校驗一遍（逐個文件核對 SHA-256，包括 raw-store/ 裡的，SQLite 再做 integrity_check），
     不通過就刪掉並報錯。

恢復（只能用命令行，見 cli.py 的 restore）：
  1. 校驗備份；數據庫類型必須和現在的一致；表結構版本必須是這個程序認識的（更新版本程序做的備份要先升級程序）。
  2. 調度器心跳顯示服務還開著時拒絕（--force 可以跳過，但服務開著時替換數據庫文件會出問題）。
  3. 先把現在的狀態做一份 pre-restore 備份，恢復錯了還能回去。
  4. 替換數據庫（SQLite 原子替換文件；PostgreSQL 用 pg_restore --clean），把 data/ 下的文件放回去
     （原始文件從 raw-store/ 取；只覆蓋同名文件，不刪多出來的）；
     配置文件預設不動（它們在 git 裡），加 --with-config 才覆蓋。
  5. 升級表結構到當前版本，記一條日誌。
  備份之後做的文件入庫、撤銷、清除不在恢復出來的庫裡，但 data/ledger/ 裡它們的台賬還在（恢復不刪多出來的文件）：
  命令行恢復完會說有幾條，用 crudelab replay 補回來。恢復就是為了丟掉它們的話不要補；庫裡之後有了更新的操作，
  它們就不會再被補（見 ledger.pending），恢復完會把這樣的另列出來。

PostgreSQL 的連接信息（含密碼）通過環境變量交給 pg_dump / pg_restore，不出現在命令行參數裡（命令行參數別的用戶看得到）；
它們的錯誤輸出先脫敏再給人看。
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import zlib
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from . import __version__, credentials, db
from .config import Config
from .settings import Settings

FORMAT = 2            # 2：原始文件不進包，在 raw-store/ 裡只存一份（清單的 raw_store）
NAME = re.compile(r"^crudelab-(?P<stamp>\d{8}-\d{6})-(?P<label>scheduled|manual|pre-restore)\.tar\.gz$")
LABELS = {"scheduled": "定時", "manual": "手動", "pre-restore": "恢復前自動"}
DB_SQLITE, DB_PG = "database/crudelab.sqlite", "database/postgres.dump"
ROOTS = ("config/", "data/", "database/")
RAW_PREFIX = "data/raw/"
RAW_STORE = "raw-store"
RAW_NAME = re.compile(r"^([0-9a-f]{16})_")
SECRET_LIKE = re.compile(r"(^secrets|\.env$|^\.env|\.pem$|\.key$|\.p12$|\.pfx$|^id_rsa|^credentials.*\.json$)", re.I)
CHUNK = 1 << 20
log = logging.getLogger("crudelab.backup")


class BackupError(Exception):
    """備份或恢復出錯，訊息可以直接給人看。"""


# ------------------------------ 位置與類型 ------------------------------

def directory(settings: Settings, cfg: Config) -> Path:
    raw = os.environ.get("CRUDELAB_BACKUP_DIR", "").strip() or cfg.backup.directory
    path = Path(raw).expanduser()
    return path if path.is_absolute() else settings.data_dir / path


def database_kind(settings: Settings) -> str:
    backend = make_url(settings.database_url).get_backend_name()
    if backend in ("sqlite", "postgresql"):
        return backend
    raise BackupError(f"不支持備份 {backend} 數據庫，只支持 SQLite 和 PostgreSQL")


def _sqlite_path(settings: Settings) -> Path:
    name = make_url(settings.database_url).database
    if not name or name == ":memory:":
        raise BackupError("內存數據庫無法備份")
    return Path(name)


def same_disk(settings: Settings, cfg: Config) -> bool | None:
    """備份目錄和數據目錄是不是在同一塊磁盤上。判斷不了時回 None。"""
    try:
        target = directory(settings, cfg)
        probe = target if target.exists() else next(p for p in target.parents if p.exists())
        return probe.stat().st_dev == settings.data_dir.stat().st_dev
    except (OSError, StopIteration):
        return None


def _private(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:          # Windows 等不支持 POSIX 權限的系統
        pass


# ------------------------------ 數據庫快照 ------------------------------

def _check_sqlite(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
    except sqlite3.DatabaseError:
        result = "無法打開"
    finally:
        conn.close()
    if result != "ok":
        raise BackupError(f"數據庫快照檢查不通過：{result}")


def _snapshot_sqlite(src: Path, dest: Path) -> None:
    if not src.exists():
        raise BackupError("數據庫文件不存在：還沒有初始化過（crudelab init）")
    try:
        source = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
        try:
            target = sqlite3.connect(dest)
            try:
                source.backup(target)    # SQLite 在線備份：一致快照，包含 WAL 裡已提交的內容
            finally:
                target.close()
        finally:
            source.close()
    except sqlite3.Error as exc:         # 現在的庫已經壞了：報成 BackupError，恢復時才能用 --force 跳過這一步
        raise BackupError(f"數據庫文件讀不出來，可能已損壞（{type(exc).__name__}）") from None
    _check_sqlite(dest)


def _sqlite_facts(path: Path) -> tuple[str | None, dict[str, int]]:
    try:
        conn = sqlite3.connect(path)
        try:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            counts = {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
            revision = (conn.execute("SELECT version_num FROM alembic_version").fetchone() or [None])[0] \
                if "alembic_version" in tables else None
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise BackupError(f"數據庫快照讀不出來，可能已損壞（{type(exc).__name__}）") from None
    counts.pop("alembic_version", None)
    return revision, counts


def _live_facts() -> tuple[str | None, dict[str, int]]:
    from sqlalchemy import inspect

    from .models import Base
    with db.session_scope() as session:
        # 只數庫裡真的有的表：表結構還沒升級的舊庫（升級前備份、恢復前備份）沒有新版本才加的表
        existing = set(inspect(session.connection()).get_table_names())
        counts = {t.name: session.scalar(select(func.count()).select_from(t)) or 0
                  for t in Base.metadata.sorted_tables if t.name in existing}
        revision = (session.connection().exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
                    if "alembic_version" in existing else None)
    return revision, dict(sorted(counts.items()))


def _pg_env(settings: Settings) -> dict[str, str]:
    """把連接串拆成 libpq 的環境變量。密碼只出現在環境變量裡，不出現在命令行參數裡。"""
    url = make_url(settings.database_url)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    for key, value in (("PGHOST", url.host), ("PGPORT", url.port), ("PGUSER", url.username),
                       ("PGPASSWORD", url.password), ("PGDATABASE", url.database)):
        if value is not None:
            env[key] = str(value)
    if "sslmode" in url.query:
        env["PGSSLMODE"] = str(url.query["sslmode"])
    return env


def _other_pg_connections(settings: Settings) -> list[str]:
    """除了這次檢查本身，還有誰連着這個數據庫。恢復要刪表重建，有別的連接開着事務時 pg_restore 會一直等它
    （備份文件裡自帶 SET lock_timeout = 0，在外面設超時也沒用），所以恢復前先查。"""
    from sqlalchemy import create_engine, text
    engine = create_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT coalesce(nullif(application_name, ''), '未命名客戶端'), "
                                     "coalesce(host(client_addr), '本機') FROM pg_stat_activity "
                                     "WHERE datname = current_database() AND pid <> pg_backend_pid()")).fetchall()
    finally:
        engine.dispose()
    return [f"{name}（{addr}）" for name, addr in rows]


def _drop_pg_tables(settings: Settings) -> None:
    """把目標庫裡現有的表全部刪掉（一個事務裡）。pg_restore --clean 只刪備份裡有的表：備份比現在的表結構舊時，
    之後才加的表會留下來，接着升級表結構就撞上「表已存在」。只刪表，不動 schema 本身（權限、擴展都留着）。"""
    from sqlalchemy import create_engine, inspect
    engine = create_engine(settings.database_url)
    try:
        with engine.begin() as conn:
            prepare = conn.dialect.identifier_preparer
            for name in inspect(conn).get_table_names():
                conn.exec_driver_sql(f"DROP TABLE IF EXISTS {prepare.quote(name)} CASCADE")
    finally:
        engine.dispose()


def _run_pg(args: list[str], settings: Settings) -> None:
    exe = shutil.which(args[0])
    if exe is None:
        raise BackupError(f"找不到 {args[0]}：PostgreSQL 的備份要用它，請在這台機器上安裝 PostgreSQL 客戶端"
                          "（版本不低於數據庫服務器）")
    try:
        done = subprocess.run([exe, *args[1:]], env=_pg_env(settings), capture_output=True, text=True,
                              timeout=6 * 3600, check=False)
    except subprocess.TimeoutExpired:
        raise BackupError(f"{args[0]} 超時") from None
    if done.returncode != 0:
        tail = "\n".join(done.stderr.strip().splitlines()[-3:])
        if "unrecognized configuration parameter" in done.stderr:
            # 客戶端比服務器新：新版 pg_dump / pg_restore 會發出舊服務器不認識的設定（例如 17 版的 transaction_timeout）
            raise BackupError(f"{args[0]} 失敗：它的版本比數據庫服務器新，發出了服務器不認識的設定。"
                              f"請改用和服務器同一大版本的 PostgreSQL 客戶端（{credentials.redact(tail)}）")
        raise BackupError(f"{args[0]} 失敗：{credentials.redact(tail)}")


# ------------------------------ 要備份的文件 ------------------------------

def _is_secret_like(path: Path) -> bool:
    return bool(SECRET_LIKE.search(path.name))


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
        return True
    except ValueError:
        return False


def collect_files(settings: Settings, cfg: Config) -> list[tuple[Path, str]]:
    """（文件, 備份裡的路徑）。數據庫本身另外處理，不在這裡。"""
    out: list[tuple[Path, str]] = []
    secrets = credentials.secrets_path().resolve()
    if settings.config_dir.exists():
        for p in sorted(settings.config_dir.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and not _is_secret_like(p) and p.resolve() != secrets:
                out.append((p, "config/" + p.relative_to(settings.config_dir).as_posix()))
    target = directory(settings, cfg)
    skip: set[Path] = set()
    if database_kind(settings) == "sqlite":
        base = _sqlite_path(settings).resolve()
        skip = {base, *(base.with_name(base.name + s) for s in ("-wal", "-shm", "-journal"))}
    if settings.data_dir.exists():
        for p in sorted(settings.data_dir.rglob("*")):
            if not p.is_file() or p.is_symlink() or _inside(p, target) or p.resolve() in skip:
                continue
            if (p.name.startswith(".upload-") and p.suffix == ".tmp") or p.suffix == ".restoring" \
                    or any(part.startswith(".crudelab-restore-") for part in p.parts):
                continue                      # 上傳、恢復做到一半的臨時文件：不是數據，轉眼就沒了
            rel = p.relative_to(settings.data_dir)
            if (not cfg.backup.include_raw and rel.parts[0] == "raw") or _is_secret_like(p) or p.resolve() == secrets:
                continue
            out.append((p, "data/" + rel.as_posix()))
    return out


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------ 原始文件庫 ------------------------------

def _store_path(folder: Path, arc: str) -> Path:
    """清單裡的 data/raw/ab/x.pdf 在原始文件庫裡的位置。路徑不安全或不在 data/raw/ 下就拒絕。"""
    if not arc.startswith(RAW_PREFIX) or len(arc) == len(RAW_PREFIX):
        raise BackupError(f"備份裡有不安全的路徑：{arc}")
    return folder / RAW_STORE / _safe(arc).relative_to(RAW_PREFIX)


def _matches_name(name: str, digest: str) -> bool | None:
    """原始文件的名字以內容 SHA-256 的前 16 位開頭（imports 存的時候起的）：內容還是不是當初那份。
    名字不是這個樣子時回 None。"""
    m = RAW_NAME.match(name)
    return None if m is None else digest.startswith(m[1])


def _sync_raw(files: list[tuple[Path, str]], folder: Path) -> tuple[list[dict], list[str], list[str]]:
    """讓 raw-store/ 裡有這些原始文件各一份，回（清單條目, 原件已損壞的文件名, 其中庫裡也沒有完好份可留的）。
    已經有且內容一樣的不動；
    沒有的、內容不對的（抄到一半、盤上壞了）重抄。抄完再讀一遍核對，確保清單記的校驗碼和庫裡那份一致。
    原件自己壞了（內容對不上文件名裡的校驗碼）而庫裡那份是好的：絕不拿壞的蓋掉好的，清單記庫裡那份，恢復時能救回來。"""
    entries: list[dict] = []
    damaged: list[str] = []
    unrescued: list[str] = []
    for src, arc in files:
        dest = _store_path(folder, arc)
        try:
            digest, size = _sha256(src), src.stat().st_size
        except FileNotFoundError:
            continue
        if _matches_name(src.name, digest) is False:
            damaged.append(src.name)
            log.warning("原始文件 %s 的內容和文件名裡的校驗碼對不上：data/raw 裡這份已損壞", src.name)
            if dest.is_file() and _matches_name(dest.name, kept := _sha256(dest)):
                entries.append({"path": arc, "size": dest.stat().st_size, "sha256": kept})
                continue
            unrescued.append(src.name)        # 庫裡沒有完好的那份可留：備份裡這個文件也是壞的
        if not (dest.is_file() and dest.stat().st_size == size and _sha256(dest) == digest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            _private(folder / RAW_STORE, 0o700)
            # 臨時文件名每次不一樣：定時備份和手動備份同時抄同一個文件時，不會互相蓋掉、刪掉對方抄到一半的
            fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=dest.name + ".", suffix=".partial")
            os.close(fd)
            partial = Path(tmp_name)
            try:
                shutil.copyfile(src, partial)
                if _sha256(partial) != digest:
                    raise BackupError(f"原始文件 {src.name} 複製後校驗碼不符：備份盤可能有問題，或文件正在被改動")
                _private(partial, 0o600)
                os.replace(partial, dest)
            finally:
                partial.unlink(missing_ok=True)
        entries.append({"path": arc, "size": size, "sha256": digest})
    return entries, damaged, unrescued


def _raw_problems(path: Path, manifest: dict) -> list[str]:
    """這份備份的清單上列的原始文件，在它旁邊的 raw-store/ 裡缺了或壞了哪些（清單路徑）。"""
    bad = []
    for entry in manifest.get("raw_store") or []:
        stored = _store_path(path.parent, entry["path"])
        try:
            ok = stored.is_file() and stored.stat().st_size == entry["size"] and _sha256(stored) == entry["sha256"]
        except OSError:
            ok = False
        if not ok:
            bad.append(entry["path"])
    return bad


def _raw_error(path: Path, bad: list[str]) -> BackupError:
    return BackupError(f"原始文件庫（{path.parent / RAW_STORE}）裡有 {len(bad)} 個這份備份要用的原始文件缺失或已損壞，"
                       f"例如 {PurePosixPath(bad[0]).name}。備份要連同 {RAW_STORE} 文件夾一起搬")


# ------------------------------ 備份 ------------------------------

def create(settings: Settings, cfg: Config, label: str = "manual", now: datetime | None = None) -> dict:
    try:
        return _create(settings, cfg, label, now)
    except OSError as exc:
        raise BackupError(f"備份目錄無法寫入或磁盤已滿：{exc.strerror or type(exc).__name__}"
                          f"（{directory(settings, cfg)}）") from None


def _create(settings: Settings, cfg: Config, label: str, now: datetime | None) -> dict:
    if label not in LABELS:
        raise BackupError(f"不認識的備份類型 {label}")
    now = now or datetime.now(UTC)
    if database_kind(settings) != "sqlite" or _sqlite_path(settings).exists():
        # 導入台賬有還沒寫成文件的先補寫：備份裡的台賬要和數據庫對得上。
        # 庫文件不存在時不做：一連上 SQLite 就會建出一個空庫，下面「還沒有初始化過」就報不出來了
        from . import ledger
        ledger.sync(settings)
    target = directory(settings, cfg)
    target.mkdir(parents=True, exist_ok=True)
    _private(target, 0o700)
    name = f"crudelab-{now.astimezone(UTC):%Y%m%d-%H%M%S}-{label}.tar.gz"
    final = target / name
    if final.exists():
        raise BackupError("同一秒已經有一份備份，請稍後再試")
    kind = database_kind(settings)
    with tempfile.TemporaryDirectory(prefix=".crudelab-backup-", dir=target) as tmp:
        stage = Path(tmp) / "stage"
        db_arc = DB_SQLITE if kind == "sqlite" else DB_PG
        db_file = stage / db_arc
        db_file.parent.mkdir(parents=True)
        if kind == "sqlite":
            _snapshot_sqlite(_sqlite_path(settings), db_file)
            revision, counts = _sqlite_facts(db_file)
        else:
            _run_pg(["pg_dump", "--format=custom", "--no-owner", f"--file={db_file}"], settings)
            revision, counts = _live_facts()
        staged = [(db_file, db_arc)]
        collected = collect_files(settings, cfg)
        raw_store, raw_damaged, raw_unrescued = _sync_raw(
            [f for f in collected if f[1].startswith(RAW_PREFIX)], target)
        for src, arc in collected:        # 先複製一份，之後只讀副本
            if arc.startswith(RAW_PREFIX):                     # 原始文件不進包：上面已經在 raw-store/ 裡備好
                continue
            dest = stage / arc
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(src, dest)
            except FileNotFoundError:                          # 收件夾裡的文件剛好被導入移走
                continue
            staged.append((dest, arc))
        manifest = {"format": FORMAT, "app": "crudelab", "version": __version__, "label": label,
                    "created_at": now.astimezone(UTC).isoformat(timespec="seconds"), "database": kind,
                    "revision": revision, "counts": counts, "secrets_included": False,
                    "files": [{"path": arc, "size": p.stat().st_size, "sha256": _sha256(p)} for p, arc in staged],
                    "raw_store": raw_store}
        partial = Path(tmp) / (name + ".partial")       # 放在這次備份自己的臨時目錄裡：同一秒的兩次備份不會寫同一個文件
        try:
            with tarfile.open(partial, "w:gz") as tar:
                data = json.dumps(manifest, ensure_ascii=False, indent=1).encode()
                info = tarfile.TarInfo("manifest.json")
                info.size, info.mtime, info.mode = len(data), int(now.timestamp()), 0o600
                tar.addfile(info, io.BytesIO(data))
                for path, arc in staged:
                    tar.add(path, arcname=arc, recursive=False)
            _private(partial, 0o600)
            os.replace(partial, final)
        finally:
            partial.unlink(missing_ok=True)
    try:
        verify(final)
    except BackupError:
        final.unlink(missing_ok=True)
        raise
    return {**describe(final), "raw_damaged": raw_damaged, "raw_unrescued": raw_unrescued}


def damaged_note(made: dict) -> str:
    """做完備份後提醒原件損壞時的後半句：損壞的那些，備份裡留的是不是完好的。"""
    lost = made.get("raw_unrescued") or []
    if not lost:
        return "備份裡保留的是之前完好的那份"
    if len(lost) == len(made.get("raw_damaged") or []):
        return f"之前沒有備份過完好的，備份裡這 {len(lost)} 個也是壞的，要重新導入原文件"
    return (f"其中 {len(lost)} 個（例如 {lost[0]}）之前沒有備份過完好的，備份裡也是壞的，要重新導入原文件；"
            "其餘保留的是之前完好的那份")


# ------------------------------ 讀取與校驗 ------------------------------

def read_manifest(path: Path) -> dict:
    try:
        with tarfile.open(path, "r:gz") as tar:
            first = tar.next()
            if first is None or first.name != "manifest.json" or not first.isfile():
                raise BackupError(f"{path.name} 不是 crudelab 的備份（第一個文件不是 manifest.json）")
            handle = tar.extractfile(first)
            if handle is None:
                raise BackupError(f"{path.name} 的 manifest.json 讀不出來")
            manifest = json.load(handle)
    except (tarfile.TarError, OSError, EOFError, json.JSONDecodeError, UnicodeDecodeError):
        raise BackupError(f"{path.name} 無法讀取：文件損壞或不是備份文件") from None
    if (not isinstance(manifest, dict) or manifest.get("app") != "crudelab"
            or not isinstance(manifest.get("files"), list)
            or not isinstance(manifest.get("raw_store") or [], list)
            or not all(isinstance(f, dict) and isinstance(f.get("path"), str)
                       and isinstance(f.get("size"), int) and not isinstance(f.get("size"), bool)
                       and isinstance(f.get("sha256"), str)
                       for f in [*manifest["files"], *(manifest.get("raw_store") or [])])
            or not isinstance(manifest.get("format", 0), int) or isinstance(manifest.get("format"), bool)):
        raise BackupError(f"{path.name} 的清單不完整")
    if manifest.get("format", 0) > FORMAT:
        raise BackupError(f"{path.name} 是更新版本的程序做的備份（格式 {manifest['format']}），請先升級程序")
    return manifest


def _safe(name: str) -> PurePosixPath:
    p = PurePosixPath(name)
    # 「data/」「data/.」這種只有一層的是目錄，不是文件：恢復時會寫不進去
    if p.is_absolute() or ".." in p.parts or "\\" in name or not name.startswith(ROOTS) or len(p.parts) < 2:
        raise BackupError(f"備份裡有不安全的路徑：{name}")
    return p


def _members(path: Path):
    """逐個（成員, 文件對象）遍歷，跳過 manifest。每個成員都檢查路徑和類型。"""
    with tarfile.open(path, "r:gz") as tar:
        for member in tar:
            if member.name == "manifest.json":
                continue
            _safe(member.name)
            if not member.isfile():
                raise BackupError(f"備份裡有非普通文件：{member.name}")
            yield member, tar.extractfile(member)


def verify(path: Path, *, raw_store: bool = True) -> dict:
    """逐個文件核對大小和 SHA-256；SQLite 快照再做一次 integrity_check；清單列的原始文件在 raw-store/ 裡也逐個核對
    （raw_store=False 時跳過這一步，恢復時自己另查）。不通過就拋 BackupError。"""
    manifest = read_manifest(path)
    expected = {f["path"]: f for f in manifest["files"]}
    seen: set[str] = set()
    try:
        try:
            holder = tempfile.TemporaryDirectory(prefix=".crudelab-verify-", dir=path.parent)
        except OSError:
            # 備份放在只讀的介質上（NAS 快照、寫保護的 U 盤）：旁邊建不了臨時目錄，改用系統的臨時文件夾，
            # 否則好的備份會因為寫不進去被報成「已損壞」
            holder = tempfile.TemporaryDirectory(prefix="crudelab-verify-")
        with holder as tmp:
            for member, stream in _members(path):
                entry = expected.get(member.name)
                if entry is None:
                    raise BackupError(f"備份裡有清單之外的文件：{member.name}")
                h, size = hashlib.sha256(), 0
                keep = Path(tmp) / "db.sqlite" if member.name == DB_SQLITE else None
                sink = keep.open("wb") if keep else None
                try:
                    while chunk := stream.read(CHUNK):
                        h.update(chunk)
                        size += len(chunk)
                        if sink:
                            sink.write(chunk)
                finally:
                    if sink:
                        sink.close()
                if size != entry["size"] or h.hexdigest() != entry["sha256"]:
                    raise BackupError(f"{member.name} 的校驗碼不符：備份文件已損壞")
                if keep:
                    _check_sqlite(keep)
                seen.add(member.name)
    except (tarfile.TarError, OSError, EOFError, zlib.error):
        raise BackupError(f"{path.name} 讀到一半出錯：文件不完整或已損壞") from None
    missing = set(expected) - seen
    if missing:
        raise BackupError(f"備份裡缺少 {len(missing)} 個清單上的文件，例如 {sorted(missing)[0]}")
    if not any(name.startswith("database/") for name in seen):
        raise BackupError("備份裡沒有數據庫")
    listed = manifest.get("raw_store") or []
    if raw_store and (bad := _raw_problems(path, manifest)):
        raise _raw_error(path, bad)
    return {"ok": True, "name": path.name, "files": len(seen), "raw_files": len(listed)}


def describe(path: Path) -> dict:
    m = NAME.match(path.name)
    if m is None:                                  # 調用處都先篩過文件名；這裡防止以後有人漏篩
        raise BackupError(f"{path.name} 不是 crudelab 的備份文件名")
    try:
        created: str | None = datetime.strptime(m["stamp"], "%Y%m%d-%H%M%S").replace(tzinfo=UTC).isoformat()
    except ValueError:                             # 文件名裡的時間不是一個日子（20269999）：照列出來，標成有問題
        created = None
    out = {"name": path.name, "label": m["label"], "label_zh": LABELS[m["label"]],
           "created_at": created, "size": path.stat().st_size,
           "error": None if created else "文件名裡的時間不對，不是 crudelab 做的備份"}
    if created is None:
        return out
    try:
        manifest = read_manifest(path)
        raw_counts = manifest.get("counts")
        counts: dict = raw_counts if isinstance(raw_counts, dict) else {}
        inside = sum(f["path"].startswith(RAW_PREFIX) for f in manifest["files"])      # 格式 1：原始文件在包裡
        out.update(version=manifest.get("version"), database=manifest.get("database"),
                   revision=manifest.get("revision"), files=len(manifest["files"]),
                   observations=counts.get("observation"),
                   raw_files=inside + len(manifest.get("raw_store") or []), raw_in_archive=inside > 0)
    except BackupError as exc:
        out["error"] = str(exc)
    return out


def list_backups(settings: Settings, cfg: Config) -> list[dict]:
    target = directory(settings, cfg)
    if not target.exists():
        return []
    found = [describe(p) for p in target.iterdir() if p.is_file() and NAME.match(p.name)]
    return sorted(found, key=lambda b: b["name"][9:24], reverse=True)


def resolve(settings: Settings, cfg: Config, name: str) -> Path:
    """後台按名字找備份：名字必須符合命名規則，不能帶路徑。"""
    if not NAME.match(name):
        raise BackupError("備份名稱不正確")
    path = directory(settings, cfg) / name
    if not path.is_file():
        raise BackupError(f"沒有找到備份 {name}")
    return path


# ------------------------------ 清理 ------------------------------

def prune(settings: Settings, cfg: Config) -> list[str]:
    """按保留策略刪掉多餘的定時備份。手動和恢復前的備份不動；最新一份定時備份永遠保留。"""
    rule = cfg.backup
    scheduled = [b for b in list_backups(settings, cfg) if b["label"] == "scheduled"]   # 新 → 舊
    keep: set[str] = set()
    days: set[date] = set()
    weeks: set[tuple[int, int]] = set()
    months: set[tuple[int, int]] = set()
    readable = [b for b in scheduled if not b["error"]]
    for b in readable:                  # 讀不出來的不佔保留名額：否則幾份壞的會把好的擠出去刪掉
        d = datetime.fromisoformat(b["created_at"]).date()
        iso = d.isocalendar()
        week, month = (iso[0], iso[1]), (d.year, d.month)
        if d not in days and len(days) < rule.keep_daily:
            days.add(d)
            keep.add(b["name"])
        if week not in weeks and len(weeks) < rule.keep_weekly:
            weeks.add(week)
            keep.add(b["name"])
        if month not in months and len(months) < rule.keep_monthly:
            months.add(month)
            keep.add(b["name"])
    if readable:
        keep.add(readable[0]["name"])
    target = directory(settings, cfg)
    removed = []
    for b in readable:                  # 讀不出來的也不刪：可能只是暫時讀不到（盤沒掛好），留給人判斷
        if b["name"] not in keep:
            (target / b["name"]).unlink(missing_ok=True)
            removed.append(b["name"])
    return removed


# ------------------------------ 恢復 ------------------------------

def _known_revisions() -> set[str]:
    from alembic.script import ScriptDirectory
    return {r.revision for r in ScriptDirectory.from_config(db.alembic_config()).walk_revisions()}


def _service_running() -> bool:
    from .models import SchedulerHeartbeat, utcnow
    from .scheduler import HEARTBEAT_FRESH
    try:
        with db.session_scope() as session:
            beat = session.get(SchedulerHeartbeat, 1)
            return beat is not None and utcnow() - beat.at <= HEARTBEAT_FRESH
    except Exception:            # 現在的數據庫壞了或不存在：正是需要恢復的時候，不擋
        return False


def restore(settings: Settings, cfg: Config, path: Path, *, with_config: bool = False, force: bool = False,
            actor: str = "local") -> dict:
    manifest = read_manifest(path)
    verify(path, raw_store=False)
    raw_bad = _raw_problems(path, manifest)
    if raw_bad and not force:
        raise BackupError(f"{_raw_error(path, raw_bad)}。數據沒有改動。"
                          "只想先恢復數據庫、原始文件之後再補，可以加 --force")
    kind = database_kind(settings)
    if manifest["database"] != kind:
        raise BackupError(f"這份備份是 {manifest['database']} 數據庫的，現在用的是 {kind}，不能直接恢復")
    if manifest.get("revision") and manifest["revision"] not in _known_revisions():
        raise BackupError("這份備份來自更新版本的程序（表結構版本不認識），請先把程序升級到同一版本再恢復")
    current_exists = kind != "sqlite" or _sqlite_path(settings).exists()
    if current_exists:
        # 先按「不升級、舊結構也照開」連上現在的庫：否則下面第一次用到數據庫時會自動把它升級到最新，
        # 恢復前的那份備份就不是原樣的舊庫了（恢復錯了想回去，回到的是被改過的庫）
        try:
            db.init_engine(settings, upgrade=False, require_current=False)
        except Exception as exc:        # 連不上、打不開：正是需要恢復的時候，交給下面的備份步驟報錯或 --force 跳過
            log.warning("恢復前連接現有數據庫失敗（%s）", type(exc).__name__)
    if current_exists and not force and _service_running():
        raise BackupError("服務還開著（調度器一分鐘內還在運行）。請先關掉 crudelab serve / crudelab scheduler 再恢復，"
                          "確定已經關掉可以加 --force")
    safety = None
    if current_exists:
        try:
            safety = create(settings, cfg, "pre-restore")["name"]
        except BackupError as exc:
            if not force:
                raise BackupError(f"恢復前先備份現有數據，但失敗了：{exc}。如果現有數據已經損壞、確定不需要保留，"
                                  "可以加 --force 跳過") from None

    settings.data_dir.mkdir(parents=True, exist_ok=True)       # 換了新機器：數據目錄可能還不存在
    with tempfile.TemporaryDirectory(prefix=".crudelab-restore-", dir=settings.data_dir) as tmp:
        root = Path(tmp)
        for member, stream in _members(path):
            dest = root / member.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as f:
                shutil.copyfileobj(stream, f, CHUNK)
            if not member.mode & 0o077:      # 備份時只有本人能讀的文件（導入台賬）：放回去也只有本人能讀
                _private(dest, 0o600)
        if db._engine is not None:
            db._engine.dispose()
        if kind == "sqlite":
            target = _sqlite_path(settings)
            target.parent.mkdir(parents=True, exist_ok=True)
            staging = target.with_name(target.name + ".restoring")
            shutil.copyfile(root / DB_SQLITE, staging)
            for suffix in ("-wal", "-shm", "-journal"):
                target.with_name(target.name + suffix).unlink(missing_ok=True)
            os.replace(staging, target)
        else:
            others = _other_pg_connections(settings)
            if others:
                raise BackupError(f"還有 {len(others)} 個連接開着這個數據庫：{'、'.join(others[:5])}。"
                                  "恢復要刪表重建，會一直等它們。請先關掉 crudelab serve / scheduler "
                                  "和其他連着它的客戶端（例如數據庫管理工具）再恢復；數據沒有改動")
            dbname = make_url(settings.database_url).database
            if shutil.which("pg_restore") is None:          # 先確認工具在：下面一刪表就回不了頭
                _run_pg(["pg_restore"], settings)
            _drop_pg_tables(settings)
            try:
                _run_pg(["pg_restore", "--clean", "--if-exists", "--no-owner", "--single-transaction",
                         f"--dbname={dbname}", str(root / DB_PG)], settings)
            except BackupError as exc:
                back = f"恢復前的狀態在備份 {safety} 裡，可以用它恢復回去" if safety else "恢復前沒有做成備份"
                raise BackupError(f"{exc}。數據庫裡原有的表已經清掉，現在是空的；{back}") from None
        restored_files = 0
        for entry in manifest["files"]:
            arc = entry["path"]
            if arc.startswith("data/"):
                dest = settings.data_dir / PurePosixPath(arc).relative_to("data")
            elif arc.startswith("config/") and with_config:
                dest = settings.config_dir / PurePosixPath(arc).relative_to("config")
            else:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / arc, dest)
            restored_files += 1
        for entry in manifest.get("raw_store") or []:          # 原始文件從 raw-store/ 取（--force 時缺的、壞的跳過）
            if entry["path"] in raw_bad:
                continue
            dest = settings.data_dir / PurePosixPath(entry["path"]).relative_to("data")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(_store_path(path.parent, entry["path"]), dest)
            restored_files += 1

    db.init_engine(settings)                 # 升級表結構到當前版本
    from . import ledger
    from .models import AuditLog
    detail = {"backup": path.name, "created_at": manifest["created_at"], "revision": manifest.get("revision"),
              "safety_backup": safety, "files": restored_files, "with_config": with_config,
              "raw_missing": len(raw_bad)}
    with db.session_scope() as session:
        session.add(AuditLog(actor=actor, action="restore", entity="backup", entity_id=path.name, detail=detail))
        # 這份備份是有導入台賬之前做的：裡面的批次先補記（編號和當初補記的一樣），之後才分得出哪些台賬是備份之後的
        ledger.backfill(session)
    return detail
