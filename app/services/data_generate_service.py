"""数据生成模块：改写 / 条件生成 / 对抗样本。

- 改写：多文本或整数据集；多种改写方式
- 生成：按提示词生成新样本
- 对抗：保持语义前提下加扰动（规则 + 可选大模型）
"""

from __future__ import annotations

import json
import logging
import random
import re
from typing import Any

log = logging.getLogger(__name__)

REWRITE_METHODS = {
    "llm_paraphrase": "大模型改写（保持原意）",
    "synonym": "同义替换（轻量）",
    "noise_space": "插入空格/分隔噪声",
    "case_mix": "大小写/全半角扰动",
}

GENERATE_METHODS = {
    "llm_prompt": "大模型按提示词生成",
    "llm_fewshot": "大模型 + 示例仿写",
}

ADVERSARIAL_METHODS = {
    "space_insert": "空格/符号插入（保语义）",
    "homoglyph": "形近字/同音扰动",
    "llm_adversarial": "大模型对抗改写（保语义）",
}

_REWRITE_SYSTEM = (
    "你是文本改写器。保持原意，只输出改写后的正文，不要解释、不要编号、不要引号包裹。"
)
_ADV_SYSTEM = (
    "你是对抗样本生成器。在保持原句语义与意图不变的前提下，对文本做轻微扰动"
    "（空格、同义、语序微调、形近表达等），使其更难被简单规则命中。"
    "只输出扰动后的正文，不要解释。"
)
_GEN_SYSTEM = (
    "你是数据样本生成器。根据用户指令生成文本样本。"
    "只输出样本正文；若要求多条，每行一条，不要编号前缀、不要解释。"
)


def list_methods() -> dict[str, dict[str, str]]:
    return {
        "rewrite": dict(REWRITE_METHODS),
        "generate": dict(GENERATE_METHODS),
        "adversarial": dict(ADVERSARIAL_METHODS),
    }


def _chat(system: str, user: str, *, temperature: float = 0.4) -> str:
    from config import ANNOTATOR_MODEL
    from llm_client import chat, get_annotator_client

    try:
        out = chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            model=ANNOTATOR_MODEL,
            temperature=temperature,
            client=get_annotator_client(),
        )
        return (out or "").strip()
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"本地大模型调用失败（{ANNOTATOR_MODEL}）：{e}") from e


def _clean_out(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:\w+)?\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
        t = t.strip()
    # 去掉常见「改写：」前缀
    t = re.sub(r"^(改写|结果|输出|样本)\s*[:：]\s*", "", t)
    return t.strip().strip('"').strip("'")


# ---------- 规则改写 / 对抗 ----------

_SYNONYM_PAIRS = [
    ("很好", "不错"),
    ("非常", "十分"),
    ("可以", "能够"),
    ("需要", "须要"),
    ("因为", "由于"),
    ("但是", "可是"),
    ("已经", "业已"),
    ("现在", "目前"),
    ("推荐", "建议"),
    ("联系", "联络"),
    ("优惠", "特惠"),
    ("立刻", "马上"),
]


def _rule_synonym(text: str) -> str:
    out = text
    for a, b in _SYNONYM_PAIRS:
        if a in out:
            out = out.replace(a, b, 1)
        elif b in out:
            out = out.replace(b, a, 1)
    return out if out != text else text + ""  # 可能无替换


