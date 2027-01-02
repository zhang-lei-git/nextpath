// Exercise actual page/component methods with a minimal WeChat runtime.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const path = require('path');
const root = path.resolve(__dirname, '../../miniprogram');
let checks = 0;
function page(relative, overrides = {}) {
  let definition;
  const sandbox = {Page:p=>definition=p,Component:p=>definition=p,require:(name)=>String(name).endsWith('/share') ? require(require('path').resolve(__dirname,'../../miniprogram/utils/share.js')) : name.endsWith('/onboarding') ? {signedIn:()=>true,startEntry:()=>{}} : name.endsWith('/recommendations') ? recommendations.exports : name.endsWith('/navigation') || name.endsWith('/report-view') || name.endsWith('/home-sample') || name.endsWith('/confidence-guardrails') || name.endsWith('/format-utils') ? require(path.join(root,'utils',path.basename(name))) : ({request:async()=>({}),track:()=>{}}),
    wx:{},getApp:()=>({globalData:{accessToken:'isolated'}}),setTimeout:()=>0,clearTimeout:()=>{},console,...overrides};
  const pageWx = overrides.wx || {}
  const recommendations = {exports:{}};
  vm.runInNewContext(fs.readFileSync(path.join(root,'utils/recommendations.js'),'utf8'),{
    module:recommendations,require:(name)=>name.endsWith('/confidence-guardrails') ? require(path.join(root,'utils/confidence-guardrails.js')) : require(path.join(root,'utils/navigation.js')),wx:pageWx
  });
  vm.runInNewContext(fs.readFileSync(path.join(root,relative),'utf8'),sandbox);
  definition.data = JSON.parse(JSON.stringify(definition.data || {}));
  definition.setData = function(values) {for(const [key,value] of Object.entries(values)){const parts=key.split('.');let obj=this.data;for(const part of parts.slice(0,-1)) obj=obj[part] ||= {};obj[parts.at(-1)]=value}};
  return definition;
}
const entry = page('pages/score-entry/index.js');
entry.data.subjects = [{key:'math',fullMark:120},{key:'chinese',fullMark:120},{key:'pe',fullMark:60}];
entry.data.form.culture_total = '520';
entry.updateSubject({currentTarget:{dataset:{key:'math'}},detail:{value:'100'}});
assert.equal(entry.data.form.culture_total,'520'); checks++;
assert.equal(entry.isCompleteSubjectSet(entry.data.form.scores),false); checks++;
entry.data.subjects=[]; assert.equal(entry.isCompleteSubjectSet({pe:60}),false); checks++;
entry.data.form.grade_rank='15'; entry.data.form.grade_size='';
assert.equal(entry.validateAnomalies().length,0); checks++;
entry.data.form.grade_rank='0'; assert.ok(entry.validateAnomalies().length); checks++;
let navigated='';
const home = page('pages/home/index.js',{wx:{navigateTo:({url})=>navigated=url}});
const conditionalHome = home.buildHomeView({forecast:{candidate_count_confidence:'rank_coordinate_only',reasonable_projection:{position_available:true,estimated_rank_range:[30000,38000]}}});
assert.equal(conditionalHome.hero.rankDisplay,'约 30,000–38,000 名'); checks++;
home.data.dashboard={cohort_year:2027}; home.openSchool({currentTarget:{dataset:{name:'学校A'}}});
assert.ok(navigated.includes('/school-detail/') && navigated.includes('2027')); checks++;
home.data.home={current:{estimated_rank_range:[33000,42000]}};
home.goSchools({currentTarget:{dataset:{scenario:'current'}}});
assert.ok(navigated.includes('rank_low=33000') && navigated.includes('rank_high=42000')); checks++;
const compactHome = home.buildHomeView({forecast:{reasonable_projection:{title:"中考预估",estimated_rank_range:[25000,32000]},exam_outcomes:[
  {key:'steady',title:'正常发挥',estimated_rank_range:[25000,32000],representative_schools:['学校A']},
  {key:'strong',title:'发挥较好',estimated_rank_range:[21000,25000]},
  {key:'variable',title:'成绩有波动',estimated_rank_range:[32000,35000]}
]}});
assert.equal(compactHome.projection.title,'中考预估');
checks++;
const tiers = home.buildHomeView({
  latest_exam:{name:'三模',total_score:529.5},target_school:'目标高中',
  forecast:{current_snapshot:{position_available:true,estimated_rank_range:[28700,36800],
    school_candidates:{reach:['A','B','C'],match:['D','E','F','G','H'],safe:['I','J']}},
    target_comparison:{school:'目标高中',current_gap_rank_range:[2700,9900],current_rank_gap:6300}},
  change_summary:{comparable:true,total_delta:14.5,previous_exam_name:'二模'}
});
assert.equal(tiers.cards[0].count,10);
assert.equal(tiers.cards[0].groups.map(item=>item.schools.length).join(','),'3,5,2');
assert.equal(tiers.cards[0].groups.map(item=>item.label).join(','),'冲,稳,保');
assert.equal(tiers.target.gapMain,'差约 6,300 名');
assert.equal(tiers.hero.deltaText,'较上次 +14.5'); checks++;
home.data.home=compactHome;
home.goSchools({currentTarget:{dataset:{scenario:'projection'}}});
assert.ok(navigated.includes('rank_low=25000') && navigated.includes('rank_high=32000')); checks++;
home.goToAnalysis(); assert.equal(navigated,'/pages/analysis/index'); checks++;
const analysis = page('pages/analysis/index.js',{wx:{navigateTo:({url})=>navigated=url}});
analysis.data.year=2027; analysis.data.region='西咸新区';
analysis.data.groups=[{key:'reasonable_projection',title:'按中考预估看',scenario:{estimated_rank_range:[22000,35000],school_tiers:{}}}];
analysis.openGroupSchools({currentTarget:{dataset:{key:'reasonable_projection'}}});
assert.ok(navigated.includes('/schools/index?') && navigated.includes('rank_low=22000') && navigated.includes('2027') && navigated.includes(encodeURIComponent('西咸新区'))); checks++;
const schools = page('pages/schools/index.js');
schools.data.rankLow=33000; schools.data.rankHigh=42000;
schools.input({currentTarget:{dataset:{field:'query'}},detail:{value:'高中'}});
assert.equal(schools.data.rankLow,33000); checks++;
schools.input({currentTarget:{dataset:{field:'rank'}},detail:{value:'12000'}});
assert.equal(schools.data.rankLow,null); assert.equal(schools.data.rankHigh,null); checks++;
const chart=page('components/trend-chart/index.js');
const operations=[];
const context = new Proxy({}, {get:(_,key)=> (...args)=>operations.push([key,...args]),set:()=>true});
const instance={ctx:context,width:360,height:220,data:{mode:'rank',rankScope:'grade',points:[{grade_rank:30,exam_date:'2026-10-01'},{grade_rank:20,exam_date:'2026-11-01'}]}};
Object.assign(instance,chart.methods); instance.drawChart(); assert.ok(operations.length); checks++;
instance.data.mode='score'; assert.equal(instance.getValue({total_score:0}),0); checks++;
async function verifyHomeRetries() {
  const responses = [];
  let requested = 0;
  let loginOpened = 0;
  const app = {
    whenIdentityReady:async()=>{},
    globalData:{accessToken:'isolated'},
    clearIdentity(){ this.globalData.accessToken = ''; },
    leavePersonalService(){ this.clearIdentity(); loginOpened++; }
  };
  const source = fs.readFileSync(path.join(root,'utils/request.js'),'utf8');
  const requestModule = {exports:{}};
  vm.runInNewContext(source,{
    module:requestModule,require:()=>({API_BASE_URL:'https://test.invalid'}),
    getApp:()=>app,setTimeout:fn=>fn(),
    wx:{request:options=>{ requested++; responses.shift()(options); }}
  });
  const request = requestModule.exports.request;
  const requestFailure = ({fail})=>fail({errMsg:'模拟连接中断'});
  const liveHome = page('pages/home/index.js', {
    require:name=>String(name).endsWith('/share') ? require(require('path').resolve(__dirname,'../../miniprogram/utils/share.js')) : name.endsWith('/onboarding') ? {signedIn:()=>true,startEntry:()=>{}} : name.endsWith('/recommendations') ? require(path.join(root,'utils/recommendations')) :
      name.endsWith('/navigation') ? require(path.join(root,'utils/navigation')) : name.endsWith('/home-sample') ? require(path.join(root,'utils/home-sample')) : name.endsWith('/confidence-guardrails') ? require(path.join(root,'utils/confidence-guardrails')) : name.endsWith('/format-utils') ? require(path.join(root,'utils/format-utils')) : {request,track(){}},
    wx:{getStorageSync(){throw Error('模拟本地存储错误');}}
  });
  const dashboard = {
    profile_complete:true,latest_exam:{name:'三模',total_score:529.5,analysis_status:'completed'},change_summary:{reference_change:'招生资料有更新'},report_id:'report',
    forecast:{current_snapshot:{position_available:true},reasonable_projection:{position_available:true}}
  };
  responses.push(requestFailure, ({success})=>success({statusCode:200,data:dashboard}));
  await liveHome.loadDashboard();
  assert.equal(requested,2); assert.equal(liveHome.data.home.cards.length,2);
  assert.equal(Object.hasOwn(liveHome.data.home,'referenceChange'),false); assert.equal(liveHome.data.loadError,false); checks++;
  responses.push(({success})=>success({statusCode:502,data:null}),requestFailure);
  await liveHome.loadDashboard();
  assert.equal(requested,4); assert.equal(liveHome.data.home.cards.length,2);
  assert.equal(liveHome.data.loadError,true); checks++;
  responses.push(({success})=>success({statusCode:401,data:null}));
  await assert.rejects(request({path:'/dashboard',retryRead:true}),{status:401});
  assert.equal(requested,5); assert.equal(loginOpened,1); checks++;
  responses.push(requestFailure);
  await assert.rejects(request({path:'/exams',method:'POST',retryRead:true}));
  assert.equal(requested,6); checks++;
}
async function verifyScoreCards() {
  const scores = page('pages/scores/index.js', {
    require:name=>String(name).endsWith('/share') ? require(require('path').resolve(__dirname,'../../miniprogram/utils/share.js')) : name.endsWith('/onboarding') ? {signedIn:()=>true} : {
      request:async({path})=>{
        if (path === '/exams/trend') throw Error('模拟趋势请求失败');
        return [
          {total_score:474.75,inclusive_total_score:534.75,analysis_full_mark:640,class_rank:27},
          {total_score:529.5,inclusive_total_score:529.5,analysis_full_mark:640},
          {total_score:520,inclusive_total_score:520,analysis_full_mark:640,physical_score:0}
        ];
      }
    }
  });
  await scores.load();
  assert.equal(scores.data.exams.map(item=>item.score_rate).join(','),'83.6%,82.7%,81.3%');
  assert.equal(scores.data.exams[0].position_summary,'班级第 27 名');
  assert.equal(scores.data.exams[0].inclusive_total_score,534.75);
  assert.ok(fs.readFileSync(path.join(root,'pages/scores/index.wxml'),'utf8').includes('{{item.inclusive_total_score}}'));
  checks++;
}
async function verifyDeletingScore() {
  let modal;
  const calls = [];
  const cleared = [];
  let wentBack = false;
  const edit = page('pages/score-entry/index.js', {
    require:(name)=>String(name).endsWith('/share') ? require(require('path').resolve(__dirname,'../../miniprogram/utils/share.js')) : ({request:async({path,method})=>{calls.push([path,method])}}),
    getCurrentPages:()=>[{route:'pages/scores/index'},{route:'pages/score-entry/index'}],
    wx:{showModal:options=>{modal = options},showToast(){},navigateBack(){wentBack = true},removeStorageSync:key=>cleared.push(key)}
  });
  assert.ok(!fs.readFileSync(path.join(root,'pages/scores/index.wxml'),'utf8').includes('confirmDelete'));
  assert.match(fs.readFileSync(path.join(root,'pages/score-entry/index.wxml'),'utf8'), /保存并查看报告[\s\S]*?wx:if="{{examId}}"[\s\S]*?bindtap="confirmDelete"/);
  edit.confirmDelete();
  assert.equal(modal,undefined);
  edit.data.examId = 'exam-1';
  edit.data.form.name = '尚未保存的新名字';
  edit.savedExamName = '一模';
  edit.draftKey = 'nextpath-score-draft-isolated-exam-1';
  edit.confirmDelete();
  assert.ok(modal.content.includes('一模'));
  assert.ok(!modal.content.includes(edit.data.form.name));
  await modal.success({confirm:false});
  assert.equal(calls.length,0);
  assert.equal(edit.saved,undefined);
  assert.equal(wentBack,false);
  edit.confirmDelete();
  await modal.success({confirm:true});
  assert.deepEqual(calls,[['/exams/exam-1','DELETE']]);
  assert.deepEqual(cleared,['nextpath-score-draft-isolated-exam-1']);
  assert.equal(wentBack,true);
  assert.equal(edit.saved,true);
  assert.equal(edit.data.deleting,false);
  checks++;
}
verifyHomeRetries().then(verifyScoreCards).then(verifyDeletingScore).then(()=>console.log(JSON.stringify({suite:'miniprogram-page-logic',checks,passed:checks})))
  .catch(error=>{ console.error(error); process.exitCode=1; });
