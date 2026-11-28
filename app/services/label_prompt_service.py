"""标签提示词服务：按 模态+标签 分组，版本只增不改；label=other 表示其他（新标签）。

不同标签的提示词之间没有上下文关联，标注时每个标签独立调用自己的激活版本。
"""

from __future__ import annotations

import difflib
from typing import Any

from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session

from app.models import LabelPrompt

MODALITIES = (
    {"id": "text", "name": "文本", "enabled": True},
    {"id": "image", "name": "图像", "enabled": False},
    {"id": "audio", "name": "音频", "enabled": False},
    {"id": "video", "name": "视频", "enabled": False},
)
OTHER = "other"


def check_modality(modality: str) -> str:
    m = (modality or "text").strip().lower()
    found = next((x for x in MODALITIES if x["id"] == m), None)
    if found is None:
        raise ValueError(f"不支持的模态: {modality}")
    if not found["enabled"]:
        raise ValueError(f"模态「{found['name']}」暂未实现，目前仅支持文本")
    return m


def norm_label(label: str) -> str:
    s = (label or "").strip()
    if not s:
        raise ValueError("标签不能为空，没有对应标签请选择「其他」")
    return OTHER if s.lower() == OTHER else s


def data_labels(db: Session, modality: str = "text") -> list[str]:
    """可选标签：数据表中已有的 label 去重 + 已有提示词的标签 + other。"""
    check_modality(modality)
    seen: dict[str, None] = {}
    from app.db import engine
    from app.services import tier_store as ts

    try:
        with engine.connect() as conn:
            for tb in ts.ALL_TABLES:
                rows = conn.execute(
                    sa_text(
                        f"SELECT DISTINCT label FROM {tb} WHERE label != '' LIMIT 20000"
                    )
                ).fetchall()
                for r in rows:
                    for part in str(r[0]).replace("，", ",").split(","):
                        part = part.strip()
                        if part:
                            seen[part] = None
    except Exception:  # noqa: BLE001
        pass
    for (lb,) in (
        db.query(LabelPrompt.label)
        .filter(LabelPrompt.modality == modality)
        .distinct()
        .all()
    ):
        seen[str(lb)] = None
    seen.pop(OTHER, None)
    return sorted(seen) + [OTHER]


def list_versions(db: Session, modality: str, label: str) -> list[LabelPrompt]:
    modality = check_modality(modality)
    label = norm_label(label)
    return (
        db.query(LabelPrompt)
        .filter(LabelPrompt.modality == modality, LabelPrompt.label == label)
        .order_by(LabelPrompt.version.asc())
        .all()
    )


def active_prompt(db: Session, modality: str, label: str) -> LabelPrompt | None:
    """该标签当前激活的提示词；没有则回退到「其他」的激活版本。"""
    modality = check_modality(modality)
    label = norm_label(label)
    for lb in (label, OTHER):
        pv = (
            db.query(LabelPrompt)
            .filter(
                LabelPrompt.modality == modality,
                LabelPrompt.label == lb,
                LabelPrompt.is_active.is_(True),
            )
            .order_by(LabelPrompt.version.desc())
            .first()
        )
        if pv is not None:
            return pv
    return None


def save_version(
    db: Session,
    modality: str,
    label: str,
    prompt_text: str,
    change_reason: str | None = None,
) -> LabelPrompt:
    modality = check_modality(modality)
    label = norm_label(label)
    text = (prompt_text or "").strip()
    if not text:
        raise ValueError("提示词不能为空")
    versions = list_versions(db, modality, label)
    cur = next((v for v in reversed(versions) if v.is_active), None)
    if cur is not None and (cur.prompt_text or "").strip() == text:
        raise ValueError("与当前激活版本无差异，无需保存")
    for v in versions:
        v.is_active = False
    pv = LabelPrompt(
        modality=modality,
        label=label,
        version=(versions[-1].version + 1) if versions else 1,
        prompt_text=text,
        change_reason=(change_reason or "").strip() or "（未填写修改说明）",
        parent_version=cur.version if cur else None,
        is_active=True,
    )
    db.add(pv)
    db.commit()
    db.refresh(pv)
    return pv


def activate(db: Session, modality: str, label: str, version: int) -> LabelPrompt:
    versions = list_versions(db, modality, label)
    target = next((v for v in versions if v.version == version), None)
    if target is None:
        raise ValueError(f"版本 v{version} 不存在")
    for v in versions:
        v.is_active = v is target
    db.commit()
    db.refresh(target)
    return target


def diff(db: Session, modality: str, label: str, version: int) -> dict[str, Any]:
    versions = list_versions(db, modality, label)
    cur = next((v for v in versions if v.version == version), None)
    if cur is None:
        raise ValueError(f"版本 v{version} 不存在")
    prev = next((v for v in versions if v.version == cur.parent_version), None)
    if prev is None and version > 1:
        prev = next((v for v in versions if v.version == version - 1), None)
    old = (prev.prompt_text if prev else "").splitlines(keepends=True)
    new = (cur.prompt_text or "").splitlines(keepends=True)
    text = "".join(
        difflib.unified_diff(
            old,
            new,
            fromfile=f"v{prev.version}" if prev else "(空)",
            tofile=f"v{cur.version}",
        )
    )
    return {
        "version": version,
        "parent_version": prev.version if prev else None,
        "diff": text,
        "change_reason": cur.change_reason,
    }


def to_dict(v: LabelPrompt) -> dict[str, Any]:
    return {
        "id": v.id,
        "modality": v.modality,
        "label": v.label,
        "version": v.version,
        "prompt_text": v.prompt_text,
        "change_reason": v.change_reason,
        "parent_version": v.parent_version,
        "is_active": bool(v.is_active),
        "created_at": v.created_at.isoformat() if v.created_at else None,
    }
