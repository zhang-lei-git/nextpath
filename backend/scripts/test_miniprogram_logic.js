// Exercise actual page/component methods with a minimal WeChat runtime.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const path = require('path');
const root = path.resolve(__dirname, '../../miniprogram');
let checks = 0;
function page(relative, overrides = {}) {
  let definition;
  const sandbox = {Page:p=>definition=p,Component:p=>definition=p,require:(name)=>name.endsWith('/navigation') ? require(path.join(root,'utils/navigation.js')) : ({request:async()=>({}),track:()=>{}}),
    wx:{},getApp:()=>({globalData:{accessToken:'isolated'}}),setTimeout:()=>0,clearTimeout:()=>{},console,...overrides};
  vm.runInNewContext(fs.readFileSync(path.join(root,relative),'utf8'),sandbox);
  definition.data = JSON.parse(JSON.stringify(definition.data || {}));
  definition.setData = function(values) {for(const [key,value] of Object.entries(values)){const parts=key.split('.');let obj=this.data;for(const part of parts.slice(0,-1)) obj=obj[part] ||= {};obj[parts.at(-1)]=value}};
  return definition;
}
const entry = page('pages/score-entry/index.js');
entry.data.subjects = [{key:'math',fullMark:120},{key:'chinese',fullMark:120},{key:'pe',fullMark:60}];
entry.data.form.total_score = '520';
entry.updateSubject({currentTarget:{dataset:{key:'math'}},detail:{value:'100'}});
assert.equal(entry.data.form.total_score,'520'); checks++;
assert.equal(entry.isCompleteSubjectSet(entry.data.form.scores),false); checks++;
entry.data.subjects=[]; assert.equal(entry.isCompleteSubjectSet({pe:60}),false); checks++;
entry.data.form.grade_rank='15'; entry.data.form.grade_size='';
assert.equal(entry.validateAnomalies().length,0); checks++;
entry.data.form.grade_rank='0'; assert.ok(entry.validateAnomalies().length); checks++;
let navigated='';
const home = page('pages/home/index.js',{wx:{navigateTo:({url})=>navigated=url}});
const conditionalHome = home.buildHomeView({forecast:{candidate_count_confidence:'rank_coordinate_only',reasonable_projection:{estimated_rank_range:[30000,38000]}}});
assert.ok(conditionalHome.projectionRank.startsWith('预估全区排名')); checks++;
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
assert.equal(compactHome.otherOutcomes.length,0); checks++;
assert.equal(home.data.showOtherOutcomes,false);
home.toggleOutcomes(); assert.equal(home.data.showOtherOutcomes,true);
home.toggleOutcomes(); assert.equal(home.data.showOtherOutcomes,false); checks++;
home.data.home=compactHome;
home.goSchools({currentTarget:{dataset:{scenario:'projection'}}});
assert.ok(navigated.includes('rank_low=25000') && navigated.includes('rank_high=32000')); checks++;
home.goToBasis(); assert.equal(navigated,'/pages/analysis/index?basis=1'); checks++;
const analysis = page('pages/analysis/index.js',{wx:{navigateTo:({url})=>navigated=url}});
analysis.data.year=2027; analysis.data.region='西咸新区';
analysis.data.forecast={exam_outcomes:[{key:'steady',estimated_rank_range:[22000,35000],school_tiers:{}}]};
analysis.openOutcomeSchools({currentTarget:{dataset:{key:'steady'}}});
assert.ok(navigated.includes('/schools/index?') && navigated.includes('rank_low=22000') && navigated.includes('2027') && navigated.includes(encodeURIComponent('西咸新区'))); checks++;
analysis.toggleBasis(); assert.equal(analysis.data.showBasis,true); checks++;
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
console.log(JSON.stringify({suite:'miniprogram-page-logic',checks,passed:checks}));
