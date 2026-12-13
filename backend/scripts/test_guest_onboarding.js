const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const root = path.resolve(__dirname,'../../miniprogram')
let app, page, component, routes=[], requests=[], stored=new Map(), reply, pending, shareMenu=[]
const wx = {
  getStorageSync:k=>stored.get(k), setStorageSync:(k,v)=>stored.set(k,v),
  removeStorageSync:k=>stored.delete(k), getStorageInfoSync:()=>({keys:[...stored.keys()]}),
  navigateTo:({url})=>routes.push(url), reLaunch:({url})=>routes.push(url),
  showShareMenu:o=>shareMenu.push(['show',o]), hideShareMenu:o=>shareMenu.push(['hide',o]),
  redirectTo:({url})=>routes.push(url), showToast(){},
  request(opts) { requests.push(opts); if (pending) pending=opts; else opts.success(reply || {statusCode:200,data:{}}) }
}
const cache=new Map()
function load(relative) {
  const filename=path.resolve(root,relative)
  if (cache.has(filename)) return cache.get(filename)
  const module={exports:{}}
  vm.runInNewContext(fs.readFileSync(filename,'utf8'),{
    module, exports:module.exports, wx, getApp:()=>app, getCurrentPages:()=>[],
    App:value=>app=value, Page:value=>page=value, Component:value=>component=value,
    require:name=>{const resolved=path.resolve(path.dirname(filename),name);return resolved.endsWith('.json')?JSON.parse(fs.readFileSync(resolved)):load(resolved+'.js')},
    setTimeout:()=>0,clearTimeout(){},console
  })
  cache.set(filename,module.exports)
  return module.exports
}
function open(name) {
  cache.delete(path.join(root,'pages',name,'index.js'))
  load('pages/'+name+'/index.js')
  page.setData=function(values) {Object.assign(this.data,values)}
  return page
}
;(async()=>{
  assert.equal(JSON.parse(fs.readFileSync(path.join(root,'app.json'))).pages[0],'pages/home/index')
  load('app.js'); app.onLaunch()
  const {request,track}=load('utils/request.js')
  const home=open('home');home.onLoad({});await home.loadDashboard()
  assert.equal(home.data.guest,true); assert.equal(requests.length,0)
  assert.equal(home.data.sample.score,572); assert.ok(home.data.sample.tiers.length>=2)
  assert.ok(home.data.sample.current.rank && home.data.sample.projection.rank && !/%/.test(JSON.stringify(home.data.sample)))
  home.onHide(); assert.equal(home.data.playing,false); home.onShow(); assert.equal(home.data.playing,true)
  home.openExample(); assert.equal(routes.at(-1),'/pages/analysis/index?example=1'); routes.pop()
  home.findSchools(); assert.ok(routes.at(-1).startsWith('/pages/schools/index?')); routes.pop()
  const scores=open('scores');await scores.load();assert.equal(scores.data.guest,true);assert.equal(requests.length,0)
  const mine=open('profile');await mine.onLoad();await mine.onShow();assert.equal(mine.data.guest,true)
  assert.deepEqual(routes,['/pages/login/index?intent=profile']);routes.pop()
  await mine.onShow();assert.equal(routes.length,0)
  load('components/bottom-nav/index.js');const nav=component;nav.data.current='home'
  nav.methods.select.call(nav,{currentTarget:{dataset:{key:'profile'}}})
  assert.equal(routes.pop(),'/pages/login/index?intent=profile')
  nav.methods.select.call(nav,{currentTarget:{dataset:{key:'scores'}}})
  assert.equal(routes.pop(),'/pages/scores/index')
  // 所有页面都能转发，卡片和落地页统一为示例报告，不带页面参数。
  for (const route of JSON.parse(fs.readFileSync(path.join(root,'app.json'))).pages) {
    const shared=open(route.split('/')[1]);shared.options={exam_id:'secret-exam',name:'某中学',rank:'1234'}
    const card=shared.onShareAppMessage.call(shared),moment=shared.onShareTimeline.call(shared)
    assert.equal(card.path,'/pages/analysis/index?example=1&from=share',route)
    assert.equal(card.imageUrl,'/assets/share/example.png',route)
    assert.equal(moment.query,'example=1&from=timeline',route);assert.equal(card.title,moment.title,route)
  }
  for (const name of ['home','schools','school-detail']) assert.ok(!fs.readFileSync(path.join(root,'pages',name,'index.wxml'),'utf8').includes('open-type="share"'),name)
  track('result_view');assert.equal(requests.length,0)
  await request({path:'/data/consumer/school-directory'})
  await request({path:'/data/consumer/schools/'+encodeURIComponent('西安雁南中学')})
  assert.equal(requests.length,2);assert.ok(requests.every(r=>!r.header.Authorization))
  await assert.rejects(request({path:'/dashboard'}),{status:401})
  await assert.rejects(request({path:'/data/consumer/school-options',method:'POST'}),{status:401})
  assert.equal(routes.length,0)
  await home.goToEntry();assert.equal(routes.at(-1),'/pages/login/index?intent=entry')
  const login=open('login');login.onLoad({intent:'entry'});login.cancel()
  assert.equal(routes.at(-1),'/pages/home/index')
  reply={statusCode:200,data:{schools:[]}}
  const example=open('analysis');await example.onLoad({example:'1'})
  assert.equal(example.data.example,true); assert.equal(example.data.groups.length,2)
  assert.equal(shareMenu.at(-1)[0],'show')
  assert.equal(example.onShareAppMessage().path,'/pages/analysis/index?example=1&from=share')
  assert.equal(example.onShareTimeline().query,'example=1&from=timeline')
  const reportMarkup=fs.readFileSync(path.join(root,'pages/analysis/index.wxml'),'utf8')
  assert.ok(reportMarkup.includes('>转发给好友<') && !reportMarkup.includes('家长群'))
  assert.ok(reportMarkup.includes('bindtap="startUsing">开始使用<'))
  example.startUsing();assert.equal(routes.pop(),'/pages/home/index')
  assert.equal(example.data.latest.total_score,572)
  assert.equal(example.data.view.points.length,2); assert.equal(example.data.view.radar.length,6)
  assert.ok(example.data.groups.every(g=>g.total>0))
  assert.ok(requests.slice(2).every(r=>r.url.includes('/data/consumer/')))
  example.openGroupSchools({currentTarget:{dataset:{key:'current_snapshot'}}})
  assert.equal(routes.at(-1),'/pages/schools/index?example=1&group=current_snapshot')
  const list=open('schools');list.onLoad({example:'1',group:'current_snapshot'})
  assert.equal(list.data.example,true);assert.ok(list.data.total>0)
  assert.ok(list.data.groupTitle.includes('示例'))
  await example.recordNext();assert.equal(routes.at(-1),'/pages/login/index?intent=entry')
  app.login=async()=>{app.globalData.accessToken='test-token';app.globalData.privacyAccepted=true}
  reply={statusCode:200,data:{student_name:'',junior_school:'',grade:'初三'}}
  const login2=open('login');login2.onLoad({intent:'entry'});login2.data.agreed=true;await login2.login()
  assert.equal(routes.at(-1),'/pages/profile/index?intent=entry')
  app.globalData.accessToken='';app.globalData.privacyAccepted=false
  const login3=open('login');login3.onLoad({intent:'profile'});login3.data.agreed=true;await login3.login()
  assert.equal(routes.at(-1),'/pages/profile/index')
  pending=null;reply={statusCode:200,data:{schools:[]}};shareMenu.length=0
  const personal=open('analysis');await personal.onLoad({exam_id:'secret-exam'})
  assert.equal(shareMenu.at(-1)[0],'show')
  const card=personal.onShareAppMessage();assert.equal(card.path,'/pages/analysis/index?example=1&from=share');assert.ok(!card.path.includes('secret'))
  reply={statusCode:200,data:{student_name:'',junior_school:'',grade:'初三'}}
  reply={statusCode:200,data:{student_name:'测试孩子',junior_school:'示例中学',grade:'初三'}}
  await load('utils/onboarding.js').startEntry();assert.equal(routes.at(-1),'/pages/score-entry/index')
  stored.set('nextpath-score-draft-test-token-new',{private:true})
  pending=true;const old=request({path:'/dashboard'});await new Promise(resolve=>setImmediate(resolve))
  app.leavePersonalService(); assert.equal(stored.has('nextpath-score-draft-test-token-new'),false)
  pending.success({statusCode:200,data:{private:true}});pending=null
  await assert.rejects(old,/登录状态已变化/)
  app.globalData.accessToken='second-token';app.globalData.privacyAccepted=true
  reply={statusCode:401,data:{}}
  await assert.rejects(request({path:'/dashboard'}),{status:401})
  assert.equal(routes.at(-1),'/pages/home/index');assert.equal(app.isSignedIn(),false)
  console.log('Guest onboarding: public pages, private API, example, cancel, login-to-entry, login-to-profile, sharing on every page, logout and stale response passed')
})().catch(e=>{console.error(e);process.exitCode=1})
