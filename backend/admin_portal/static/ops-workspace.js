// Task-oriented workspaces. Only the active module fetches its page of records.
const workspacePages={facts:1,materials:1,runs:1,alerts:1,gaps:1,business:1,evidence:1};
let reviewQuery='',reviewStatus='pending_review',reviewSource='',captureTab='tasks',previewRelease=null,activeModelType='current_level';
const selectedFacts=new Map();
const capture=document.querySelector('#capture');
const forms=['quickMaterialForm','admissionImportForm','evidenceForm','factForm','documentForm','collectionForm'];
for(const id of forms){const f=$('#'+id);f.closest('section').dataset.captureForm=id;}
const taskPanel=$('#collectionList').closest('section'),materialPanel=$('#ingestionList').closest('section'),runPanel=$('#collectionRunList').closest('section');
materialPanel.querySelector('h2').textContent='资料库';
runPanel.querySelector('h2').textContent='执行记录';
taskPanel.id='taskPanel';materialPanel.id='materialPanel';runPanel.id='runPanel';
const captureNav=document.createElement('div');captureNav.className='workspace-tabs';captureNav.innerHTML=['tasks:自动采集任务','manual:手工录入','materials:资料库','runs:运行记录'].map(v=>{const [k,label]=v.split(':');return `<button type="button" class="workspace-tab" data-capture-tab="${k}">${label}</button>`}).join('');capture.prepend(captureNav);
const manualNav=document.createElement('div');manualNav.id='manualMethod';manualNav.className='workspace-tabs workspace-tabs-secondary';manualNav.innerHTML=[['quickMaterialForm','链接或正文'],['documentForm','文件上传'],['admissionImportForm','批量招生录入'],['factForm','高级结构化录入'],['evidenceForm','证据登记']].map(([k,l])=>`<button type="button" class="workspace-tab" data-manual-form="${k}">${l}</button>`).join('');captureNav.after(manualNav);
let manualForm='quickMaterialForm';
const originalOpenLibrarySchool=openLibrarySchool;
openLibrarySchool=async function(id){await loadLookups();return originalOpenLibrarySchool(id)};
// Existing technical controls remain available, moved out of business content.
const technicalPanels=$('#technicalPanels');
const technicalReleases=$('#legacyReleases');technicalReleases.dataset.technicalPane='releases';technicalPanels.appendChild(technicalReleases);
const technicalRules=$('#governanceRuleList').closest('section');technicalRules.dataset.technicalPane='rules';technicalPanels.appendChild(technicalRules);
const ruleForm=$('#governanceRuleForm');const ruleSection=ruleForm.closest('section');
const ruleDialog=document.createElement('dialog');ruleDialog.id='ruleEditor';ruleDialog.className='school-drawer';ruleDialog.setAttribute('aria-label','新增治理规则');ruleDialog.innerHTML='<header class="school-drawer-header"><h2>新增治理规则</h2><button type="button" class="button text-action" data-close>关闭</button></header><div class="school-drawer-body"></div>';ruleDialog.querySelector('.school-drawer-body').appendChild(ruleForm);document.body.appendChild(ruleDialog);ruleSection.hidden=true;ruleDialog.querySelector('[data-close]').onclick=()=>ruleDialog.close();
const newRule=document.createElement('button');newRule.className='button';newRule.type='button';newRule.textContent='新增规则';newRule.onclick=()=>ruleDialog.showModal();technicalRules.querySelector('.panel-head').appendChild(newRule);
const technicalOverview=document.createElement('div');technicalOverview.dataset.technicalPane='operations';technicalOverview.className='panel';technicalOverview.innerHTML='<h2>运行与费用</h2>';
for(const id of ['operationsHealth','pricingForm','usageLedger'])technicalOverview.appendChild($('#'+id).closest('details'));
technicalPanels.appendChild(technicalOverview);
let technicalTab='releases';
function showTechnicalTab(tab){technicalTab=tab;$$('[data-technical-tab]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.technicalTab===tab)));$$('[data-technical-pane]').forEach(pane=>pane.hidden=pane.dataset.technicalPane!==tab)}
async function loadModelService() {
  const form = $('#modelServiceForm');
  try {
    const result = await dataApi('ops/model-service');
    const canEdit = state.operatorRole === 'admin';
    $('#modelServiceStatus').textContent = result.config.enabled ? '定时提取已启用' : '定时提取已关闭';
    $('#modelServiceLastSuccess').textContent = result.last_success
      ? `最近提取成功 · ${formatDate(result.last_success.at)}` : '暂无成功提取记录';
    const credentialStatus = {environment: '已配置 · 服务器环境变量', managed: '已配置 · 管理员维护', unavailable: '凭据文件无法读取'};
    $('#modelCredentialStatus').textContent = credentialStatus[result.credential_source] || '待配置';
    for (const [key, value] of Object.entries(result.config)) {
      form.elements[key].value = String(value);
      form.elements[key].disabled = !canEdit;
    }
    $('#saveModelService').hidden = !canEdit;
    $('#modelServiceCredential').hidden = !canEdit;
    $('#checkModelCredential').disabled = !result.credential_ready;
    form.hidden = false;
  } catch (error) {
    form.hidden = true;
    $('#modelServiceCredential').hidden = true;
    $('#modelServiceStatus').textContent = error.message;
  }
}

$('#modelServiceForm').onsubmit = async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = $('#saveModelService');
  const feedback = $('#modelServiceFeedback');
  const values = new FormData(form);
  const payload = {enabled: values.get('enabled') === 'true', model: values.get('model').trim(),
    timeout_seconds: Number(values.get('timeout_seconds')), daily_limit: Number(values.get('daily_limit'))};
  button.disabled = true;
  feedback.textContent = '正在保存…';
  try {
    await dataApi('ops/model-service', {method:'POST', body:JSON.stringify(payload)});
    await loadModelService();
    feedback.textContent = '配置已保存';
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    button.disabled = false;
  }
};

async function submitModelCredential(event, replace) {
  event.preventDefault();
  const form = $('#modelServiceCredential');
  const save = form.querySelector('[type="submit"]');
  const check = $('#checkModelCredential');
  const checkWasDisabled = check.disabled;
  const feedback = $('#modelCredentialFeedback');
  const key = replace ? form.elements.api_key.value.trim() : '';
  save.disabled = check.disabled = form.elements.api_key.disabled = true;
  if (replace) form.reset();
  feedback.textContent = '正在连接百炼…';
  let saved = false;
  try {
    const endpoint = replace ? 'credential' : 'check';
    const result = await dataApi('ops/model-service/' + endpoint, {
      method: 'POST', ...(replace ? {body:JSON.stringify({api_key:key})} : {}),
    });
    const duration = result.duration_ms == null ? '' : `（${result.duration_ms} 毫秒）`;
    saved = replace && result.ok;
    feedback.textContent = (saved ? '连接成功，已保存新 Key' : result.message) + duration;
    if (saved) $('#modelCredentialStatus').textContent = '已配置 · 管理员维护';
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    save.disabled = form.elements.api_key.disabled = false;
    check.disabled = saved ? false : checkWasDisabled;
  }
}
$('#modelServiceCredential').onsubmit = event => submitModelCredential(event, true);
$('#checkModelCredential').onclick = event => submitModelCredential(event, false);

const callOperations = {
  public_admissions_extraction:'正文提取', public_admissions_attachment_extraction:'附件提取',
  model_service_connection_test:'连接测试', official_attachment_ocr:'附件识别',
};
const callProviders = {'aliyun-bailian':'阿里云百炼', 'aliyun-general':'阿里云 OCR'};
function callStatus(status) {
  return status === 'succeeded' ? '<span class="badge approved">成功</span>'
    : ['failed','running'].includes(status) ? badge(status) : text(status || '—');
}
function callDuration(row) {
  return row.duration_ms == null ? '—' : `${row.duration_ms} 毫秒`;
}
function callDetails(row) {
  const extraction = Boolean(row.at);
  const fields = [
    ['时间', formatDate(row.at || row.created_at)], ['状态', {succeeded:'成功', failed:'失败', running:'运行中'}[row.status] || row.status],
    ['调用类型', callOperations[row.operation] || row.operation], ['模型', row.model],
    ['耗时', callDuration(row)], ['失败原因', row.error || row.error_message],
    ['错误代码', row.error_code], ['服务商请求 ID', row.request_id],
    ['输入 Token', row.unit_type === 'token' || extraction ? row.input_units : null],
    ['输出 Token', row.unit_type === 'token' || extraction ? row.output_units : null],
    ...(extraction ? [['采集任务', row.job], ['附件页码', row.source_page], ['采集记录 ID', row.run_id],
      ['模型返回', row.returned], ['原文校验通过', row.source_checked], ['新增候选', row.candidate_count]]
      : [['服务', callProviders[row.provider] || row.provider], ['费用归属', row.cost_scope === 'family' ? '家庭直接成本' : '公共资料运营成本'],
        ['估算费用', row.estimated_cost == null ? '单价待配置' : `${row.estimated_cost} 元`]]),
  ];
  const dialog = document.createElement('dialog');
  dialog.innerHTML = '<dl class="call-detail">' + fields.filter(([,value]) => value != null)
    .map(([label,value]) => `<div><dt>${text(label)}</dt><dd>${text(value)}</dd></div>`).join('') + '</dl>';
  workspaceDrawer(dialog, '调用详情');
}

async function loadCallPage(forModel, page = 1) {
  const form = forModel ? $('#modelCallFilters') : $('#usageFilters');
  const panel = forModel ? $('#modelCallHistory') : $('#usageLedger');
  const query = new URLSearchParams({page, page_size:20});
  for (const [key, value] of new FormData(form)) {
    if (value.trim()) query.set(key, value.trim());
  }
  const endpoint = forModel ? 'ops/model-service/attempts' : 'usage-ledger';
  const request = new AbortController();
  const previous = callPageRequests.get(panel);
  previous?.abort();
  callPageRequests.set(panel, request);
  panel.setAttribute('aria-busy', 'true');
  try {
    const result = await dataApi(endpoint + '?' + query, {signal:request.signal});
    if (request.signal.aborted) return;
    const headers = forModel ? ['时间','采集任务','类型','模型','状态','耗时','新增候选','操作']
      : ['时间','服务','调用类型','状态','耗时','估算费用','操作'];
    const rows = result.items.map((row, index) => {
      const operation = text(callOperations[row.operation] || row.operation);
      const cells = forModel ? [text(row.job), operation + (row.source_page ? ` · 第 ${text(row.source_page)} 页` : ''), text(row.model)]
        : [text(callProviders[row.provider] || row.provider), operation];
      return [text(formatDate(row.at || row.created_at)), ...cells, callStatus(row.status), text(callDuration(row)),
        forModel ? text(row.candidate_count ?? '—') : (row.estimated_cost == null ? '待定价' : text(row.estimated_cost) + ' 元'),
        workspaceAction('详情','data-call-detail',index)];
    });
    panel.innerHTML = workspaceTable(headers, rows, '没有符合条件的记录。');
    if (!forModel && rows.length) {
      const cost = document.createElement('p');
      cost.className = 'muted';
      cost.textContent = `${result.note} 本页 ${result.unpriced_calls} 次待定价。`;
      panel.append(cost);
    }
    panel.querySelectorAll('[data-call-detail]').forEach(button => {
      button.onclick = () => callDetails(result.items[Number(button.dataset.callDetail)]);
    });
    pager(panel, result, next => loadCallPage(forModel, next));
  } catch (error) {
    if (!request.signal.aborted) panel.textContent = error.message;
  } finally {
    if (callPageRequests.get(panel) === request) {
      callPageRequests.delete(panel);
      panel.removeAttribute('aria-busy');
    }
  }
}
const callPageRequests = new Map();
$('#modelCallFilters').onsubmit = event => { event.preventDefault(); loadCallPage(true); };
$('#usageFilters').onsubmit = event => { event.preventDefault(); loadCallPage(false); };
$('#usageLedger').closest('details').addEventListener('toggle', event => {
  if (event.currentTarget.open && !$('#usageLedger').hasChildNodes()) loadCallPage(false);
});
function refreshModelService() {
  return Promise.all([loadModelService(), loadCallPage(true)]);
}
$$('[data-technical-tab]').forEach(button=>button.onclick=()=>{
  showTechnicalTab(button.dataset.technicalTab);
  if (technicalTab === 'model-service') refreshModelService();
});
$$('[data-user-tab]').forEach(button=>button.onclick=()=>{$$('[data-user-tab]').forEach(item=>item.setAttribute('aria-pressed',String(item===button)));$$('[data-user-pane]').forEach(pane=>pane.hidden=pane.dataset.userPane!==button.dataset.userTab)});
$('#addUser').onclick=()=>$('#userEditor').showModal();$('#closeUserEditor').onclick=()=>$('#userEditor').close();
$('#factList').closest('section').hidden=true;
$('#alertList').closest('section').hidden=true;
$('#gapList').closest('section').hidden=true;
const modelSpecs={current_level:'本次成绩对应的当前位置；实考分数单独保留。',school_mapping:'用经审核配对样本将校内位置映射到区域证据。样本管理在“样本与数据集”。',exam_scenarios:'中考预估的阶段、趋势及波动参数；家长端展示一组预估。',score_forecast:'按已核验配对样本校准模考与中考分数差，与位次映射独立版本。',position:'融合成绩与已验证位置证据；参数变化须评估。',annual_distribution:'使用历史资料构造目标届年度分数位次参考。',school_boundary:'用学校历史录取和招生计划形成目标届边界。'};
$('#modelTypeSelect').innerHTML=Object.keys(modelSpecs).map(k=>`<option value="${k}">${modelType(k)}</option>`).join('');
$('#modelTypeSelect').value=activeModelType;
$('#modelTypeSelect').onchange=()=>{activeModelType=$('#modelTypeSelect').value;modelPage=1;renderModels()};
$('#modelRegionSelect').onchange=$('#modelStatusSelect').onchange=()=>{modelPage=1;renderModels()};
$('#modelReset').onclick=()=>{activeModelType='current_level';$('#modelTypeSelect').value=activeModelType;$('#modelRegionSelect').value='';$('#modelStatusSelect').value='';modelPage=1;renderModels()};
let modelPage=1;
function showModelTab(tab) {
  $$('[data-model-tab]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.modelTab===tab)));
  $$('[data-model-pane]').forEach(pane=>pane.hidden=pane.dataset.modelPane!==tab);
}
$$('[data-model-tab]').forEach(button=>button.onclick=()=>showModelTab(button.dataset.modelTab));
$('#closeModelDetail').onclick=()=>$('#modelDetail').close();
$('#modelDetail').addEventListener('close',()=>{const id=state.selectedModelId;state.selectedModelId='';$('#modelId').value='';$('#replayResult').replaceChildren();renderModels();$$('[data-model-id]').find(button=>button.dataset.modelId===id)?.focus()});


function workspaceTable(headers, rows, empty) {
  return `<div class="school-table-scroll"><table class="school-table workspace-table">
    <thead><tr>${headers.map(header => `<th scope="col">${text(header)}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(cells => `<tr>${cells.map(cell => `<td>${cell}</td>`).join('')}</tr>`).join('') ||
      `<tr><td colspan="${headers.length}" class="library-state">${text(empty)}</td></tr>`}</tbody>
  </table></div>`;
}

function workspaceAction(label, attribute, id) {
  return `<button type="button" class="button text-action" ${attribute}="${text(id)}">${text(label)} ›</button>`;
}

function dialogError(dialog, message) {
  let node=dialog.querySelector('.dialog-feedback');
  if(!node){node=document.createElement('p');node.className='dialog-feedback notice error';node.setAttribute('role','alert');(dialog.querySelector('.school-drawer-body') || dialog).prepend(node)}
  node.textContent=message;node.scrollIntoView({block:'nearest'});
}

function workspaceDrawer(dialog, title, opener = document.activeElement) {
  dialog.classList.add('school-drawer', 'workspace-drawer');
  dialog.setAttribute('aria-label', title);
  const body = document.createElement('div');
  body.className = 'school-drawer-body';
  body.append(...dialog.childNodes);
  dialog.innerHTML = '<header class="school-drawer-header"><h2></h2><button type="button" class="button text-action" data-drawer-close>关闭</button></header>';
  dialog.querySelector('h2').textContent = title;
  body.querySelector(':scope > h2')?.remove();
  dialog.append(body);
  const form=body.querySelector(':scope > form');
  if(form){const buttons=[...form.children].filter(node=>node.matches('button'));if(buttons.length){const actions=document.createElement('div');actions.className='dialog-actions';buttons.forEach(button=>actions.appendChild(button));form.appendChild(actions)}}
  else {const buttons=[...body.children].filter(node=>node.matches('button'));if(buttons.length>1){const actions=document.createElement('div');actions.className='dialog-actions';buttons.forEach(button=>actions.appendChild(button));body.appendChild(actions)}}
  dialog.querySelector('[data-drawer-close]').onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    dialog.remove();
    if (opener?.isConnected) opener.focus();
  });
  document.body.appendChild(dialog);
  dialog.showModal();
}

function pager(node, result, action) {
  const pages = Math.max(1, Math.ceil(result.total / result.page_size));
  const div = document.createElement('div');
  div.className = 'school-pager';
  div.innerHTML = `<span class="muted">共 ${result.total} 条 · 第 ${result.page} / ${pages} 页</span>
    <div class="actions"><button type="button" class="button secondary" data-prev ${result.page === 1 ? 'disabled' : ''}>上一页</button>
    <button type="button" class="button secondary" data-next ${result.page >= pages ? 'disabled' : ''}>下一页</button></div>`;
  node.appendChild(div);
  div.querySelector('[data-prev]').onclick = () => action(result.page - 1);
  div.querySelector('[data-next]').onclick = () => action(result.page + 1);
}
$('#releaseForm').addEventListener('input',()=>$('#releasePreviewWorkspace').replaceChildren());

async function loadWorkspace(view){
  if(view==='overview'){
    const summary=await dataApi('ops/summary');$('#metrics').innerHTML=Object.entries({待审核:summary.pending_review,已审核:summary.approved,待治理问题:summary.open_alerts,待补资料:summary.open_gaps}).map(([k,v])=>`<div class="metric"><span>${k}</span><strong>${v}</strong></div>`).join('');
    $('#releaseList').closest('section').querySelector('h2').textContent='运营入口';$('#releaseList').closest('section').querySelector('.panel-head span').textContent='按任务进入';
    $('#releaseList').innerHTML='基础数据查看当前内容；业务资料目录查看原始依据；发布历史在“发布与技术配置”。';$('#pendingPreview').innerHTML='<p>进入审核发布，按资料批次核对；进入数据治理，处理冲突和异常。</p>';return;
  }
  if(view==='data'){await refreshSchoolLibrary();await loadBusiness();return;}
  if(view==='sources'){state.sources=await dataApi('sources');renderSources();return;}
  if(view==='capture'){await loadCapture();return;}
  if(view==='review'){await loadReview();return;}
  if(view==='quality'){await loadQuality();return;}
  if(view==='evidenceCalibration'){if(typeof loadEvidenceCalibration==='function')await loadEvidenceCalibration();return;}
  if(view==='gaps'){await loadGapsWorkspace();return;}
  if(view==='businessDocs'){await loadBusinessDocuments();return;}
  if(view==='samples'){await loadSampleWorkspace();return;}
  if(view==='models'){
    $('#openForecastScenarios').hidden=!['admin','analyst'].includes(state.operatorRole);
    state.models=await analysisApi('models');
    const region=$('#modelRegionSelect'), selectedRegion=region.value;
    region.innerHTML='<option value="">全部区域</option>'+[...new Set(state.models.map(m=>m.region))].map(name=>`<option value="${text(name)}">${text(name)}</option>`).join('');region.value=selectedRegion;
    renderModels();
    if($('#modelDetail').open && state.selectedModelId){await loadValidations();renderModelDetail();}return;
  }
  if(view==='technical'){showTechnicalTab(technicalTab);if(technicalTab==='model-service')await refreshModelService();state.releases=await dataApi('releases');state.governanceRules=await dataApi('governance-rules');await renderReleaseHistory();renderLegacyQuality();return;}
  if(view==='users'){state.users=await api('users');renderUsers();}
}

async function loadBusiness(){
  const node=$('#businessDataWorkspace');if(!$('#businessQuery'))node.innerHTML='<div class="data-filter"><label>业务关键词<input id="businessQuery" placeholder="学校、政策或指标"></label><label>业务类别<select id="businessCategory"><option value="policy">政策与计分</option><option value="population">考生人数</option><option value="distribution">分数位次分布</option><option value="plans">招生计划</option><option value="admission">招生录取</option><option value="school">学校资料</option><option value="">全部业务</option></select></label><div class="actions"><button class="button query" id="businessSearch">查询</button><button class="button text-action" id="businessReset">重置</button></div></div><div id="businessRows"></div>';
  $('#businessSearch').onclick=()=>{workspacePages.business=1;loadBusiness().catch(error=>notice(error.message,true))};
  $('#businessReset').onclick=()=>{$('#businessQuery').value='';$('#businessCategory').value='policy';$('#businessSearch').click()};
  const result=await dataApi('ops/business-data?'+new URLSearchParams({page:workspacePages.business,page_size:20,query:$('#businessQuery').value,category:$('#businessCategory').value}));
  const rows=$('#businessRows');rows.innerHTML=workspaceTable(['业务对象','资料字段','区域','年度','操作'], result.items.map(f => [
    `<strong>${text(f.entity_name)}</strong>`,text(f.field),text(f.region),text(f.reference_year),
    workspaceAction('查看详情','data-business-lineage',f.id)
  ]), '暂无匹配业务数据，请调整筛选条件。');
  rows.querySelectorAll('[data-business-lineage]').forEach(b=>b.onclick=()=>{const fact=result.items.find(f=>f.id===b.dataset.businessLineage);const dialog=document.createElement('dialog');dialog.innerHTML=`<p class="muted">${text(fact.region)} · ${text(fact.reference_year)} 年</p>${factValueHtml(fact)}<button class="button text-action" data-origin>查看原件与来源 ›</button>`;workspaceDrawer(dialog,fact.entity_name+' · '+fact.field,b);dialog.querySelector('[data-origin]').onclick=()=>showLineage(fact.id)});pager(rows,result,p=>{workspacePages.business=p;loadBusiness()});
}

function attachEvidencePicker(select, selectedId=select.value) {
  if(select.dataset.picker==='true')return;
  select.dataset.picker='true';
  const control=document.createElement('div');control.className='evidence-picker';
  const initial=select.selectedOptions[0]?.textContent||'';
  select.replaceChildren(new Option('请选择原件',''));
  if(selectedId)select.append(new Option(initial||'已选原件',selectedId,true,true));
  control.innerHTML='<div class="evidence-picker-actions"><input type="search" placeholder="搜索原件标题" aria-label="搜索原件标题"><button type="button" class="button query" data-find>查询</button><button type="button" class="button text-action" data-prev-evidence>上一页</button><button type="button" class="button text-action" data-next-evidence>下一页</button><span class="muted" data-page-info></span></div>';
  select.before(control);let page=1,ticket=0;
  async function loadPage(){const request=++ticket,query=control.querySelector('input').value.trim(),oldId=select.value,oldLabel=select.selectedOptions[0]?.textContent;try{const result=await dataApi('ops/records/evidence?'+new URLSearchParams({page,page_size:20,query}));if(ticket!==request||!select.isConnected)return;select.replaceChildren(new Option('请选择原件',''));for(const item of result.items)select.append(new Option(item.title,item.id));if(oldId&&!result.items.some(item=>item.id===oldId))select.append(new Option(oldLabel||'已选原件',oldId));select.value=oldId;control.querySelector('[data-page-info]').textContent=`${result.total} 条 · 第 ${page} 页`;control.querySelector('[data-prev-evidence]').disabled=page===1;control.querySelector('[data-next-evidence]').disabled=page*20>=result.total}catch(error){control.querySelector('[data-page-info]').textContent=error.message}}
  control.querySelector('[data-find]').onclick=()=>{page=1;loadPage()};control.querySelector('[data-prev-evidence]').onclick=()=>{page--;loadPage()};control.querySelector('[data-next-evidence]').onclick=()=>{page++;loadPage()};control.querySelector('input').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();page=1;loadPage()}};loadPage();
}
async function loadLookups(){
  const sources=await dataApi('sources');state.sources=sources;
  const options=state.sources.filter(s=>s.is_active).map(s=>`<option value="${s.id}">${text(s.name)}</option>`).join('');
  ['evidenceSource','documentSource','collectionSource'].forEach(id=>{const el=$('#'+id),previous=el.value;el.innerHTML='<option value="">未指定来源</option>'+options;if(previous){if(![...el.options].some(o=>o.value===previous)){const source=state.sources.find(s=>s.id===previous);if(source)el.append(new Option(source.name+'（已停用）',source.id))}el.value=previous}});
  attachEvidencePicker($('#factEvidence'));
}
function captureVisibility(){
  for(const button of captureNav.querySelectorAll('[data-capture-tab]')) button.setAttribute('aria-pressed', String(button.dataset.captureTab === captureTab));
  for(const button of manualNav.querySelectorAll('[data-manual-form]')) button.setAttribute('aria-pressed', String(button.dataset.manualForm === manualForm));
  document.querySelectorAll('[data-capture-form]').forEach(n=>n.hidden=!(captureTab==='manual'&&n.dataset.captureForm===manualForm || captureTab==='tasks'&&n.dataset.captureForm==='collectionForm'));
  taskPanel.hidden=captureTab!=='tasks';materialPanel.hidden=captureTab!=='materials';runPanel.hidden=captureTab!=='runs';$('#manualMethod').hidden=captureTab!=='manual';
}
async function loadCapture(){
  captureVisibility();
  if($('#captureFilter'))$('#captureFilter').hidden=!['materials','runs'].includes(captureTab);
  if(captureTab==='tasks'){state.collectionJobs=await dataApi('collection-jobs');state.governanceRules=await dataApi('governance-rules');renderCollectionJobs();await loadLookups();$('#collectionRule').innerHTML='<option value="">基础规则</option>'+state.governanceRules.map(r=>`<option value="${text(r.version)}">${text(r.name)}</option>`).join('');return;}
  if(captureTab==='manual'){await loadLookups();return;}
  const kind=captureTab==='runs'?'runs':'materials',target=kind==='runs'?$('#collectionRunList'):$('#ingestionList');
  if(!$('#captureFilter')){const f=document.createElement('div');f.id='captureFilter';f.className='data-filter';f.innerHTML='<label>采集方式<select id="captureSource"><option value="">全部来源</option></select></label><label>处理结果<select id="captureStatus"><option value="">全部结果</option><option value="pending_review">待审核</option><option value="failed">失败</option><option value="unchanged">无变化</option><option value="extracted">已提取</option></select></label><div class="actions"><button id="captureSearch" class="button query">查询</button><button id="captureReset" class="button text-action">重置</button></div>';captureNav.after(f);}
  const source=$('#captureSource');if(source.dataset.kind!==kind){const status=$('#captureStatus');status.innerHTML=kind==='runs'?'<option value="">全部结果</option><option value="running">运行中</option><option value="pending_review">待审核</option><option value="normalized">已治理</option><option value="unchanged">无变化</option><option value="failed">失败</option>':'<option value="">全部结果</option><option value="pending_review">待审核</option><option value="extracted">已提取</option><option value="failed">失败</option>';source.innerHTML=kind==='runs'?'<option value="">全部触发方式</option><option value="scheduled">定时</option><option value="manual">手动执行</option><option value="retry">重试</option><option value="reprocess">重新治理</option>':'<option value="">全部交入方式</option><option value="web">网页采集</option><option value="document">文件上传</option><option value="text">手工正文</option><option value="reprocess">重新治理</option>';source.dataset.kind=kind;}
  $('#captureSearch').onclick=()=>{workspacePages[kind]=1;loadCapture().catch(error=>notice(error.message,true))};
  $('#captureReset').onclick=()=>{source.value='';$('#captureStatus').value='';$('#captureSearch').click()};
  const result=await dataApi(`ops/records/${kind}?`+new URLSearchParams({page:workspacePages[kind],page_size:20,...(source.value?{source:source.value}:{}),...($('#captureStatus').value?{status:$('#captureStatus').value}:{})}));
  const runs = kind === 'runs';
  const ingestionNames = {web:'网页采集', document:'文件上传', text:'手工正文', reprocess:'重新治理'};
  target.innerHTML = workspaceTable([runs ? '任务' : '资料', runs ? '触发方式' : '交入方式','状态','时间','操作'],
    result.items.map(row => [
      `<strong>${text(row.title || row.job_name)}</strong>`,
      text(runs ? triggerType(row.trigger_type) : ingestionNames[row.ingestion_type] || row.ingestion_type),
      badge(row.status), formatDate(row.created_at),
      runs ? workspaceAction('运行详情','data-work-run',row.id) :
        row.evidence_id ? workspaceAction('原件与进度','data-work-evidence',row.evidence_id) : '—'
    ]), '暂无记录，请调整筛选条件。');
  target.querySelectorAll('[data-work-run]').forEach(b=>b.onclick=()=>openRunDialog(b.dataset.workRun));target.querySelectorAll('[data-work-evidence]').forEach(b=>b.onclick=()=>openMaterial(b.dataset.workEvidence));pager(target,result,p=>{workspacePages[kind]=p;loadCapture()});
}

async function openRunDialog(id) {
  const opener = document.activeElement;
  try {
    const run = await dataApi('collection-runs/' + id);
    const dialog = document.createElement('dialog');
    const steps = run.steps.map(step => {
      const status = {succeeded:'完成', running:'处理中', failed:'失败'}[step.status] || step.status;
      return `<div class="list-item"><strong>${text(stepName(step.step_name))} · ${text(status)}</strong>
        <p>${text(step.error_message || '')}</p>
        <pre class="technical-json">${text(JSON.stringify(step.output_payload, null, 2))}</pre></div>`;
    }).join('');
    dialog.innerHTML = `<p>${text(triggerType(run.trigger_type))} · ${formatDate(run.started_at)}</p>
      <p>${text(run.error_message || '')}</p>${steps}
      ${run.status === 'failed' ? '<button class="button" data-retry>重试本次采集</button>' : ''}
      ${run.snapshots?.some(snapshot => snapshot.evidence_id) ? '<button class="button secondary" data-reprocess>原件重新治理</button>' : ''}
      <button class="button secondary" data-close>关闭</button>`;
    workspaceDrawer(dialog, '运行详情 · ' + collectionStatus(run.status), opener);
    dialog.querySelector('[data-close]').onclick = () => dialog.close();
    const reprocess = dialog.querySelector('[data-reprocess]');
    if (reprocess) {
      const field = document.createElement('label');
      field.textContent = '治理规则版本';
      const input = document.createElement('input');
      input.name = 'reprocessVersion';
      input.placeholder = '留空时使用任务当前版本';
      field.appendChild(input);
      dialog.querySelector('.dialog-actions').before(field);
    }
    for (const action of ['retry', 'reprocess']) {
      const button = dialog.querySelector('[data-' + action + ']');
      if (!button) continue;
      button.onclick = async () => {
        button.disabled = true;
        try {
          await dataApi(`collection-runs/${id}/${action}`, {
            method:'POST', ...(action === 'reprocess' ? {
              body:JSON.stringify({governance_rule_version: dialog.querySelector('[name="reprocessVersion"]').value.trim() || null}),
            } : {}),
          });
          await loadCapture();
          dialog.close();
          $('#collectionRunList [data-work-run]')?.focus();
        } catch (error) {
          dialogError(dialog, error.message);
          button.disabled = false;
        }
      };
    }
  } catch (error) {
    notice(error.message, true);
  }
}
async function openMaterial(evidenceId){
  const opener = document.activeElement;
  const item=await dataApi('ops/material/'+evidenceId),d=document.createElement('dialog');
  d.innerHTML=`<h2>${text(item.title)}</h2><p>${text(item.source_name || '来源待登记')}</p><p>关联候选${item.progress.candidates}条；待审核${item.progress.pending}条；已审核${item.progress.approved}条</p>${item.url?`<a href="${text(item.url)}" target="_blank" rel="noreferrer">查看原文</a>`:''}${item.file_available?`<a href="${opsBase}/api/data/evidence/${item.id}/file" target="_blank">下载原件</a>`:''}<pre style="white-space:pre-wrap;max-height:400px;overflow:auto">${text(item.text || item.excerpt || '无提取正文')}</pre><button class="button" data-review-material>核对本份资料候选</button><button class="button secondary" data-close>关闭</button>`;
  workspaceDrawer(d, item.title, opener);d.querySelector('[data-close]').onclick=()=>d.close();d.querySelector('[data-review-material]').onclick=()=>{reviewSource=evidenceId;reviewQuery='';reviewStatus='pending_review';workspacePages.facts=1;selectedFacts.clear();if($('#reviewQuery'))$('#reviewQuery').value='';d.close();d.remove();document.querySelector('[data-view="review"]').click();};
}

async function loadReview(){
  const node=$('#reviewWorkspace');if(!$('#reviewStatusFilter'))node.innerHTML='<div class="data-filter"><label>审核状态<select id="reviewStatusFilter"><option value="pending_review">待审核</option><option value="approved">已审核</option><option value="rejected">已拒绝</option></select></label><label>关键词<input id="reviewQuery" placeholder="学校或字段"></label><label>资料批次<select id="reviewEvidence"><option value="">全部资料批次</option></select></label><div class="actions"><button class="button query" id="reviewSearch">查询</button><button class="button text-action" id="reviewReset">重置</button></div></div><div class="workspace-batch"><span id="reviewSelected" class="muted" aria-live="polite"></span><div class="actions"><button class="button text-action" id="selectReviewPage">选择当前页</button><button class="button text-action" id="selectAllReview">选择全部查询结果</button><button class="button text-action" id="clearReview">清空选择</button><button class="button" id="batchApprove">批量通过</button><button class="button danger" id="batchReject">批量拒绝</button></div></div><p id="reviewBatchResult" role="status"></p><div id="reviewRows"></div>';
  const select=$('#reviewEvidence');if(reviewSource&&![...select.options].some(o=>o.value===reviewSource))select.append(new Option('已选原件',reviewSource));select.value=reviewSource;attachEvidencePicker(select);
  $('#reviewStatusFilter').value=reviewStatus;
  $('#reviewSearch').onclick=()=>{reviewStatus=$('#reviewStatusFilter').value;reviewSource=$('#reviewEvidence').value;reviewQuery=$('#reviewQuery').value;workspacePages.facts=1;selectedFacts.clear();loadReview().catch(error=>notice(error.message,true))};
  $('#reviewReset').onclick=()=>{$('#reviewStatusFilter').value='pending_review';$('#reviewEvidence').value='';$('#reviewQuery').value='';$('#reviewSearch').click()};
  const params={status:reviewStatus,page:workspacePages.facts,page_size:20,query:reviewQuery,...(reviewSource?{source:reviewSource}:{})};let result=await dataApi('ops/records/facts?'+new URLSearchParams(params));if(result.page>1&&!result.items.length){workspacePages.facts=Math.max(1,Math.ceil(result.total/20));params.page=workspacePages.facts;result=await dataApi('ops/records/facts?'+new URLSearchParams(params))}state.facts=result.items;
  $('#reviewRows').innerHTML = workspaceTable(['选择','业务对象／字段','区域','年度','状态','操作'],
    result.items.map(fact => {
      const needsReview = fact.scope.needs_entity_review || fact.scope.missing_fields?.length;
      const conflict = fact.scope.conflict_fact_ids?.length;
      return [
        `<input type="checkbox" aria-label="选择 ${text(fact.entity_name)} ${text(fact.field)}" data-select-fact="${text(fact.id)}" ${selectedFacts.has(fact.id) ? 'checked' : ''}>`,
        `<strong>${text(fact.entity_name)}</strong><div class="muted">${text(fact.field)}${fact.scope.admission_type ? ' · '+text(fact.scope.admission_type) : ''}</div>`,
        text(fact.region), text(fact.reference_year),
        badge(fact.status) + (needsReview ? '<div class="muted">待补齐或核对</div>' : '') + (conflict ? '<div class="muted">待处理冲突</div>' : ''),
        workspaceAction('核对详情', 'data-review-detail', fact.id)
      ];
    }), '没有符合条件的候选，请调整筛选条件。');
  $('#reviewRows th').innerHTML='<input type="checkbox" id="reviewHeaderCheck" aria-label="全选当前页">';
  const syncPage=()=>{const boxes=[...$('#reviewRows').querySelectorAll('[data-select-fact]')];const count=boxes.filter(b=>b.checked).length;const header=$('#reviewHeaderCheck');header.checked=boxes.length>0&&count===boxes.length;header.indeterminate=count>0&&count<boxes.length;header.disabled=!boxes.length};
  const togglePage=checked=>{result.items.forEach(f=>checked?selectedFacts.set(f.id,f):selectedFacts.delete(f.id));$('#reviewRows').querySelectorAll('[data-select-fact]').forEach(box=>box.checked=checked);syncPage();updateReleaseSelection()};
  $('#reviewHeaderCheck').onchange=e=>togglePage(e.target.checked);
  $('#reviewRows').querySelectorAll('[data-review-detail]').forEach(button => {
    button.onclick = () => openReviewDetail(result.items.find(fact => fact.id === button.dataset.reviewDetail));
  });
  $('#reviewRows').querySelectorAll('[data-select-fact]').forEach(box=>box.onchange=()=>{const fact=result.items.find(f=>f.id===box.dataset.selectFact);box.checked?selectedFacts.set(fact.id,fact):selectedFacts.delete(fact.id);syncPage();updateReleaseSelection()});
  $('#selectReviewPage').onclick=()=>togglePage(true);
  $('#clearReview').onclick=()=>{selectedFacts.clear();togglePage(false)};
  $('#selectAllReview').onclick=async()=>{const button=$('#selectAllReview');button.disabled=true;try{const selected=new Map(),filter={status:reviewStatus,query:reviewQuery,...(reviewSource?{source:reviewSource}:{})};let page=1,total=0;do{const r=await dataApi('ops/records/facts?'+new URLSearchParams({page,page_size:100,...filter}));r.items.forEach(f=>selected.set(f.id,f));total=r.total;page++}while((page-1)*100<total);if(filter.status!==reviewStatus||filter.query!==reviewQuery||(filter.source||'')!==reviewSource)return;selectedFacts.clear();selected.forEach((f,id)=>selectedFacts.set(id,f));await loadReview()}catch(error){notice(error.message,true)}finally{button.disabled=false}};
  for(const [id,decision] of [['batchApprove','approved'],['batchReject','rejected']])$('#'+id).onclick=()=>reviewDialog([...selectedFacts.values()],decision);
  syncPage();
  pager($('#reviewRows'),result,p=>{workspacePages.facts=p;loadReview()});updateReleaseSelection();
}
function reviewDialog(facts,decision){
  if(!facts.length)return;
  const opener=document.activeElement;
  const dialog=document.createElement('dialog');dialog.className='short-confirm';
  const label=decision==='approved'?'审核通过':'拒绝';
  dialog.innerHTML=`<h2>${facts.length === 1 ? '提交审核' : '提交批量审核'}</h2><p>本次选择 ${facts.length} 条，缺字段、冲突或无来源的资料须完成核对。</p><label>核对依据<textarea data-batch-note required rows="4"></textarea></label><div class="dialog-actions"><button class="button secondary" data-close>取消</button><button class="button ${decision==='rejected'?'danger':''}" data-batch-confirm>确认${label}</button></div>`;
  document.body.appendChild(dialog);dialog.showModal();dialog.addEventListener('close',()=>{dialog.remove();if(opener?.isConnected)opener.focus()});dialog.querySelector('[data-close]').onclick=()=>dialog.close();
  dialog.querySelector('[data-batch-confirm]').onclick=async()=>{const note=dialog.querySelector('[data-batch-note]').value.trim(),button=dialog.querySelector('[data-batch-confirm]');if(!note)return dialogError(dialog,'请填写核对依据');button.disabled=true;const results=[];let failure=null;try{for(let index=0;index<facts.length;index+=200){const chunk=facts.slice(index,index+200);const response=await dataApi('ops/batch-review',{method:'POST',body:JSON.stringify({fact_ids:chunk.map(f=>f.id),decision,note})});results.push(...response.results)}}catch(error){failure=error.message}
    const processed=results.filter(r=>r.status===decision);const skipped=results.filter(r=>r.status==='skipped');const finished=new Set([...processed,...skipped].map(r=>r.id));const failures=facts.filter(f=>!finished.has(f.id));selectedFacts.clear();failures.forEach(f=>selectedFacts.set(f.id,f));
    if(failure){dialogError(dialog,`已处理 ${processed.length} 条，剩余 ${failures.length} 条已保留。${failure}`);button.disabled=false;button.onclick=null;dialog.querySelector('[data-close]').textContent='关闭并查看剩余';dialog.querySelector('[data-close]').onclick=async()=>{dialog.close();await loadReview()};return}
    const reasons = new Map(results.filter(row => row.status === 'blocked').map(row => [row.id,row.reason]));
    if (facts.length === 1 && failures.length) {
      dialogError(dialog,`审核未通过，记录仍为待审核。${reasons.get(facts[0].id) || ''}`);
      button.disabled = false;
      await loadReview();
      return;
    }
    dialog.close();await loadReview();const node=$('#reviewBatchResult');node.innerHTML=`已${label} ${processed.length} 条，已跳过 ${skipped.length} 条，待核对 ${failures.length} 条。`+failures.map(f=>`<div><button class="button text-action" data-failed-fact="${text(f.id)}">${text(f.entity_name)} · ${text(f.reference_year)} · ${text(f.field)}</button><span class="muted">${text(reasons.get(f.id))}</span></div>`).join('');node.querySelectorAll('[data-failed-fact]').forEach(b=>b.onclick=()=>openReviewDetail(failures.find(f=>f.id===b.dataset.failedFact)));
  };
}
function openReviewDetail(fact) {
  const dialog = document.createElement('dialog');
  dialog.innerHTML = `<section class="panel">
    <p class="muted">${text(fact.region)} · ${text(fact.reference_year)} 年</p>
    ${badge(fact.status)}${fact.scope.missing_fields?.length?'<p class="selection-note">待核对：'+text(fact.scope.missing_fields.join('、'))+'</p>':''}${factValueHtml(fact)}
    <div class="actions">
      <button class="button text-action" data-review-lineage>原件与来源</button>
      <button class="button secondary" data-review-edit>核对修改</button>
      ${fact.status === 'pending_review' ? '<button class="button" data-review-one>通过</button><button class="button danger" data-review-reject>拒绝</button>' : ''}
    </div>
  </section>`;
  workspaceDrawer(dialog, fact.entity_name+' · '+fact.field);
  dialog.querySelector('[data-review-lineage]').onclick = () => showLineage(fact.id);
  dialog.querySelector('[data-review-edit]').onclick = () => { dialog.close(); editCandidate(fact); };
  const approve = dialog.querySelector('[data-review-one]');
  if (approve) approve.onclick=()=>{dialog.close();reviewDialog([fact],'approved')};
  const reject=dialog.querySelector('[data-review-reject]');if(reject)reject.onclick=()=>{dialog.close();reviewDialog([fact],'rejected')};
}
function renderFacts(){return loadReview()}
function updateReleaseSelection() {
  const rows = [...selectedFacts.values()].filter(f => f.status === 'approved');
  $('#reviewSelected').textContent = `已选 ${selectedFacts.size} 条`;
  $('#batchApprove').disabled = $('#batchReject').disabled = !selectedFacts.size || reviewStatus !== 'pending_review';
  $('#releaseSelection').textContent = `已选择 ${rows.length} 条已审核数据，需预览影响后发布。`;
  $('#releasePreviewWorkspace').replaceChildren();
  $('#releaseForm button[type=submit]').disabled = !rows.length;
}
async function previewWorkspaceRelease(form){
  const facts=[...selectedFacts.values()].filter(f=>f.status==='approved');if(!facts.length)return notice('请在已审核列表勾选记录',true);
  const body=formData(form),mode=body.release_mode || 'incremental';delete body.release_mode;delete body.base_release_id;body.reference_year=Number(body.reference_year);body.fact_ids=facts.map(f=>f.id);
  try{previewRelease=await dataApi('ops/release-preview',{method:'POST',body:JSON.stringify({release:body,mode})});
    const p = previewRelease;
    const counts = [['新增',p.counts.added],['替换',p.counts.changed],['停用',p.counts.removed],['保留',p.counts.kept]];
    $('#releasePreviewWorkspace').innerHTML = `<section class="release-preview">
      <h3>发布预览 · ${mode === 'incremental' ? '增量更新' : '完整替换'}</h3>
      <dl class="release-counts">${counts.map(([label,count]) => `<div><dt>${label}</dt><dd>${text(count)}</dd></div>`).join('')}</dl>
      <p>${text(p.impact.consumer)}</p><p class="muted">${text(p.impact.family_count_note)}：${text(p.impact.target_families)}</p>
      ${workspaceTable(['变更','对象','字段'], p.changes.map(change => [text(change.action),text(change.name),text(change.field)]), '无内容变更。')}
      <div class="actions"><button type="button" class="button" id="confirmWorkspaceRelease">确认发布以上变更</button></div>
    </section>`;
    $('#confirmWorkspaceRelease').onclick=async()=>{const button=$('#confirmWorkspaceRelease');button.disabled=true;try{await dataApi('ops/release-apply',{method:'POST',body:JSON.stringify({release:body,mode,preview_token:p.preview_token})});selectedFacts.clear();await loadReview();$('#releasePreviewWorkspace').textContent='已发布；旧报告保留原样。';}catch(error){notice(error.message,true);button.disabled=false}};
  }catch(error){notice(error.message,true)}
}

let qualityStatus='open';
async function loadQuality(){
  const node=$('#qualityWorkspace');const summary=await dataApi('ops/governance-summary');const result=await dataApi('ops/records/alerts?'+new URLSearchParams({page:workspacePages.alerts,page_size:20,...(qualityStatus?{status:qualityStatus}:{})}));
  node.innerHTML = `<div class="data-filter"><label>处理状态<select id="qualityStatus"><option value="open">待处理</option><option value="resolved">已处理</option><option value="">全部</option></select></label></div><p class="muted">${text(summary.note)} · 待审核 ${text(summary.pending)} 条</p>` +
    workspaceTable(['治理问题','状态','发现时间','操作'], result.items.map(alert => [
      `<strong>${text(alert.title)}</strong>`,badge(alert.status),formatDate(alert.created_at),
      workspaceAction('诊断并处理','data-resolve-alert',alert.id)
    ]), '暂无待处理治理问题。');
  $('#qualityStatus').value=qualityStatus;$('#qualityStatus').onchange=event=>{qualityStatus=event.target.value;workspacePages.alerts=1;loadQuality()};
  node.querySelectorAll('[data-resolve-alert]').forEach(b=>b.onclick=()=>problemDialog(result.items.find(a=>a.id===b.dataset.resolveAlert)));
  pager(node,result,p=>{workspacePages.alerts=p;loadQuality()});
}
function renderQuality(){return loadQuality()}
async function problemDialog(alert){
  const opener = document.activeElement;
  const d=document.createElement('dialog');
  let values='';const ids=[alert.details.candidate_fact_id,...(alert.details.conflict_fact_ids || [])].filter(Boolean);
  for(const id of ids){try{const item=await dataApi(`facts/${id}/lineage`);values+=`<section class="list-item"><h3>${id===alert.details.candidate_fact_id?'新候选':'已有记录'}：${text(item.fact.entity_name)} · ${text(item.fact.field)}</h3>${factValueHtml(item.fact)}<button class="button small secondary" data-problem-fact="${id}">查看原始证据</button></section>`;}catch(error){values+='<p>关联记录读取失败，请稍后重试。</p>'}}
  d.innerHTML=`<h2>${text(alert.title)}</h2>${values}<p>冲突：核对原值及新值，修订或拆分口径后审核发布。结构变化：检查提取内容，调整规则后重治理并复验。</p>${alert.run_id?'<button class="button secondary" data-run>查看本次处理步骤</button>':''}${alert.status==='resolved'?`<p>处理结论：${text(alert.details.resolution_note||'已处理')}</p><p>处理时间：${formatDate(alert.resolved_at || alert.details.resolved_at)}</p>`:'<label>处理结论<textarea data-note></textarea></label><button class="button" data-done>提交处理结论</button>'}<button class="button secondary" data-close>关闭</button>`;
  workspaceDrawer(d, alert.title, opener);d.querySelectorAll('[data-problem-fact]').forEach(b=>b.onclick=()=>showLineage(b.dataset.problemFact));d.querySelector('[data-close]').onclick=()=>{d.close();d.remove()};if(alert.run_id)d.querySelector('[data-run]').onclick=()=>openRunDialog(alert.run_id);
  if(d.querySelector('[data-done]'))d.querySelector('[data-done]').onclick=async()=>{const note=d.querySelector('[data-note]').value;if(!note.trim())return dialogError(d,'请填写处理依据');try{await dataApi(`alerts/${alert.id}`,{method:'PATCH',body:JSON.stringify({status:'resolved',resolution_note:note})});d.close();d.remove();loadQuality()}catch(error){dialogError(d,error.message)}};
}

async function loadGapsWorkspace() {
  const node = $('#gapWorkspace');
  const result = await dataApi('ops/records/gaps?'+new URLSearchParams({page:workspacePages.gaps,page_size:20,status:'open'}));
  node.innerHTML = workspaceTable(['补数事项','区域','影响用户','优先级','操作'], result.items.map(gap => [
    `<strong>${text(gapType(gap.gap_type))}</strong><div class="muted">${text(gap.details.reason || '')}</div>`,
    text(gap.region),text(gap.affected_users),text(Math.round(gap.priority_score)),
    workspaceAction('处理任务','data-gap-task',gap.id)
  ]), '暂无待处理补数任务。');
  node.querySelectorAll('[data-gap-task]').forEach(button => {
    button.onclick = () => gapTaskDialog(result.items.find(gap => gap.id === button.dataset.gapTask));
  });
  pager(node,result,page=>{workspacePages.gaps=page;loadGapsWorkspace()});
}
function renderGaps(){return loadGapsWorkspace()}
function gapTaskDialog(gap){const d=document.createElement('dialog');d.innerHTML=`<h2>${text(gapType(gap.gap_type))}</h2><p>${text(gap.details.reason || '')}</p><label>负责人<input data-owner value="${text(gap.details.owner || '')}"></label><label>处理阶段<select data-stage><option value="working">处理中</option><option value="review">待审核</option><option value="publish">待发布</option><option value="verify">待消费验证</option><option value="blocked">暂时无法取得</option><option value="done">验证完成</option></select></label><label>关联已发布版本ID（完成时必填）<input data-release value="${text(gap.details.release_id || '')}"></label><label>处理说明及消费验证结果<textarea data-note>${text(gap.details.resolution_note || '')}</textarea></label><button class="button" data-save>保存进度</button><button class="button secondary" data-close>关闭</button>`;workspaceDrawer(d,'补数任务');d.querySelector('[data-stage]').value=gap.details.stage || 'working';d.querySelector('[data-close]').onclick=()=>{d.close();d.remove()};d.querySelector('[data-save]').onclick=async()=>{const stage=d.querySelector('[data-stage]').value;try{await dataApi(`gaps/${gap.id}`,{method:'PATCH',body:JSON.stringify({status:stage==='done'?'resolved':'open',owner:d.querySelector('[data-owner]').value,stage,resolution_note:d.querySelector('[data-note]').value,release_id:d.querySelector('[data-release]').value || null})});d.close();d.remove();loadGapsWorkspace()}catch(error){dialogError(d,error.message)}};}

async function loadBusinessDocuments() {
  const node = $('#businessDocsWorkspace');
  const result = await dataApi('ops/records/evidence?'+new URLSearchParams({page:workspacePages.evidence,page_size:20}));
  node.innerHTML = workspaceTable(['资料','采集时间','操作'], result.items.map(item => [
    `<strong>${text(item.title)}</strong>`,formatDate(item.captured_at),
    workspaceAction('查看资料','data-document-review',item.id)
  ]), '暂无业务资料。');
  node.querySelectorAll('[data-document-review]').forEach(button => {
    button.onclick = () => openMaterial(button.dataset.documentReview);
  });
  pager(node,result,page=>{workspacePages.evidence=page;loadBusinessDocuments()});
}
async function renderReleaseHistory(){const select=$('#releaseSelect'),previous=select.value;select.innerHTML=state.releases.map(r=>`<option value="${r.id}">${text(releaseLabel(r))} · ${text(r.name)}</option>`).join('');if(state.releases.some(r=>r.id===previous))select.value=previous;state.selectedReleaseId=select.value;await loadPublishedFacts();renderLegacyPublishedFacts();}
document.addEventListener('click',event=>{const b=event.target.closest('button');if(!b)return;if(b.dataset.captureTab){captureTab=b.dataset.captureTab;loadCapture().catch(error=>notice(error.message,true))}if(b.dataset.manualForm){manualForm=b.dataset.manualForm;loadCapture().catch(error=>notice(error.message,true))}});
load().catch(error=>notice(error.message,true));

async function loadSampleWorkspace(){
  const node=$('#samplePanels');node.innerHTML='<section class="panel"><h2>历史映射资料</h2><div class="workspace-tabs"><button class="workspace-tab" id="sampleLeadTab">收集线索</button><button class="workspace-tab" id="samplePairTab">匿名配对样本</button><button class="workspace-tab" id="sampleDatasetTab">数据集版本</button></div><div id="sampleBody"></div></section>';
  if (['admin', 'analyst'].includes(state.operatorRole)) {
    const button = document.createElement('button');
    button.type = 'button';
    button.id = 'sampleOutcomeTab';
    button.className = 'workspace-tab';
    button.textContent = '家庭回填';
    button.onclick = renderSampleOutcomes;
    node.querySelector('.workspace-tabs').append(button);
  }
  $('#sampleLeadTab').onclick=renderSampleLead;$('#samplePairTab').onclick=renderSamplePairs;$('#sampleDatasetTab').onclick=renderSampleDatasets;
  await renderSamplePairs();
}
function selectSampleTab(id){for(const key of ['sampleLeadTab','samplePairTab','sampleDatasetTab','sampleOutcomeTab'])$('#'+key)?.setAttribute('aria-pressed',String(key===id))}

function renderSampleOutcomes() {
  selectSampleTab('sampleOutcomeTab');
  const body = $('#sampleBody');
  body.innerHTML = `<p class="muted">核对实际中考成绩、模考和计分口径后，可将回填标记为留出评估样本。</p>
    <form class="data-filter"><label>中考届别<input name="year" type="number" min="2020" max="2100" placeholder="全部届别"></label>
    <label>状态<select name="status"><option value="">全部</option><option value="pending_review">待审核</option><option value="approved">已核验</option><option value="rejected">已驳回</option></select></label>
    <button class="button query">查询</button></form><div data-outcomes aria-live="polite"></div>`;
  const form = body.querySelector('form');
  const list = body.querySelector('[data-outcomes]');
  let latestRequest = 0;
  async function load(page, filters) {
    const currentRequest = ++latestRequest;
    try {
      const params = new URLSearchParams({page, ...filters});
      const result = await analysisApi('family-outcomes?' + params);
      if (!list.isConnected || currentRequest !== latestRequest) return;
      function position(rank, count) { return `${text(rank ?? '—')} / ${text(count ?? '—')}`; }
      list.innerHTML = workspaceTable(['初中／班型','届别','模考','模考年级排名','中考成绩','中考城六区排名','状态','操作'], result.items.map((row,index) => [
        `<strong>${text(row.junior_school)}</strong><div class="muted">${text(row.class_type_standard)}</div>`, text(row.cohort_year),
        `${text(row.assessment_stage)} · ${text(row.assessment_date)}<br>${position(row.mock_total_score, row.mock_full_mark)} 分`,
        position(row.grade_rank, row.grade_size), position(row.final_total_score, row.final_full_mark) + ' 分',
        position(row.final_city_rank, row.final_candidate_count), badge(['pending_review','approved','rejected'].includes(row.status) ? row.status : 'pending_review'),
        workspaceAction(row.status === 'pending_review' ? '核验' : '详情','data-outcome-review',index),
      ]), '暂无家庭回填记录。');
      list.querySelectorAll('[data-outcome-review]').forEach(button => {
        button.onclick = () => reviewFamilyOutcome(result.items[Number(button.dataset.outcomeReview)], button, () => load(page, filters));
      });
      pager(list, result, next => load(next, filters));
    } catch (error) {
      if (currentRequest === latestRequest) list.textContent = error.message;
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    load(1, Object.fromEntries([...new FormData(form)].filter(([,value]) => value)));
  };
  return load(1, {});
}

function reviewFamilyOutcome(row, opener, refresh) {
  const dialog = document.createElement('dialog');
  dialog.innerHTML = `<p>${text(row.junior_school)} · ${text(row.cohort_year)} 届 · ${text(row.assessment_stage)}</p>
    <p>模考 ${text(row.mock_total_score)} / ${text(row.mock_full_mark)} 分 · 中考 ${text(row.final_total_score)} / ${text(row.final_full_mark)} 分</p>
    <p class="muted">回填时间 ${text(formatDate(row.created_at))}</p>`;
  if (row.status !== 'pending_review') {
    dialog.innerHTML += `<p>${text(row.review_note)}</p>`;
    for (const identity of row.evidence_ids || []) {
      const button = document.createElement('button');
      button.className = 'button secondary';
      button.textContent = '查看脱敏核验资料';
      button.onclick = () => openMaterial(identity);
      dialog.append(button);
    }
    return workspaceDrawer(dialog,'回填详情',opener);
  }
  dialog.innerHTML += `<form class="form-stack"><label>结果<select name="decision"><option value="approved">通过</option><option value="rejected">驳回</option></select></label>
    <div data-outcome-evidence><label>核验资料<select name="evidence_id"><option value="">请选择脱敏原件</option></select></label></div>
    <label>核验说明<textarea name="note" required maxlength="1000" placeholder="记录核对依据，避免填写姓名或联系方式"></textarea></label><button class="button">保存核验</button></form>`;
  workspaceDrawer(dialog,'核验家庭回填',opener);
  const form = dialog.querySelector('form');
  attachEvidencePicker(form.elements.evidence_id);
  form.elements.decision.onchange = () => { form.querySelector('[data-outcome-evidence]').hidden = form.elements.decision.value === 'rejected'; };
  form.onsubmit = async event => {
    event.preventDefault();
    const payload = formData(form);
    if (!payload.note.trim()) return dialogError(dialog,'请填写核验说明');
    if (payload.decision === 'approved' && !payload.evidence_id) return dialogError(dialog,'请关联已核对的脱敏原件');
    const save = form.querySelector('button:last-of-type');
    save.disabled = true;
    try {
      await analysisApi(`family-outcomes/${encodeURIComponent(row.id)}/review`, {method:'POST',body:JSON.stringify({
        ...payload, evidence_id:payload.evidence_id || null, submitted_at:row.created_at,
      })});
      dialog.close();
      await refresh();
    } catch (error) { dialogError(dialog,error.message); }
    finally { save.disabled = false; }
  };
}
async function renderSampleLead(){
  selectSampleTab('sampleLeadTab');
  const body=$('#sampleBody');body.innerHTML=`<h3>先登记不完整线索</h3><p>适合社交帖子、截图转录或人工访谈。保留“约”“范围”和缺项，核实后再录成配对样本。这里不会直接进入预测。</p><form id="sampleLeadForm" class="form-stack"><label>标题<input name="title" required placeholder="学校 · 届别 · 阶段"></label><label>原文链接（有则填）<input name="url" type="url"></label><label>学校、班型、阶段、约数或范围、来源与待核实项<textarea name="excerpt" rows="7" required></textarea></label><button class="button">保存待核验线索</button></form><button class="button secondary" id="leadLibrary">查看业务资料目录</button>`;
  $('#leadLibrary').onclick=()=>document.querySelector('[data-view="businessDocs"]').click();
  $('#sampleLeadForm').onsubmit=async event=>{event.preventDefault();const form=event.currentTarget,value=formData(form);try{await dataApi('evidence',{method:'POST',body:JSON.stringify({...value,title:'历史映射线索｜'+value.title,url:value.url || null})});notice('线索已留存，请在业务资料目录核验；未进入模型');form.reset()}catch(error){notice(error.message,true)}};
}
let samplePage=1,sampleQuery="";
async function renderSamplePairs(){
  selectSampleTab('samplePairTab');
  const sampleResult=await analysisApi('sample-pages?'+new URLSearchParams({page:samplePage,query:sampleQuery}));if($('#samplePairTab')?.getAttribute('aria-pressed')!=='true')return;const samples=sampleResult.items;state.calibrationSamples=samples;
  const body=$('#sampleBody');body.innerHTML=`<div class="workspace-actions"><div><h3>模考—中考匿名配对</h3><p class="muted">审核后的样本可冻结为数据集。</p></div><button class="button" id="newPair">新增配对样本</button></div><div class="data-filter"><label>样本关键词<input id="sampleQuery" placeholder="初中或来源说明" value="${text(sampleQuery)}"></label><div class="actions"><button class="button query" id="sampleSearch">查询</button><button class="button text-action" id="sampleReset">重置</button></div></div><div id="pairRows"></div>`;
  $('#pairRows').innerHTML=workspaceTable(['学校／班型','届别／阶段','校内 → 区域排名','模考 → 中考','状态','操作'],samples.map(item=>[
    `<strong>${text(item.junior_school)}</strong><div class="muted">${text(item.class_type_raw || item.class_type_standard)}</div>`,
    `${text(item.cohort_year)} 届 · ${text(item.assessment_stage)}`,`${text(item.grade_rank ?? '待补')}/${text(item.grade_size ?? '待补')} → ${text(item.final_city_rank ?? '待补')}/${text(item.final_candidate_count || '待补')}`,
    `${text(item.mock_total_score ?? '待补')}/${text(item.mock_full_mark || '待补')} → ${text(item.final_total_score ?? '待补')}/${text(item.final_full_mark || '待补')}`,badge(item.status),workspaceAction(item.status==='pending_review'?'核对审核':'查看详情','data-pair-review',item.id)
  ]),'暂无配对样本，先收集线索或新增已取得的资料。');
  $('#sampleSearch').onclick=()=>{sampleQuery=$('#sampleQuery').value;samplePage=1;renderSamplePairs()};$('#sampleReset').onclick=()=>{$('#sampleQuery').value='';$('#sampleSearch').click()};pager($('#pairRows'),sampleResult,p=>{samplePage=p;renderSamplePairs()});
  $('#newPair').onclick=()=>{const d=document.createElement('dialog');d.innerHTML=`<h2>新增匿名配对样本</h2><form class="form-stack"><label>地区<input name="region" value="西安" required></label><label>初中学校<input name="junior_school" required></label><label>已核验初中层级（选填，同一口径统一名称）<input name="school_level" placeholder="需在来源说明写明分层依据"></label><label>学校班型原称<input name="class_type_raw"></label><label>班型标准类<select name="class_type_standard"><option>平行</option><option>重点</option><option>创新</option><option>未知</option></select></label><label>随机匿名关联键（同学生多次保持一致）<input name="anonymous_group" required></label><label>考试阶段<select name="assessment_stage"><option>一模</option><option>二模</option><option>三模</option><option>期中</option><option>期末</option><option>月考</option></select></label><label>考试日期<input name="assessment_date" type="date"></label><label>中考届别<input name="cohort_year" type="number" value="2025" required></label>${[['mock_total_score','模考总分'],['mock_full_mark','模考满分'],['grade_rank','模考年级排名'],['grade_size','模考年级人数'],['final_total_score','中考总分'],['final_full_mark','中考满分'],['final_city_rank','中考区域排名'],['final_candidate_count','中考区域人数']].map(([key,label])=>`<label>${label}<input name="${key}" type="number" step="any"  ></label>`).join('')}<label>原始证据<select name="evidence_id" required><option value="">请选择</option></select></label><label>来源与核验说明<textarea name="source_note" required></textarea></label><button class="button">提交待审核</button><button type="button" class="button secondary" data-close>取消</button></form>`;workspaceDrawer(d,'新增匿名配对样本',$('#newPair'));attachEvidencePicker(d.querySelector('select[name=evidence_id]'));d.querySelector('[data-close]').onclick=()=>d.close();d.querySelector('form').onsubmit=async event=>{event.preventDefault();const value=formData(event.currentTarget);for(const key of ['cohort_year','mock_total_score','mock_full_mark','grade_rank','grade_size','final_total_score','final_full_mark','final_city_rank','final_candidate_count'])value[key]=value[key]!==''?Number(value[key]):null;value.evidence_ids=[value.evidence_id];delete value.evidence_id;if(!value.assessment_date)value.assessment_date=null;try{await analysisApi('calibration-samples',{method:'POST',body:JSON.stringify(value)});d.close();d.remove();await renderSamplePairs()}catch(error){dialogError(d,error.message)}};};
  body.querySelectorAll('[data-pair-review]').forEach(button=>button.onclick=()=>{const sample=samples.find(s=>s.id===button.dataset.pairReview);const d=document.createElement('dialog');d.innerHTML=`<h2>核对样本</h2><p>${text(sample.junior_school)} · ${sample.cohort_year}届 · ${text(sample.source_note)}</p><p>确认同一个体、年度、地区、阶段、满分和来源；不要把转载算独立样本。</p>${sample.evidence_ids.map(id=>`<button class="button secondary" data-source="${id}">查看原始证据</button>`).join('')}${sample.status==='pending_review'?'<label>核验依据<textarea data-note></textarea></label><button class="button" data-approve>通过</button><button class="button danger" data-reject>驳回</button>':''}<button class="button secondary" data-close>关闭</button>`;workspaceDrawer(d,'核对样本',button);d.querySelectorAll('[data-source]').forEach(b=>b.onclick=()=>openMaterial(b.dataset.source));d.querySelector('[data-close]').onclick=()=>{d.close();d.remove()};for(const [key,decision] of [['approve','approved'],['reject','rejected']])if(d.querySelector('[data-'+key+']'))d.querySelector('[data-'+key+']').onclick=async()=>{const note=d.querySelector('[data-note]').value;if(!note.trim())return dialogError(d,'请填写核验依据');try{await analysisApi(`calibration-samples/${sample.id}/review`,{method:'POST',body:JSON.stringify({decision,note})});d.close();d.remove();await renderSamplePairs()}catch(error){dialogError(d,error.message)}};});
}
async function renderSampleDatasets(){
  selectSampleTab('sampleDatasetTab');
  const [sets,samples]=await Promise.all([analysisApi('calibration-datasets'),analysisApi('calibration-samples')]);
  if($('#sampleDatasetTab')?.getAttribute('aria-pressed')!=='true')return;
  const body=$('#sampleBody'),approved=samples.filter(sample=>sample.status==='approved');
  body.innerHTML='<div class="workspace-actions"><div><h3>数据集版本</h3><p class="muted">冻结已核验样本，按地区启用。</p></div><button type="button" class="button" id="newDataset">新建候选数据集</button></div><div id="datasetRows"></div>';
  $('#datasetRows').innerHTML=workspaceTable(['名称','区域','样本数','状态','创建时间','操作'],sets.map(set=>[`<strong>${text(set.name)}</strong>`,text(set.region),text(set.sample_count),badge(set.status),formatDate(set.created_at),workspaceAction('查看详情','data-dataset-id',set.id)]),'暂无数据集，请先核验匿名配对样本。');
  $('#newDataset').onclick=()=>{
    const dialog=document.createElement('dialog');
    dialog.innerHTML=`<form class="form-stack"><label>名称<input name="name" required></label><label>地区<input name="region" value="西安" required></label><div class="data-filter"><label>学校、地区、届别或阶段<input data-sample-filter placeholder="输入关键词"></label><button type="button" class="button query" data-select-visible>全选筛选结果</button><button type="button" class="button text-action" data-deselect-visible>取消筛选结果</button><button type="button" class="button text-action" data-clear-samples>清空</button></div><p data-sample-count class="muted">已选 0 条</p><fieldset class="sample-choices"><legend>已审核样本</legend>${approved.map(sample=>`<label class="sample-choice"><input type="checkbox" name="samples" value="${text(sample.id)}"><span>${text(sample.junior_school)} · ${text(sample.cohort_year)} · ${text(sample.assessment_stage)} · ${text(sample.region)}</span></label>`).join('')||'<p class="muted">暂无已审核样本。</p>'}</fieldset><label>数据范围与核验说明<textarea name="note" required></textarea></label><div class="actions"><button class="button" ${approved.length?'':'disabled'}>冻结为候选数据集</button></div></form>`;
    workspaceDrawer(dialog,'新建候选数据集',$('#newDataset'));
    const choices=[...dialog.querySelectorAll('.sample-choice')];
    const syncSelection=()=>{const ids=new Set(choices.filter(c=>c.querySelector('input').checked).map(c=>c.querySelector('input').value));const selected=approved.filter(item=>ids.has(item.id));const independent=new Set(selected.map(item=>item.cohort_year+'|'+(item.anonymous_group||item.id)));const score=selected.filter(item=>item.mock_total_score!=null&&item.final_total_score!=null&&item.mock_full_mark&&item.mock_full_mark===item.final_full_mark).length;const rank=selected.filter(item=>item.grade_rank&&item.grade_size&&item.final_city_rank&&item.final_candidate_count).length;dialog.querySelector('[data-sample-count]').textContent=`已选 ${selected.length} 条 · ${independent.size} 个独立学生 · 分数可用 ${score} 条 · 位次可用 ${rank} 条`};
    dialog.querySelector('[data-sample-filter]').oninput=e=>{choices.forEach(choice=>choice.hidden=!choice.textContent.includes(e.target.value.trim()))};
    dialog.querySelector('[data-select-visible]').onclick=()=>{choices.filter(c=>!c.hidden).forEach(c=>c.querySelector('input').checked=true);syncSelection()};dialog.querySelector('[data-deselect-visible]').onclick=()=>{choices.filter(c=>!c.hidden).forEach(c=>c.querySelector('input').checked=false);syncSelection()};dialog.querySelector('[data-clear-samples]').onclick=()=>{choices.forEach(c=>c.querySelector('input').checked=false);syncSelection()};choices.forEach(c=>c.querySelector('input').onchange=syncSelection);syncSelection();

    dialog.querySelector('form').onsubmit=async event=>{event.preventDefault();const form=event.currentTarget,value=formData(form),button=form.querySelector('button[type=submit],button:not([type])');delete value.samples;value.sample_ids=[...form.querySelectorAll('input[name="samples"]:checked')].map(input=>input.value);if(!value.sample_ids.length)return dialogError(dialog,'请选择已审核样本');button.disabled=true;try{await analysisApi('calibration-datasets',{method:'POST',body:JSON.stringify(value)});dialog.close();await renderSampleDatasets()}catch(error){dialogError(dialog,error.message);button.disabled=false}};
  };
  body.querySelectorAll('[data-dataset-id]').forEach(button=>button.onclick=()=>{
    const set=sets.find(item=>item.id===button.dataset.datasetId),dialog=document.createElement('dialog');
    dialog.innerHTML=`<p>${text(set.region)} · ${badge(set.status)} · ${text(set.sample_count)} 个样本 · ${text(set.independent_students??set.sample_count)} 个独立学生</p><p>分数可用 ${text(set.score_sample_count??0)} 条 · 位次可用 ${text(set.rank_sample_count??0)} 条</p><p>${text(set.note)}</p><details><summary>数据指纹</summary><pre class="technical-json">${text(set.content_hash)}</pre></details>${set.status!=='active'?'<label>启用依据<textarea data-note></textarea></label><button class="button" data-confirm>确认启用</button>':''}`;
    workspaceDrawer(dialog,set.name,button);
    const confirm=dialog.querySelector('[data-confirm]');if(confirm)confirm.onclick=async()=>{const note=dialog.querySelector('[data-note]').value.trim();if(!note)return dialogError(dialog,'请填写启用依据');confirm.disabled=true;try{await analysisApi(`calibration-datasets/${set.id}/activate`,{method:'POST',body:JSON.stringify({note})});dialog.close();await renderSampleDatasets()}catch(error){dialogError(dialog,error.message);confirm.disabled=false}};
  });
}
