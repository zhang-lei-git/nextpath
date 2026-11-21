// Task-oriented workspaces. Only the active module fetches its page of records.
const workspacePages={facts:1,materials:1,runs:1,alerts:1,gaps:1,business:1,evidence:1};
let reviewStatus='pending_review',reviewSource='',captureTab='tasks',previewRelease=null,activeModelType='current_level';
const selectedFacts=new Map();
const capture=document.querySelector('#capture');
const forms=['quickMaterialForm','admissionImportForm','evidenceForm','factForm','documentForm','collectionForm'];
for(const id of forms){const f=$('#'+id);f.closest('section').dataset.captureForm=id;}
const taskPanel=$('#collectionList').closest('section'),materialPanel=$('#ingestionList').closest('section'),runPanel=$('#collectionRunList').closest('section');
materialPanel.querySelector('h2').textContent='资料库';
runPanel.querySelector('h2').textContent='执行记录';
taskPanel.id='taskPanel';materialPanel.id='materialPanel';runPanel.id='runPanel';
const captureNav=document.createElement('div');captureNav.className='actions';captureNav.innerHTML=['tasks:自动采集任务','manual:手工录入','materials:资料库','runs:运行记录'].map(v=>{const [k,label]=v.split(':');return `<button class="button secondary" data-capture-tab="${k}">${label}</button>`}).join('');capture.prepend(captureNav);
const manualNav=document.createElement('div');manualNav.id='manualMethod';manualNav.className='actions';manualNav.innerHTML=[['quickMaterialForm','链接或正文'],['documentForm','文件上传'],['admissionImportForm','批量招生录入'],['factForm','高级结构化录入'],['evidenceForm','证据登记']].map(([k,l])=>`<button class="button secondary" data-manual-form="${k}">${l}</button>`).join('');captureNav.after(manualNav);
let manualForm='quickMaterialForm';
const originalOpenLibrarySchool=openLibrarySchool;
openLibrarySchool=async function(id){await loadLookups();return originalOpenLibrarySchool(id)};
// Existing technical controls remain available, moved out of business content.
$('#technicalPanels').appendChild($('#legacyReleases'));
$('#technicalPanels').appendChild($('#governanceRuleForm').closest('section'));
$('#technicalPanels').appendChild($('#governanceRuleList').closest('section'));
$('#samplePanels').appendChild($('#calibrationForm').closest('.grid-two'));
const technicalOverview=document.createElement('div');technicalOverview.className='panel';technicalOverview.innerHTML='<h2>技术运行与费用</h2>';
for(const id of ['operationsHealth','pricingForm','usageLedger'])technicalOverview.appendChild($('#'+id).closest('details'));
$('#technicalPanels').prepend(technicalOverview);
$('#factList').closest('section').hidden=true;
$('#alertList').closest('section').hidden=true;
$('#gapList').closest('section').hidden=true;
const modelSpecs={current_level:'综合历次成绩形成当前位置；输入为成绩历史，输出为水平范围。',school_mapping:'用经审核配对样本将校内位置映射到区域证据。样本管理在“样本与数据集”。',exam_scenarios:'形成正常发挥、较好发挥与波动情景，输出分数与位次联合范围。',position:'融合成绩与已验证位置证据；参数变化须评估。',annual_distribution:'使用历史资料构造目标届年度分数位次参考。',school_boundary:'用学校历史录取和招生计划形成目标届边界。'};
$('#modelTypeSelect').innerHTML=Object.keys(modelSpecs).map(k=>`<option value="${k}">${modelType(k)}</option>`).join('');
$('#modelTypeSelect').value=activeModelType;
$('#modelTypeSelect').onchange=async()=>{activeModelType=$('#modelTypeSelect').value;state.selectedModelId=state.models.find(m=>m.analysis_type===activeModelType&&m.status==='active')?.id || state.models.find(m=>m.analysis_type===activeModelType)?.id;await loadValidations();renderModels();};
$('#modelList').closest('section').querySelector('h2').textContent='所选类型的模型版本';
const oldRenderModels=renderModels;
renderModels=function(){const all=state.models;state.models=all.filter(m=>m.analysis_type===activeModelType);$('#modelPurpose').textContent=modelSpecs[activeModelType];try{oldRenderModels()}finally{state.models=all}};
$('#validationForm').insertAdjacentHTML('afterbegin','<p class="muted">外部验证证据登记：用于人工审核模型是否可启用；不是自动测算准确率。固定输入比较也不等于历史真值评估。</p>');

