$('#openForecastScenarios').onclick = async event => {
  const opener = event.currentTarget;
  opener.disabled = true;
  try {
    const report = await api('forecast-scenarios', {cache:'no-store'});
    const dialog = document.createElement('dialog');
    dialog.innerHTML = `
      <p class="selection-note">离线情景 · 生产预测仍运行现行模型</p>
      <p>历史分段覆盖 ${text(report.historical_score_range.join('–'))} 分。人数及计划为测试假设，实际预测精度待独立回测。</p>
      <div class="data-filter">
        <label>固定考试<select data-case></select></label>
        <label>情景<select data-scenario></select></label>
      </div>
      <div data-comparison aria-live="polite"></div>
      <details><summary>逐校边界与历史计划</summary><div data-boundaries></div></details>`;
    const choices = dialog.querySelector('[data-case]');
    report.cases.forEach((item,index) => choices.add(new Option(`${item.case} · ${item.observed_score} 分`,index)));
    const scenarios = dialog.querySelector('[data-scenario]');
    report.scenarios.forEach(row => scenarios.add(new Option(row.title,row.key)));
    const panel = dialog.querySelector('[data-comparison]');
    const schools = dialog.querySelector('[data-boundaries]');
    const rank = value => value ? value.map(n => n.toLocaleString('zh-CN')).join('–') : '暂无依据';
    const gap = value => value ? value.map(n => n.toLocaleString('zh-CN')).join(' 至 ') : '暂无依据';
    const location = group => text(rank(group.ranks)) +
      (group.scores ? '<div class="muted">' + text(group.scores.join('–')) + ' 分</div>' : '');
    const tiers = ['reach','match','safe'];
    const labels = {reach:'冲',match:'稳',safe:'保'};
    const counts = group => tiers.map(tier => group.tiers[tier].length).join(' / ');
    const schoolsByTier = group => tiers.map(tier => `<div>${labels[tier]} · ${text(group.tiers[tier].join('、') || '—')}</div>`).join('');
    const targetSummary = (result, group) => !result ? '未设目标校' : text(result[group+'_relation'] || '资料不足') +
      '<div class="muted">位次差 ' + text(gap(result[group+'_gap_rank_range'])) + '</div>';
    function render() {
      const item = report.cases[Number(choices.value)];
      const scenario = item.scenarios[scenarios.value];
      const definition = report.scenarios.find(row => row.key === scenarios.value);
      const reference = item.scenarios.historical_reference;
      const changes = scenario.changes_from_production || scenario.changes_from_reference;
      const summarize = group => [
        group === 'current' ? '按现在成绩看' : '按中考预估看',
        location(item.production[group]), location(reference[group]), location(scenario[group]),
        [['线上',item.production],['历史参考',reference],['所选情景',scenario]].map(([label,row]) => label + ' · ' + counts(row[group])).join('<br>'),
        ['线上 · '+targetSummary(item.production.target,group),'情景 · '+targetSummary(scenario.target,group)].join('<br>'),
      ];
      const hint = scenario.changes_from_production ? '学校变化相对原线上结果' : '学校变化相对历史参考基线';
      panel.innerHTML = workspaceTable(['推荐组','原线上位次／分数','历史参考位次／分数','所选情景位次／分数','冲 / 稳 / 保','目标校'],
        [summarize('current'),summarize('projected')],'暂无对照') +
        (scenario.target?.school ? `<p class="muted">目标校 ${text(scenario.target.school)} · 名次差为正表示仍需前移</p>` : '') +
        ['current','projected'].map(group => {
          const title = group === 'current' ? '按现在成绩看' : '按中考预估看';
          const rows = changes[group].map(row => [text(row.school),labels[row.before] || '未入档',labels[row.after] || '未入档']);
          return `<details><summary>${title} · 学校变化 ${rows.length} 所</summary>
            <p class="muted">${hint}</p>${workspaceTable(['学校','原档','情景档'],rows,'该对照下无换档')}
            <p class="muted">所选情景全部分档</p>${schoolsByTier(scenario[group])}</details>`;
        }).join('') +
        ['current','projected'].map(group => scenario[group].note ? `<p class="muted">${text(scenario[group].note)}</p>` : '').join('');
      const boundaries = report.school_boundaries[scenarios.value];
      schools.innerHTML = workspaceTable(['学校／校区','历史统招参考','情景边界','2025 / 2026 统招生类','测试计划','原始计划'],
        report.schools.map(school => [
          text(school.school)+'<div class="muted">'+text(school.school_code)+' · '+text(school.campus)+'</div>',
          text(school.reference_score)+' 分',text(rank(boundaries[school.school]?.ranks)),
          text(`${school.plan_2025 ?? '—'} / ${school.plan_2026 ?? '—'}`),
          definition.with_plan ? text((definition.reverse_plan ? school.reverse_scenario_plan : school.scenario_plan) ?? school.plan_reason) : '沿用历史边界',
          school.plan_sources.map(source => `<a href="${text(source.url)}" target="_blank" rel="noopener">${text(source.year)} · 第 ${text(source.page)} 页</a>`).join(' · '),
        ]),'暂无可比较学校');
    }
    choices.onchange = scenarios.onchange = render;
    render();
    workspaceDrawer(dialog,`${report.cohort_year} 届 · ${report.admission_unit}考前情景对照`,opener);
  } catch(error) {
    notice(error.message,true);
  } finally {
    opener.disabled = false;
  }
};
