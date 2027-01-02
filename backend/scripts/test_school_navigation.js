// Exercise actual navigation option parsing, request data, retries and stale responses.
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict'),path=require('path');
const root=path.resolve(__dirname,'../../miniprogram');
const navigation=require(path.join(root,'utils/navigation'));
let checks=0,route='',recommendationPayload;
function page(name,request) {
  let p;
  const pageWx = {
    navigateTo({url,success}) {
      route=url;
      success?.({eventChannel:{emit:(event,payload)=>{
        assert.equal(event,'recommendations');
        recommendationPayload=payload;
      }}});
    },
    redirectTo:({url})=>route=url,showToast:()=>{},showShareMenu(){},hideShareMenu(){}
  };
  const recommendations = {exports:{}};
  vm.runInNewContext(fs.readFileSync(path.join(root,'utils/recommendations.js'),'utf8'),{
    module:recommendations,require:(name)=>name.endsWith('/confidence-guardrails') ? require(path.join(root,'utils/confidence-guardrails.js')) : require(path.join(root,'utils/navigation.js')),wx:pageWx
  });
  vm.runInNewContext(fs.readFileSync(path.join(root,`pages/${name}/index.js`),'utf8'),{
    Page:value=>p=value,getApp:()=>({isSignedIn:()=>true}),require:name=>String(name).endsWith('/share') ? require(require('path').resolve(__dirname,'../../miniprogram/utils/share.js')) : name.endsWith('/onboarding') ? {signedIn:()=>true,startEntry:()=>{}} : name.endsWith('/recommendations') ? recommendations.exports : name.endsWith('/navigation') ? navigation : /\/(report-view|school-detail-view|home-sample|confidence-guardrails|format-utils)$/.test(name) ? require(path.join(root,'utils',path.basename(name))) : {request},
    wx:pageWx,
    setTimeout:()=>0,clearTimeout:()=>{},console
  });
  p.data=JSON.parse(JSON.stringify(p.data)); p.setData=function(values,callback){
    for(const [key,value] of Object.entries(values)) {
      const [field, nested] = key.split('.');
      if(nested) this.data[field][nested]=value;
      else this.data[field]=value;
    }
    callback?.();
  };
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
    assert.ok(detail.data.detail.info.includes('公办')); checks++;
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
  home.openTarget();assert.ok(route.includes('/school-detail/') && route.includes(encodeURIComponent('目标高中')) && route.includes('historical=1')); checks++;
  home.data.dashboard={cohort_year:2027,admission_region:'西安城六区',first_screen:{score:'490.5'},latest_exam:{name:'模考',total_score:490.5},
    forecast:{current_snapshot:{total_full_mark:640,position_available:false}}};
  home.data.home=home.buildHomeView(home.data.dashboard);
  home.findHistoricalSchools({currentTarget:{dataset:{scenario:'current'}}});
  assert.ok(route.includes('score_range=490.5,490.5')); checks++;
  const aligned=home.buildHomeView({target_school:'目标高中',forecast:{target_comparison:{school:'目标高中',projected_score_gap:4,projected_rank_gap:1900,projected_relation:'综合预测结论'},exam_outcomes:[{key:'steady',target_relation:'正常发挥结论'}]}});
  assert.equal(aligned.target.gapMain,'差约 4 分');checks++;
  home.data.dashboard={cohort_year:2027,admission_region:'西安城六区',latest_exam:{id:'recent',name:'三模',total_score:529.5},
    forecast:{current_snapshot:{position_available:true,estimated_rank_range:[28700,36800],
      school_candidates:{reach:['A','B','C'],match:['D','E','F','G','H'],safe:['I','J']},school_fit:{D:{rank_range:[33500,35900]}}}}};
  home.data.home=home.buildHomeView(home.data.dashboard);
  home.goSchools({currentTarget:{dataset:{scenario:'current'}}});
  assert.ok(route.includes('recommendation=1') && !route.includes('names='));
  const group=page('schools',async ({path})=>{
    assert.equal(path,'/data/consumer/school-directory');
    return {schools:[{name:'D',district:'碑林区',ownership:'公办',aliases:['测试简称']},{name:'X',district:'碑林区',ownership:'公办'}]};
  });
  group.getOpenerEventChannel=()=>({once:(name,handler)=>{assert.equal(name,'recommendations');handler(recommendationPayload)}});
  group.onLoad(Object.fromEntries(new URL('https://local'+route).searchParams));
  assert.equal(group.data.total,10);
  assert.equal(group.data.groups.map(tier=>tier.schools.length).join(','),'3,5,2');
  assert.equal(group.data.groupTitle,'仅看卷面分');
  group.open({currentTarget:{dataset:{name:'D',tier:'match'}}});
  const savedDetail=page('school-detail',async()=>({facts:[{field:'学校档案',value:{district:'碑林区'}}],school_rank_range:[1000,2000]}));
  await savedDetail.onLoad(Object.fromEntries(new URL('https://local'+route).searchParams));
  assert.equal(savedDetail.data.detail.rankText,'33500–35900'); checks++;
  group.open({currentTarget:{dataset:{name:'E',tier:'match'}}});
  await savedDetail.onLoad(Object.fromEntries(new URL('https://local'+route).searchParams));
  assert.equal(savedDetail.data.detail.rankText,undefined); checks++;
  await group.loadDirectory();
  group.pickGroupFilter({currentTarget:{dataset:{key:'district'}},detail:{value:'1'}});
  group.pickGroupFilter({currentTarget:{dataset:{key:'ownership'}},detail:{value:'1'}});
  group.pickGroupFilter({currentTarget:{dataset:{key:'tier'}},detail:{value:'2'}});
  assert.equal(group.data.shownTotal,1); assert.equal(group.data.shownGroups[0].rows[0].name,'D'); checks++;
  group.resetGroupFilters(); assert.equal(group.data.shownTotal,10); checks++;
  const filtersSeen = [];
  const browse = page('schools',async ({data})=>{
    filtersSeen.push(data);
    return {schools:[],filters:{district:['碑林区'],ownership:['公办','民办']}};
  });
  await browse.onLoad({browse:'1'});
  browse.pickBrowseFilter({currentTarget:{dataset:{key:'district'}},detail:{value:'1'}});
  browse.pickBrowseFilter({currentTarget:{dataset:{key:'ownership'}},detail:{value:'2'}});
  await browse.search();
  assert.equal(filtersSeen.at(-1).district,'碑林区');
  assert.equal(filtersSeen.at(-1).ownership,'民办');
  browse.open({currentTarget:{dataset:{name:'验收高中'}}});
  assert.ok(route.includes('/school-detail/'));
  assert.equal(browse.data.district,'碑林区');
  browse.resetBrowseFilters();
  assert.equal(browse.data.ownership,''); checks++;
  group.browseSchools();
  assert.ok(route.includes('browse=1')&&!route.includes('recommendation=1'));checks++;
  home.goToAnalysis();assert.ok(route.includes('exam_id=recent'));checks++;
  const analysis=page('analysis',async()=>({forecast:{},target_school:'目标高中',cohort_year:2027,admission_region:'西安城六区'}));
  await analysis.onLoad();analysis.openTarget();assert.ok(route.includes('/school-detail/') && route.includes('2027')); checks++;
  const detail=page('school-detail',async()=>{if(fail)throw Error('offline');return {facts:[{field:'学校档案',value:{district:'碑林区'}}]}});
  fail=true;await detail.onLoad({region:encodeURIComponent('西安'),name:encodeURIComponent('高中A')});assert.equal(detail.data.failed,true);checks++;
  fail=false;await detail.retry();assert.equal(detail.data.failed,false);assert.equal(detail.data.facts.length,1);checks++;
  const display=detail.formatSchoolFact({value:{classes:['实验班','平行班'],first_tier_rate:.8,statistical_scope:'全校'}});
  assert.ok(display.includes('班型：实验班、平行班') && display.includes('一本比例：80.0%') && display.includes('统计对象：全校'));checks++;
  const report=page('report-web',async()=>({report_type:'exam',exam_id:'old-exam',content:{is_latest_revision:false,outcomes:[{score:'490.5 分'}]}}));
  route='';
  await report.onLoad({id:'old-report'});
  assert.equal(route,'');
  assert.equal(report.data.report.content.outcomes[0].score,'490.5 分');checks++;
  const shadow=JSON.parse(fs.readFileSync(path.join(root,'../docs/testing/phase-two-low-score-20261126/shadow-results.json'),'utf8'));
  for(const test of shadow.fixed_input_replays){
    const study=test.candidate.groups;
    const scenario=group=>({position_available:group.position_available,total_range:group.scores,
      total_full_mark:640,estimated_rank_range:group.ranks});
    const dashboard={cohort_year:2027,admission_region:'西安城六区',latest_exam:{name:'模考',total_score:study.current.scores[0]},
      forecast:{current_snapshot:scenario(study.current),reasonable_projection:scenario(study.projected)}};
    home.data.dashboard=dashboard;
    home.data.home=home.buildHomeView(dashboard);
    assert.equal(home.data.home.cards.length,2);
    assert.equal(Boolean(home.data.home.cards[1].rank),study.projected.position_available);
    if(study.current.position_available){
      assert.equal(home.data.home.cards[0].groups.length,3);
      assert.equal(home.data.home.cards[0].groups.find(group=>group.key==='safe').count,0);
    }else{
      assert.equal(home.data.home.cards[0].groups.length,0);
      assert.equal(home.data.home.cards[1].score,'490.5');
      home.findHistoricalSchools({currentTarget:{dataset:{scenario:'current'}}});
      assert.ok(route.includes('historical=1') && !route.includes('rank='));
      assert.ok(route.includes('score_range=490.5,490.5'));
      const missingReport=page('analysis',async()=>dashboard);
      await missingReport.onLoad();
      assert.equal(missingReport.data.view.forecastScore,'491');
      assert.equal(missingReport.data.view.forecastRank,'');
      missingReport.findHistoricalSchools({currentTarget:{dataset:{key:'reasonable_projection'}}});
      assert.ok(route.includes('historical=1') && route.includes('full_mark=640'));
    }
    checks++;
  }
  let browseArgs;
  const byName=page('schools',async args=>{browseArgs=args;return {schools:[{name:'西安西港花园高级中学',school_code:'010621',campus:'本部'}]}});
  await byName.onLoad(Object.fromEntries(new URL('https://local'+route).searchParams));
  byName.data.query='西港花园';await byName.search();
  assert.equal(browseArgs.data.query,'西港花园');
  assert.equal(browseArgs.data.band,'all');
  assert.ok(!Object.hasOwn(browseArgs.data,'rank'));
  byName.open({currentTarget:{dataset:{name:'西安西港花园高级中学',code:'010621',campus:'本部'}}});
  const history=page('school-detail',async ({data})=>{
    assert.equal(data.school_code,'010621');
    return {school_rank_range:[20000,30000],historical_school_reference:{lines:{2025:600}},
      facts:[
        {field:'录取参考线',reference_year:2026,scope:{admission_type:'统招参考'},value:{score:518.5,score_range:[518.1,518.9],full_mark:640}},
        {field:'录取参考线',reference_year:2026,scope:{admission_type:'统招',batch:'征集补录'},value:{score:465,full_mark:640}},
        {field:'录取参考线',reference_year:2025,scope:{admission_type:'统招',batch:'第二批次'},value:{score:620,full_mark:820}}
      ]};
  });
  await history.onLoad(Object.fromEntries(new URL('https://local'+route).searchParams));
  assert.equal(history.data.detail.admissions.length,2);
  assert.equal(history.data.detail.admissions[0].score,'518.1–518.9');
  assert.equal(history.data.detail.admissions[0].gap,'低于往年参考 27.6–28.4 分');
  assert.equal(history.data.detail.admissions[1].gap,undefined);
  assert.equal(history.data.detail.rankText,undefined);
  checks++;
  console.log(JSON.stringify({suite:'school-navigation',checks,passed:checks}));
})().catch(error=>{console.error(error);process.exitCode=1});