function pager(node,result,action){
  const pages=Math.max(1,Math.ceil(result.total/result.page_size));
  const div=document.createElement('div');div.className='actions';div.innerHTML=`<span>共${result.total}条 · 第${result.page}/${pages}页</span><button class="button secondary" data-prev ${result.page===1?'disabled':''}>上一页</button><button class="button secondary" data-next ${result.page>=pages?'disabled':''}>下一页</button>`;node.appendChild(div);
  div.querySelector('[data-prev]').onclick=()=>action(result.page-1);div.querySelector('[data-next]').onclick=()=>action(result.page+1);
}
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
  if(view==='gaps'){await loadGapsWorkspace();return;}
  if(view==='businessDocs'){await loadBusinessDocuments();return;}
  if(view==='models'||view==='samples'){
    state.models=await analysisApi('models');state.calibrationSamples=await analysisApi('calibration-samples');
    if(!state.models.some(m=>m.id===state.selectedModelId&&m.analysis_type===activeModelType))state.selectedModelId=state.models.find(m=>m.analysis_type===activeModelType&&m.status==='active')?.id || state.models.find(m=>m.analysis_type===activeModelType)?.id;
    await loadValidations();renderModels();return;
  }
  if(view==='technical'){state.releases=await dataApi('releases');state.governanceRules=await dataApi('governance-rules');renderReleaseHistory();renderLegacyQuality();return;}
  if(view==='users'){state.users=await api('users');renderUsers();}
}

async function loadBusiness(){
  const node=$('#businessDataWorkspace');if(!$('#businessQuery'))node.innerHTML='<div class="data-filter"><input id="businessQuery" placeholder="学校、政策或指标"><select id="businessCategory"><option value="policy">政策与计分</option><option value="population">考生人数</option><option value="distribution">分数位次分布</option><option value="plans">招生计划</option><option value="admission">招生录取</option><option value="school">学校资料</option><option value="">全部业务</option></select><button class="button secondary" id="businessSearch">查询</button></div><div id="businessRows"></div>';
  $('#businessSearch').onclick=()=>{workspacePages.business=1;loadBusiness()};
  const result=await dataApi('ops/business-data?'+new URLSearchParams({page:workspacePages.business,page_size:20,query:$('#businessQuery').value,category:$('#businessCategory').value}));
  const rows=$('#businessRows');rows.innerHTML=result.items.map(f=>`<div class="list-item"><strong>${text(f.entity_name)} · ${text(f.field)}</strong><p>${text(f.region)} · ${f.reference_year}年</p>${factValueHtml(f)}<button class="button small secondary" data-business-lineage="${f.id}">查看业务来源</button></div>`).join('') || '暂无匹配业务数据';
  rows.querySelectorAll('[data-business-lineage]').forEach(b=>b.onclick=()=>showLineage(b.dataset.businessLineage));pager(rows,result,p=>{workspacePages.business=p;loadBusiness()});
}

