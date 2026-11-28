"""两层数据表：训练集 / 测试集 各有 recent（近期上传）与 stable（稳定）两层，结构一致。

表：train_recent / train_stable / test_recent / test_stable
视图：train_all / test_all（recent UNION ALL stable，训练时合并读取）
固定列：index(主键自增) / requestid(默认 default) / text / label / cn_label(默认 default) / tag
必填：text、label、tag
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text as sa_text

from app.db import engine

SPLITS = ("train", "test")
TIERS = ("recent", "stable")
TABLES = {s: tuple(f"{s}_{t}" for t in TIERS) for s in SPLITS}
ALL_TABLES = tuple(t for v in TABLES.values() for t in v)
VIEWS = {s: f"{s}_all" for s in SPLITS}

COLUMNS = ("index", "requestid", "text", "label", "cn_label", "tag")
REQUIRED = ("text",)
DEFAULTED = ("requestid", "cn_label")
DEFAULT_VALUE = "default"


def _ddl(name: str) -> str:
    return (
        f"CREATE TABLE IF NOT EXISTS {name} ("
        "`index` INTEGER PRIMARY KEY AUTOINCREMENT, "
        "requestid TEXT NOT NULL DEFAULT 'default', "
        "text TEXT NOT NULL, "
        "label TEXT NOT NULL, "
        "cn_label TEXT NOT NULL DEFAULT 'default', "
        "tag TEXT NOT NULL)"
    )


def _view_ddl(split: str) -> str:
    rec, sta = TABLES[split]
    return (
        f"CREATE VIEW IF NOT EXISTS {VIEWS[split]} AS "
        f"SELECT 'recent' AS tier, * FROM {rec} "
        f"UNION ALL SELECT 'stable' AS tier, * FROM {sta}"
    )


def init_tier_tables() -> None:
    """建四张表和两个合并视图（幂等）。"""
    with engine.begin() as conn:
        for name in ALL_TABLES:
            conn.execute(sa_text(_ddl(name)))
        for split in SPLITS:
            conn.execute(sa_text(_view_ddl(split)))


def resolve_table(split: str, tier: str) -> str:
    if split not in SPLITS or tier not in TIERS:
        raise ValueError("split 仅支持 train/test，tier 仅支持 recent/stable")
    return f"{split}_{tier}"


# ---- SECTION: 行校验与入库 ----


def _clean(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v != v:  # NaN
        return ""
    return str(v).strip()


def normalize_rows(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """校验并规整行，返回 (合法行, 错误列表)。

    - 仅 text 必填，为空则拒绝该行；label / tag 可为空（未标注数据）
    - requestid / cn_label 为空则填 default
    - index 由数据库自增，忽略输入中的 index 列
    - 错误中的 row 为输入顺序的 1-based 行号（不含表头）
    """
    good: list[dict[str, str]] = []
    errors: list[dict[str, Any]] = []
    for i, raw in enumerate(rows, start=1):
        rec = {k: _clean(raw.get(k)) for k in COLUMNS if k != "index"}
        missing = [k for k in REQUIRED if not rec[k]]
        if missing:
            errors.append({"row": i, "reason": "必填列为空: " + ",".join(missing)})
            continue
        for k in DEFAULTED:
            if not rec[k]:
                rec[k] = DEFAULT_VALUE
        good.append(rec)
    return good, errors


def insert_rows(table: str, rows: list[dict[str, str]]) -> int:
    """批量写入已规整的行，单事务，返回写入条数。"""
    if table not in ALL_TABLES:
        raise ValueError(f"未知数据表: {table}")
    if not rows:
        return 0
    sql = sa_text(
        f"INSERT INTO {table} (requestid, text, label, cn_label, tag) "
        "VALUES (:requestid, :text, :label, :cn_label, :tag)"
    )
    with engine.begin() as conn:
        conn.execute(sql, rows)
    return len(rows)


def table_stats() -> dict[str, int]:
    out: dict[str, int] = {}
    with engine.connect() as conn:
        for name in ALL_TABLES:
            out[name] = int(
                conn.execute(sa_text(f"SELECT COUNT(*) FROM {name}")).scalar() or 0
            )
    return out


# ---- SECTION: 只读 SQL 检索 ----

import re as _re
import sqlite3 as _sqlite3
import time as _time

from config import DB_PATH

MAX_SQL_ROWS = 2000
SQL_TIMEOUT_SEC = 10.0
_FORBIDDEN = _re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|pragma|vacuum|reindex|truncate)\b",
    _re.IGNORECASE,
)


def _regexp(pattern: str, value: Any) -> int:
    if pattern is None or value is None:
        return 0
    try:
        return 1 if _re.search(pattern, str(value), _re.IGNORECASE) else 0
    except _re.error:
        return 0


def _authorizer(action: int, arg1, arg2, dbname, source):  # type: ignore[no-untyped-def]
    allowed = {
        _sqlite3.SQLITE_SELECT,
        _sqlite3.SQLITE_READ,
        _sqlite3.SQLITE_FUNCTION,
        _sqlite3.SQLITE_RECURSIVE,
    }
    return _sqlite3.SQLITE_OK if action in allowed else _sqlite3.SQLITE_DENY


def validate_select(sql: str) -> str:
    s = (sql or "").strip().rstrip(";").strip()
    if not s:
        raise ValueError("SQL 不能为空")
    if ";" in s:
        raise ValueError("只允许单条语句")
    if not _re.match(r"^(select|with)\b", s, _re.IGNORECASE):
        raise ValueError("只允许 SELECT 查询")
    if _FORBIDDEN.search(s):
        raise ValueError("检测到写操作或危险关键字，已拒绝")
    return s


def run_select(
    sql: str, *, limit: int = MAX_SQL_ROWS, params: tuple | None = None
) -> dict[str, Any]:
    """在只读连接中执行单条 SELECT，支持 REGEXP，限制行数与耗时。"""
    s = validate_select(sql)
    limit = max(1, min(int(limit), MAX_SQL_ROWS))
    uri = f"file:{DB_PATH.as_posix()}?mode=ro"
    conn = _sqlite3.connect(uri, uri=True, check_same_thread=False)
    try:
        conn.create_function("REGEXP", 2, _regexp)
        conn.set_authorizer(_authorizer)
        deadline = _time.monotonic() + SQL_TIMEOUT_SEC
        conn.set_progress_handler(lambda: 1 if _time.monotonic() > deadline else 0, 10000)
        cur = conn.execute(s, params or ())
        cols = [d[0] for d in (cur.description or [])]
        rows = cur.fetchmany(limit + 1)
        truncated = len(rows) > limit
        rows = rows[:limit]
        return {
            "columns": cols,
            "rows": [list(r) for r in rows],
            "count": len(rows),
            "truncated": truncated,
            "limit": limit,
        }
    except _sqlite3.OperationalError as e:
        msg = str(e)
        if "interrupted" in msg:
            raise ValueError(f"查询超过 {SQL_TIMEOUT_SEC:.0f} 秒已中止，请缩小范围") from e
        raise ValueError(f"SQL 执行失败: {msg}") from e
    finally:
        conn.close()

# ---- SECTION: 向量化与向量检索 ----

import json as _json
import threading as _threading
from datetime import datetime as _dt, timezone as _tz

import numpy as _np

from config import DATA_DIR

VECTOR_ROOT = DATA_DIR / "vectors"
INDEX_KINDS = ("tfidf", "model")
_index_lock = _threading.Lock()


def _vdir(table: str, kind: str):
    if table not in ALL_TABLES:
        raise ValueError(f"未知数据表: {table}")
    if kind not in INDEX_KINDS:
        raise ValueError("kind 仅支持 tfidf / model")
    d = VECTOR_ROOT / table / kind
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_status(table: str, kind: str, status: str, **extra: Any) -> None:
    payload = {
        "status": status,
        "updated_at": _dt.now(_tz.utc).isoformat(),
        **extra,
    }
    (_vdir(table, kind) / "status.json").write_text(
        _json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def index_status(table: str, kind: str) -> dict[str, Any]:
    p = _vdir(table, kind) / "status.json"
    if not p.exists():
        return {"status": "none"}
    try:
        return _json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"status": "error", "error": "status.json 损坏"}


def build_table_index(table: str, kind: str = "tfidf") -> dict[str, Any]:
    """为一张表构建向量索引（同步执行；上传后由后台任务调用）。"""
    from app.services import dataset_vector as dv

    if table not in ALL_TABLES:
        raise ValueError(f"未知数据表: {table}")
    import os

    max_rows = int(os.getenv("TIER_INDEX_MAX_ROWS", "200000"))
    with engine.connect() as conn:
        total = int(conn.execute(sa_text(f"SELECT COUNT(*) FROM {table}")).scalar() or 0)
    if total > max_rows:
        reason = f"表有 {total} 行，超过向量索引上限 {max_rows}，已跳过（可用 SQL 检索，或调大环境变量 TIER_INDEX_MAX_ROWS）"
        _write_status(table, kind, "skipped", n=total, reason=reason)
        return {"table": table, "kind": kind, "n": total, "status": "skipped", "reason": reason}
    with engine.connect() as conn:
        rows = conn.execute(
            sa_text(f"SELECT `index`, text FROM {table} ORDER BY `index`")
        ).fetchall()
    if not rows:
        _write_status(table, kind, "empty", n=0)
        return {"table": table, "kind": kind, "n": 0, "status": "empty"}
    keys = [int(r[0]) for r in rows]
    texts = [str(r[1]) for r in rows]
    _write_status(table, kind, "indexing", n=len(texts))
    try:
        vocab_payload = None
        if kind == "tfidf":
            mat, meta, vocab_payload = dv._build_tfidf(texts)
        else:
            mat, model_name = dv._embed_batch_model(texts)
            meta = {
                "provider": "model",
                "kind": "model",
                "model": model_name,
                "dim": int(mat.shape[1]),
            }
        d = _vdir(table, kind)
        _np.save(d / "matrix.npy", mat)
        (d / "keys.json").write_text(_json.dumps(keys), encoding="utf-8")
        (d / "texts.json").write_text(
            _json.dumps(texts, ensure_ascii=False), encoding="utf-8"
        )
        if vocab_payload is not None:
            (d / "vocab.json").write_text(
                _json.dumps(vocab_payload, ensure_ascii=False), encoding="utf-8"
            )
        (d / "config.json").write_text(
            _json.dumps({**meta, "n": len(keys)}, ensure_ascii=False),
            encoding="utf-8",
        )
        _write_status(table, kind, "ready", n=len(keys), model=meta.get("model"))
        return {"table": table, "kind": kind, "n": len(keys), "status": "ready"}
    except Exception as e:  # noqa: BLE001
        _write_status(table, kind, "error", error=str(e))
        raise


def build_indexes_background(table: str, kinds: tuple[str, ...] = INDEX_KINDS) -> None:
    """后台依次构建索引，单个失败不影响其他类型（如 BGE 模型下载失败时 TF-IDF 仍可用）。"""
    with _index_lock:
        for kind in kinds:
            try:
                build_table_index(table, kind)
            except Exception:  # noqa: BLE001
                pass


def _load_table_index(table: str, kind: str):
    d = _vdir(table, kind)
    if index_status(table, kind).get("status") != "ready":
        raise ValueError(f"{table} 的 {kind} 向量索引未就绪，请先建索引")
    mat = _np.load(d / "matrix.npy")
    keys = _json.loads((d / "keys.json").read_text(encoding="utf-8"))
    texts = _json.loads((d / "texts.json").read_text(encoding="utf-8"))
    cfg = _json.loads((d / "config.json").read_text(encoding="utf-8"))
    vocab = None
    if (d / "vocab.json").exists():
        vocab = _json.loads((d / "vocab.json").read_text(encoding="utf-8"))
    return mat, keys, texts, cfg, vocab


def vector_search(
    split: str,
    query: str,
    *,
    kind: str = "tfidf",
    tiers: tuple[str, ...] = TIERS,
    top_k: int = 20,
    min_score: float | None = None,
) -> dict[str, Any]:
    """对 recent / stable 两层做向量检索，合并后按分数排序。"""
    from app.services import dataset_vector as dv

    q = (query or "").strip()
    if not q:
        raise ValueError("检索内容不能为空")
    top_k = max(1, min(int(top_k), 500))
    hits: list[dict[str, Any]] = []
    qv_cache: Any = None
    stats = table_stats()
    skipped: list[str] = []
    pending: list[dict[str, str]] = []
    for tier in tiers:
        table = resolve_table(split, tier)
        if stats.get(table, 0) == 0:
            skipped.append(tier)  # 空表无需检索
            continue
        st = index_status(table, kind).get("status")
        if st == "skipped":
            raise ValueError(index_status(table, kind).get("reason") or f"{table} 行数过多，未建向量索引")
        if st != "ready":
            if st in ("indexing", "none"):
                pending.append({"tier": tier, "status": st or "none"})
                continue
            raise ValueError(f"{table} 的 {kind} 向量索引状态为 {st}，请重建索引")
        mat, keys, texts, cfg, vocab = _load_table_index(table, kind)
        if kind == "tfidf":
            # 每层词表独立，查询向量必须按该层词表编码
            qv = dv._embed_query_tfidf(q, vocab)
        else:
            if qv_cache is None:
                qv_cache = dv._embed_batch_model([q], cfg.get("model"))[0][0]
            qv = qv_cache
        scores = mat @ qv.astype(_np.float32)
        if kind == "tfidf":
            scores = scores + _np.array(
                [dv._literal_bonus(q, t) for t in texts], dtype=_np.float32
            )
        for i in _np.argsort(-scores)[:top_k]:
            s = float(scores[int(i)])
            if min_score is not None and s < float(min_score):
                continue
            hits.append({"tier": tier, "index": int(keys[int(i)]), "score": s})
    hits.sort(key=lambda h: -h["score"])
    hits = hits[:top_k]
    if pending and not hits and len(pending) == len([t for t in tiers if t not in skipped]):
        raise ValueError("向量索引正在构建或尚未建立，请稍后重试")
    for tier in tiers:
        ids = [h["index"] for h in hits if h["tier"] == tier]
        if not ids:
            continue
        table = resolve_table(split, tier)
        marks = ",".join(str(int(x)) for x in ids)
        with engine.connect() as conn:
            got = {
                int(r[0]): r
                for r in conn.execute(
                    sa_text(
                        f"SELECT `index`, requestid, text, label, cn_label, tag "
                        f"FROM {table} WHERE `index` IN ({marks})"
                    )
                ).fetchall()
            }
        for h in hits:
            if h["tier"] == tier and h["index"] in got:
                r = got[h["index"]]
                h.update(
                    requestid=r[1], text=r[2], label=r[3], cn_label=r[4], tag=r[5]
                )
    return {
        "split": split,
        "kind": kind,
        "count": len(hits),
        "hits": hits,
        "skipped_tiers": skipped,
        "pending_tiers": pending,
    }
