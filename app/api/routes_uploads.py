"""数据上传页 API：文件只进暂存区（不入库），到期自动清理。"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.routes_datasets import _bg_build_vectors
from app.db import get_db
from app.services import dataset_manage_service as dms
from app.services import tier_qc
from app.services import tier_staging as st

router = APIRouter(prefix='/api/v1/uploads', tags=['uploads'])


@router.post('')
async def upload(file: UploadFile = File(...)) -> dict:
    try:
        return st.save_upload(file.file, file.filename or '')
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get('')
def list_files() -> dict:
    return {'files': st.list_uploads(), 'ttl_hours': st.TTL_SECONDS // 3600}


@router.get('/{uid}')
def detail(uid: str) -> dict:
    try:
        return st.get_meta(uid)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e


@router.get('/{uid}/mapping')
def mapping_info(uid: str) -> dict:
    '''字段映射信息：源文件列、按列名自动匹配的结果、需要手动映射的目标列。'''
    try:
        meta = st.get_meta(uid)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    auto = st.auto_mapping(meta['columns'])
    return {
        'columns': meta['columns'],
        'targets': list(st.TARGETS),
        'required': ['text'],
        'auto': auto,
        'unmapped': [t for t, v in auto.items() if v is None],
        'preview': meta.get('preview', []),
    }


class MapBody(BaseModel):
    mapping: dict = {}


@router.post('/{uid}/map')
def apply_map(uid: str, body: MapBody) -> dict:
    '''应用字段映射（把源列重命名为固定列名），返回更新后的元信息。映射完成后再做质检。'''
    try:
        return st.apply_mapping(uid, {str(k): str(v) for k, v in body.mapping.items() if v})
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f'映射失败: {e}') from e


@router.post('/{uid}/analyze')
def analyze(uid: str) -> dict:
    '''质检：列出质检项，风险项 level=risk。'''
    try:
        return tier_qc.analyze(uid)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f'质检失败: {e}') from e


class FixBody(BaseModel):
    key: str
    value: str = ''
    options: dict = {}


@router.post('/{uid}/fix')
def fix(uid: str, body: FixBody) -> dict:
    '''修复某个质检警告项，返回修复后的元信息与最新质检报告。'''
    try:
        res = tier_qc.fix(uid, body.key, body.value, body.options)
        report = tier_qc.analyze(uid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f'修复失败: {e}') from e
    return {'removed': res['removed'], 'meta': res['meta'], 'report': report}


class SaveBody(BaseModel):
    name: str = ''
    zone: str = 'train'
    ignore_risks: bool = False


@router.post('/{uid}/save')
def save(
    uid: str,
    body: SaveBody,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict:
    '''保存到磁盘：有风险项时必须 ignore_risks=true；保存后删除暂存文件。'''
    if body.zone not in ('train', 'test'):
        raise HTTPException(400, '保存目标仅支持训练集 / 测试集')
    try:
        report = tier_qc.analyze(uid)
        meta = st.get_meta(uid)
        path = st.get_path(uid)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    if report['summary']['risk'] and not body.ignore_risks:
        raise HTTPException(400, '存在风险项，请确认忽略风险后再保存')
    if not report['text_column']:
        raise HTTPException(400, '缺少 text 列，无法保存')
    name = body.name.strip() or Path(meta['filename']).stem
    try:
        ds = dms.create_dataset(
            db,
            name=name,
            description='来自数据上传页',
            modality='text',
            upload_path=path,
            original_filename=meta['filename'],
            text_column=report['text_column'],
            build_vectors=False,
            zone=body.zone,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    limit = int(os.getenv('TIER_INDEX_MAX_ROWS', '200000'))
    indexing = int(ds.row_count or 0) <= limit
    if indexing:
        background_tasks.add_task(_bg_build_vectors, int(ds.id))
    st.delete_upload(uid)
    return {
        'dataset_id': int(ds.id),
        'name': ds.name,
        'zone': ds.zone,
        'row_count': int(ds.row_count or 0),
        'indexing': indexing,
        'ignored_risks': report['summary']['risk'] if body.ignore_risks else 0,
    }


@router.delete('/{uid}')
def remove(uid: str) -> dict:
    try:
        st.delete_upload(uid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {'ok': True, 'deleted': uid}
