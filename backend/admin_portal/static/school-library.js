// School-centred operations inside 基础数据; existing audit/review/release APIs.
let libraryRows=[],libraryDetail=null;
let libraryPage=1,libraryTotal=0;
const sectionLabels={basic:'基本信息',classes:'班型与培养',outcomes:'升学表现',conditions:'就读条件'};
const schoolFields={basic:{short_name:'简称',aliases:'别名（每行一个）',level:'学校类型',ownership:'公办/民办',district:'所在区',address:'地址',summary:'学校介绍',phone:'电话',website:'官网'},
  classes:{summary:'培养说明',classes:'班型（每行一个）',source_title:'来源标题',source_url:'来源链接',note:'适用说明'},
  outcomes:{summary:'升学表现说明',cohort_year:'毕业届别',sample_size:'统计人数',statistical_scope:'统计对象（全校/具体班型）',first_tier_rate:'一本比例（0至1）',six_hundred_rate:'600分比例（0至1）',high_score_count:'高分人数',double_first_class_rate:'双一流比例（0至1）',undergraduate_rate:'本科比例（0至1）',source_title:'来源标题',source_url:'来源链接',note:'限制说明'},
  conditions:{summary:'就读说明',boarding:'住宿',tuition:'收费',management:'管理',transport:'交通',note:'适用说明'}};
let schoolRequest = 0
let schoolDetailRequest = 0
let schoolFilter = { query: '', district: '', completeness: '' }
const schoolPageSize = 20

async function refreshSchoolLibrary() {
  const ticket = ++schoolRequest
  const node = $('#schoolLibraryList')
  const params = new URLSearchParams({
    page: libraryPage, page_size: schoolPageSize, query: schoolFilter.query,
    district: schoolFilter.district, missing: schoolFilter.completeness === 'missing',
    complete: schoolFilter.completeness === 'complete'
  })
  node.setAttribute('aria-busy', 'true')
  $('#refreshSchoolLibrary').disabled = true
  $('#schoolLibrarySummary').textContent = '正在读取学校档案…'
  try {
    const result = await dataApi('ops/schools?' + params)
    if (ticket !== schoolRequest) return
    libraryRows = result.items
    libraryTotal = result.total
    const district = $('#schoolLibraryDistrict')
    const selected = district.value
    district.innerHTML = '<option value="">全部区域</option>' + result.districts.map(name =>
      `<option value="${text(name)}">${text(name)}</option>`).join('')
    district.value = selected
    renderSchoolLibrary()
  } catch (error) {
    if (ticket !== schoolRequest) return
    $('#schoolLibrarySummary').textContent = '学校档案暂时无法读取'
    node.innerHTML = '<p class="empty">请检查网络后重新查询。</p>'
    notice(error.message, true)
  } finally {
    if (ticket === schoolRequest) {
      node.setAttribute('aria-busy', 'false')
      $('#refreshSchoolLibrary').disabled = false
    }
  }
}

function renderSchoolLibrary() {
  const rows = libraryRows.map(school => `<tr>
    <td><strong>${text(school.name)}</strong><p class="muted school-code">${text([school.school_code, school.campus].filter(Boolean).join(' · '))}</p></td>
    <td>${text(school.district || '待补')}</td><td>${text(school.ownership || '待补')}</td>
    <td class="muted">${text(school.missing_sections.join('、') || '资料齐全')}</td>
    <td>${school.has_pending_revision ? '<span class="badge pending_review">有待审修订</span>' : '<span class="badge approved">已发布</span>'}</td>
    <td><button type="button" class="button text-action" data-school-library-id="${text(school.id)}" aria-label="查看 ${text(school.name)}">查看详情 ›</button></td>
  </tr>`).join('') || '<tr><td colspan="6" class="library-state">没有符合条件的学校，请调整筛选条件。</td></tr>'
  const pages = Math.max(1, Math.ceil(libraryTotal / schoolPageSize))
  const interval = libraryTotal ? `第 ${(libraryPage - 1) * schoolPageSize + 1}–${Math.min(libraryPage * schoolPageSize, libraryTotal)} 条 · 第 ${libraryPage} / ${pages} 页` : '0 条记录'
  $('#schoolLibrarySummary').textContent = `共 ${libraryTotal} 所学校／校区`
  $('#schoolLibraryList').innerHTML = `<div class="school-table-scroll"><table class="school-table">
    <thead><tr><th scope="col">学校／校区</th><th scope="col">区域</th><th scope="col">性质</th><th scope="col">待补资料</th><th scope="col">资料更新</th><th scope="col">操作</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <div class="school-pager"><span class="muted">${interval}</span><div class="actions">
    <button type="button" class="button secondary" id="libraryPrev" ${libraryPage === 1 ? 'disabled' : ''}>上一页</button>
    <button type="button" class="button secondary" id="libraryNext" ${libraryPage >= pages ? 'disabled' : ''}>下一页</button></div></div>`
  $('#libraryPrev').onclick = () => { if (libraryPage > 1) { libraryPage--; refreshSchoolLibrary() } }
  $('#libraryNext').onclick = () => { if (libraryPage < pages) { libraryPage++; refreshSchoolLibrary() } }
}