async function loadLookups(){
  const [sources,evidence]=await Promise.all([dataApi('sources'),dataApi('ops/records/evidence?page_size=100')]);state.sources=sources;state.evidence=evidence.items;
  const options=state.sources.map(s=>`<option value="${s.id}">${text(s.name)}</option>`).join('');
  ['evidenceSource','documentSource','collectionSource'].forEach(id=>$('#'+id).innerHTML='<option value="">未指定来源</option>'+options);
  $('#factEvidence').innerHTML='<option value="">请选择</option>'+state.evidence.map(e=>`<option value="${e.id}">${text(e.title)}</option>`).join('');
}
function captureVisibility(){
  document.querySelectorAll('[data-capture-form]').forEach(n=>n.hidden=!(captureTab==='manual'&&n.dataset.captureForm===manualForm || captureTab==='tasks'&&n.dataset.captureForm==='collectionForm'));
  taskPanel.hidden=captureTab!=='tasks';materialPanel.hidden=captureTab!=='materials';runPanel.hidden=captureTab!=='runs';$('#manualMethod').hidden=captureTab!=='manual';
}
async function loadCapture(){
  captureVisibility();
  if($('#captureFilter'))$('#captureFilter').hidden=!['materials','runs'].includes(captureTab);
  if(captureTab==='tasks'){state.collectionJobs=await dataApi('collection-jobs');state.governanceRules=await dataApi('governance-rules');renderCollectionJobs();await loadLookups();$('#collectionRule').innerHTML='<option value="">基础规则</option>'+state.governanceRules.map(r=>`<option value="${text(r.version)}">${text(r.name)}</option>`).join('');return;}
  if(captureTab==='manual'){await loadLookups();return;}
  const kind=captureTab==='runs'?'runs':'materials',target=kind==='runs'?$('#collectionRunList'):$('#ingestionList');
  if(!$('#captureFilter')){const f=document.createElement('div');f.id='captureFilter';f.className='data-filter';f.innerHTML='<select id="captureSource"><option value="">全部来源</option></select><select id="captureStatus"><option value="">全部结果</option><option value="pending_review">待审核</option><option value="failed">失败</option><option value="unchanged">无变化</option><option value="extracted">已提取</option></select><button id="captureSearch" class="button secondary">筛选</button>';captureNav.after(f);}
  const source=$('#captureSource');if(source.dataset.kind!==kind){source.innerHTML=kind==='runs'?'<option value="">全部触发方式</option><option value="scheduled">定时</option><option value="manual">手动执行</option><option value="retry">重试</option><option value="reprocess">重新治理</option>':'<option value="">全部交入方式</option><option value="web">网页采集</option><option value="document">文件上传</option><option value="text">手工正文</option><option value="reprocess">重新治理</option>';source.dataset.kind=kind;}
  $('#captureSearch').onclick=()=>{workspacePages[kind]=1;loadCapture()};
  const result=await dataApi(`ops/records/${kind}?`+new URLSearchParams({page:workspacePages[kind],page_size:20,...(source.value?{source:source.value}:{}),...($('#captureStatus').value?{status:$('#captureStatus').value}:{})}));
  target.innerHTML=result.items.map(r=>`<div class="list-item"><strong>${text(r.title || r.job_name)}</strong><p>${text(triggerType(r.trigger_type) || ({web:'网页采集',document:'手工上传',text:'手工正文',reprocess:'重新治理'})[r.ingestion_type])} · ${text(collectionStatus(r.status))} · ${formatDate(r.created_at)}</p>${kind==='runs'?`<button class="button small secondary" data-work-run="${r.id}">查看运行详情</button>`:r.evidence_id?`<button class="button small secondary" data-work-evidence="${r.evidence_id}">查看原件与处理进度</button>`:''}</div>`).join('') || '暂无记录';
  target.querySelectorAll('[data-work-run]').forEach(b=>b.onclick=()=>openRunDialog(b.dataset.workRun));target.querySelectorAll('[data-work-evidence]').forEach(b=>b.onclick=()=>openMaterial(b.dataset.workEvidence));pager(target,result,p=>{workspacePages[kind]=p;loadCapture()});
}

