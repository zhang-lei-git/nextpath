// School-centred operations inside 基础数据; existing audit/review/release APIs.
let libraryRows=[],libraryDetail=null;
let libraryPage=1,libraryTotal=0;
const sectionLabels={basic:'基本信息',classes:'班型与培养',outcomes:'升学表现',conditions:'就读条件'};
const schoolFields={basic:{short_name:'简称',aliases:'别名（每行一个）',level:'学校类型',ownership:'公办/民办',district:'所在区',address:'地址',summary:'学校介绍',phone:'电话',website:'官网'},
  classes:{summary:'培养说明',classes:'班型（每行一个）',source_title:'来源标题',source_url:'来源链接',note:'适用说明'},
  outcomes:{summary:'升学表现说明',cohort_year:'毕业届别',sample_size:'统计人数',statistical_scope:'统计对象（全校/具体班型）',first_tier_rate:'一本比例（0至1）',six_hundred_rate:'600分比例（0至1）',high_score_count:'高分人数',double_first_class_rate:'双一流比例（0至1）',undergraduate_rate:'本科比例（0至1）',source_title:'来源标题',source_url:'来源链接',note:'限制说明'},
  conditions:{summary:'就读说明',boarding:'住宿',tuition:'收费',management:'管理',transport:'交通',note:'适用说明'}};
