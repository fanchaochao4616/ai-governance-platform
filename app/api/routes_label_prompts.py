"""标签提示词 API：先选模态（仅文本），再选标签，列出该标签的全部版本。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db import get_db
from app.services import label_prompt_service as lps

router = APIRouter(prefix="/api/v1/label-prompts", tags=["label-prompts"])


def _bad(e: Exception) -> HTTPException:
    return HTTPException(400, str(e))


@router.get("/modalities")
def modalities() -> dict:
    return {"modalities": list(lps.MODALITIES)}


@router.get("/{modality}/labels")
def labels(modality: str, db: Session = Depends(get_db)) -> dict:
    """可选标签（数据中已有的标签 + 其他）；每个标签附带版本数。"""
    try:
        items = lps.data_labels(db, modality)
        out = []
        for lb in items:
            vs = lps.list_versions(db, modality, lb)
            out.append({"label": lb, "is_other": lb == lps.OTHER, "version_count": len(vs)})
        return {"modality": modality, "labels": out}
    except ValueError as e:
        raise _bad(e) from e


@router.get("/{modality}/{label}/versions")
def versions(modality: str, label: str, db: Session = Depends(get_db)) -> dict:
    try:
        vs = lps.list_versions(db, modality, label)
    except ValueError as e:
        raise _bad(e) from e
    return {"modality": modality, "label": lps.norm_label(label), "versions": [lps.to_dict(v) for v in vs]}


class SaveBody(BaseModel):
    prompt_text: str
    change_reason: str | None = None


@router.post("/{modality}/{label}/versions")
def save(modality: str, label: str, body: SaveBody, db: Session = Depends(get_db)) -> dict:
    try:
        return lps.to_dict(lps.save_version(db, modality, label, body.prompt_text, body.change_reason))
    except ValueError as e:
        raise _bad(e) from e


@router.post("/{modality}/{label}/versions/{version}/activate")
def activate(modality: str, label: str, version: int, db: Session = Depends(get_db)) -> dict:
    try:
        return lps.to_dict(lps.activate(db, modality, label, version))
    except ValueError as e:
        raise _bad(e) from e


@router.get("/{modality}/{label}/versions/{version}/diff")
def diff(modality: str, label: str, version: int, db: Session = Depends(get_db)) -> dict:
    try:
        return lps.diff(db, modality, label, version)
    except ValueError as e:
        raise _bad(e) from e
