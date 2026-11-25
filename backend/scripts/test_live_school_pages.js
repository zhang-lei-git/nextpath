// Run shipped page methods and request wrapper against public production APIs.
// Keep navigateTo values encoded, matching the runtime behavior that exposed the bug.
const fs=require('fs'),vm=require('vm'),path=require('path'),https=require('https'),assert=require('assert/strict');
const root=path.resolve(__dirname,'../../miniprogram');
const navigation=require(path.join(root,'utils/navigation'));
let route='',requests=0;
const app={globalData:{accessToken:''},whenIdentityReady:()=>Promise.resolve()};
const wx={navigateTo:({url})=>route=url,redirectTo:({url})=>route=url,showToast:()=>{},request(options){
  const url=new URL(options.url);
  Object.entries(options.data || {}).forEach(([key,value])=>url.searchParams.set(key,String(value)));
  requests++;
  https.get(url,{headers:options.header},response=>{
    let body='';response.on('data',chunk=>body+=chunk);response.on('end',()=>{
      try{options.success({statusCode:response.statusCode,data:JSON.parse(body)})}catch(error){options.fail(error)}
    });
  }).on('error',options.fail);
}};
let requestModule={exports:{}};
vm.runInNewContext(fs.readFileSync(path.join(root,'utils/request.js'),'utf8'),{
  module:requestModule,require:()=>require(path.join(root,'utils/config')),getApp:()=>app,wx,setTimeout,clearTimeout
});
function page(name){
  let p;
  const pageWx = wx
  const recommendations = {exports:{}};
  vm.runInNewContext(fs.readFileSync(path.join(root,'utils/recommendations.js'),'utf8'),{
    module:recommendations,require:()=>require(path.join(root,'utils/navigation.js')),wx:pageWx
  });
  vm.runInNewContext(fs.readFileSync(path.join(root,`pages/${name}/index.js`),'utf8'),{
    Page:value=>p=value,require:name=>name.endsWith('/recommendations')?recommendations.exports:name.endsWith('/navigation') ? navigation : /\/(report-view|school-detail-view)$/.test(name) ? require(path.join(root,'utils',path.basename(name))) : requestModule.exports,
    wx,getApp:()=>app,setTimeout,clearTimeout,console
  });
  p.data=JSON.parse(JSON.stringify(p.data));p.setData=function(values){Object.assign(this.data,values)};return p;
}
function rawOptions(url){return Object.fromEntries((url.split('?')[1]||'').split('&').filter(Boolean).map(pair=>pair.split('=')))}
(async()=>{
  const cases=[['current',[33124,41194]],['projection',[25458,31899]],['strong',[21828,25458]],['variable',[31899,34842]]];
  const home=page('home');home.data.dashboard={cohort_year:2027,admission_region:'西安城六区',target_school:'高新区第四完全中学'};
  home.data.home={current:{estimated_rank_range:cases[0][1]},projection:{estimated_rank_range:cases[1][1]},...Object.fromEntries(cases.slice(2).map(([key,range])=>[key,{estimated_rank_range:range}]))};
  let summary=[];
  for(const [key,range] of cases){
    home.goSchools({currentTarget:{dataset:{scenario:key}}});
    const list=page('schools');await list.onLoad(rawOptions(route));
    assert.equal(list.data.region,'西安');assert.ok(list.data.schools.length>0);assert.equal(list.data.failed,false);
    list.open({currentTarget:{dataset:{name:list.data.schools[0].name}}});
    const detail=page('school-detail');await detail.onLoad(rawOptions(route));
    assert.ok(detail.data.facts.some(f=>f.field==='学校基本信息'));assert.equal(detail.data.failed,false);
    summary.push({scenario:key,range,schools:list.data.schools.length,first_detail:'passed'});
  }
  home.openTarget();const target=page('school-detail');await target.onLoad(rawOptions(route));
  assert.equal(target.data.name,'高新区第四完全中学');assert.ok(target.data.facts.some(f=>f.field==='学校基本信息'));
  const list=page('schools');await list.onLoad({region:encodeURIComponent('西安'),year:2027});
  list.data.band='all';await list.search();
  const allSchools=[...list.data.schools];
  for(let index=0;index<allSchools.length;index+=6){
    await Promise.all(allSchools.slice(index,index+6).map(async school=>{
      const details=await requestModule.exports.request({path:'/data/consumer/schools/'+encodeURIComponent(school.name),data:{region:'西安',reference_year:2027}});
      assert.ok(details.facts.some(f=>f.field==='学校基本信息'),school.name);
    }));
  }
  list.input({currentTarget:{dataset:{field:'query'}},detail:{value:'第三十四'}});await list.search();assert.ok(list.data.schools.some(s=>s.name==='西安市第三十四中学'));
  list.input({currentTarget:{dataset:{field:'query'}},detail:{value:'不存在的测试学校XYZ'}});await list.search();assert.equal(list.data.schools.length,0);assert.ok(list.data.message);
  console.log(JSON.stringify({suite:'live-school-page-chain',requests,scenarios:summary,target_detail:'passed',all_school_profiles:allSchools.length,name_search:'passed',empty_search:'passed'}));
})().catch(error=>{console.error(error);process.exitCode=1});