async function refreshSchoolLibrary(){
  try{const result=await dataApi('ops/schools?'+new URLSearchParams({page:libraryPage,page_size:20,query:$('#schoolLibraryQuery').value.trim(),district:$('#schoolLibraryDistrict').value,missing:$('#schoolLibraryMissing').value==='missing'}));libraryRows=result.items;libraryTotal=result.total;
    const selected=$('#schoolLibraryDistrict').value;
    $('#schoolLibraryDistrict').innerHTML='<option value="">全部区域</option>'+result.districts.map(d=>`<option>${text(d)}</option>`).join('');
    $('#schoolLibraryDistrict').value=selected;renderSchoolLibrary();
  }catch(error){notice(error.message,true)}
}
function renderSchoolLibrary(){
  const rows=libraryRows;
  $('#schoolLibrarySummary').textContent=`共${libraryTotal}所学校/校区 · 第${libraryPage}页 · 每页20所`;
  $('#schoolLibraryList').innerHTML=rows.map(row=>`<div class="list-item"><strong>${text(row.name)}</strong><p>${text(row.campus)} · ${text(row.school_code)} · ${text(row.district || '')} · ${text(row.ownership || '')}</p><p>待补栏目：${text(row.missing_sections.join('、') || '无')}</p><button class="button small secondary" data-school-library-id="${row.id}">查看档案</button></div>`).join('') || '<div class="empty">未找到对应学校</div>';
  const pager=document.createElement('div');pager.className='actions';pager.innerHTML=`<button class="button secondary" id="libraryPrev" ${libraryPage===1?'disabled':''}>上一页</button><button class="button secondary" id="libraryNext" ${libraryPage*20>=libraryTotal?'disabled':''}>下一页</button>`;$('#schoolLibraryList').appendChild(pager);
  $('#libraryPrev').onclick=()=>{libraryPage--;refreshSchoolLibrary()};$('#libraryNext').onclick=()=>{libraryPage++;refreshSchoolLibrary()};
}
async function openLibrarySchool(id){
  try{libraryDetail=await dataApi(`school-library/${id}`);renderLibraryDetail();$('#schoolLibraryList').hidden=true;$('#schoolLibraryDetail').hidden=false;$('#schoolLibraryDetail').scrollIntoView({behavior:'smooth'});}catch(error){notice(error.message,true)}
}
function renderLibraryDetail(){
  const {school,facts,candidates}=libraryDetail;
  const sections=Object.entries(sectionLabels).map(([key,label])=>{
    const rows=facts.filter(f=>f.field===(key==='basic'?'学校基本信息':label));
    return `<section class="panel"><div class="panel-head"><h3>${label}</h3><button class="button small secondary" data-school-revise="${key}">新增/修订</button></div>${rows.map(f=>`<div class="list-item"><p>${f.reference_year}年 · ${text(f.confidence)}</p><dl>${Object.entries(f.value).filter(([k,v])=>v!=='' && v!==null && k!=='school_stage').map(([k,v])=>`<div><dt>${text(schoolFields[key][k] || ({school_code:'学校代码',campus:'校区'})[k] || k)}</dt><dd>${text(Array.isArray(v)?v.join('、'):v)}</dd></div>`).join('')}</dl><button class="button small secondary" data-school-lineage="${f.id}">来源与变更记录</button></div>`).join('') || '<p class="muted">此栏目尚无已发布资料；可从旧资料或新来源整理核对。</p>'}</section>`;
  }).join('');
  $('#schoolLibraryDetail').innerHTML=`<button class="button secondary" id="libraryBack">返回学校列表</button><h2>${text(school.name)} · ${text(school.campus)}</h2>${sections}<section class="panel"><h3>招生与录取</h3>${facts.filter(f=>f.fact_type==='admission').map(f=>`<div class="list-item">${f.reference_year}年 ${text(f.field)}：${text(JSON.stringify(f.value))}<button class="button small secondary" data-school-lineage="${f.id}">来源</button></div>`).join('') || '暂无已发布记录'}</section><section class="panel"><h3>待核对资料</h3>${candidates.map(f=>`<div class="list-item"><strong>${text(f.field)} · ${f.year}年</strong><p>${text(JSON.stringify(f.value))}</p><button class="button small secondary" data-school-lineage="${f.id}">原始证据</button><button class="button small secondary" data-school-adopt="${f.id}">整理为修订</button></div>`).join('') || '暂无待核对资料'}</section><section class="panel"><h3>已审核修订</h3>${state.facts.filter(f=>f.scope.school_id===school.id && f.status==='approved').map(f=>`<div class="list-item">${text(f.field)} · ${f.reference_year}年 <button class="button small" data-school-publish="${f.id}">预览发布</button></div>`).join('') || '暂无'}</section>`;
}
function reviseSchool(section,adopted){
  const detail=libraryDetail,school=detail.school,label=section==='basic'?'学校基本信息':sectionLabels[section];
  const current=detail.facts.find(f=>f.field===label),value=adopted ? adopted.value : current?.value || {};
  const dialog=document.createElement('dialog');
  dialog.innerHTML=`<form class="form-stack"><h2>${text(school.name)} · ${sectionLabels[section]}</h2><p>提交后进入待审核，线上资料保持当前版本。</p><label>资料年度<input name="year" type="number" min="2020" max="2100" value="${adopted?.year || current?.reference_year || 2026}" required></label>${Object.entries(schoolFields[section]).map(([key,label])=>`<label>${text(label)}<textarea name="${key}" rows="2">${text(Array.isArray(value[key])?value[key].join('\n'):value[key] ?? '')}</textarea></label>`).join('')}<label>原始证据<select name="evidence_id" required><option value="">请选择</option>${state.evidence.map(e=>`<option value="${e.id}" ${(adopted?.evidence_ids || current?.evidence_ids || []).includes(e.id)?'selected':''}>${text(e.title)}</option>`).join('')}</select></label><label>修订原因与核对说明<textarea name="reason" required></textarea></label><button class="button">提交修订</button><button type="button" data-cancel class="button secondary">取消</button></form>`;
  document.body.appendChild(dialog);dialog.showModal();dialog.querySelector('[data-cancel]').onclick=()=>{dialog.close();dialog.remove()};
  dialog.querySelector('form').onsubmit=async event=>{
    event.preventDefault();const form=Object.fromEntries(new FormData(event.currentTarget)),payload={};
    for(const key of Object.keys(schoolFields[section])){
      const input=form[key].trim();
      if(key==='classes' || key==='aliases')payload[key]=input.split('\n').map(v=>v.trim()).filter(Boolean);
      else if(key.endsWith('_rate') || ['cohort_year','sample_size','high_score_count'].includes(key)){if(input)payload[key]=Number(input)}
      else payload[key]=input;
    }
    try{await dataApi(`school-library/${school.id}/revisions`,{method:'POST',body:JSON.stringify({region:'西安',reference_year:Number(form.year),section,source_fact_id:current?.id || null,value:payload,evidence_ids:[form.evidence_id],reason:form.reason})});dialog.close();dialog.remove();notice('已进入待审核；请在审核发布中核对通过');await load();await openLibrarySchool(school.id);}catch(error){notice(error.message,true)}
  };
}
document.addEventListener('click',async event=>{
  const button=event.target.closest('button');if(!button)return;
  if(button.id==='libraryBack'){$('#schoolLibraryList').hidden=false;$('#schoolLibraryDetail').hidden=true;}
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
$('#refreshSchoolLibrary').onclick=refreshSchoolLibrary;
['schoolLibraryQuery','schoolLibraryDistrict','schoolLibraryMissing'].forEach(id=>$('#'+id).addEventListener(id==='schoolLibraryQuery'?'change':'change',()=>{libraryPage=1;refreshSchoolLibrary()}));
document.querySelector('[data-view="data"]').addEventListener('click',refreshSchoolLibrary);
