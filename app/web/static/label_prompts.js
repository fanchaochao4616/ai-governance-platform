/* 提示词调试：模态 -> 标签 -> 该标签全部版本（标签之间互相独立；无对应标签选「其他」） */
(function () {
  const $ = (id) => document.getElementById(id);
  const LP = '/label-prompts';
  let loaded = false;
  let curVer = null;
  let versions = [];

  function curKey() {
    return { m: $('lp-modality').value, l: encodeURIComponent($('lp-label').value) };
  }

  async function loadModalities() {
    const d = await api(LP + '/modalities');
    $('lp-modality').innerHTML = d.modalities
      .map((m) => `<option value='${m.id}'${m.enabled ? '' : ' disabled'}>${m.name}${m.enabled ? '' : '（暂未实现）'}</option>`)
      .join('');
    $('lp-modality').value = 'text';
    await loadLabels();
  }

  async function loadLabels() {
    const m = $('lp-modality').value;
    const d = await api(`${LP}/${m}/labels`);
    $('lp-label').innerHTML = d.labels
      .map((x) => `<option value='${escapeHtml(x.label)}'>${x.is_other ? '其他（无对应标签）' : escapeHtml(x.label)}（${x.version_count} 个版本）</option>`)
      .join('');
    await loadVersions();
  }

  async function loadVersions(keepText) {
    const k = curKey();
    const d = await api(`${LP}/${k.m}/${k.l}/versions`);
    versions = d.versions || [];
    curVer = null;
    const box = $('lp-versions');
    if (!versions.length) {
      box.innerHTML = `<span class='hint'>该标签暂无版本，在下方编辑后点「保存为标签版本」即为 v1</span>`;
      if (!keepText) $('pd-prompt-editor').value = '';
    } else {
      box.innerHTML = versions
        .slice()
        .reverse()
        .map((v) => `<button type='button' class='secondary lp-ver${v.is_active ? ' active' : ''}' data-v='${v.version}' title='${escapeHtml(v.change_reason || '')}'>v${v.version}${v.is_active ? ' · 激活' : ''}</button>`)
        .join('');
      box.querySelectorAll('.lp-ver').forEach((b) => b.addEventListener('click', () => pick(+b.dataset.v)));
      const act = versions.find((v) => v.is_active) || versions[versions.length - 1];
      if (!keepText) pick(act.version);
    }
    $('btn-lp-activate').disabled = true;
  }

  function pick(ver) {
    const v = versions.find((x) => x.version === ver);
    if (!v) return;
    curVer = ver;
    $('pd-prompt-editor').value = v.prompt_text || '';
    $('pd-prompt-editor').dataset.dirty = '0';
    $('pd-change-reason').value = v.change_reason || '';
    $('lp-cur').textContent = `当前查看 v${v.version}${v.is_active ? '（已激活，标注时使用）' : ''}`;
    $('btn-lp-activate').disabled = !!v.is_active;
    document.querySelectorAll('#lp-versions .lp-ver').forEach((b) => b.classList.toggle('sel', +b.dataset.v === ver));
  }

  async function save() {
    const text = $('pd-prompt-editor').value.trim();
    if (!text) {
      toast('提示词不能为空', true);
      return;
    }
    const btn = $('btn-lp-save');
    btn.disabled = true;
    try {
      const k = curKey();
      const r = await api(`${LP}/${k.m}/${k.l}/versions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ prompt_text: text, change_reason: $('pd-change-reason').value.trim() }),
      });
      toast(`已保存为标签版本 v${r.version}`);
      await loadVersions();
      pick(r.version);
    } catch (e) {
      toast(e.message || '保存失败', true);
    } finally {
      btn.disabled = false;
    }
  }

  async function activate() {
    if (!curVer) return;
    const btn = $('btn-lp-activate');
    btn.disabled = true;
    try {
      const k = curKey();
      await api(`${LP}/${k.m}/${k.l}/versions/${curVer}/activate`, { method: 'POST' });
      toast(`已激活 v${curVer}`);
      const keep = curVer;
      await loadVersions(true);
      pick(keep);
    } catch (e) {
      btn.disabled = false;
      toast(e.message || '激活失败', true);
    }
  }

  function bind() {
    $('lp-modality').addEventListener('change', () => loadLabels().catch((e) => toast(e.message, true)));
    $('lp-label').addEventListener('change', () => loadVersions().catch((e) => toast(e.message, true)));
    $('btn-lp-save').addEventListener('click', save);
    $('btn-lp-activate').addEventListener('click', activate);
  }

  document.addEventListener('DOMContentLoaded', () => {
    if ($('lp-bar')) bind();
  });
  setInterval(() => {
    const v = $('view-prompt-debug');
    if (v && v.classList.contains('active') && !loaded && $('lp-bar')) {
      loaded = true;
      loadModalities().catch((e) => {
        loaded = false;
        toast(e.message || '加载标签提示词失败', true);
      });
    }
  }, 800);
})();
