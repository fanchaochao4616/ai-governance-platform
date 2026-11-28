"""数据集完整表格读取：优先读原始归档文件（保留全部列），否则退回 id/text 记录。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.models import ManagedDataset
from app.services import dataset_manage_service as dms
from app.services import dataset_store as store
from app.services.io_tabular import read_tabular


def raw_file(ds: ManagedDataset) -> Path | None:
    """数据集的原始上传归档文件；id 引用包等没有归档时返回 None。"""
    if not ds.raw_archive_path:
        return None
    p = dms.package_path(ds) / ds.raw_archive_path
    return p if p.exists() else None


def table_page(ds: ManagedDataset, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    """分页返回完整表格（全部列、完整内容）。"""
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    raw = raw_file(ds)
    if raw is not None:
        df = read_tabular(raw)
        df.columns = [str(c) for c in df.columns]
        part = df.iloc[offset : offset + limit].fillna("").astype(str)
        return {
            "source": "raw",
            "columns": list(df.columns),
            "rows": part.to_dict("records"),
            "total": int(len(df)),
            "offset": offset,
            "limit": limit,
        }
    recs = store.load_records(dms.package_path(ds))
    has_id = any(r.get("id") not in (None, "") for r in recs)
    cols = ["id", "text"] if has_id else ["text"]
    rows = [
        {c: "" if r.get(c) is None else str(r.get(c)) for c in cols}
        for r in recs[offset : offset + limit]
    ]
    return {
        "source": "records",
        "columns": cols,
        "rows": rows,
        "total": len(recs),
        "offset": offset,
        "limit": limit,
    }
