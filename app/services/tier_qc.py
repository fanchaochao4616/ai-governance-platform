'''暂存文件质检：列出质检项，风险项 level=risk（前端标红）。'''

from __future__ import annotations

from typing import Any

from app.services import tier_staging as stg
from app.services.io_tabular import read_tabular

MIN_LEN = 2
MAX_LEN = 2000
BIG_ROWS = 200000
FIXED = {'index', 'requestid', 'text', 'label', 'cn_label', 'tag'}


def _rows(mask: Any, limit: int = 5) -> list[int]:
    return [int(i) + 2 for i in mask[mask].index[:limit]]


def analyze(uid: str) -> dict[str, Any]:
    meta = stg.get_meta(uid)
    df = read_tabular(stg.get_path(uid))
    df.columns = [str(c).strip() for c in df.columns]
    low = {c.lower(): c for c in df.columns}
    text_c = next((low[a.lower()] for a in stg.TEXT_ALIASES if a.lower() in low), None)
    label_c = low.get('label')
    tag_c = low.get('tag')
    items: list[dict[str, Any]] = []

    def add(key: str, name: str, level: str, detail: str, count: int = 0, rows: list[int] | None = None) -> None:
        items.append({'key': key, 'name': name, 'level': level, 'detail': detail, 'count': int(count), 'rows': rows or []})

    def blank(c: str) -> Any:
        s = df[c]
        return s.isna() | (s.astype(str).str.strip() == '')

    if text_c is None:
        add('required_cols', '必填列', 'risk', '缺少必填列：text', 1)
    else:
        add('required_cols', '必填列', 'ok', 'text 列存在（label / tag 为可选，未标注数据可留空）')

    if text_c is not None:
        m = blank(text_c)
        n = int(m.sum())
        if n:
            add('empty_text', 'text 空值', 'risk', f'{n} 行 text 为空，这些行入库时会被拒绝', n, _rows(m))
        else:
            add('empty_text', 'text 空值', 'ok', '无空值')

    if text_c is not None:
        t = df[text_c].astype(str).str.strip()
        valid = ~blank(text_c)
        dup = t.duplicated(keep='first') & valid
        nd = int(dup.sum())
        add('dup_text', '文本重复', 'warn' if nd else 'ok', f'{nd} 行文本与前面的行重复' if nd else '无重复文本', nd, _rows(dup))
        short = valid & (t.str.len() < MIN_LEN)
        long_ = valid & (t.str.len() > MAX_LEN)
        ns, nl = int(short.sum()), int(long_.sum())
        add('text_len', '文本长度', 'warn' if (ns or nl) else 'ok', f'过短(<{MIN_LEN}) {ns} 行，过长(>{MAX_LEN}) {nl} 行' if (ns or nl) else f'长度均在 {MIN_LEN} 到 {MAX_LEN} 之间', ns + nl, _rows(short | long_))
        bad = t.str.contains('�', regex=False)
        nb = int(bad.sum())
        add('garbled', '疑似乱码', 'risk' if nb else 'ok', f'{nb} 行含乱码替换字符，可能是编码错误' if nb else '未发现乱码', nb, _rows(bad))
        if label_c is not None:
            g = df.assign(_t=t)[valid].groupby('_t')[label_c].nunique()
            nc = int((g > 1).sum())
            add('label_conflict', '标签冲突', 'risk' if nc else 'ok', f'{nc} 条相同文本对应了不同标签' if nc else '相同文本的标签一致', nc)

    if label_c is not None:
        vc = df[label_c].astype(str).str.strip().value_counts()
        top = '；'.join(f'{k}: {v}' for k, v in vc.head(6).items())
        lvl = 'warn' if (len(vc) > 50 or len(vc) < 2) else 'ok'
        add('label_dist', '标签分布', lvl, f'共 {len(vc)} 种标签。{top}', len(vc))

    extra = [c for c in df.columns if c.lower() not in FIXED and c.lower() not in {a.lower() for a in stg.TEXT_ALIASES}]
    add('extra_cols', '额外列', 'warn' if extra else 'ok', ('以下列不属于固定列，将不会入库：' + ', '.join(extra[:8])) if extra else '没有额外列', len(extra))
    present_l = {c.lower() for c in df.columns}
    miss_target = [c for c in ('requestid', 'cn_label', 'label', 'tag') if c not in present_l]
    items[-1]['extra'] = extra
    items[-1]['map_targets'] = miss_target
    for it in items:
        if it['key'] == 'required_cols':
            it['missing'] = []
    big = len(df) > BIG_ROWS
    add('scale', '数据规模', 'warn' if big else 'ok', f'{len(df)} 行，超过 {BIG_ROWS} 行时不会自动建向量索引，只能用 SQL 检索' if big else f'{len(df)} 行', len(df))

    summary = {k: sum(1 for i in items if i['level'] == k) for k in ('risk', 'warn', 'ok')}
    return {'id': uid, 'filename': meta.get('filename'), 'rows': int(len(df)), 'text_column': text_c, 'items': items, 'summary': summary}