async function openRunDialog(id){
  const run=await dataApi('collection-runs/'+id);const dialog=document.createElement('dialog');
  dialog.innerHTML=`<h2>运行详情 · ${collectionStatus(run.status)}</h2><p>${triggerType(run.trigger_type)} · ${formatDate(run.started_at)}</p><p>${text(run.error_message || '')}</p>${run.steps.map(s=>`<div class="list-item"><strong>${text(stepName(s.step_name))} · ${s.status==='succeeded'?'完成':'失败'}</strong><p>${text(s.error_message || '')}</p><p>${text(JSON.stringify(s.output_payload))}</p></div>`).join('')}<button class="button secondary" data-reprocess>原件重新治理</button><button class="button secondary" data-close>关闭</button>`;
  document.body.appendChild(dialog);dialog.showModal();dialog.querySelector('[data-close]').onclick=()=>{dialog.close();dialog.remove()};dialog.querySelector('[data-reprocess]').onclick=async()=>{await reprocessCollectionRun(id);dialog.close();dialog.remove()};
}
async function openMaterial(evidenceId){
  const item=await dataApi('ops/material/'+evidenceId),d=document.createElement('dialog');
  d.innerHTML=`<h2>${text(item.title)}</h2><p>${text(item.source_name || '来源待登记')}</p><p>关联候选${item.progress.candidates}条；待审核${item.progress.pending}条；已审核${item.progress.approved}条</p>${item.url?`<a href="${text(item.url)}" target="_blank" rel="noreferrer">查看原文</a>`:''}${item.file_available?`<a href="${opsBase}/api/data/evidence/${item.id}/file" target="_blank">下载原件</a>`:''}<pre style="white-space:pre-wrap;max-height:400px;overflow:auto">${text(item.text || item.excerpt || '无提取正文')}</pre><button class="button" data-review-material>核对本份资料候选</button><button class="button secondary" data-close>关闭</button>`;
  document.body.appendChild(d);d.showModal();d.querySelector('[data-close]').onclick=()=>{d.close();d.remove()};d.querySelector('[data-review-material]').onclick=()=>{reviewSource=evidenceId;reviewStatus='pending_review';workspacePages.facts=1;d.close();d.remove();document.querySelector('[data-view="review"]').click();};
}

