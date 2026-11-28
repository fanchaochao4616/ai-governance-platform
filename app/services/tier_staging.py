"""数据上传暂存区：文件只落在磁盘临时目录，不写数据库，到期自动清理。"""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, BinaryIO

from app.services.io_tabular import read_tabular
from config import UPLOAD_DIR, ensure_data_dirs

STAGING_DIR = UPLOAD_DIR / 'staging'
TTL_SECONDS = 24 * 3600
ALLOWED = {'.csv', '.xlsx', '.xlsm', '.xls'}
TEXT_ALIASES = {'text', 'content', '文本', '内容', '正文'}
REQUIRED = ('text',)
_ID_RE = re.compile(r'^[0-9a-f]{32}$')


def _root() -> Path:
    ensure_data_dirs()
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    return STAGING_DIR


def _check_id(uid: str) -> None:
    if not _ID_RE.match(uid or ''):
        raise ValueError('无效的上传 id')


def delete_upload(uid: str) -> None:
    _check_id(uid)
    for p in _root().glob(f'{uid}.*'):
        p.unlink(missing_ok=True)


def get_meta(uid: str) -> dict[str, Any]:
    _check_id(uid)
    p = _root() / f'{uid}.json'
    if not p.exists():
        raise ValueError('暂存文件不存在或已过期')
    meta = json.loads(p.read_text(encoding='utf-8'))
    if float(meta.get('expires_at') or 0) < time.time():
        delete_upload(uid)
        raise ValueError('暂存文件已过期，请重新上传')
    return meta


def get_path(uid: str) -> Path:
    meta = get_meta(uid)
    path = _root() / meta['stored_name']
    if not path.exists():
        raise ValueError('暂存文件已丢失，请重新上传')
    return path


def cleanup_expired() -> int:
    n = 0
    for p in _root().glob('*.json'):
        try:
            meta = json.loads(p.read_text(encoding='utf-8'))
            if float(meta.get('expires_at') or 0) < time.time():
                delete_upload(p.stem)
                n += 1
        except Exception:  # noqa: BLE001
            continue
    return n


def list_uploads() -> list[dict[str, Any]]:
    cleanup_expired()
    out: list[dict[str, Any]] = []
    for p in _root().glob('*.json'):
        try:
            out.append(json.loads(p.read_text(encoding='utf-8')))
        except Exception:  # noqa: BLE001
            continue
    out.sort(key=lambda m: m.get('uploaded_at') or 0, reverse=True)
    return out


def save_upload(fileobj: BinaryIO, filename: str) -> dict[str, Any]:
    """保存到暂存区并解析一次，返回元信息（列、行数、预览、缺失必填列）。"""
    suf = Path(filename or '').suffix.lower()
    if suf not in ALLOWED:
        raise ValueError('仅支持 .csv / .xlsx / .xls')
    cleanup_expired()
    uid = uuid.uuid4().hex
    stored = f'{uid}{suf}'
    dest = _root() / stored
    with dest.open('wb') as f:
        shutil.copyfileobj(fileobj, f)
    try:
        df = read_tabular(dest)
    except Exception as e:  # noqa: BLE001
        dest.unlink(missing_ok=True)
        raise ValueError(f'解析失败: {e}') from e
    if df is None or df.empty:
        dest.unlink(missing_ok=True)
        raise ValueError('文件为空')
    cols = [str(c).strip() for c in df.columns]
    low = {c.lower() for c in cols}
    missing = []
    if not (low & {a.lower() for a in TEXT_ALIASES}):
        missing.insert(0, 'text')
    now = time.time()
    meta = {
        'id': uid,
        'filename': filename,
        'stored_name': stored,
        'size': dest.stat().st_size,
        'rows': int(len(df)),
        'columns': cols,
        'missing_required': missing,
        'preview': df.head(5).fillna('').astype(str).to_dict('records'),
        'uploaded_at': now,
        'expires_at': now + TTL_SECONDS,
    }
    (_root() / f'{uid}.json').write_text(
        json.dumps(meta, ensure_ascii=False), encoding='utf-8'
    )
    return meta


TARGETS = ('requestid', 'text', 'label', 'cn_label', 'tag')


def auto_mapping(cols: list[str]) -> dict[str, str | None]:
    '''列名与固定列同名（大小写不敏感，text 支持常见别名）则自动映射，否则为 None 待手动映射。'''
    low = {str(c).strip().lower(): str(c).strip() for c in cols}
    out: dict[str, str | None] = {}
    for t in TARGETS:
        if t == 'text':
            out[t] = low.get('text') or next((low[a.lower()] for a in TEXT_ALIASES if a.lower() in low), None)
        else:
            out[t] = low.get(t)
    return out


def apply_mapping(uid: str, mapping: dict[str, str]) -> dict[str, Any]:
    '''按映射把源列重命名为固定列名（target -> source），其余列原样保留，并刷新元信息。'''
    df = read_tabular(get_path(uid))
    df.columns = [str(c).strip() for c in df.columns]
    rename: dict[str, str] = {}
    for target, src in (mapping or {}).items():
        if not src:
            continue
        if target not in TARGETS:
            raise ValueError(f'不支持的目标列: {target}')
        if src not in df.columns:
            raise ValueError(f'源列不存在: {src}')
        if src in rename:
            raise ValueError(f'源列 {src} 被重复映射')
        rename[src] = target
    targets_used = set(rename.values())
    for c in df.columns:
        if c in rename:
            continue
        if c.lower() in targets_used:
            raise ValueError(f'列 {c} 与映射目标重名，请先处理或改选源列')
    df = df.rename(columns=rename)
    return replace_df(uid, df)


def replace_df(uid: str, df: Any) -> dict[str, Any]:
    """用修复后的表格覆盖暂存文件（csv 仍存 csv，其余统一存 xlsx），并刷新元信息。"""
    meta = get_meta(uid)
    old = _root() / meta['stored_name']
    if old.suffix.lower() == '.csv':
        new_name = f'{uid}.csv'
        df.to_csv(_root() / new_name, index=False, encoding='utf-8-sig')
    else:
        new_name = f'{uid}.xlsx'
        df.to_excel(_root() / new_name, index=False)
    if new_name != meta['stored_name']:
        old.unlink(missing_ok=True)
        meta['filename'] = Path(meta['filename']).stem + Path(new_name).suffix
    cols = [str(c).strip() for c in df.columns]
    low = {c.lower() for c in cols}
    missing = []
    if not (low & {a.lower() for a in TEXT_ALIASES}):
        missing.insert(0, 'text')
    meta.update(
        stored_name=new_name,
        size=(_root() / new_name).stat().st_size,
        rows=int(len(df)),
        columns=cols,
        missing_required=missing,
        preview=df.head(5).fillna('').astype(str).to_dict('records'),
    )
    (_root() / f'{uid}.json').write_text(
        json.dumps(meta, ensure_ascii=False), encoding='utf-8'
    )
    return meta
