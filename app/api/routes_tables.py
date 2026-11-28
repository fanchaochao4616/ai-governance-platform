"""固定列两层数据表 API：train/test × recent/stable。"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
)
from pydantic import BaseModel, Field
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session

from app.db import engine, get_db
from app.services import dataset_manage_service as dms
from app.services import dataset_table as dtable
from app.services import tier_store as ts
from app.services.io_tabular import read_tabular
from config import DATA_DIR, UPLOAD_DIR, ensure_data_dirs

router = APIRouter(prefix="/api/v1/tables", tags=["tables"])

_ALLOWED = {".csv", ".xlsx", ".xlsm", ".xls"}
_TEXT_ALIASES = {"text", "content", "文本", "内容", "正文"}


def _check(split: str, tier: str) -> str:
    try:
        return ts.resolve_table(split, tier)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e


@router.get("")
def overview() -> dict:
    """四张表的行数与向量索引状态。"""
    stats = ts.table_stats()
    items = []
    for split in ts.SPLITS:
        for tier in ts.TIERS:
            name = ts.resolve_table(split, tier)
            items.append(
                {
                    "table": name,
                    "split": split,
                    "tier": tier,
                    "rows": stats.get(name, 0),
                    "modality": "text",
                    "tfidf": ts.index_status(name, "tfidf").get("status"),
                    "bge": ts.index_status(name, "model").get("status"),
                }
            )
    return {"tables": items, "merged_views": ts.VIEWS, "columns": list(ts.COLUMNS)}


def _rows_from_df(df) -> list[dict]:
    """按固定列取值；列名大小写不敏感，text 支持常见别名。"""
    lower = {str(c).strip().lower(): c for c in df.columns}
    col = {}
    for k in ("requestid", "label", "cn_label", "tag"):
        col[k] = lower.get(k)
    col["text"] = next(
        (lower[a] for a in _TEXT_ALIASES if a in lower), lower.get("text")
    )
    records = df.to_dict("records")
    return [
        {k: (r.get(c) if c is not None else None) for k, c in col.items()}
        for r in records
    ]


@router.post("/{split}/{tier}/upload")
async def upload(
    split: str,
    tier: str,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
) -> dict:
    """上传 CSV/Excel：文件只读一次，按固定列校验入库，向量化走后台。"""
    table = _check(split, tier)
    ensure_data_dirs()
    suf = Path(file.filename or "").suffix.lower()
    if suf not in _ALLOWED:
        raise HTTPException(400, "仅支持 .csv / .xlsx / .xls")
    tmp = UPLOAD_DIR / f"tb_{uuid.uuid4().hex}{suf}"
    try:
        with tmp.open("wb") as f:
            shutil.copyfileobj(file.file, f)
        try:
            df = read_tabular(tmp)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, f"解析失败: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)
    if df is None or df.empty:
        raise HTTPException(400, "文件为空")
    present = {str(c).strip().lower() for c in df.columns}
    has_text = bool(present & ({"text"} | {a.lower() for a in _TEXT_ALIASES}))
    missing = []
    if not has_text:
        missing.insert(0, "text")
    if missing:
        raise HTTPException(
            400,
            "缺少必填列: " + ", ".join(missing)
            + "（必填 text / label / tag；index 自动生成，"
            "requestid / cn_label 缺省为 default）",
        )
    good, errors = ts.normalize_rows(_rows_from_df(df))
    inserted = ts.insert_rows(table, good)
    if inserted:
        background_tasks.add_task(ts.build_indexes_background, table)
    return {
        "table": table,
        "inserted": inserted,
        "rejected": len(errors),
        "errors": errors[:20],
        "indexing": bool(inserted),
    }


@router.get("/{split}/{tier}/rows")
def rows(
    split: str,
    tier: str,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict:
    table = _check(split, tier)
    with engine.connect() as conn:
        total = int(conn.execute(sa_text(f"SELECT COUNT(*) FROM {table}")).scalar() or 0)
        res = conn.execute(
            sa_text(
                f"SELECT `index`, requestid, text, label, cn_label, tag FROM {table} "
                "ORDER BY `index` LIMIT :l OFFSET :o"
            ),
            {"l": limit, "o": offset},
        )
        data = [dict(zip(res.keys(), r)) for r in res.fetchall()]
    return {"table": table, "total": total, "offset": offset, "rows": data}


class ImportStagedBody(BaseModel):
    upload_id: str = Field(description="数据上传页暂存文件的 id")
    test_ratio: float = Field(
        default=0.0, ge=0.0, le=0.9, description="切分到同层测试表的比例，仅训练集可用"
    )
    seed: int = Field(default=42, description="随机种子，保证切分可复现")


@router.post("/{split}/{tier}/import-staged")
def import_staged(
    split: str,
    tier: str,
    body: ImportStagedBody,
    background_tasks: BackgroundTasks,
) -> dict:
    """从暂存文件入库；训练集可按比例切分一部分到同层测试表（近期只进近期）。"""
    import random

    from app.services import tier_staging as stg

    table = _check(split, tier)
    if split == "test" and body.test_ratio > 0:
        raise HTTPException(400, "测试集入库不能再切分，请选择训练集")
    try:
        meta = stg.get_meta(body.upload_id)
        path = stg.get_path(body.upload_id)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    if meta.get("missing_required"):
        raise HTTPException(
            400,
            "缺少必填列: " + ", ".join(meta["missing_required"])
            + "（必填 text / label / tag）",
        )
    try:
        df = read_tabular(path)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"解析失败: {e}") from e
    return _import_df(df, table, tier, body.test_ratio, body.seed, background_tasks)


def _import_df(
    df, table: str, tier: str, test_ratio: float, seed: int, background_tasks: BackgroundTasks
) -> dict:
    """校验入库；可按比例把一部分随机切到同层测试表。"""
    import random

    good, errors = ts.normalize_rows(_rows_from_df(df))
    if not good:
        raise HTTPException(400, "没有合规的行可入库")
    test_rows: list[dict] = []
    if test_ratio > 0:
        k = int(round(len(good) * test_ratio))
        picked = set(random.Random(seed).sample(range(len(good)), k))
        test_rows = [r for i, r in enumerate(good) if i in picked]
        good = [r for i, r in enumerate(good) if i not in picked]
    test_table = ts.resolve_table("test", tier)
    n_main = ts.insert_rows(table, good)
    n_test = ts.insert_rows(test_table, test_rows)
    if n_main:
        background_tasks.add_task(ts.build_indexes_background, table)
    if n_test:
        background_tasks.add_task(ts.build_indexes_background, test_table)
    return {
        "table": table,
        "inserted": n_main,
        "test_table": test_table if n_test else None,
        "test_inserted": n_test,
        "rejected": len(errors),
        "errors": errors[:20],
        "indexing": bool(n_main or n_test),
    }


class ImportDatasetBody(BaseModel):
    dataset_id: int = Field(description="数据集管理中的数据集 id")
    test_ratio: float = Field(default=0.0, ge=0.0, le=0.9)
    seed: int = 42
    mapping: dict[str, str] = Field(
        default_factory=dict,
        description="列映射：目标固定列 -> 源文件列名，例如 {\"tag\": \"channel\"}",
    )
    defaults: dict[str, str] = Field(
        default_factory=dict,
        description="缺失列的默认值：目标固定列 -> 填充值，例如 {\"tag\": \"default\"}",
    )


_TARGET_COLS = ("requestid", "text", "label", "cn_label", "tag")


def _apply_guided(df, mapping: dict[str, str], defaults: dict[str, str]):
    """按引导设置整理源表：先做列映射，再给仍缺失的列填默认值。"""
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    low = {c.lower(): c for c in df.columns}
    for target, src in (mapping or {}).items():
        if target not in _TARGET_COLS or not src:
            continue
        real = low.get(str(src).strip().lower())
        if real is None:
            raise HTTPException(400, f"映射的源列不存在: {src}")
        if real != target:
            df[target] = df[real]
    low = {c.lower(): c for c in df.columns}
    for target, val in (defaults or {}).items():
        if target not in _TARGET_COLS:
            continue
        val = str(val or "").strip()
        if not val:
            continue
        if target == "text":
            raise HTTPException(400, "text 列不能用默认值填充，请映射一个源列")
        if target.lower() not in low:
            df[target] = val
    return df


@router.get("/inspect-dataset/{dataset_id}")
def inspect_dataset(dataset_id: int, db: Session = Depends(get_db)) -> dict:
    """读取数据集原始文件表头：缺哪些固定列、有哪些额外列，供入库前引导修复。"""
    ds = dms.get_dataset(db, dataset_id)
    if not ds:
        raise HTTPException(404, "dataset not found")
    raw = dtable.raw_file(ds)
    if raw is None:
        raise HTTPException(400, "该数据集没有原始文件，无法入库")
    try:
        df = read_tabular(raw)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"解析失败: {e}") from e
    cols = [str(c).strip() for c in df.columns]
    low = {c.lower() for c in cols}
    aliases = {a.lower() for a in _TEXT_ALIASES}
    has_text = bool(low & ({"text"} | aliases))
    present = {t for t in _TARGET_COLS if t != "text" and t in low}
    if has_text:
        present.add("text")
    missing_required = [t for t in ("text",) if t not in present]
    missing_optional = [t for t in ("requestid", "cn_label") if t not in present]
    fixed = set(_TARGET_COLS) | {"index"} | aliases
    extra = [c for c in cols if c.lower() not in fixed]
    return {
        "dataset_id": dataset_id,
        "rows": int(len(df)),
        "columns": cols,
        "missing_required": missing_required,
        "missing_optional": missing_optional,
        "extra_columns": extra,
    }


@router.post("/{split}/{tier}/import-dataset")
def import_dataset(
    split: str,
    tier: str,
    body: ImportDatasetBody,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict:
    """从数据集管理里已保存的数据集入库（读取其原始文件，保留 label / tag 等列）。"""
    table = _check(split, tier)
    if split == "test" and body.test_ratio > 0:
        raise HTTPException(400, "测试集入库不能再切分，请选择训练集")
    ds = dms.get_dataset(db, body.dataset_id)
    if not ds:
        raise HTTPException(404, "dataset not found")
    raw = dtable.raw_file(ds)
    if raw is None:
        raise HTTPException(400, "该数据集没有原始文件（如 id 引用包），无法入库")
    try:
        df = read_tabular(raw)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"解析失败: {e}") from e
    df = _apply_guided(df, body.mapping, body.defaults)
    cols = {str(c).strip().lower() for c in df.columns}
    missing = []
    if not (cols & ({"text"} | {a.lower() for a in _TEXT_ALIASES})):
        missing.insert(0, "text")
    if missing:
        raise HTTPException(
            400, "仍缺少必填列: " + ", ".join(missing) + "，请在引导里映射或填写默认值"
        )
    return _import_df(df, table, tier, body.test_ratio, body.seed, background_tasks)


class PromoteBody(BaseModel):
    indexes: list[int] | None = Field(
        default=None, description="要转入稳定层的 index 列表；不传则转入全部"
    )


SYNONYM_FILE = DATA_DIR / "synonyms.json"
_DEFAULT_SYNONYMS = {"作业": ["功课", "家庭作业"], "孩子": ["小孩", "儿童", "娃"]}


def _load_synonyms() -> dict[str, list[str]]:
    if not SYNONYM_FILE.exists():
        SYNONYM_FILE.write_text(
            ts._json.dumps(_DEFAULT_SYNONYMS, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    try:
        data = ts._json.loads(SYNONYM_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = {}
    return {str(k): [str(x) for x in v] for k, v in data.items() if isinstance(v, list)}


_SQL_TARGETS = set(ts.ALL_TABLES) | set(ts.VIEWS.values())


class ConnectBody(BaseModel):
    table: str


class QueryBody(BaseModel):
    table: str = Field(description="已连接的表或合并视图")
    sql: str
    limit: int = Field(default=200, ge=1, le=2000)


@router.post("/sql/connect")
def sql_connect(body: ConnectBody) -> dict:
    """选择要查询的表后才建立连接，返回列信息与示例 SQL。"""
    if body.table not in _SQL_TARGETS:
        raise HTTPException(404, f"未知数据表: {body.table}")
    with engine.connect() as conn:
        cols = [r[1] for r in conn.execute(sa_text(f"PRAGMA table_info({body.table})")).fetchall()]
    return {
        "table": body.table,
        "columns": cols,
        "sample_sql": f"SELECT * FROM {body.table} WHERE text REGEXP '关键词1|关键词2' LIMIT 50",
        "readonly": True,
        "regexp": True,
    }


@router.post("/sql/query")
def sql_query(body: QueryBody) -> dict:
    if body.table not in _SQL_TARGETS:
        raise HTTPException(404, f"未知数据表: {body.table}")
    others = (_SQL_TARGETS - {body.table}) | {"users", "user_sessions", "sqlite_master", "jobs"}
    low = body.sql.lower()
    for name in others:
        if ts._re.search(rf"\b{ts._re.escape(name)}\b", low):
            raise HTTPException(400, f"当前连接的表是 {body.table}，不能访问 {name}")
    try:
        return ts.run_select(body.sql, limit=body.limit)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/{split}/modality")
def modality(split: str) -> dict:
    """按数据库自动判断模态，返回该模态可用的检索方式。"""
    if split not in ts.SPLITS:
        raise HTTPException(404, "split 仅支持 train/test")
    return {
        "split": split,
        "modality": "text",
        "methods": [
            {"id": "vector", "name": "BGE 向量检索", "enabled": True},
            {"id": "vector_fast", "name": "快速向量检索（TF-IDF）", "enabled": True},
            {"id": "keywords", "name": "关键词相似检索（含同义词）", "enabled": True},
            {"id": "sql", "name": "SQL 检索（支持 REGEXP）", "enabled": True},
            {"id": "bert", "name": "BERT 筛选", "enabled": False, "note": "后续实现"},
            {"id": "local_llm", "name": "本地大模型筛选", "enabled": False, "note": "后续实现"},
        ],
    }


class SearchBody(BaseModel):
    method: str = Field(default="vector_fast")
    query: str = ""
    keywords: list[str] | None = None
    tiers: list[str] = Field(default_factory=lambda: list(ts.TIERS))
    top_k: int = Field(default=20, ge=1, le=500)
    min_score: float | None = None
    use_synonyms: bool = True


@router.post("/{split}/search")
def search(split: str, body: SearchBody) -> dict:
    if split not in ts.SPLITS:
        raise HTTPException(404, "split 仅支持 train/test")
    tiers = tuple(t for t in body.tiers if t in ts.TIERS) or ts.TIERS
    try:
        if body.method in {"vector", "vector_fast"}:
            return ts.vector_search(
                split,
                body.query,
                kind="model" if body.method == "vector" else "tfidf",
                tiers=tiers,
                top_k=body.top_k,
                min_score=body.min_score,
            )
        if body.method == "keywords":
            kws = [k.strip() for k in (body.keywords or body.query.replace("，", ",").replace(",", " ").split()) if k.strip()]
            if not kws:
                raise ValueError("请提供至少一个关键词")
            syn = _load_synonyms() if body.use_synonyms else {}
            expanded = sorted({w for k in kws for w in [k, *syn.get(k, [])]})
            pattern = "|".join(ts._re.escape(w) for w in expanded)
            sql = (
                "SELECT tier, `index`, requestid, text, label, cn_label, tag "
                f"FROM {ts.VIEWS[split]} WHERE text REGEXP ?"
            )
            params: tuple = (pattern,)
            if len(tiers) == 1:
                sql += " AND tier = ?"
                params = (pattern, tiers[0])
            res = ts.run_select(sql, limit=body.top_k, params=params)
            res["expanded_keywords"] = expanded
            return res
        if body.method in {"bert", "local_llm"}:
            raise ValueError("该筛选方式暂未实现")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    raise HTTPException(400, f"未知检索方式: {body.method}")


@router.post("/{split}/recent/promote")
def promote(split: str, body: PromoteBody, background_tasks: BackgroundTasks) -> dict:
    """把 recent 层数据转入 stable 层（复制后从 recent 删除，index 在 stable 重新自增）。"""
    src = _check(split, "recent")
    dst = _check(split, "stable")
    where = ""
    params: dict = {}
    if body.indexes is not None:
        if not body.indexes:
            raise HTTPException(400, "indexes 不能为空列表")
        marks = ",".join(str(int(i)) for i in body.indexes)
        where = f" WHERE `index` IN ({marks})"
    with engine.begin() as conn:
        moved = conn.execute(
            sa_text(
                f"INSERT INTO {dst} (requestid, text, label, cn_label, tag) "
                f"SELECT requestid, text, label, cn_label, tag FROM {src}{where} "
                "ORDER BY `index`"
            ),
            params,
        ).rowcount
        conn.execute(sa_text(f"DELETE FROM {src}{where}"), params)
    if moved:
        background_tasks.add_task(ts.build_indexes_background, src)
        background_tasks.add_task(ts.build_indexes_background, dst)
    return {"moved": int(moved or 0), "from": src, "to": dst, "indexing": bool(moved)}