async function loadReview(){
  const node=$('#reviewWorkspace');if(!$('#reviewStatusFilter'))node.innerHTML='<div class="data-filter"><select id="reviewStatusFilter"><option value="pending_review">待审核</option><option value="approved">已审核</option><option value="rejected">已拒绝</option></select><input id="reviewQuery" placeholder="学校或字段"><select id="reviewEvidence"><option value="">全部资料批次</option></select><button class="button secondary" id="reviewSearch">查询</button></div><div class="actions"><button class="button secondary" id="selectReviewPage">选择当前页</button><button class="button" id="batchApprove">批量通过</button><button class="button secondary" id="batchReject">批量拒绝</button></div><p id="reviewBatchResult"></p><div id="reviewRows"></div>';
  const evidence=await dataApi('ops/records/evidence?page_size=100');$('#reviewEvidence').innerHTML='<option value="">全部资料批次</option>'+evidence.items.map(e=>`<option value="${e.id}">${text(e.title)}</option>`).join('');
  $('#reviewStatusFilter').value=reviewStatus;$('#reviewEvidence').value=reviewSource;
  $('#reviewSearch').onclick=()=>{reviewStatus=$('#reviewStatusFilter').value;reviewSource=$('#reviewEvidence').value;workspacePages.facts=1;selectedFacts.clear();loadReview()};
  const result=await dataApi('ops/records/facts?'+new URLSearchParams({status:reviewStatus,page:workspacePages.facts,page_size:20,query:$('#reviewQuery').value,...(reviewSource?{source:reviewSource}:{})}));state.facts=result.items;
  $('#reviewRows').innerHTML=result.items.map(f=>`<article class="fact-row"><label><input type="checkbox" data-select-fact="${f.id}" ${selectedFacts.has(f.id)?'checked':''}>${text(f.entity_name)} · ${text(f.field)} · ${f.reference_year}年</label><p>${text(f.region)} · ${badge(f.status)}</p>${factValueHtml(f)}<p>${f.scope.needs_entity_review || f.scope.missing_fields?.length?'需要补齐字段和实体核对':''}${f.scope.conflict_fact_ids?.length?' 存在冲突':''}</p><button class="button small secondary" data-review-lineage="${f.id}">原件与来源</button><button class="button small secondary" data-review-edit="${f.id}">核对修改</button>${f.status==='pending_review'?`<button class="button small" data-review-one="${f.id}">审核此条</button>`:''}</article>`).join('') || '没有符合条件的候选';
  $('#reviewRows').querySelectorAll('[data-select-fact]').forEach(box=>box.onchange=()=>{const fact=result.items.find(f=>f.id===box.dataset.selectFact);box.checked?selectedFacts.set(fact.id,fact):selectedFacts.delete(fact.id);updateReleaseSelection()});
  $('#reviewRows').querySelectorAll('[data-review-lineage]').forEach(b=>b.onclick=()=>showLineage(b.dataset.reviewLineage));$('#reviewRows').querySelectorAll('[data-review-edit]').forEach(b=>b.onclick=()=>editCandidate(result.items.find(f=>f.id===b.dataset.reviewEdit)));
  $('#reviewRows').querySelectorAll('[data-review-one]').forEach(b=>b.onclick=()=>reviewFact(b.dataset.reviewOne,'approved'));
  $('#selectReviewPage').onclick=()=>{result.items.forEach(f=>selectedFacts.set(f.id,f));loadReview()};
  for(const [id,decision] of [['batchApprove','approved'],['batchReject','rejected']])$('#'+id).onclick=()=>{
    const d=document.createElement('dialog');d.innerHTML=`<h2>${decision==='approved'?'批量审核通过':'批量拒绝'}</h2><p>已选择${selectedFacts.size}条；缺字段、冲突及无来源记录不会批量通过。</p><label>核对依据<textarea data-batch-note required></textarea></label><button class="button" data-batch-confirm>执行本批审核</button><button class="button secondary" data-close>取消</button>`;
    document.body.appendChild(d);d.showModal();d.querySelector('[data-close]').onclick=()=>{d.close();d.remove()};d.querySelector('[data-batch-confirm]').onclick=async()=>{
      const note=d.querySelector('[data-batch-note]').value;if(!note.trim())return notice('请填写核对依据',true);
      try{const response=await dataApi('ops/batch-review',{method:'POST',body:JSON.stringify({fact_ids:[...selectedFacts.keys()],decision,note})});selectedFacts.clear();d.close();d.remove();await loadReview();$('#reviewBatchResult').textContent=`处理${response.processed}条；`+response.results.filter(r=>r.reason).map(r=>r.reason).join('；');}catch(error){notice(error.message,true)}
    };
  };
  pager($('#reviewRows'),result,p=>{workspacePages.facts=p;loadReview()});updateReleaseSelection();
}
function renderFacts(){return loadReview()}
function updateReleaseSelection(){const rows=[...selectedFacts.values()].filter(f=>f.status==='approved');$('#releaseSelection').textContent=`已选择${rows.length}条已审核数据，需预览影响后发布。`;}
async function previewWorkspaceRelease(form){
  const facts=[...selectedFacts.values()].filter(f=>f.status==='approved');if(!facts.length)return notice('请在已审核列表勾选记录',true);
  const body=formData(form),mode=body.release_mode || 'incremental';delete body.release_mode;delete body.base_release_id;body.reference_year=Number(body.reference_year);body.fact_ids=facts.map(f=>f.id);
  try{previewRelease=await dataApi('ops/release-preview',{method:'POST',body:JSON.stringify({release:body,mode})});
    const p=previewRelease;$('#releasePreviewWorkspace').innerHTML=`<h3>${mode==='incremental'?'增量更新':'完整替换'}</h3><p>新增${p.counts.added}、替换${p.counts.changed}、停用${p.counts.removed}、保留${p.counts.kept}</p><p>${text(p.impact.consumer)}；${text(p.impact.family_count_note)}：${p.impact.target_families}</p>${p.changes.map(c=>`<p>${c.action}：${text(c.name)} · ${text(c.field)}</p>`).join('')}<button class="button" id="confirmWorkspaceRelease">确认发布以上变更</button>`;
    $('#confirmWorkspaceRelease').onclick=async()=>{const button=$('#confirmWorkspaceRelease');button.disabled=true;try{await dataApi('ops/release-apply',{method:'POST',body:JSON.stringify({release:body,mode,preview_token:p.preview_token})});selectedFacts.clear();$('#releasePreviewWorkspace').textContent='已发布；旧报告保留原样。';await loadReview();}catch(error){notice(error.message,true);button.disabled=false}};
  }catch(error){notice(error.message,true)}
}

