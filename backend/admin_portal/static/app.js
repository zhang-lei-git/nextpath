const state = { sources: [], evidence: [], facts: [], releases: [], publishedFacts: [], users: [], models: [], validations: [], calibrationSamples: [], ingestions: [], collectionJobs: [], collectionRuns: [], alerts: [], governanceRules: [], gaps: [], selectedCollectionRun: null, activeStatus: "pending_review", activeAlertStatus: "open", activeGapStatus: "open", selectedReleaseId: "", selectedModelId: "" };
const opsBase = window.location.pathname.startsWith('/ops') ? '/ops' : '';
$('#loadOperationsHealth').addEventListener('click',async()=>{
  try {const h=await dataApi('operations-health');$('#operationsHealth').textContent=`调度器：${h.scheduler_status==='ok'?'正常':'心跳超时'}；待分析${h.analysis_pending}，失败${h.analysis_failed}，运行超时${h.analysis_stale}；磁盘可用${(h.disk_free_bytes/1024/1024/1024).toFixed(1)}GB；运营告警${h.open_alerts}条。`;}
  catch(error){notice(error.message,true)}
});
const roleSelect=document.createElement('label');roleSelect.innerHTML='操作角色<select name="role"><option value="collector">采集录入</option><option value="reviewer">核对审核</option><option value="publisher">版本发布</option><option value="analyst">模型维护</option><option value="viewer">只读</option><option value="admin">管理员</option></select>';$('#userForm').insertBefore(roleSelect,$('#userForm .actions'));
$('#loadAudit').addEventListener('click',async()=>{
  try { const rows=await api('audit');$('#auditList').innerHTML=workspaceTable(['操作者','方法','状态','路径','时间'],rows.map(row=>[text(row.actor),text(row.method),text(row.status),text(row.path),formatDate(row.created_at)]),'暂无操作记录。'); }
  catch(error){notice(error.message,true)}
});
const titles = { overview: "数据总览", data: "基础数据", sources: "数据来源", capture: "采集录入", review: "审核发布", quality: "质量治理", evidenceCalibration: "证据与校准", gaps: "数据缺口", models: "分析模型", users: "用户管理" };
function $(selector) { return document.querySelector(selector); }
function $$(selector) { return [...document.querySelectorAll(selector)]; }
$('#modelForm').noValidate = true;
const validationFields = document.createElement('label');
validationFields.innerHTML = '验证结论<select name="passed"><option value="false">未通过/仅登记</option><option value="true">通过，允许启用</option></select><small>通过须填写样本量和依据；不代表已取得跨届预测精度。</small>';
$('#validationForm').prepend(validationFields);
$('#pricingForm').addEventListener('submit',async event=>{event.preventDefault(); const values=formData(event.currentTarget); values.ocr_price_per_image=Number(values.ocr_price_per_image);try{await dataApi('service-pricing',{method:'POST',body:JSON.stringify(values)});notice('新计价版本已保存，后续调用按新价估算');await load()}catch(error){notice(error.message,true)}});