def _rule_noise_space(text: str) -> str:
    if len(text) < 2:
        return text
    chars = list(text)
    # 在中间随机插 1～2 个空格或零宽空格
    n = min(2, max(1, len(chars) // 8))
    for _ in range(n):
        i = random.randint(1, len(chars) - 1)
        chars.insert(i, random.choice([" ", " ", "\u200b"]))
    return "".join(chars)


def _rule_case_mix(text: str) -> str:
    # 半角/全角数字与字母扰动
    full = str.maketrans(
        "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
        "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
        "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ",
    )
    half_chars = [c for c in text if c.isascii() and c.isalnum()]
    if not half_chars:
        return _rule_noise_space(text)
    out = []
    for c in text:
        if c.isascii() and c.isalnum() and random.random() < 0.35:
            out.append(c.translate(full))
        else:
            out.append(c)
    return "".join(out)


_HOMO = {
    "的": "得",
    "得": "的",
    "地": "的",
    "在": "再",
    "再": "在",
    "有": "又",
    "会": "汇",
    "微": "威",
    "信": "芯",
    "号": "嚎",
    "加": "伽",
    "群": "裙",
    "钱": "前",
    "联": "连",
    "系": "洗",
}


def _rule_homoglyph(text: str) -> str:
    chars = list(text)
    changed = 0
    for i, c in enumerate(chars):
        if c in _HOMO and random.random() < 0.25 and changed < 3:
            chars[i] = _HOMO[c]
            changed += 1
    if changed == 0 and chars:
        # 至少插一处空格
        return _rule_noise_space(text)
    return "".join(chars)


def _rule_space_insert(text: str) -> str:
    return _rule_noise_space(text)


def rewrite_one(text: str, method: str) -> str:
    method = (method or "llm_paraphrase").strip()
    src = (text or "").strip()
    if not src:
        return ""
    if method == "synonym":
        return _rule_synonym(src)
    if method == "noise_space":
        return _rule_noise_space(src)
    if method == "case_mix":
        return _rule_case_mix(src)
    if method == "llm_paraphrase":
        out = _chat(
            _REWRITE_SYSTEM,
            f"请改写下面文本，保持原意，换种说法：\n\n{src}",
            temperature=0.5,
        )
        return _clean_out(out) or src
    raise ValueError(f"不支持的改写方式: {method}")


def adversarial_one(text: str, method: str) -> str:
    method = (method or "space_insert").strip()
    src = (text or "").strip()
    if not src:
        return ""
    if method == "space_insert":
        return _rule_space_insert(src)
    if method == "homoglyph":
        return _rule_homoglyph(src)
    if method == "llm_adversarial":
        out = _chat(
            _ADV_SYSTEM,
            f"在保持语义不变的前提下，生成对抗扰动文本：\n\n{src}",
            temperature=0.6,
        )
        return _clean_out(out) or _rule_space_insert(src)
    raise ValueError(f"不支持的对抗方式: {method}")


def rewrite_texts(
    texts: list[str],
    *,
    method: str = "llm_paraphrase",
) -> list[dict[str, Any]]:
    method = (method or "llm_paraphrase").strip()
    if method not in REWRITE_METHODS:
        raise ValueError(
            f"改写方式仅支持: {', '.join(REWRITE_METHODS)}"
        )
    out: list[dict[str, Any]] = []
    for i, t in enumerate(texts):
        src = str(t or "").strip()
        if not src:
            out.append({"index": i, "source": src, "result": "", "ok": False, "error": "空文本"})
            continue
        try:
            res = rewrite_one(src, method)
            out.append(
                {
                    "index": i,
                    "source": src,
                    "result": res,
                    "ok": True,
                    "method": method,
                }
            )
        except Exception as e:  # noqa: BLE001
            out.append(
                {
                    "index": i,
                    "source": src,
                    "result": "",
                    "ok": False,
                    "error": str(e),
                    "method": method,
                }
            )
    return out


def rewrite_dataset(
    db: Any,
    dataset_id: int,
    *,
    method: str = "llm_paraphrase",
    limit: int = 200,
) -> dict[str, Any]:
    """对数据集生效样本做改写（最多 limit 条预览结果，不落库）。"""
    from app.services import dataset_clean_ops as dclean
    from app.services import dataset_manage_service as dms
    from app.services import dataset_store as store

    ds = dms.get_dataset(db, int(dataset_id))
    if not ds:
        raise ValueError("dataset not found")
    dms.ensure_file_package(db, ds)
    root = store.dataset_root(ds.id)
    act = dclean.active_records(root)
    lim = max(1, min(int(limit or 200), 500))
    subset = act[:lim]
    texts = [str(r.get("text") or "") for r in subset]
    rows = rewrite_texts(texts, method=method)
    # 附上源 id
    for j, row in enumerate(rows):
        if j < len(subset):
            row["id"] = subset[j].get("_sid")
    return {
        "dataset_id": ds.id,
        "dataset_name": ds.name,
        "method": method,
        "method_label": REWRITE_METHODS.get(method, method),
        "total_active": len(act),
        "processed": len(rows),
        "truncated": len(act) > lim,
        "items": rows,
    }


def generate_texts(
    *,
    prompt: str,
    method: str = "llm_prompt",
    count: int = 5,
    examples: list[str] | None = None,
) -> list[dict[str, Any]]:
    method = (method or "llm_prompt").strip()
    if method not in GENERATE_METHODS:
        raise ValueError(
            f"生成方式仅支持: {', '.join(GENERATE_METHODS)}"
        )
    p = (prompt or "").strip()
    if not p:
        raise ValueError("请填写生成提示词")
    n = max(1, min(int(count or 5), 50))
    ex = [str(x).strip() for x in (examples or []) if str(x).strip()]
    if method == "llm_fewshot" and not ex:
        raise ValueError("few-shot 生成请至少提供一条示例文本")

    user_parts = [
        f"【生成指令】\n{p}",
        f"【数量】请生成 {n} 条，每行一条。",
    ]
    if ex:
        user_parts.append(
            "【参考示例】\n" + "\n".join(f"- {e}" for e in ex[:10])
        )
    raw = _chat(_GEN_SYSTEM, "\n\n".join(user_parts), temperature=0.7)
    lines = []
    for line in (raw or "").splitlines():
        s = line.strip()
        if not s:
            continue
        s = re.sub(r"^\d+[\.\)、]\s*", "", s)
        s = s.strip("-• ").strip()
        if s:
            lines.append(s)
    # 若模型用同一段落，整段当一条
    if not lines and raw.strip():
        lines = [_clean_out(raw)]
    lines = lines[:n]
    while len(lines) < n:
        # 不足则再请求单条（最多补 2 次，避免爆炸）
        if len(lines) >= n or n - len(lines) > 2:
            break
        extra = _clean_out(
            _chat(
                _GEN_SYSTEM,
                f"【生成指令】\n{p}\n\n再生成 1 条样本，只输出正文。",
                temperature=0.8,
            )
        )
        if extra and extra not in lines:
            lines.append(extra)
        else:
            break
    return [
        {"index": i, "text": t, "ok": True, "method": method}
        for i, t in enumerate(lines)
    ]


def adversarial_texts(
    texts: list[str],
    *,
    method: str = "space_insert",
) -> list[dict[str, Any]]:
    method = (method or "space_insert").strip()
    if method not in ADVERSARIAL_METHODS:
        raise ValueError(
            f"对抗方式仅支持: {', '.join(ADVERSARIAL_METHODS)}"
        )
    out: list[dict[str, Any]] = []
    for i, t in enumerate(texts):
        src = str(t or "").strip()
        if not src:
            out.append(
                {
                    "index": i,
                    "source": src,
                    "result": "",
                    "ok": False,
                    "error": "空文本",
                }
            )
            continue
        try:
            res = adversarial_one(src, method)
            out.append(
                {
                    "index": i,
                    "source": src,
                    "result": res,
                    "ok": True,
                    "method": method,
                }
            )
        except Exception as e:  # noqa: BLE001
            out.append(
                {
                    "index": i,
                    "source": src,
                    "result": "",
                    "ok": False,
                    "error": str(e),
                    "method": method,
                }
            )
    return out


def adversarial_dataset(
    db: Any,
    dataset_id: int,
    *,
    method: str = "space_insert",
    limit: int = 200,
) -> dict[str, Any]:
    from app.services import dataset_clean_ops as dclean
    from app.services import dataset_manage_service as dms
    from app.services import dataset_store as store

    ds = dms.get_dataset(db, int(dataset_id))
    if not ds:
        raise ValueError("dataset not found")
    dms.ensure_file_package(db, ds)
    root = store.dataset_root(ds.id)
    act = dclean.active_records(root)
    lim = max(1, min(int(limit or 200), 500))
    subset = act[:lim]
    texts = [str(r.get("text") or "") for r in subset]
    rows = adversarial_texts(texts, method=method)
    for j, row in enumerate(rows):
        if j < len(subset):
            row["id"] = subset[j].get("_sid")
    return {
        "dataset_id": ds.id,
        "dataset_name": ds.name,
        "method": method,
        "method_label": ADVERSARIAL_METHODS.get(method, method),
        "total_active": len(act),
        "processed": len(rows),
        "truncated": len(act) > lim,
        "items": rows,
    }