async function loadQuality(){
  const node=$('#qualityWorkspace');const summary=await dataApi('ops/governance-summary');const result=await dataApi('ops/records/alerts?'+new URLSearchParams({page:workspacePages.alerts,page_size:20,status:'open'}));
  node.innerHTML=`<p>自动处理记录：${Object.entries(summary.run_results).map(([k,v])=>collectionStatus(k)+v+'次').join('；')}；待审核${summary.pending}条。</p><p>${text(summary.note)}</p>`+'<p>自动流水线：提取正文 → 识别类型/年度 → 匹配实体 → 校验必填 → 去重/发现冲突 → 待人工审核。以下问题必须处理后复验。</p>'+result.items.map(a=>`<div class="list-item"><strong>${text(a.title)}</strong><p>${formatDate(a.created_at)}</p><button class="button small secondary" data-resolve-alert="${a.id}">诊断并处理</button></div>`).join('');
  node.querySelectorAll('[data-resolve-alert]').forEach(b=>b.onclick=()=>problemDialog(result.items.find(a=>a.id===b.dataset.resolveAlert)));
  pager(node,result,p=>{workspacePages.alerts=p;loadQuality()});
}
function renderQuality(){return loadQuality()}
async function problemDialog(alert){
  const d=document.createElement('dialog');
  let values='';const ids=[alert.details.candidate_fact_id,...(alert.details.conflict_fact_ids || [])].filter(Boolean);
  for(const id of ids){try{const item=await dataApi(`facts/${id}/lineage`);values+=`<section class="list-item"><h3>${id===alert.details.candidate_fact_id?'新候选':'已有记录'}：${text(item.fact.entity_name)} · ${text(item.fact.field)}</h3>${factValueHtml(item.fact)}<button class="button small secondary" data-problem-fact="${id}">查看原始证据</button></section>`;}catch(error){values+='<p>关联记录读取失败，请稍后重试。</p>'}}
  d.innerHTML=`<h2>${text(alert.title)}</h2>${values}<p>冲突：核对原值及新值，修订或拆分口径后审核发布。结构变化：检查提取内容，调整规则后重治理并复验。</p>${alert.run_id?'<button class="button secondary" data-run>查看本次处理步骤</button>':''}<label>处理结论<textarea data-note></textarea></label><button class="button" data-done>提交处理结论</button><button class="button secondary" data-close>关闭</button>`;
  document.body.appendChild(d);d.showModal();d.querySelectorAll('[data-problem-fact]').forEach(b=>b.onclick=()=>showLineage(b.dataset.problemFact));d.querySelector('[data-close]').onclick=()=>{d.close();d.remove()};if(alert.run_id)d.querySelector('[data-run]').onclick=()=>openRunDialog(alert.run_id);
  d.querySelector('[data-done]').onclick=async()=>{const note=d.querySelector('[data-note]').value;if(!note.trim())return notice('请填写处理依据',true);try{await dataApi(`alerts/${alert.id}`,{method:'PATCH',body:JSON.stringify({status:'resolved',resolution_note:note})});d.close();d.remove();loadQuality()}catch(error){notice(error.message,true)}};
}