async function api(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (method !== "GET" && state.csrfToken && !headers["X-CSRF-Token"]) {
    headers["X-CSRF-Token"] = state.csrfToken;
  }
  const response = await fetch(`${opsBase}/api/${path}`, { ...options, headers });
  if (response.status === 401) {
    const hash = typeof window !== "undefined" && window.location && typeof window.location.hash === "string" ? window.location.hash : "";
    const safeHash = /^#evidence-calibration(?:\?.*)?$/.test(hash) ? hash : "";
    window.location.assign(opsBase + '/login' + safeHash);
    throw new Error("登录已失效");
  }
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "请求失败");
  return payload;
}
async function dataApi(path, options = {}) { return api(`data/${path}`, options); }
$('#refreshReplayRuns').addEventListener('click',async()=>{
  try {
    const runs=await api('analysis/runs');
    $('#replayRunSelect').innerHTML='<option value="">请选择分析记录</option>'+runs.filter(r=>r.artifact_available).map(r=>`<option value="${text(r.id)}">${formatDate(r.created_at)} · ${text(r.id.slice(0,8))}</option>`).join('');
  } catch(error){notice(error.message,true)}
});
$('#compareReplay').addEventListener('click',async()=>{
  if(!state.selectedModelId || !$('#replayRunSelect').value) return dialogError($('#modelDetail'),'请选择可重放的分析记录');
  $('#compareReplay').disabled=true;
  try {
    const result=await api(`analysis/models/${state.selectedModelId}/shadow-compare`,{method:'POST',body:JSON.stringify({analysis_run_id:$('#replayRunSelect').value})});
    $('#replayResult').innerHTML=`<p class="selection-note">${text(result.scope)} · 原记录重放${result.persisted_forecast_matches?'一致':'有差异'}</p>`+workspaceTable(['场景','原分数','候选分数','原位次','候选位次','变化'],result.rows.map(row=>[row.scenario==='current_snapshot'?'当前水平':'中考预估',text(row.before.total_range?.join('–')||'—'),text(row.after.total_range?.join('–')||'—'),text(row.before.estimated_rank_range?.join('–')||'—'),text(row.after.estimated_rank_range?.join('–')||'—'),row.changed?'有变化':'无变化']),'暂无比较结果。');
  } catch(error){dialogError($('#modelDetail'),error.message)} finally{$('#compareReplay').disabled=false}
});
function releaseLabel(release) {
  if (release.environment !== 'production') return '测试/回测';
  if (release.data_purpose === 'school_directory') return '学校基础资料';
  return release.usable_for_prediction && release.data_purpose === 'forecast' ? '生产预测' : '未启用';
}
async function analysisApi(path, options = {}) { return api(`analysis/${path}`, options); }
function notice(message, error = false) { const node = $("#notice"); node.textContent = message; node.className = `notice${error ? " error" : ""}`; setTimeout(() => node.classList.add("hidden"), 4200); }
function text(value) { return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#039;" }[char])); }
function factValueHtml(fact) {
  if (fact.field !== '录取参考线') {
    const labels={summary:'说明',count:'人数',kind:'统计类型',source:'来源',source_title:'来源标题',source_url:'来源链接',published_on:'发布日期',
      school_stage:'学段',short_name:'简称',level:'类型',ownership:'办学性质',district:'所在区',school_code:'学校代码',campus:'校区',
      classes:'班型',cohort_year:'毕业届别',statistical_scope:'统计对象',sample_size:'统计人数',first_tier_rate:'一本比例',six_hundred_rate:'600分比例',
      high_score_count:'高分人数',double_first_class_rate:'双一流比例',undergraduate_rate:'本科比例',note:'适用说明',address:'地址',boarding:'住宿',tuition:'收费',management:'管理',phone:'电话',website:'官网',
      plan:'统招生类计划',enrollment:'招生总计划',total_plan:'招生总计划',unified:'统招生类',featured_within_unified:'其中特色班',featured_quota:'其中特色班',directional_category:'定向生类',directional:'定向生类',previous_year_plan:'上年计划',total_full_mark:'总分满分',counted_subjects:'计分科目',points:'分段点',candidate_count:'参考人数',max_score:'满分',
      supporting_url:'补充来源',policy_status:'政策确认情况',chinese:'语文',math:'数学',english:'英语',physics:'物理',politics:'道德与法治',history:'历史',pe:'体育',score:'分数',rank:'位次'};
    const terms={existing_policy_pending_annual_confirmation:'按现行政策，待年度通知确认',registered:'报名人数',eligible:'具备报考资格人数',actual:'实际参考人数'};
    const display=(value,key)=> typeof value==='number'&&key.endsWith('_rate')?`${(value*100).toFixed(1)}%`:Array.isArray(value)?value.map(v=>display(v,key)).join('、'):value&&typeof value==='object'?Object.entries(value).map(([k,v])=>`${labels[k]||k}：${display(v,k)}`).join('；'):terms[value]||String(value??'');
    const entries=Object.entries(fact.value || {}).filter(([k,v])=>v!==null&&v!==''&&k!=='school_stage');
    const known=entries.filter(([k])=>labels[k]),extra=entries.filter(([k])=>!labels[k]);
    return `<dl>${known.map(([k,v])=>`<div><dt>${text(labels[k])}</dt><dd>${text(display(v,k))}</dd></div>`).join('')}</dl>`+(extra.length?`<details><summary>其他原始字段</summary><pre>${text(JSON.stringify(Object.fromEntries(extra),null,2))}</pre></details>`:'');
  }
  const value = fact.value || {}, scope = fact.scope || {};
  return `<strong>${text(value.score)}${value.full_mark ? ' / '+text(value.full_mark) : ''} 分</strong><p>${text(scope.campus || '校区未登记')} · ${text(scope.batch || '批次未登记')} · ${text(scope.admission_type || '招生方式未登记')}</p><p>${value.rank ? '资料排名：'+text(value.rank)+'（需核实）' : '未提供排名'} · 发布日期：${text(value.published_on || '未登记')}</p><p>${text(value.source || (fact.evidence_ids?.length ? '已关联证据，见原件与来源' : '未登记来源'))}</p>`;
}
function formatDate(value) {
  if(!value) return '-';
  const utc=typeof value==='string' && /^\d{4}-\d{2}-\d{2}T/.test(value) && !/(Z|[+-]\d\d:\d\d)$/.test(value) ? value+'Z' : value;
  return new Date(typeof utc==='number' ? utc*1000 : utc).toLocaleString('zh-CN',{hour12:false,timeZone:'Asia/Shanghai'});
}
function badge(status) { return `<span class="badge ${status}">${({pending_review:"待审核",approved:"已通过",rejected:"已拒绝",running:"运行中",normalized:"已治理",unchanged:"无变化",failed:"失败",active:"已启用",inactive:"未启用",candidate:"候选版本",archived:"已归档",paused:"已暂停",open:"待处理",resolved:"已处理",high:"高",medium:"中",low:"低"})[status] || status}</span>`; }
function collectionStatus(status) { return ({running:"运行中",pending_review:"待审核",normalized:"已治理",unchanged:"无变化",failed:"失败"})[status] || status; }
function triggerType(value) { return ({scheduled:"定时",manual:"手动",retry:"重试",reprocess:"重新治理"})[value] || value; }
function changeType(value) { return ({new:"首次采集",changed:"内容有变化",unchanged:"内容无变化"})[value] || value; }
function stepName(value) { return ({capture:"采集快照",extract:"提取内容",normalize:"治理标准化",public_admissions_extraction:"大模型核对",public_admissions_attachment_extraction:"附件逐页提取"})[value] || value; }
function gapType(value) { return ({annual_distribution:"年度分数位次曲线",scoring_scheme:"年度计分方案",policy:"中招政策",school_boundary:"高中录取边界",junior_school_mapping:"初中排名映射",class_type_mapping:"班型映射",assessment_calibration:"模考校准样本"})[value] || value; }
function modelType(value) { return ({position:"学生位置",annual_distribution:"年度分布",school_boundary:"学校边界",current_level:'当前水平',school_mapping:'校内映射',exam_scenarios:'中考发展预估',score_forecast:'中考分数校准'})[value] || value; }

async function load() {
  const [me]=await Promise.all([api('auth/me')]);
  state.operatorRole = me.role;
  state.csrfToken = me.csrf_token || "";
  $('#currentUser').textContent=me.username;
  const ecNav = document.querySelector('.nav-item[data-view="evidenceCalibration"]');
  if (ecNav) ecNav.hidden = me.role !== 'admin';
  if (typeof window.hasPendingEvidenceBookmarkletImport === 'function' && window.hasPendingEvidenceBookmarkletImport()) {
    const consumed = window.consumeEvidenceBookmarkletImport({ role: me.role });
    if (consumed && consumed.applied) { return; }
  }
  const active=document.querySelector('.nav-item.active')?.dataset.view || 'overview';
  if(typeof loadWorkspace==='function') { await loadWorkspace(active); return; }
}
async function loadPublishedFacts() { state.publishedFacts = state.selectedReleaseId ? await dataApi(`releases/${state.selectedReleaseId}/facts`) : []; }
async function loadValidations() { state.validations = state.selectedModelId ? await analysisApi(`models/${state.selectedModelId}/validations`) : []; }
function render() { renderOverview(); renderSources(); renderSelectors(); renderFacts(); renderPublishedFacts(); renderIngestions(); renderCollectionJobs(); renderCollectionRuns(); renderQuality(); renderGaps(); renderModels(); renderUsers(); }
function renderOverview() {
  let costNote = $('#costStatus');
  if (!costNote) { costNote=document.createElement('p'); costNote.id='costStatus'; $('#metrics').after(costNote); }
  costNote.textContent = state.usage?.unpriced_calls ? `有${state.usage.unpriced_calls}次调用尚未配置单价，当前合计不含这些费用；以供应商账单核对。` : '费用为已配置价格的估算，需与供应商账单核对。';
  const pending = state.facts.filter((fact) => fact.status === "pending_review").length;
  const openWork = state.alerts.filter((alert) => alert.status === "open").length + state.gaps.filter((gap) => gap.status === "open").length;
  const productionReleases = state.releases.filter((release) => release.environment === "production" && release.data_purpose === "forecast" && release.usable_for_prediction);
  $("#metrics").innerHTML = [["数据来源",state.sources.length,"已登记"],["待审核",pending,"暂未进入家长端"],["运营待办",openWork,"告警和补数任务"],["生产预测版本",productionReleases.length,"家长端可读取"],["外部调用",state.usage?.total_calls || 0,"OCR/模型累计次数"],["估算成本",(state.usage?.estimated_cost || 0).toFixed(4),"按当前价格版本"]].map(([label,value,note]) => `<div class="metric"><span>${label}</span><strong>${value}</strong><small>${note}</small></div>`).join("");
  $("#releaseList").innerHTML = state.releases.length ? state.releases.slice(0,5).map((release) => { const usable=release.environment === "production" && release.data_purpose === "forecast" && release.usable_for_prediction; return `<div class="list-item"><strong>${text(release.name)}</strong><p>${releaseLabel(release)} · ${text(release.region)} · ${release.reference_year} · ${release.fact_count} 条数据</p><p>${formatDate(release.published_at)}</p></div>`; }).join("") : '<div class="empty">还没有发布版本</div>';
  const pendingFacts = state.facts.filter((fact) => fact.status === "pending_review").slice(0,5);
  $("#pendingPreview").innerHTML = pendingFacts.length ? pendingFacts.map((fact) => `<div class="list-item"><strong>${text(fact.entity_name)} · ${text(fact.field)}</strong><p>${text(fact.fact_type)} · ${fact.reference_year} · ${badge(fact.status)}</p></div>`).join("") : '<div class="empty">没有待审核数据</div>';
}
let sourcePage=1,sourceQuery='',sourceType='',sourceStatus='';
function renderSources() {
  const types={official:'主管部门',school_official:'学校官方',media:'媒体',expert:'专家',parent:'家长',manual:'人工'};
  const node=$('#sourceList');
  const rows=state.sources.filter(source=>(!sourceQuery||source.name.includes(sourceQuery))&&(!sourceType||source.source_type===sourceType)&&(!sourceStatus||String(source.is_active)===sourceStatus));
  sourcePage=Math.min(sourcePage,Math.max(1,Math.ceil(rows.length/20)));
  $('#sourceCount').textContent=`${state.sources.length} 个来源`;
  node.innerHTML=`<div class="data-filter"><label>名称<input id="sourceQuery" value="${text(sourceQuery)}"></label><label>类型<select id="sourceType"><option value="">全部</option>${Object.entries(types).map(([key,label])=>`<option value="${key}">${label}</option>`).join('')}</select></label><label>状态<select id="sourceStatus"><option value="">全部</option><option value="true">启用</option><option value="false">停用</option></select></label><button class="button query" id="sourceSearch">查询</button><button class="button text-action" id="sourceReset">重置</button></div>`+workspaceTable(['来源名称','类型','可信度','状态','操作'],rows.slice((sourcePage-1)*20,sourcePage*20).map(source=>[
    `<strong>${text(source.name)}</strong>`,text(types[source.source_type]||source.source_type),text(source.reliability),badge(source.is_active?'active':'inactive'),workspaceAction('编辑','data-source-edit',source.id)+(source.homepage_url?`<a class="button text-action" href="${text(source.homepage_url)}" target="_blank" rel="noreferrer">原文</a>`:'')
  ]),'暂无符合条件的数据来源。');
  $('#sourceType').value=sourceType;$('#sourceStatus').value=sourceStatus;$('#sourceSearch').onclick=()=>{sourcePage=1;sourceQuery=$('#sourceQuery').value;sourceType=$('#sourceType').value;sourceStatus=$('#sourceStatus').value;renderSources()};$('#sourceReset').onclick=()=>{sourcePage=1;sourceQuery=sourceType=sourceStatus='';renderSources()};pager(node,{page:sourcePage,total:rows.length,page_size:20},page=>{sourcePage=page;renderSources()});
  node.querySelectorAll('[data-source-edit]').forEach(button=>button.onclick=async()=>{const source=state.sources.find(s=>s.id===button.dataset.sourceEdit);try{const refs=await dataApi('sources/'+source.id+'/references'),dialog=document.createElement('dialog');dialog.innerHTML=`<p class="selection-note">关联原件 ${refs.evidence} 份、采集任务 ${refs.jobs} 个、导入记录 ${refs.ingestions} 条</p><form class="form-stack"><label>名称<input name="name" value="${text(source.name)}" required></label><label>类型<select name="source_type">${Object.entries(types).map(([key,label])=>`<option value="${key}">${label}</option>`).join('')}</select></label><label>可信等级<select name="reliability"><option value="official">官方</option><option value="verified">已核验</option><option value="observation">待核验</option></select></label><label>主页或原文<input name="homepage_url" type="url" value="${text(source.homepage_url||'')}"></label><label>状态<select name="is_active"><option value="true">启用</option><option value="false">停用（暂停关联任务）</option></select></label><div class="dialog-actions"><button type="button" class="button secondary" data-close>取消</button>${Object.values(refs).some(Boolean)?'':'<button type="button" class="button danger" data-delete>删除空来源</button>'}<button class="button" type="submit">保存</button></div></form>`;workspaceDrawer(dialog,'维护数据来源',button);const form=dialog.querySelector('form');for(const key of ['source_type','reliability','is_active'])form.elements[key].value=String(source[key]);dialog.querySelector('[data-close]').onclick=()=>dialog.close();dialog.querySelector('[data-delete]')?.addEventListener('click',()=>{if(!window.confirm('确认删除该无引用来源？'))return;dataApi('sources/'+source.id,{method:'DELETE'}).then(()=>{dialog.close();load()}).catch(error=>dialogError(dialog,error.message))});form.onsubmit=async event=>{event.preventDefault();const body=formData(form);body.is_active=body.is_active==='true';body.homepage_url=body.homepage_url||null;try{await dataApi('sources/'+source.id,{method:'PATCH',body:JSON.stringify(body)});dialog.close();await load()}catch(error){dialogError(dialog,error.message)}}}catch(error){notice(error.message,true)}});
}
function renderSelectors() {
  $("#evidenceSource").innerHTML = `<option value="">请选择</option>${state.sources.map((source) => `<option value="${source.id}">${text(source.name)}</option>`).join("")}`;
  $("#documentSource").innerHTML = `<option value="">未指定来源</option>${state.sources.map((source) => `<option value="${source.id}">${text(source.name)}</option>`).join("")}`;
  $("#collectionSource").innerHTML = `<option value="">未指定来源</option>${state.sources.map((source) => `<option value="${source.id}">${text(source.name)}</option>`).join("")}`;
  $("#collectionRule").innerHTML = `<option value="">基础规则</option>${state.governanceRules.filter((rule) => rule.status === "active").map((rule) => `<option value="${text(rule.version)}">${text(rule.name)} · ${text(rule.version)}</option>`).join("")}`;
  $("#factEvidence").innerHTML = `<option value="">请选择</option>${state.evidence.map((item) => `<option value="${item.id}">${text(item.title)}${item.source_name ? `（${text(item.source_name)}）` : ""}</option>`).join("")}`;
  $("#releaseSelect").innerHTML = state.releases.map((release) => { const usable=release.environment === "production" && release.data_purpose === "forecast" && release.usable_for_prediction; return `<option value="${release.id}">${releaseLabel(release)} · ${text(release.name)} · ${release.fact_count} 条</option>`; }).join("");
  $("#releaseSelect").value = state.selectedReleaseId;
  const base = $('#baseReleaseSelect');
  const selected = base.value;
  base.innerHTML = '<option value="">新建完整版本（仅所选数据）</option>' + state.releases.map(release => `<option value="${release.id}">${text(release.name)} · ${text(release.environment)}</option>`).join('');
  base.value = selected;
}
function renderIngestions() {
  $("#ingestionCount").textContent = `${state.ingestions.length} 份`;
  $("#ingestionList").innerHTML = state.ingestions.length ? state.ingestions.map((item) => `<div class="list-item"><strong>${text(item.title)}</strong><p>${text(item.ingestion_type)} · ${text(item.status)} · ${formatDate(item.created_at)}</p>${item.extraction_text ? `<details><summary>查看提取文字</summary><pre style="white-space:pre-wrap;max-height:260px;overflow:auto">${text(item.extraction_text)}</pre></details>` : ''}${item.error_message ? `<p>${text(item.error_message)}</p>` : ""}<button class="button small secondary" data-prepare-ingestion="${item.id}">整理为录取数据</button></div>`).join("") : '<div class="empty">上传截图或文档后，查看提取文字，再整理提交审核</div>';
}

// Operate on the original material; no operator needs to hand-write JSON.
document.addEventListener('click', (event) => {
  const button = event.target.closest('[data-prepare-ingestion]');
  if (!button) return;
  const item = state.ingestions.find(row => row.id === button.dataset.prepareIngestion);
  if (!item) return;
  const form = $('#admissionImportForm');
  form.elements.title.value = item.title;
  form.elements.original_evidence_id.value = item.evidence_id || '';
  form.elements.excerpt.value = (item.extraction_text || '').slice(0, 4000);
  form.elements.source_url.value = item.source_url || '';
  $('#submitAdmissions').disabled = true;
  $('#admissionPreview').textContent = '资料已带入。请将学校、分数、排名、校区和代码整理成表后粘贴，并核对年度及招生单元。';
  form.scrollIntoView({behavior:'smooth', block:'start'});
});
let admissionPreviewBody = null;
$('#quickMaterialForm').addEventListener('submit', async event => {
  event.preventDefault();
  const form=event.currentTarget, button=form.querySelector('button'), values=formData(form);
  if (!values.url && !values.content.trim()) { notice('请粘贴链接或正文，也可以在下方上传文件',true); return }
  button.disabled=true; $('#quickMaterialStatus').textContent='正在保存资料…';
  try {
    if (values.content.trim()) {
      const payload=new FormData(); payload.append('title',values.title);
      payload.append('file',new Blob([values.url+'\n'+values.content],{type:'text/plain'}),'article.txt');
      const response=await fetch(opsBase+'/api/data/ingestions/documents',{method:'POST',body:payload});
      if (!response.ok) throw new Error('正文保存失败，请重试');
    } else {
      const job=await dataApi('collection-jobs',{method:'POST',body:JSON.stringify({name:values.title,target_url:values.url,interval_minutes:1440,is_active:false,timeout_seconds:15})});
      $('#quickMaterialStatus').textContent='链接已保存，正在尝试读取正文…';
      await dataApi(`collection-jobs/${job.id}/run`,{method:'POST'});
    }
    form.reset(); $('#quickMaterialStatus').textContent='资料已保存，在“待治理资料”查看文字并继续整理。'; await load();
  } catch(error) { $('#quickMaterialStatus').textContent='未完成提取：'+error.message+'。可保留链接并粘贴正文后重试；受限公众号不保证能自动读取。'; }
  finally { button.disabled=false; }
});
$('#admissionImportForm').addEventListener('input', () => {
  admissionPreviewBody = null;
  $('#submitAdmissions').disabled = true;
});
$('#previewAdmissions').addEventListener('click', () => {
  const form = $('#admissionImportForm');
  if (!form.reportValidity()) return;
  try {
    const body = formData(form);
    body.evidence_ids = body.original_evidence_id ? [body.original_evidence_id] : [];
    delete body.original_evidence_id;
    body.reference_year = Number(body.reference_year);
    const rows = parseAdmissionRows($('#admissionRows').value, Number(body.full_mark));
    delete body.full_mark;
    body.rows = rows.map(row => ({...row, batch:body.batch, admission_type:body.admission_type}));
    delete body.batch; delete body.admission_type;
    if (!body.source_url) delete body.source_url;
    admissionPreviewBody = body;
    $('#admissionPreview').innerHTML = `<p>共 ${rows.length} 所 · ${text(body.reference_year)}年 · ${text(form.elements.region.selectedOptions[0].text)} · 待核实资料，不直接发布</p>` + rows.map(row => `<div class="list-item"><strong>${text(row.school)} · ${text(row.campus)}</strong><p>${row.score}/${row.full_mark}分 · ${row.rank === null ? '未提供排名' : '资料声称第'+row.rank+'名'} · ${text(form.elements.batch.value)} · ${text(form.elements.admission_type.value)}</p></div>`).join('');
    $('#submitAdmissions').disabled = false;
  } catch(error) { admissionPreviewBody = null; $('#submitAdmissions').disabled = true; notice(error.message,true); }
});
$('#admissionImportForm').addEventListener('submit', async event => {
  event.preventDefault();
  if (!admissionPreviewBody) return;
  $('#submitAdmissions').disabled = true;
  try {
    const result = await dataApi('admissions/import', {method:'POST',body:JSON.stringify(admissionPreviewBody)});
    admissionPreviewBody = null;
    $('#admissionImportForm').reset();
    $('#admissionPreview').textContent = `已提交 ${result.length} 条待审核数据。到“审核发布”核对来源和已有记录后，再决定是否发布。`;
    notice('已提交审核，线上数据未变更'); await load();
  } catch(error) { notice(error.message,true); $('#submitAdmissions').disabled = false; }
});
let jobPage=1,jobQuery='',jobStatus='current',jobResult='';
function renderCollectionJobs() {
  const rows=state.collectionJobs.filter(j=>(!jobResult||j.last_status===jobResult)&&(!jobQuery||j.name.includes(jobQuery))&&(jobStatus==='all'||(jobStatus==='archived'?j.archived:!j.archived&&(jobStatus==='current'||String(j.is_active)===jobStatus))));jobPage=Math.min(jobPage,Math.max(1,Math.ceil(rows.length/20)));
  $("#collectionCount").textContent = `${state.collectionJobs.length} 个`;
  $('#collectionList').innerHTML=`<div class="data-filter"><label>任务名称<input id="jobQuery" value="${text(jobQuery)}"></label><label>状态<select id="jobStatus"><option value="current">日常任务</option><option value="true">启用</option><option value="false">暂停</option><option value="archived">已归档</option><option value="all">全部</option></select></label><label>执行结果<select id="jobResult"><option value="">全部</option><option value="failed">失败</option><option value="pending_review">待审核</option><option value="normalized">已治理</option><option value="unchanged">无变化</option></select></label><button class="button query" id="jobSearch">查询</button><button class="button text-action" id="jobReset">重置</button></div>`+workspaceTable(['采集任务','状态／频率','最近执行','操作'],rows.slice((jobPage-1)*20,jobPage*20).map(job=>[
    `<strong>${text(job.name)}</strong><p class="muted">${text(job.target_url)}</p><span class="muted">${text(job.governance_rule_version || '基础规则')}</span>`,
    `${badge(job.archived?'archived':job.is_active?'active':'paused')}<div class="muted">每 ${text(job.interval_minutes)} 分钟</div>`,
    `${text(job.last_status?collectionStatus(job.last_status):'尚未运行')}<div class="muted">${text(job.last_message || '')}</div>`,
    `<div class="actions" ${job.archived?'hidden':''}><button class="button text-action" data-run-collection="${text(job.id)}">立即采集</button><button class="button text-action" data-edit-job="${text(job.id)}">编辑</button><button class="button secondary" data-toggle-job="${text(job.id)}" data-active="${job.is_active}">${job.is_active?'暂停':'启用'}</button><button class="button danger" data-remove-job="${text(job.id)}">删除/归档</button></div>`
  ]),'还没有采集任务');
  $('#jobStatus').value=jobStatus;$('#jobResult').value=jobResult;$('#jobSearch').onclick=()=>{jobQuery=$('#jobQuery').value;jobStatus=$('#jobStatus').value;jobResult=$('#jobResult').value;jobPage=1;renderCollectionJobs()};$('#jobReset').onclick=()=>{jobQuery='';jobStatus='current';jobResult='';jobPage=1;renderCollectionJobs()};pager($('#collectionList'),{page:jobPage,total:rows.length,page_size:20},page=>{jobPage=page;renderCollectionJobs()});
  $$('[data-remove-job]').forEach(button=>button.onclick=async()=>{const job=state.collectionJobs.find(j=>j.id===button.dataset.removeJob);if(!window.confirm(`处理 ${job.name}？无运行历史的任务将删除，有历史的任务将归档。`))return;try{const result=await dataApi('collection-jobs/'+job.id,{method:'DELETE'});notice(result.archived?'任务已归档，历史保留':'任务已删除');await load()}catch(error){notice(error.message,true)}});
  $$("[data-run-collection]").forEach((button) => button.addEventListener("click", () => runCollection(button.dataset.runCollection)));
  $$("[data-edit-job]").forEach((button) => button.addEventListener("click", () => editCollectionJob(button.dataset.editJob)));
  $$("[data-toggle-job]").forEach((button) => button.addEventListener("click", () => toggleCollectionJob(button.dataset.toggleJob, button.dataset.active === "true")));
}
function renderCollectionRuns() {
  const jobNames = Object.fromEntries(state.collectionJobs.map((job) => [job.id, job.name]));
  $("#collectionRunCount").textContent = `${state.collectionRuns.length} 次`;
  $("#collectionRunList").innerHTML = state.collectionRuns.length ? state.collectionRuns.slice(0,20).map((run) => `<div class="run-row"><div><strong>${text(jobNames[run.job_id] || "采集任务")}</strong><p>${triggerType(run.trigger_type)} · ${formatDate(run.started_at || run.created_at)} · ${run.changed_count ? "发现变化" : "未发现变化"}</p></div><div class="run-status">${badge(run.status)}<button class="button small secondary" data-run-detail="${run.id}">查看日志</button></div></div>`).join("") : '<div class="empty">采集任务运行后，这里会显示完整记录</div>';
  $$("[data-run-detail]").forEach((button) => button.addEventListener("click", () => showCollectionRun(button.dataset.runDetail)));
  renderCollectionRunDetail();
}
function renderCollectionRunDetail() {
  const detail = state.selectedCollectionRun;
  const node = $("#collectionRunDetail");
  if (!detail) { node.innerHTML = '<div class="empty compact">选择一条运行记录查看采集和治理步骤</div>'; return; }
  const snapshots = detail.snapshots.map((snapshot) => {
    const summary = snapshot.diff_summary || {};
    const attachments = summary.attachments || [];
    const diff = summary.text_diff || {};
    const attachmentList = attachments.length ? `<div class="attachment-list">${attachments.map((item)=>`<p>${item.error ? "未保存" : "已保存"} · ${text(item.url)}${item.size ? ` · ${Math.ceil(item.size/1024)}KB` : ""}${item.error ? ` · ${text(item.error)}` : ""}</p>`).join("")}</div>` : "";
    const textChanges = diff.similarity === null || diff.similarity === undefined ? "" : `<div class="change-summary"><strong>正文变化 · 相似度 ${Math.round(diff.similarity * 100)}%</strong>${diff.added?.length ? `<div class="change-group added"><span>新增 ${diff.added_count} 处</span>${diff.added.map((item) => `<p>${text(item)}</p>`).join("")}</div>` : ""}${diff.removed?.length ? `<div class="change-group removed"><span>删除 ${diff.removed_count} 处</span>${diff.removed.map((item) => `<p>${text(item)}</p>`).join("")}</div>` : ""}</div>`;
    return `<div class="detail-block"><strong>原始快照 · ${text(changeType(snapshot.change_type))}</strong><p>${text(snapshot.final_url || snapshot.source_url)}</p><dl><div><dt>响应状态</dt><dd>${snapshot.response_status ?? "-"}</dd></div><div><dt>内容哈希</dt><dd class="mono">${text(snapshot.content_hash || "-")}</dd></div><div><dt>结构变化</dt><dd>${summary.structure_changed ? "有" : "无"}</dd></div><div><dt>附件</dt><dd>${attachments.length} 个</dd></div></dl>${textChanges}${attachmentList}</div>`;
  }).join("");
  const steps = detail.steps.map((step) => `<div class="step-row"><span class="step-dot ${step.status}"></span><div><strong>${text(stepName(step.step_name))}</strong><p>${formatDate(step.started_at)} · ${step.status === "succeeded" ? "完成" : "失败"}${step.processor_version ? ` · ${text(step.processor_version)}` : ""}</p>${step.error_message ? `<p class="error-text">${text(step.error_message)}</p>` : ""}</div></div>`).join("");
  const retryButton = detail.status === "failed" ? `<button class="button small" id="retryRun">重试</button>` : "";
  const reprocessButton = detail.snapshots.length ? `<button class="button small secondary" id="reprocessRun">重新治理</button>` : "";
  node.innerHTML = `<div class="detail-head"><div><strong>${collectionStatus(detail.status)}</strong><p>${triggerType(detail.trigger_type)}触发 · ${formatDate(detail.started_at)} 至 ${formatDate(detail.finished_at)}</p></div><button class="icon-button" id="closeRunDetail" aria-label="关闭详情" title="关闭详情">×</button></div>${detail.error_message ? `<p class="error-text">${text(detail.error_message)}</p>` : ""}<div class="actions detail-actions">${retryButton}${reprocessButton}</div>${snapshots}<div class="step-list">${steps || '<div class="empty compact">暂无处理步骤</div>'}</div>`;
  $("#closeRunDetail").addEventListener("click", () => { state.selectedCollectionRun = null; renderCollectionRunDetail(); });
  $("#retryRun")?.addEventListener("click", () => retryCollectionRun(detail.id));
  $("#reprocessRun")?.addEventListener("click", () => reprocessCollectionRun(detail.id));
}
function renderLegacyFacts() {
  const visible = state.facts.filter((fact) => fact.status === state.activeStatus);
  $("#factList").innerHTML = visible.length ? visible.map((fact) => { const conflicts=fact.scope?.conflict_fact_ids || []; return `<article class="fact-row${conflicts.length ? " has-conflict" : ""}"><div class="fact-top">${state.activeStatus === "approved" ? `<input class="release-check" type="checkbox" value="${fact.id}" aria-label="选择 ${text(fact.entity_name)}">` : ""}<div class="fact-main"><div class="fact-title">${text(fact.entity_name)} · ${text(fact.field)} ${badge(fact.status)}${conflicts.length ? '<span class="badge high">有冲突</span>' : ""}</div><div class="fact-meta">${text(fact.fact_type)} · ${text(fact.region)} · ${fact.reference_year} · ${text(fact.confidence)}</div><div class="fact-value">${factValueHtml(fact)}</div>${conflicts.length ? `<div class="conflict-note">发现 ${conflicts.length} 条同对象、同年度、同字段但内容不同的数据，请核对后再审核。</div>` : ""}<div class="actions"><button class="button small secondary" data-lineage="${fact.id}">查看追溯</button>${fact.status === "pending_review" ? `<button class="button small" data-review="approved" data-id="${fact.id}">通过</button><button class="button small danger" data-review="rejected" data-id="${fact.id}">拒绝</button>` : ""}</div>${fact.status !== "pending_review" && fact.review_note ? `<div class="fact-meta">审核说明：${text(fact.review_note)}</div>` : ""}</div></div></article>`; }).join("") : '<div class="empty">当前没有这类数据</div>';
  $$("[data-review]").forEach((button) => button.addEventListener("click", () => reviewFact(button.dataset.id, button.dataset.review)));
  $$('#factList .fact-row').forEach((row, index) => {
    const fact = visible[index];
    if (fact.status !== 'pending_review') return;
    const button = document.createElement('button');
    button.className = 'button small secondary'; button.textContent = '核对并修改';
    button.addEventListener('click', () => editCandidate(fact));
    row.querySelector('.actions').prepend(button);
    if (fact.evidence_ids.length) {
      const link = document.createElement('a'); link.textContent = '原始附件'; link.className = 'button small secondary';
      link.href = `${opsBase}/api/data/evidence/${fact.evidence_ids[0]}/file`; link.target = '_blank';
      row.querySelector('.actions').appendChild(link);
    }
  });
  $$("#factList [data-lineage]").forEach((button) => button.addEventListener("click", () => showLineage(button.dataset.lineage)));
  $$(".release-check").forEach((checkbox) => checkbox.addEventListener("change", updateReleaseSelection)); updateReleaseSelection();
}
let publishedPage=1;
function renderLegacyPublishedFacts() {
  const query=$('#dataSearch').value.trim().toLowerCase(),type=$('#dataType').value;
  const visible=state.publishedFacts.filter(fact=>(type==='all'||fact.fact_type===type)&&(!query||`${fact.entity_name} ${fact.field} ${JSON.stringify(fact.value)}`.toLowerCase().includes(query)));
  const node=$('#publishedFactList'),pageSize=20;
  publishedPage=Math.min(publishedPage,Math.max(1,Math.ceil(visible.length/pageSize)));
  node.innerHTML=workspaceTable(['对象／字段','区域','年度','状态','操作'],visible.slice((publishedPage-1)*pageSize,publishedPage*pageSize).map(fact=>[ `<strong>${text(fact.entity_name)}</strong><div class="muted">${text(fact.field)}</div>`,text(fact.region),text(fact.reference_year),badge('approved'),workspaceAction('查看详情','data-published-fact',fact.id)]),'没有符合条件的已发布数据。');
  pager(node,{page:publishedPage,total:visible.length,page_size:pageSize},page=>{publishedPage=page;renderLegacyPublishedFacts()});
  node.querySelectorAll('[data-published-fact]').forEach(button=>button.onclick=()=>{const fact=visible.find(item=>item.id===button.dataset.publishedFact);const dialog=document.createElement('dialog');dialog.innerHTML=`<p class="muted">${text(fact.region)} · ${text(fact.reference_year)}</p>${factValueHtml(fact)}<button class="button text-action" data-lineage>查看追溯 ›</button>`;workspaceDrawer(dialog,fact.entity_name+' · '+fact.field,button);dialog.querySelector('[data-lineage]').onclick=()=>showLineage(fact.id)});
}
$('#publishedReset').onclick=()=>{$('#dataSearch').value='';$('#dataType').value='all';publishedPage=1;renderLegacyPublishedFacts()};
$('#restoreRelease').onclick=()=>{const id=state.selectedReleaseId,release=state.releases.find(r=>r.id===id);if(!release)return;const dialog=document.createElement('dialog');dialog.innerHTML=`<h2>恢复所选版本</h2><p>${text(release.name)} · ${text(releaseLabel(release))}</p><p>恢复将创建新的发布版本，历史版本继续保留。</p><div class="actions"><button type="button" class="button" data-confirm>确认恢复</button><button type="button" class="button secondary" data-close>取消</button></div>`;document.body.appendChild(dialog);dialog.showModal();dialog.querySelector('[data-close]').onclick=()=>dialog.close();dialog.addEventListener('close',()=>dialog.remove());dialog.querySelector('[data-confirm]').onclick=async event=>{event.currentTarget.disabled=true;try{await dataApi(`releases/${id}/restore`,{method:'POST'});dialog.close();notice('已创建恢复版本');await load()}catch(error){dialogError(dialog,error.message);event.currentTarget.disabled=false}}};
function renderPublishedFacts(){return renderLegacyPublishedFacts()}
function renderFacts(){return typeof loadReview==='function'?loadReview():undefined}
function renderQuality(){return typeof loadQuality==='function'?loadQuality():undefined}
function renderGaps(){return typeof loadGapsWorkspace==='function'?loadGapsWorkspace():undefined}
function renderLegacyQuality() {
  const visibleAlerts = state.alerts.filter((alert) => alert.status === state.activeAlertStatus);
  $("#alertList").innerHTML = visibleAlerts.length ? visibleAlerts.map((alert) => `<div class="list-item alert-item ${text(alert.severity)}"><div class="item-title-row"><strong>${text(alert.title)}</strong><div>${badge(alert.severity)} ${badge(alert.status)}</div></div><p>${formatDate(alert.created_at)}</p><p>${text(alert.details.region || "")} ${alert.details.reference_year || ""}</p><div class="actions"><button class="button small secondary" data-alert-id="${alert.id}" data-alert-next="${alert.status === "open" ? "resolved" : "open"}">${alert.status === "open" ? "标记已处理" : "重新打开"}</button>${alert.run_id ? `<button class="button small secondary" data-alert-run="${alert.run_id}">查看采集记录</button>` : ""}</div></div>`).join("") : `<div class="empty">${state.activeAlertStatus === "open" ? "当前没有待处理事项" : "还没有已处理事项"}</div>`;
  renderGovernanceRules();
  $$('[data-alert-id]').forEach((button) => button.addEventListener("click", () => updateAlert(button.dataset.alertId, button.dataset.alertNext)));
  $$('[data-alert-run]').forEach((button) => button.addEventListener("click", async () => { await showCollectionRun(button.dataset.alertRun); document.querySelector('[data-view="capture"]').click(); }));
}
let rulePage=1;
function renderGovernanceRules(){
  const rules=state.governanceRules,node=$('#governanceRuleList'),pageSize=20;
  rulePage=Math.min(rulePage,Math.max(1,Math.ceil(rules.length/pageSize)));
  $('#governanceRuleCount').textContent=`${rules.length} 个版本`;
  node.innerHTML=workspaceTable(['名称／版本','状态','字段别名','实体别名','创建时间','操作'],rules.slice((rulePage-1)*pageSize,rulePage*pageSize).map(rule=>[`<strong>${text(rule.name)}</strong><div class="muted">${text(rule.version)}</div>`,badge(rule.status),text(Object.keys(rule.rules.field_aliases||{}).length),text(Object.keys(rule.rules.entity_aliases||{}).length),formatDate(rule.created_at),workspaceAction('查看详情','data-rule-id',rule.id||rule.version)]),'暂无规则版本。');
  pager(node,{page:rulePage,total:rules.length,page_size:pageSize},page=>{rulePage=page;renderGovernanceRules()});
  node.querySelectorAll('[data-rule-id]').forEach(button=>button.onclick=()=>{const rule=rules.find(item=>(item.id||item.version)===button.dataset.ruleId);const dialog=document.createElement('dialog');dialog.innerHTML=`<p>${text(rule.version)} · ${badge(rule.status)}</p><p class="muted">${formatDate(rule.created_at)} · ${text(rule.created_by)}</p><h3>规则内容</h3><pre class="technical-json">${text(JSON.stringify(rule.rules,null,2))}</pre>`;workspaceDrawer(dialog,rule.name,button)});
}
function renderLegacyGaps() {
  const visible = state.gaps.filter((gap) => gap.status === state.activeGapStatus);
  $("#gapList").innerHTML = visible.length ? visible.map((gap) => `<div class="list-item gap-item"><div class="item-title-row"><strong>${text(gapType(gap.gap_type))}</strong><span class="priority-score">${Math.round(gap.priority_score)}</span></div><p>${text(gap.region)}${gap.junior_school ? ` · ${text(gap.junior_school)}` : ""}${gap.class_type_standard ? ` · ${text(gap.class_type_standard)}` : ""}${gap.assessment_stage ? ` · ${text(gap.assessment_stage)}` : ""}</p><p>影响 ${gap.affected_users} 位用户${gap.details.target_school ? ` · 目标 ${text(gap.details.target_school)}` : ""}</p>${gap.details.reason ? `<p>${text(gap.details.reason)}</p>` : ""}<div class="actions"><button class="button small secondary" data-gap-id="${gap.id}" data-gap-next="${gap.status === "open" ? "resolved" : "open"}">${gap.status === "open" ? "标记完成" : "重新打开"}</button></div></div>`).join("") : `<div class="empty">${state.activeGapStatus === "open" ? "当前没有待补数据" : "还没有已完成任务"}</div>`;
  $$('[data-gap-id]').forEach((button) => button.addEventListener("click", () => updateGap(button.dataset.gapId, button.dataset.gapNext)));
}
function renderUsers() {
  const roles={admin:'管理员',collector:'采集录入',reviewer:'核对审核',publisher:'版本发布',analyst:'模型维护',viewer:'只读'};
  $('#userList').innerHTML=workspaceTable(['用户名','角色','状态','创建时间','最近修改','操作'],state.users.map(user=>[
    `<strong>${text(user.username)}</strong>`,text(roles[user.role]||user.role),badge(user.is_active?'active':'inactive'),formatDate(user.created_at),formatDate(user.updated_at),workspaceAction('维护','data-user-edit',user.id)+`<button class="button secondary" data-reset-user="${text(user.id)}" data-name="${text(user.username)}">重置密码</button>`
  ]),'还没有运营用户');
  $$('[data-reset-user]').forEach(button=>button.addEventListener('click',()=>resetPassword(button.dataset.resetUser,button.dataset.name)));
  $$('[data-user-edit]').forEach(button=>button.onclick=()=>{const user=state.users.find(row=>String(row.id)===button.dataset.userEdit),d=document.createElement('dialog');d.className='short-confirm';d.innerHTML=`<h2>维护账号 · ${text(user.username)}</h2><form class="form-stack"><label>角色<select name="role">${Object.entries(roles).map(([key,label])=>`<option value="${key}">${label}</option>`).join('')}</select></label><label>状态<select name="is_active"><option value="true">启用</option><option value="false">停用</option></select></label><div class="dialog-actions"><button type="button" class="button secondary" data-close>取消</button><button class="button">保存</button></div></form>`;document.body.appendChild(d);d.showModal();d.addEventListener('close',()=>d.remove());const form=d.querySelector('form');form.elements.role.value=user.role;form.elements.is_active.value=String(Boolean(user.is_active));d.querySelector('[data-close]').onclick=()=>d.close();form.onsubmit=async e=>{e.preventDefault();const body=formData(form);body.is_active=body.is_active==='true';try{await api('users/'+user.id,{method:'PATCH',body:JSON.stringify(body)});d.close();await load()}catch(error){dialogError(d,error.message)}}});
}
function renderModels() {
  const region=$('#modelRegionSelect').value,status=$('#modelStatusSelect').value;
  const models=state.models.filter(m=>m.analysis_type===activeModelType&&(!region||m.region===region)&&(!status||m.status===status));
  $('#modelPurpose').textContent=modelSpecs[activeModelType];
  const node=$('#modelList'), pageSize=20;
  modelPage=Math.min(modelPage,Math.max(1,Math.ceil(models.length/pageSize)));
  node.innerHTML=workspaceTable(['模型版本','区域','状态','创建时间','操作'],models.slice((modelPage-1)*pageSize,modelPage*pageSize).map(item=>[
    `<strong>${text(item.name)}</strong><div class="muted">${text(item.version)}</div>`,text(item.region),badge(item.status),formatDate(item.created_at),workspaceAction('查看详情','data-model-id',item.id)
  ]),'暂无符合条件的模型版本，请调整筛选。');
  pager(node,{page:modelPage,total:models.length,page_size:pageSize},page=>{modelPage=page;renderModels()});
  node.querySelectorAll('[data-model-id]').forEach(button=>button.onclick=async()=>{
    state.selectedModelId=button.dataset.modelId;
    try{await loadValidations();renderModelDetail();showModelTab('parameters');$('#replayResult').replaceChildren();$('#replayRunSelect').value='';$('#modelDetail').showModal();}catch(error){notice(error.message,true)}
  });
}
const modelParameterLabels={current_history_decay:'近期成绩衰减系数',rank_channel_min_samples:'排名通道最少样本数',rank_channel_calibrated_uncertainty_pp:'校准后排名不确定性（百分点）',paired_score_min_samples:'分数校准最少配对样本数',score_projection_trend_weight:'历史趋势权重',score_projection_max_trend_points:'趋势最大调整分',score_projection_range_points:'预测区间半宽（分）',score_projection_reference_days:'预测参考天数',score_projection_min_time_factor:'最小时间系数',candidate_count_multiplier:'考生人数倍率',target_score_shift:'目标分数调整',rank_interval_ratio:'位次区间比例',minimum_rank_interval:'最小位次区间'};
function syncModelField(key,value){
  try{const parameters=JSON.parse($('#modelParametersJson').value||'{}');if(value==='')delete parameters[key];else parameters[key]=Number(value);$('#modelParametersJson').value=JSON.stringify(parameters,null,2)}catch(error){dialogError($('#modelDetail'),'请先修正完整参数 JSON')}
}
function renderStructuredParameters(model){
  const node=$('#structuredModelFields');
  const entries=Object.entries(model.parameters).filter(([key,value])=>typeof value==='number'&&modelParameterLabels[key]);
  node.innerHTML=entries.map(([key,value])=>`<label>${text(modelParameterLabels[key])}<input type="number" step="any" data-model-param="${text(key)}" value="${text(value)}"></label>`).join('')||'<p class="muted">此版本的参数可在下方展开查看与编辑。</p>';
  node.querySelectorAll('[data-model-param]').forEach(input=>input.oninput=()=>syncModelField(input.dataset.modelParam,input.value));
}
$('#modelParametersJson').addEventListener('input',()=>{
  try{const params=JSON.parse($('#modelParametersJson').value);$$('[data-model-param], [data-school-param]').forEach(input=>{input.value=params[input.dataset.modelParam||input.dataset.schoolParam]??''})}catch(_){}
});
function renderModelDetail(){
  const model=state.models.find(item=>item.id===state.selectedModelId);
  if(!model)return;
  $('#modelDetailTitle').textContent=model.name;
  $('#modelDetailMeta').textContent=`${model.region} · ${model.version}`;
  $('#modelDetail').querySelector('.dialog-feedback')?.remove();
  $('#modelDetailNotice').textContent=model.status==='active'?'已启用 · 修改参数会生成新的候选版本':model.status==='candidate'?'候选版本 · 完成验证后可启用':'未启用 · 可在满足验证条件后重新启用';
  $("#modelId").value = model.id;
  const isPosition = model.analysis_type === "position";
  $("#modelFormTitle").textContent = `${model.name}参数`;
  $('#validationTitle').textContent=`登记验证：${modelType(model.analysis_type)} · ${model.version}`;
  $("#positionModelFields").classList.toggle("hidden", !isPosition);
  $("#genericModelFields").classList.toggle("hidden", isPosition);
  $("#modelParametersJson").value = JSON.stringify(model.parameters, null, 2);
  renderStructuredParameters(model);
  let schoolFields = document.querySelector('#schoolBoundaryFields');
  if (!schoolFields) {
    schoolFields = document.createElement('div'); schoolFields.id = 'schoolBoundaryFields';
    document.querySelector('#genericModelFields').after(schoolFields);
  }
  schoolFields.classList.toggle('hidden', model.analysis_type !== 'school_boundary');
  $('#structuredModelFields').hidden=model.analysis_type==='school_boundary';
  const schoolSpecs = [
    ['year_decay','年度衰减系数',0.1,1,0.05,'越小越重视最近年份；按实际年份间隔衰减'],
    ['plan_elasticity','招生计划变化敏感度',0,2,0.05,'计划增加10%时，中心位次按该系数调整；需真实样本校准'],
    ['max_plan_adjustment_ratio','计划调整比例上限',0,1,0.05,'限制单次计划变化对边界的影响'],
    ['minimum_boundary_width_pp','最小区间半宽（百分点）',0.01,30,0.1,'由独立回测覆盖率调整，不代表录取概率'],
    ['preferred_observation_count','期望历史年度数',1,10,1,'不足时扩大区间'],
    ['sparse_data_extra_width_pp','历史不足附加半宽（百分点）',0,30,0.1,'样本不足带来的额外不确定性'],
    ['anomaly_weight','异常年份权重',0.01,1,0.05,'需在数据审核时标记异常年份'],
    ['anomaly_extra_width_pp','异常年份附加半宽（百分点）',0,30,0.1,'针对异常年份增加的不确定性']
  ];
  if (model.analysis_type === 'school_boundary') {
    schoolFields.innerHTML = schoolSpecs.map(([key,label,min,max,step,note]) => `<label>${label}<input data-school-param="${key}" type="number" min="${min}" max="${max}" step="${step}" value="${text(model.parameters[key] ?? (key === 'max_plan_adjustment_ratio' ? 0.3 : ''))}"><small>${note}</small></label>`).join('');
    schoolFields.querySelectorAll('input').forEach(input => input.addEventListener('input', () => {
      syncModelField(input.dataset.schoolParam, input.value);
    }));
  } else schoolFields.innerHTML = '';
  $("#rankIntervalRatio").value = model.parameters.rank_interval_ratio ?? 0.06;
  $("#minimumRankInterval").value = model.parameters.minimum_rank_interval ?? 400;
  $("#schoolMappingMinSamples").value = model.parameters.school_mapping_min_samples ?? 15;
  $("#schoolMappingWeight").value = model.parameters.school_mapping_weight ?? 0.35;
  $("#scoreChannelUncertainty").value = model.parameters.score_channel_base_uncertainty_pp ?? 8;
  $("#rankPriorUncertainty").value = model.parameters.rank_channel_prior_uncertainty_pp ?? 12;
  $("#rankCalibratedUncertainty").value = model.parameters.rank_channel_calibrated_uncertainty_pp ?? 5;
  $("#rankChannelMinSamples").value = model.parameters.rank_channel_min_samples ?? 15;
  $("#fusionConflictThreshold").value = model.parameters.fusion_conflict_threshold_pp ?? 8;
  $("#fusionCorrelationInflation").value = model.parameters.fusion_correlation_inflation ?? 1.25;
  $("#scoreProjectionTrendWeight").value = model.parameters.score_projection_trend_weight ?? 0.6;
  $("#scoreProjectionMaxTrendPoints").value = model.parameters.score_projection_max_trend_points ?? 24;
  $("#scoreProjectionRangePoints").value = model.parameters.score_projection_range_points ?? 10;
  $("#difficultyStageUncertainty").value = JSON.stringify(model.parameters.difficulty_stage_uncertainty_pp ?? {}, null, 2);
  $("#schoolDifficultyProfiles").value = JSON.stringify(model.parameters.school_difficulty_profiles ?? {}, null, 2);
  const validationList=$('#validationList');
  validationList.innerHTML=workspaceTable(['年度','样本量','位次误差','覆盖率','结论'],state.validations.map(item=>[text(item.validation_year),text(item.sample_size),text(item.median_absolute_rank_error??'—'),item.interval_coverage==null?'—':text((item.interval_coverage*100).toFixed(1)+'%'),(/; passed\]/.test(item.notes||'')||item.passed?badge('approved'):badge('rejected'))+'<div class="muted">'+text(item.notes||'')+'</div>']),'暂无验证记录。');
  if(model.status!=='active'){
    const activate=document.createElement('button');activate.className='button';activate.textContent='启用此版本';activate.disabled=!model.quality_metrics?.release_validation_passed;
    activate.onclick=()=>{const dialog=document.createElement('dialog');dialog.innerHTML=`<h2>确认启用</h2><p>${text(model.name)} · ${text(model.version)} 将成为该区域同类模型的生效版本。</p><div class="actions"><button type="button" class="button" data-confirm>确认启用</button><button type="button" class="button secondary" data-close>取消</button></div>`;document.body.appendChild(dialog);dialog.showModal();dialog.querySelector('[data-close]').onclick=()=>dialog.close();dialog.addEventListener('close',()=>dialog.remove());dialog.querySelector('[data-confirm]').onclick=async event=>{event.currentTarget.disabled=true;try{await analysisApi(`models/${model.id}/activate`,{method:'POST'});dialog.close();await load()}catch(error){dialogError(dialog,error.message);event.currentTarget.disabled=false}}};validationList.appendChild(activate);
  }
}
function updateReleaseSelection() { const selected = $$(".release-check:checked").length; $("#releaseSelection").textContent = selected ? `已选择 ${selected} 条已审核数据，发布后家长端即可读取。` : "尚未选择可发布的数据。"; }
async function reviewFact(id, decision) { const note = window.prompt(decision === "approved" ? "审核说明（可留空）" : "拒绝原因", ""); if (note === null) return; try { await dataApi(`facts/${id}/review`, { method:"POST", body:JSON.stringify({decision,note}) }); notice("审核结果已保存"); await load(); } catch (error) { notice(error.message, true); } }
function editCandidate(fact) {
  if(fact.scope?.school_id && ['学校基本信息','班型与培养','升学表现','就读条件'].includes(fact.field)){
    notice('学校结构化资料请从“基础数据 → 学校库”整理修订；此处可审核或查看原始证据');
    return;
  }
  const dialog = document.createElement('dialog');
  const modelCandidate = Boolean(fact.scope?.model_collection_key);
  const admission = fact.field === '录取参考线';
  const plan = fact.field === '招生计划';
  const fields = admission ? [
    ['entity_name','学校',fact.entity_name], ['year','年度',fact.reference_year], ['region','招生区域',fact.region],
    ['score','分数',fact.value.score ?? fact.value.reported_number ?? ''], ['full_mark','满分',fact.value.full_mark ?? ''],
    ['school_code','招生代码',fact.scope.school_code ?? ''], ['campus','校区',fact.scope.campus ?? ''], ['batch','批次',fact.scope.batch ?? ''],
    ['admission_type','招生方式',fact.scope.admission_type ?? ''], ['published_on','资料发布日期',fact.value.published_on ?? ''],
  ] : plan ? [['entity_name','学校',fact.entity_name],['year','年度',fact.reference_year],['region','招生区域',fact.region],['school_code','招生代码',fact.scope.school_code??''],['campus','校区',fact.scope.campus??''],['plan','统招生类计划',fact.value.plan??''],['enrollment','招生总计划',fact.value.enrollment??fact.value.total_plan??'']] : [['entity_name','对象',fact.entity_name],['year','年度',fact.reference_year],['region','招生区域',fact.region],['summary','资料摘要',fact.value.summary ?? '']];
  dialog.innerHTML = `<form class="form-stack"><h2>核对候选资料</h2><p>请先查看追溯及原始资料。修改保留审计，审核通过后仍须另行发布。</p>${modelCandidate ? '<blockquote>'+text(fact.value.source_quote)+'</blockquote><label>核实的招生单元<input name="admission_unit" required></label>' : ''}${fields.map(([key,label,value])=>`<label>${label}<input name="${key}" value="${text(value)}" required></label>`).join('')}<label>审核说明<textarea name="note" required></textarea></label><div class="actions"><button type="submit" class="button">保存修改并审核通过</button><button type="button" class="button secondary" data-cancel>取消</button></div></form>`;
  workspaceDrawer(dialog,'核对候选资料');
  dialog.querySelector('[data-cancel]').onclick = () => {dialog.close(); dialog.remove()};
  dialog.querySelector('form').onsubmit = async event => {
    event.preventDefault(); const values = formData(event.currentTarget);
    const corrected = {fact_type:fact.fact_type,field:fact.field,entity_name:values.entity_name,
      reference_year:Number(values.year),region:values.region,scope:{...fact.scope},value:{...fact.value},evidence_ids:fact.evidence_ids,confidence:fact.confidence};
    if (admission) {
      corrected.value = {...corrected.value,score:Number(values.score),full_mark:Number(values.full_mark),published_on:values.published_on};
      corrected.scope = {...corrected.scope,school_code:values.school_code,campus:values.campus,batch:values.batch,admission_type:values.admission_type,missing_fields:[],needs_entity_review:false};
      if (!Number.isFinite(corrected.value.score) || corrected.value.score < 0 || corrected.value.score > corrected.value.full_mark) return dialogError(dialog,'分数应在0和满分之间');
    } else if(plan){
      const count=Number(values.plan),total=Number(values.enrollment);if(!Number.isInteger(count)||!Number.isInteger(total)||count<0||count>total)return dialogError(dialog,'请核对统招生类及总计划');
      corrected.value={...corrected.value,plan:count,unified:count,total_plan:total,enrollment:total};corrected.scope={...corrected.scope,school_code:values.school_code,campus:values.campus,missing_fields:[],needs_entity_review:false};
    } else corrected.value.summary = values.summary;
    if (modelCandidate) corrected.scope = {...corrected.scope, admission_unit:values.admission_unit,
      missing_fields:[], needs_entity_review:false};
    try {await dataApi(`facts/${fact.id}/review`,{method:'POST',body:JSON.stringify({decision:'approved',note:values.note,corrected})}); dialog.close(); dialog.remove(); notice('修改与审核已保存，请在已通过列表发布'); await load()}
    catch(error) {dialogError(dialog,error.message)}
  };
}
async function reviewCalibrationSample(id, decision) { const note = window.prompt(decision === "approved" ? "审核说明（可留空）" : "拒绝原因", ""); if (note === null) return; try { await analysisApi(`calibration-samples/${id}/review`, { method:"POST", body:JSON.stringify({decision,note}) }); notice("校准样本审核结果已保存"); await load(); } catch (error) { notice(error.message, true); } }
async function runCollection(id) { try { await dataApi(`collection-jobs/${id}/run`, { method:"POST" }); notice("采集完成，已进入待治理资料"); await load(); } catch(error) { notice(error.message,true); } }
async function showCollectionRun(id) { try { state.selectedCollectionRun = await dataApi(`collection-runs/${id}`); renderCollectionRunDetail(); } catch(error) { notice(error.message,true); } }
async function toggleCollectionJob(id, isActive) { try { await dataApi(`collection-jobs/${id}`, { method:"PATCH", body:JSON.stringify({is_active:!isActive}) }); notice(isActive ? "采集任务已暂停" : "采集任务已启用"); await load(); } catch(error) { notice(error.message,true); } }
function editCollectionJob(id) { const job=state.collectionJobs.find((item)=>item.id===id); if (!job) return; const form=$("#collectionForm"); form.elements.job_id.value=job.id; ["source_id","name","target_url","region","data_type","interval_minutes","governance_rule_version","extraction_hint"].forEach((key)=>{ form.elements[key].value=job[key] ?? ""; }); $("#collectionSubmit").textContent="保存修改"; $("#cancelCollectionEdit").classList.remove("hidden"); form.scrollIntoView({behavior:"smooth",block:"start"}); }
function resetCollectionForm() { const form=$("#collectionForm"); form.reset(); form.elements.job_id.value=""; form.elements.region.value="西安"; $("#collectionSubmit").textContent="保存任务"; $("#cancelCollectionEdit").classList.add("hidden"); }
async function retryCollectionRun(id) { try { await dataApi(`collection-runs/${id}/retry`, {method:"POST"}); state.selectedCollectionRun=null; notice("重试完成"); await load(); } catch(error) { notice(error.message,true); } }
async function reprocessCollectionRun(id) { const version=window.prompt("治理规则版本（留空则使用任务当前版本）", ""); if (version===null) return; try { await dataApi(`collection-runs/${id}/reprocess`, {method:"POST",body:JSON.stringify({governance_rule_version:version || null})}); state.selectedCollectionRun=null; notice("原始快照已重新治理"); await load(); } catch(error) { notice(error.message,true); } }
async function updateAlert(id, status) { try { await dataApi(`alerts/${id}`, {method:"PATCH",body:JSON.stringify({status})}); notice(status === "resolved" ? "待办已处理" : "待办已重新打开"); await load(); } catch(error) { notice(error.message,true); } }
async function updateGap(id, status) { try { await dataApi(`gaps/${id}`, {method:"PATCH",body:JSON.stringify({status})}); notice(status === "resolved" ? "补数任务已完成" : "补数任务已重新打开"); await load(); } catch(error) { notice(error.message,true); } }
async function showLineage(id) { try { const lineage=await dataApi(`facts/${id}/lineage`); $("#lineageTitle").textContent=`${lineage.fact.entity_name} · ${lineage.fact.field}`; const evidence=lineage.evidence.length ? lineage.evidence.map((item)=>`<div class="lineage-item"><strong>${text(item.title)}</strong><p>${text(item.source_name || "未登记来源")} · ${formatDate(item.captured_at)}</p>${item.url ? `<p><a href="${text(item.url)}" target="_blank" rel="noreferrer">查看原文</a></p>` : ""}${item.excerpt ? `<blockquote>${text(item.excerpt)}</blockquote>` : ""}</div>`).join("") : '<div class="empty compact">没有关联证据</div>'; const snapshots=lineage.snapshots.length ? lineage.snapshots.map((item)=>`<div class="lineage-item"><strong>${changeType(item.change_type)}</strong><p>${formatDate(item.captured_at)} · ${text(item.final_url || item.source_url)}</p><p>内容哈希 <span class="mono">${text(item.content_hash || "-")}</span></p></div>`).join("") : '<div class="empty compact">人工录入数据没有网页快照</div>'; const steps=lineage.steps.length ? lineage.steps.map((item)=>`<div class="lineage-item"><strong>${text(stepName(item.step_name))}</strong><p>${formatDate(item.created_at)} · ${item.status === "succeeded" ? "完成" : text(item.status)}${item.processor_version ? ` · ${text(item.processor_version)}` : ""}</p></div>`).join("") : '<div class="empty compact">没有自动处理步骤</div>'; const releases=lineage.releases.length ? lineage.releases.map((item)=>`<div class="lineage-item"><strong>${text(item.name)}</strong><p>${item.environment === "production" ? "生产" : "测试"} · ${item.reference_year} · ${formatDate(item.published_at)}</p></div>`).join("") : '<div class="empty compact">尚未进入发布版本</div>'; $("#lineageContent").innerHTML=`<div class="lineage-summary"><span>${badge(lineage.fact.status)}</span><span>${text(lineage.fact.region)} · ${lineage.fact.reference_year}</span></div><section><h3>证据来源</h3>${evidence}</section><section><h3>采集快照</h3>${snapshots}</section><section><h3>处理步骤</h3>${steps}</section><section><h3>发布记录</h3>${releases}</section>`; $("#lineageDialog").showModal(); } catch(error) { notice(error.message,true); } }
function resetPassword(userId,username){const d=document.createElement('dialog');d.className='short-confirm';d.innerHTML=`<h2>重置密码 · ${text(username)}</h2><form class="form-stack"><label>新密码<input name="password" type="password" minlength="8" required autocomplete="new-password"></label><div class="dialog-actions"><button type="button" class="button secondary" data-close>取消</button><button class="button">确认重置</button></div></form>`;document.body.appendChild(d);d.showModal();d.addEventListener('close',()=>d.remove());d.querySelector('[data-close]').onclick=()=>d.close();d.querySelector('form').onsubmit=async e=>{e.preventDefault();try{await api(`users/${userId}/password`,{method:'POST',body:JSON.stringify(formData(e.currentTarget))});d.close();notice('密码已重置');await load()}catch(error){dialogError(d,error.message)}}}
function formData(form) {
  const result = Object.fromEntries(new FormData(form).entries());
  if ('passed' in result) result.passed = result.passed === 'true';
  if (form.id === 'releaseForm') {
    result.usable_for_prediction = result.environment === 'production' && result.data_purpose !== 'school_directory';
    result.data_purpose = result.environment === 'production' ? result.data_purpose : 'demo_or_backtest';
    if (!result.base_release_id) delete result.base_release_id;
  }
  return result;
}
$('#releaseForm').addEventListener('submit', () => {
  const environment = $('#releaseForm').elements.environment.value;
  setTimeout(() => { if (environment !== 'production') notice('测试版本已保存，与生产家长查询隔离'); }, 600);
});
$("#sourceForm").addEventListener("submit", async (event) => { event.preventDefault(); const form=event.currentTarget; const body=formData(form); if (!body.homepage_url) body.homepage_url=null; try { await dataApi("sources", {method:"POST",body:JSON.stringify(body)}); form.reset(); notice("数据来源已登记"); await load(); } catch(error) { notice(error.message,true); } });
$("#evidenceForm").addEventListener("submit", async (event) => { event.preventDefault(); const form=event.currentTarget; const body=formData(form); ["url","excerpt"].forEach((key) => { if (!body[key]) body[key]=null; }); try { await dataApi("evidence", {method:"POST",body:JSON.stringify(body)}); form.reset(); notice("证据已保存，可继续录入候选数据"); await load(); } catch(error) { notice(error.message,true); } });
$("#documentForm").addEventListener("submit", async (event) => { event.preventDefault(); const form=event.currentTarget; const payload=new FormData(form); if (!payload.get("source_id")) payload.delete("source_id"); try { const response = await fetch(opsBase+"/api/data/ingestions/documents", { method:"POST", body:payload }); const result = await response.json(); if (!response.ok) throw new Error(result.detail || "上传失败"); form.reset(); notice("资料已保存，等待治理"); await load(); } catch(error) { notice(error.message,true); } });
$("#collectionForm").addEventListener("submit", async (event) => { event.preventDefault(); const body=formData(event.currentTarget); const jobId=body.job_id; delete body.job_id; body.interval_minutes=Number(body.interval_minutes); if (!body.source_id) body.source_id=null; if (!body.region) body.region=null; if (!body.data_type) body.data_type=null; if (!body.governance_rule_version) body.governance_rule_version=null; if (!body.extraction_hint) body.extraction_hint=null; try { await dataApi(jobId ? `collection-jobs/${jobId}` : "collection-jobs", {method:jobId ? "PATCH" : "POST",body:JSON.stringify(body)}); resetCollectionForm(); notice(jobId ? "采集任务已更新" : "采集任务已保存"); await load(); } catch(error) { notice(error.message,true); } });
$("#cancelCollectionEdit").addEventListener("click", resetCollectionForm);
$("#factForm").addEventListener("submit", async (event) => { event.preventDefault(); const form=event.currentTarget; const body=formData(form); try { body.scope = body.scope ? JSON.parse(body.scope) : {}; body.value = JSON.parse(body.value); body.reference_year = Number(body.reference_year); body.evidence_ids = [body.evidence_id]; delete body.evidence_id; await dataApi("facts", {method:"POST",body:JSON.stringify(body)}); form.reset(); notice("候选数据已提交，等待审核"); await load(); } catch(error) { notice(error.message.includes("JSON") ? "适用范围或数据内容不是有效 JSON" : error.message,true); } });
$("#releaseForm").addEventListener("submit", event => {event.preventDefault(); previewWorkspaceRelease(event.currentTarget);});
$("#userForm").addEventListener("submit", async (event) => { event.preventDefault(); const form=event.currentTarget; try { await api("users", { method:"POST", body:JSON.stringify(formData(form)) }); form.reset(); $('#userEditor').close(); notice("用户已添加"); await load(); } catch(error) { dialogError($("#userEditor"),error.message); } });
$("#governanceRuleForm").addEventListener("submit", async (event) => { event.preventDefault(); const form=event.currentTarget; const body=formData(form); try { body.rules=JSON.parse(body.rules); body.status="active"; await dataApi("governance-rules", {method:"POST",body:JSON.stringify(body)}); form.reset(); $('#ruleEditor').close(); notice("治理规则版本已保存"); await load(); } catch(error) { dialogError($("#ruleEditor"),error instanceof SyntaxError ? "规则配置不是有效 JSON" : error.message); } });
$("#gapForm").addEventListener("submit", async (event) => { event.preventDefault(); const form=event.currentTarget; const body=formData(form); body.affected_users=Number(body.affected_users); body.details=body.reason ? {reason:body.reason} : {}; delete body.reason; for (const key of ["junior_school","class_type_standard","assessment_stage"]) if (!body[key]) body[key]=null; try { await dataApi("gaps", {method:"POST",body:JSON.stringify(body)}); form.reset(); form.elements.region.value="西安"; form.elements.affected_users.value="1"; notice("补数任务已登记"); await load(); } catch(error) { notice(error.message,true); } });
$("#modelForm").addEventListener("submit", async (event) => { event.preventDefault(); const modelId = $("#modelId").value; const selected=state.models.find((item)=>item.id===modelId); const submit=event.currentTarget.querySelector("button[type=submit]"); if(submit.disabled||!selected)return;submit.disabled=true; try { const parameters=selected?.analysis_type !== "position" ? JSON.parse($("#modelParametersJson").value || "{}") : { rank_interval_ratio:Number($("#rankIntervalRatio").value), minimum_rank_interval:Number($("#minimumRankInterval").value), school_mapping_min_samples:Number($("#schoolMappingMinSamples").value), school_mapping_weight:Number($("#schoolMappingWeight").value), score_channel_base_uncertainty_pp:Number($("#scoreChannelUncertainty").value), rank_channel_prior_uncertainty_pp:Number($("#rankPriorUncertainty").value), rank_channel_calibrated_uncertainty_pp:Number($("#rankCalibratedUncertainty").value), rank_channel_min_samples:Number($("#rankChannelMinSamples").value), fusion_conflict_threshold_pp:Number($("#fusionConflictThreshold").value), fusion_correlation_inflation:Number($("#fusionCorrelationInflation").value), score_projection_trend_weight:Number($("#scoreProjectionTrendWeight").value), score_projection_max_trend_points:Number($("#scoreProjectionMaxTrendPoints").value), score_projection_range_points:Number($("#scoreProjectionRangePoints").value), difficulty_stage_uncertainty_pp:JSON.parse($("#difficultyStageUncertainty").value || "{}"), school_difficulty_profiles:JSON.parse($("#schoolDifficultyProfiles").value || "{}") }; const model = await analysisApi(`models/${modelId}`, { method:"PUT", body:JSON.stringify({ status:"candidate", parameters }) }); state.selectedModelId = model.id; await load(); showModelTab("validation"); } catch(error) { dialogError($("#modelDetail"),error instanceof SyntaxError ? "参数不是有效 JSON" : error.message); } finally {submit.disabled=false} });
$("#validationForm").addEventListener("submit", async (event) => { event.preventDefault(); const form=event.currentTarget; const submit=form.querySelector("button[type=submit]");if(submit.disabled||!state.selectedModelId)return;submit.disabled=true;const body=formData(form); ["validation_year", "sample_size"].forEach((key) => body[key]=Number(body[key])); ["median_absolute_rank_error", "interval_coverage"].forEach((key) => body[key]=body[key] === "" ? null : Number(body[key])); if (!body.notes) body.notes=null; try { await analysisApi(`models/${state.selectedModelId}/validations`, { method:"POST", body:JSON.stringify(body) }); form.reset(); await load(); } catch(error) { dialogError($("#modelDetail"),error.message); } finally {submit.disabled=false} });
$("#releaseSelect").addEventListener("change", async (event) => { state.selectedReleaseId=event.target.value; publishedPage=1; await loadPublishedFacts(); renderPublishedFacts(); });
$("#dataSearch").addEventListener("input", ()=>{publishedPage=1;renderPublishedFacts()}); $("#dataType").addEventListener("change", ()=>{publishedPage=1;renderPublishedFacts()});
$$(".nav-item").forEach((button) => button.addEventListener("click", () => { $$(".nav-item").forEach((item)=>item.classList.toggle("active",item===button)); $$(".view").forEach((view)=>view.classList.toggle("active",view.id===button.dataset.view)); $("#pageTitle").textContent=button.textContent; $("#notice").classList.add("hidden"); load().catch(error=>notice(error.message,true)); }));
$$("[data-status]").forEach((button) => button.addEventListener("click", () => { state.activeStatus=button.dataset.status; $$("[data-status]").forEach((item)=>item.classList.toggle("selected",item===button)); renderFacts(); }));
$$("[data-alert-status]").forEach((button) => button.addEventListener("click", () => { state.activeAlertStatus=button.dataset.alertStatus; $$("[data-alert-status]").forEach((item)=>item.classList.toggle("selected",item===button)); renderQuality(); }));
$$("[data-gap-status]").forEach((button) => button.addEventListener("click", () => { state.activeGapStatus=button.dataset.gapStatus; $$("[data-gap-status]").forEach((item)=>item.classList.toggle("selected",item===button)); renderGaps(); }));
$("#closeLineage").addEventListener("click", () => $("#lineageDialog").close());
$("#refreshButton").addEventListener("click", () => load().then(()=>notice("数据已刷新")).catch((error)=>notice(error.message,true)));
$("#logoutButton").addEventListener("click", async () => { await api("auth/logout", {method:"POST"}); window.location.assign(opsBase+"/login"); });
load().catch((error)=>notice(error.message,true));