FIXABLE = {'empty_text', 'empty_label', 'empty_tag', 'dup_text', 'text_len', 'garbled', 'label_conflict', 'extra_cols', 'required_cols'}


def fix(uid: str, key: str, value: str = '', options: dict | None = None) -> dict[str, Any]:
    '''按警告项修复暂存文件：删除问题行 / 额外列映射或删除 / 为缺失列填充默认值。

    options.defaults: 缺失必填列 -> 默认值；options.mapping: 额外列 -> 目标固定列（未映射的额外列被删除）。
    '''
    options = options or {}
    stg.get_meta(uid)
    df = read_tabular(stg.get_path(uid))
    df.columns = [str(c).strip() for c in df.columns]
    low = {c.lower(): c for c in df.columns}
    text_c = next((low[a.lower()] for a in stg.TEXT_ALIASES if a.lower() in low), None)
    label_c = low.get('label')
    tag_c = low.get('tag')
    before = len(df)

    def blank(c: str) -> Any:
        s = df[c]
        return s.isna() | (s.astype(str).str.strip() == '')

    if key in ('empty_text', 'empty_label', 'empty_tag'):
        col = {'empty_text': text_c, 'empty_label': label_c, 'empty_tag': tag_c}[key]
        if col is None:
            raise ValueError('缺少对应列，无法修复')
        df = df[~blank(col)]
    elif key in ('dup_text', 'text_len', 'garbled', 'label_conflict'):
        if text_c is None:
            raise ValueError('缺少 text 列，无法修复')
        t = df[text_c].astype(str).str.strip()
        valid = ~blank(text_c)
        if key == 'dup_text':
            drop = t.duplicated(keep='first') & valid
        elif key == 'text_len':
            drop = valid & ((t.str.len() < MIN_LEN) | (t.str.len() > MAX_LEN))
        elif key == 'garbled':
            drop = t.str.contains('�', regex=False)
        else:
            if label_c is None:
                raise ValueError('缺少 label 列，无法修复')
            g = df.assign(_t=t)[valid].groupby('_t')[label_c].nunique()
            conflict = set(g[g > 1].index)
            drop = t.isin(conflict) & t.duplicated(keep='first')
        df = df[~drop]
    elif key == 'extra_cols':
        aliases = {a.lower() for a in stg.TEXT_ALIASES}
        mapping = {str(k): str(v) for k, v in (options.get('mapping') or {}).items() if v}
        df = df.copy()
        targets = ('requestid', 'cn_label', 'label', 'tag')
        for src, dst in mapping.items():
            if src not in df.columns:
                raise ValueError(f'映射的源列不存在: {src}')
            if dst not in targets:
                raise ValueError(f'不支持映射到 {dst}')
            if dst.lower() in {c.lower() for c in df.columns}:
                raise ValueError(f'目标列 {dst} 已存在，无法再映射')
            df[dst] = df[src]
        df = df[[c for c in df.columns if c.lower() in FIXED or c.lower() in aliases]]
    elif key == 'required_cols':
        if text_c is None:
            raise ValueError('缺少 text 列，无法自动修复，请重新上传')
        defaults = {str(k): str(v).strip() for k, v in (options.get('defaults') or {}).items()}
        legacy = (value or '').strip()
        df = df.copy()
        for col, cur in (('label', label_c), ('tag', tag_c)):
            if cur is not None:
                continue
            val = defaults.get(col) or legacy
            if not val:
                raise ValueError(f'请填写缺失列 {col} 的默认值')
            df[col] = val
    else:
        raise ValueError('该项暂不支持自动修复')
    df = df.reset_index(drop=True)
    if df.empty:
        raise ValueError('修复后没有剩余数据，已取消')
    meta = stg.replace_df(uid, df)
    return {'removed': before - len(df), 'meta': meta}