async function loadGapsWorkspace(){const node=$('#gapWorkspace'),result=await dataApi('ops/records/gaps?'+new URLSearchParams({page:workspacePages.gaps,page_size:20,status:'open'}));node.innerHTML=result.items.map(g=>`<div class="list-item"><strong>${text(gapType(g.gap_type))}</strong><p>${text(g.region)} · 影响${g.affected_users} · 优先${Math.round(g.priority_score)}</p><p>${text(g.details.reason || '')}</p><button class="button secondary" data-gap-task="${g.id}">处理补数任务</button></div>`).join('');node.querySelectorAll('[data-gap-task]').forEach(b=>b.onclick=()=>gapTaskDialog(result.items.find(g=>g.id===b.dataset.gapTask)));pager(node,result,p=>{workspacePages.gaps=p;loadGapsWorkspace()});}
function renderGaps(){return loadGapsWorkspace()}
function gapTaskDialog(gap){const d=document.createElement('dialog');d.innerHTML=`<h2>${text(gapType(gap.gap_type))}</h2><p>${text(gap.details.reason || '')}</p><label>负责人<input data-owner value="${text(gap.details.owner || '')}"></label><label>处理阶段<select data-stage><option value="working">处理中</option><option value="review">待审核</option><option value="publish">待发布</option><option value="verify">待消费验证</option><option value="blocked">暂时无法取得</option><option value="done">验证完成</option></select></label><label>关联已发布版本ID（完成时必填）<input data-release value="${text(gap.details.release_id || '')}"></label><label>处理说明及消费验证结果<textarea data-note>${text(gap.details.resolution_note || '')}</textarea></label><button class="button" data-save>保存进度</button><button class="button secondary" data-close>关闭</button>`;document.body.appendChild(d);d.querySelector('[data-stage]').value=gap.details.stage || 'working';d.showModal();d.querySelector('[data-close]').onclick=()=>{d.close();d.remove()};d.querySelector('[data-save]').onclick=async()=>{const stage=d.querySelector('[data-stage]').value;try{await dataApi(`gaps/${gap.id}`,{method:'PATCH',body:JSON.stringify({status:stage==='done'?'resolved':'open',owner:d.querySelector('[data-owner]').value,stage,resolution_note:d.querySelector('[data-note]').value,release_id:d.querySelector('[data-release]').value || null})});d.close();d.remove();loadGapsWorkspace()}catch(error){notice(error.message,true)}};}

async function loadBusinessDocuments(){const node=$('#businessDocsWorkspace'),result=await dataApi('ops/records/evidence?'+new URLSearchParams({page:workspacePages.evidence,page_size:20}));node.innerHTML=result.items.map(e=>`<div class="list-item"><strong>${text(e.title)}</strong><p>${formatDate(e.captured_at)} · 业务原始证据</p>${e.url?`<a href="${text(e.url)}" target="_blank" rel="noreferrer">原文</a>`:''}<button class="button secondary" data-document-review="${e.id}">查看关联待审数据</button></div>`).join('');node.querySelectorAll('[data-document-review]').forEach(b=>b.onclick=()=>openMaterial(b.dataset.documentReview));pager(node,result,p=>{workspacePages.evidence=p;loadBusinessDocuments()});}
function renderReleaseHistory(){const select=$('#releaseSelect');select.innerHTML=state.releases.map(r=>`<option value="${r.id}">${text(releaseLabel(r))} · ${text(r.name)}</option>`).join('');state.selectedReleaseId=select.value;loadPublishedFacts().then(renderLegacyPublishedFacts);}
document.addEventListener('click',event=>{const b=event.target.closest('button');if(!b)return;if(b.dataset.captureTab){captureTab=b.dataset.captureTab;loadCapture()}if(b.dataset.manualForm){manualForm=b.dataset.manualForm;loadCapture()}});
document.addEventListener('DOMContentLoaded',()=>load().catch(error=>notice(error.message,true)));
load().catch(error=>notice(error.message,true));
