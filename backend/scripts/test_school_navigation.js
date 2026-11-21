// Exercise actual navigation option parsing, request data, retries and stale responses.
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict'),path=require('path');
const root=path.resolve(__dirname,'../../miniprogram');
const navigation=require(path.join(root,'utils/navigation'));
let checks=0,route='';
function page(name,request) {
  let p;
  vm.runInNewContext(fs.readFileSync(path.join(root,`pages/${name}/index.js`),'utf8'),{
    Page:value=>p=value,require:name=>name.endsWith('/navigation') ? navigation : {request},
    wx:{navigateTo:({url})=>route=url,redirectTo:({url})=>route=url,showToast:()=>{}},
    setTimeout:()=>0,clearTimeout:()=>{},console
  });
  p.data=JSON.parse(JSON.stringify(p.data)); p.setData=function(values){Object.assign(this.data,values)};
  return p;
}
(async()=>{
  for (const region of ['西安',encodeURIComponent('西安'),'西安城六区']) {
    let calls=[];
    const list=page('schools',async args=>{calls.push(args);return {schools:[{name:'高中A',rank_range:[33000,34000]}]}});
    await list.onLoad({region,year:'2027',rank:'37159',rank_low:'33124',rank_high:'41194'});
    assert.equal(calls.length,1); assert.equal(calls[0].data.region,'西安');
    assert.equal(calls[0].data.rank_low,33124); assert.equal(list.data.schools.length,1);
    assert.equal(list.data.loading,false); assert.equal(list.data.filtersOpen,false); checks++;
    list.open({currentTarget:{dataset:{name:'高中A'}}});
    let detailArgs;
    const detail=page('school-detail',async args=>{detailArgs=args;return {facts:[{field:'学校档案',value:{ownership:'公办',tags:['特色'],district:'未央区'},evidence:[]}]}});
    await detail.onLoad(Object.fromEntries(new URL('https://local'+route).searchParams));
    assert.equal(detailArgs.data.region,'西安');assert.equal(detail.data.name,'高中A');
    assert.ok(detail.data.facts[0].display.includes('办学性质：公办')); checks++;
  }
  let fail=true;
  const list=page('schools',async()=>{if(fail)throw Error('offline');return {schools:[{name:'恢复学校'}]}});
  await list.onLoad({region:encodeURIComponent('西安')}); assert.equal(list.data.failed,true); checks++;
  fail=false; await list.search(); assert.equal(list.data.failed,false);assert.equal(list.data.schools[0].name,'恢复学校'); checks++;
  let responses=[];
  const racing=page('schools',()=>new Promise(resolve=>responses.push(resolve)));
  const first=racing.onLoad({region:'西安'});racing.data.query='新条件';const second=racing.search();
  responses[1]({schools:[{name:'新结果'}]});await second;
  responses[0]({schools:[{name:'过时结果'}]});await first;
  assert.equal(racing.data.schools[0].name,'新结果'); checks++;
  const home=page('home',async()=>({}));home.data.dashboard={target_school:'目标高中',cohort_year:2027,admission_region:'西安城六区'};
  home.openTarget();assert.ok(route.includes('/school-detail/') && route.includes(encodeURIComponent('目标高中'))); checks++;
  const aligned=home.buildHomeView({forecast:{target_comparison:{projected_relation:'综合预测结论'},exam_outcomes:[{key:'steady',target_relation:'正常发挥结论'}]}});
  assert.equal(aligned.targetRelation,'正常发挥结论');checks++;
  const analysis=page('analysis',async()=>({forecast:{},target_school:'目标高中',cohort_year:2027,admission_region:'西安城六区'}));
  await analysis.onLoad();analysis.openTarget();assert.ok(route.includes('/school-detail/') && route.includes('2027')); checks++;
  const detail=page('school-detail',async()=>{if(fail)throw Error('offline');return {facts:[{field:'学校档案',value:{district:'碑林区'}}]}});
  fail=true;await detail.onLoad({region:encodeURIComponent('西安'),name:encodeURIComponent('高中A')});assert.equal(detail.data.failed,true);checks++;
  fail=false;await detail.retry();assert.equal(detail.data.failed,false);assert.equal(detail.data.facts.length,1);checks++;
  const display=detail.formatSchoolFact({value:{classes:['实验班','平行班'],first_tier_rate:.8,statistical_scope:'全校'}});
  assert.ok(display.includes('班型：实验班、平行班') && display.includes('一本比例：80.0%') && display.includes('统计对象：全校'));checks++;
  console.log(JSON.stringify({suite:'school-navigation',checks,passed:checks}));
})().catch(error=>{console.error(error);process.exitCode=1});
