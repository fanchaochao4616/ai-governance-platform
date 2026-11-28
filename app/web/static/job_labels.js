/* 数据标注详情：选择模态与要标注的标签（每个标签用各自激活的提示词独立打分） */
(function () {
  const $ = (id) => document.getElementById(id);
  let optionsLoaded = false;
  let syncedFor = null;

  async function loadOptions() {
    const d = await api('/label-prompts/text/labels');
    $('jl-labels').innerHTML = d.labels
      .map((x) => `<option value='${escapeHtml(x.label)}'>${x.is_other ? '其他（无对应标签）' : escapeHtml(x.label)}（${x.version_count} 个提示词版本）</option>`)
      .join('');
    optionsLoaded = true;
  }

  async function syncSelected() {
    if (!currentJobId) return;
    const job = await api('/jobs/' + currentJobId);
    const set = new Set(job.labels || []);
    Array.from($('jl-labels').options).forEach((o) => {
      o.selected = set.has(o.value);
    });
    syncedFor = currentJobId;
  }

  async function save() {
    if (!currentJobId) return;
    const labels = Array.from($('jl-labels').selectedOptions).map((o) => o.value);
    try {
      await api(`/jobs/${currentJobId}/labels`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ modality: $('jl-modality').value, labels }),
      });
    } catch (e) {
      toast(e.message || '保存标签失败', true);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    if (!$('jl-bar')) return;
    $('jl-labels').addEventListener('change', save);
    $('jl-modality').addEventListener('change', save);
  });

  setInterval(async () => {
    const v = $('view-detail');
    if (!v || !v.classList.contains('active') || !$('jl-bar')) return;
    try {
      if (!optionsLoaded) await loadOptions();
      if (currentJobId && syncedFor !== currentJobId) await syncSelected();
    } catch (_) {
      /* 下次轮询重试 */
    }
  }, 1000);
})();