async function openLibrarySchool(id) {
  const detail = $('#schoolLibraryDetail')
  const ticket = ++schoolDetailRequest
  if (!detail.open) {
    detail.innerHTML = '<header class="school-drawer-header"><h2 id="schoolDrawerTitle">学校档案</h2><button type="button" class="button text-action" id="libraryBack">关闭</button></header><p class="school-drawer-body" role="status">正在读取学校档案…</p>'
    detail.showModal()
  }
  try {
    const result = await dataApi(`school-library/${encodeURIComponent(id)}`)
    if (!detail.open || ticket !== schoolDetailRequest) return
    libraryDetail = result
    renderLibraryDetail()
    detail.scrollTop = 0
  } catch (error) {
    if (detail.open && ticket === schoolDetailRequest) {
      detail.innerHTML = '<header class="school-drawer-header"><h2 id="schoolDrawerTitle">学校档案</h2><button type="button" class="button text-action" id="libraryBack">关闭</button></header><p class="school-drawer-body">暂时无法读取学校档案，请关闭后重试。</p>'
      notice(error.message, true)
    }
  }
}

function detailFacts(rows, publishable = false) {
  return rows.map(fact => `<div class="list-item">
    <p class="muted">${text(fact.reference_year || fact.year)} 年</p>
    <div class="school-fact-value">${factValueHtml(fact)}</div>
    <button type="button" class="button text-action" data-school-lineage="${text(fact.id)}">来源与变更记录</button>
    ${publishable ? `<button type="button" class="button text-action" data-school-publish="${text(fact.id)}">预览发布</button>` : ''}
  </div>`).join('')
}

