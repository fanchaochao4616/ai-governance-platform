"""数据生成 API：改写 / 条件生成 / 对抗样本。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.services import data_generate_service as dgen

router = APIRouter(prefix="/api/v1/data-gen", tags=["data-generate"])


@router.get("/methods")
def get_methods() -> dict:
    return dgen.list_methods()


class RewriteBody(BaseModel):
    method: str = Field(default="llm_paraphrase")
    texts: list[str] = Field(default_factory=list, description="多条原文")
    dataset_id: int | None = Field(
        default=None, description="若提供则对数据集生效样本改写（优先于 texts）"
    )
    limit: int = Field(default=50, ge=1, le=500, description="整库改写最多处理条数")


@router.post("/rewrite")
def rewrite(body: RewriteBody, db: Session = Depends(get_db)) -> dict:
    try:
        if body.dataset_id:
            return dgen.rewrite_dataset(
                db,
                int(body.dataset_id),
                method=body.method,
                limit=body.limit,
            )
        texts = [str(t) for t in (body.texts or []) if str(t).strip()]
        if not texts:
            raise ValueError("请提供 texts 或 dataset_id")
        items = dgen.rewrite_texts(texts, method=body.method)
        return {
            "method": body.method,
            "method_label": dgen.REWRITE_METHODS.get(body.method, body.method),
            "processed": len(items),
            "items": items,
        }
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"改写失败: {e}") from e


class GenerateBody(BaseModel):
    method: str = Field(default="llm_prompt")
    prompt: str = Field(default="", description="生成提示词")
    count: int = Field(default=5, ge=1, le=50)
    examples: list[str] | None = Field(
        default=None, description="few-shot 示例（可选）"
    )


@router.post("/generate")
def generate(body: GenerateBody) -> dict:
    try:
        items = dgen.generate_texts(
            prompt=body.prompt,
            method=body.method,
            count=body.count,
            examples=body.examples,
        )
        return {
            "method": body.method,
            "method_label": dgen.GENERATE_METHODS.get(body.method, body.method),
            "processed": len(items),
            "items": items,
        }
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"生成失败: {e}") from e


class AdversarialBody(BaseModel):
    method: str = Field(default="space_insert")
    texts: list[str] = Field(default_factory=list)
    dataset_id: int | None = None
    limit: int = Field(default=50, ge=1, le=500)


@router.post("/adversarial")
def adversarial(body: AdversarialBody, db: Session = Depends(get_db)) -> dict:
    try:
        if body.dataset_id:
            return dgen.adversarial_dataset(
                db,
                int(body.dataset_id),
                method=body.method,
                limit=body.limit,
            )
        texts = [str(t) for t in (body.texts or []) if str(t).strip()]
        if not texts:
            raise ValueError("请提供 texts 或 dataset_id")
        items = dgen.adversarial_texts(texts, method=body.method)
        return {
            "method": body.method,
            "method_label": dgen.ADVERSARIAL_METHODS.get(body.method, body.method),
            "processed": len(items),
            "items": items,
        }
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"对抗生成失败: {e}") from e