function renderLibraryDetail() {
  const { school, facts, candidates, approved_revisions } = libraryDetail
  const sections = Object.entries(sectionLabels).map(([key, label]) => {
    const rows = facts.filter(fact => fact.field === (key === 'basic' ? '学校基本信息' : label))
    return `<section class="panel">
      <div class="panel-head"><h3>${label}</h3><button type="button" class="button text-action" data-school-revise="${key}">新增／修订</button></div>
      ${detailFacts(rows) || '<p class="muted">此栏目暂无已发布资料。</p>'}
    </section>`
  }).join('')
  const queue = candidates.map(fact => `<div class="list-item"><strong>${text(fact.field)} · ${text(fact.year)} 年</strong>
    ${factValueHtml(fact)}
    <button type="button" class="button text-action" data-school-lineage="${text(fact.id)}">原始证据</button>
    <button type="button" class="button text-action" data-school-adopt="${text(fact.id)}">整理为修订</button></div>`).join('')
  $('#schoolLibraryDetail').innerHTML = `
    <header class="school-drawer-header"><div><h2 id="schoolDrawerTitle">${text(school.name)}</h2><p class="muted">${text([school.school_code, school.campus, school.district].filter(Boolean).join(' · '))}</p></div><button type="button" class="button text-action" id="libraryBack">关闭</button></header>
    <div class="school-drawer-body">
      <div class="library-missing"><strong>资料缺口</strong><div>${text(school.missing_sections.join('、') || '资料齐全')}</div></div>
      ${sections}
      <section class="panel"><h3>招生与录取</h3>${detailFacts(facts.filter(fact => fact.fact_type === 'admission')) || '暂无已发布记录'}</section>
      <section class="panel"><h3>待核对资料</h3>${queue || '暂无待核对资料'}</section>
      <section class="panel"><h3>已审核修订</h3>${detailFacts(approved_revisions || state.facts.filter(fact => fact.scope?.school_id === school.id && fact.status === 'approved' && !facts.some(item => item.id === fact.id)), true) || '暂无待发布修订'}</section>
    </div>`
  $('#libraryBack').focus()
}
function reviseSchool(section,adopted){
  const detail=libraryDetail,school=detail.school,label=section==='basic'?'学校基本信息':sectionLabels[section];
  const current=detail.facts.find(f=>f.field===label),value=adopted ? adopted.value : current?.value || {};
  const dialog=document.createElement('dialog');
  dialog.innerHTML=`<form class="form-stack"><h2>${text(school.name)} · ${sectionLabels[section]}</h2><p>提交后进入待审核，线上资料保持当前版本。</p><label>资料年度<input name="year" type="number" min="2020" max="2100" value="${adopted?.year || current?.reference_year || 2026}" required></label>${Object.entries(schoolFields[section]).map(([key,label])=>`<label>${text(label)}<textarea name="${key}" rows="2">${text(Array.isArray(value[key])?value[key].join('\n'):value[key] ?? '')}</textarea></label>`).join('')}<label>原始证据<select name="evidence_id" required><option value="">请选择</option>${(adopted?.evidence_ids || current?.evidence_ids || []).map(id=>`<option value="${text(id)}" selected>已关联证据</option>`).join('')}</select></label><label>修订原因与核对说明<textarea name="reason" required></textarea></label><button class="button">提交修订</button><button type="button" data-cancel class="button secondary">取消</button></form>`;
  workspaceDrawer(dialog,school.name+' · '+sectionLabels[section]);attachEvidencePicker(dialog.querySelector('select[name=evidence_id]'));dialog.querySelector('[data-cancel]').onclick=()=>{dialog.close();dialog.remove()};
  dialog.querySelector('form').onsubmit=async event=>{
    event.preventDefault();const form=Object.fromEntries(new FormData(event.currentTarget)),payload={};
    for(const key of Object.keys(schoolFields[section])){
      const input=form[key].trim();
      if(key==='classes' || key==='aliases')payload[key]=input.split('\n').map(v=>v.trim()).filter(Boolean);
      else if(key.endsWith('_rate') || ['cohort_year','sample_size','high_score_count'].includes(key)){if(input)payload[key]=Number(input)}
      else payload[key]=input;
    }
    try{await dataApi(`school-library/${school.id}/revisions`,{method:'POST',body:JSON.stringify({region:'西安',reference_year:Number(form.year),section,source_fact_id:current?.id || null,value:payload,evidence_ids:[form.evidence_id],reason:form.reason})});dialog.close();dialog.remove();notice('已进入待审核；请在审核发布中核对通过');await load();await openLibrarySchool(school.id);}catch(error){dialogError(dialog,error.message)}
  };
}
document.addEventListener('click',async event=>{
  const button=event.target.closest('button');if(!button)return;
  if(button.id==='libraryBack') $('#schoolLibraryDetail').close();
  if(button.dataset.schoolLibraryId)await openLibrarySchool(button.dataset.schoolLibraryId);
  if(button.dataset.schoolLineage)await showLineage(button.dataset.schoolLineage);
  if(button.dataset.schoolRevise)reviseSchool(button.dataset.schoolRevise);
  if(button.dataset.schoolAdopt){const fact=libraryDetail.candidates.find(f=>f.id===button.dataset.schoolAdopt);const section=Object.entries(sectionLabels).find(([k,v])=>fact.field.includes(v))?.[0] || (fact.field.includes('升学')?'outcomes':fact.field.includes('班型')?'classes':'basic');reviseSchool(section,fact);}
  if(button.dataset.schoolPublish){try{const id=button.dataset.schoolPublish,preview=await dataApi(`school-revisions/${id}/preview`);
    if(preview.already_published){notice('此修订已发布');return;}
    const dialog=document.createElement('dialog');dialog.innerHTML=`<h2>发布预览</h2><p>${text(preview.name)} · ${text(preview.field)} · ${preview.year}年</p><h3>原值</h3><pre style="white-space:pre-wrap">${text(JSON.stringify(preview.before,null,2))}</pre><h3>新值</h3><pre style="white-space:pre-wrap">${text(JSON.stringify(preview.after,null,2))}</pre><p>${text(preview.affects)}</p><button class="button" data-confirm>确认发布</button><button class="button secondary" data-cancel>取消</button>`;
    document.body.appendChild(dialog);dialog.showModal();dialog.querySelector('[data-cancel]').onclick=()=>{dialog.close();dialog.remove()};dialog.querySelector('[data-confirm]').onclick=async()=>{try{await dataApi(`school-revisions/${id}/publish`,{method:'POST'});dialog.close();dialog.remove();notice('学校资料已发布');await load();await refreshSchoolLibrary();await openLibrarySchool(libraryDetail.school.id);}catch(error){notice(error.message,true)}};
  }catch(error){notice(error.message,true)}}
});
$('#schoolLibraryFilters').addEventListener('submit', event => {
  event.preventDefault()
  schoolFilter = {
    query: $('#schoolLibraryQuery').value.trim(),
    district: $('#schoolLibraryDistrict').value,
    completeness: $('#schoolLibraryMissing').value
  }
  libraryPage = 1
  refreshSchoolLibrary()
})
$('#schoolLibraryFilters').addEventListener('reset', () => {
  schoolFilter = { query: '', district: '', completeness: '' }
  libraryPage = 1
  refreshSchoolLibrary()
})
$('#schoolLibraryDetail').addEventListener('close', () => { schoolDetailRequest++ })
$('#libraryIntake').addEventListener('click', () => {
  document.querySelector('[data-view="capture"]').click()
  document.querySelector('[data-capture-tab="manual"]').click()
  document.querySelector('[data-manual-form="quickMaterialForm"]').click()
  $('#quickMaterialForm').querySelector('[name="title"]').focus()
})
