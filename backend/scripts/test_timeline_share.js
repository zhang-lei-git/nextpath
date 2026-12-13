// 朋友圈分享回归：从每个页面的 onShareTimeline 产出 query，
// 1) 在单页模式（场景值 1154）落到同一页面：只显示公开示例预览，不执行原页面生命周期，
//    无私有请求、无登录、无页面跳转、不调用分享菜单接口；
// 2) 从单页模式“前往小程序”进入完整小程序：非报告页转到完整示例报告，报告页直接打开示例；
// 3) 普通进入（不带朋友圈标记）时，原页面的登录、录入、查校逻辑不变，分享菜单照常打开。
// 规则见 docs/design/DES-SHARE-017-share-cards.md（2.1.0）。运行：node backend/scripts/test_timeline_share.js
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const root = path.resolve(__dirname, '../../miniprogram')
const pages = JSON.parse(fs.readFileSync(path.join(root, 'app.json'))).pages

let app, page, component, scene = 1001
const calls = { routes: [], requests: [], menus: [], logins: [] }
const reset = () => { for (const key of Object.keys(calls)) calls[key].length = 0 }
const stored = new Map()
function navigation(name) {
  return ({ url }) => {
    if (scene === 1154) throw new Error(`单页模式禁止 ${name}: ${url}`)
    calls.routes.push(url)
  }
}
const wx = {
  getEnterOptionsSync: () => ({ scene, query: {} }),
  getLaunchOptionsSync: () => ({ scene, query: {} }),
  getStorageSync: key => stored.get(key), setStorageSync: (key, value) => stored.set(key, value),
  removeStorageSync: key => stored.delete(key), getStorageInfoSync: () => ({ keys: [...stored.keys()] }),
  navigateTo: navigation('navigateTo'), redirectTo: navigation('redirectTo'), reLaunch: navigation('reLaunch'),
  switchTab: navigation('switchTab'), navigateBack: () => { if (scene === 1154) throw new Error('单页模式禁止 navigateBack'); calls.routes.push('back') },
  showShareMenu: options => { if (scene === 1154) throw new Error('单页模式禁止 showShareMenu'); calls.menus.push(options) },
  hideShareMenu: () => {}, showToast() {}, showModal() {}, showLoading() {}, hideLoading() {}, pageScrollTo() {},
  login: () => calls.logins.push('login'),
  request(options) { calls.requests.push(options); options.success({ statusCode: 200, data: {} }) },
  uploadFile(options) { calls.requests.push(options) }
}
const cache = new Map()
function load(relative) {
  const filename = path.resolve(root, relative)
  if (cache.has(filename)) return cache.get(filename)
  const module = { exports: {} }
  vm.runInNewContext(fs.readFileSync(filename, 'utf8'), {
    module, exports: module.exports, wx, getApp: () => app, getCurrentPages: () => [],
    App: value => app = value, Page: value => page = value, Component: value => component = value,
    require: name => { const resolved = path.resolve(path.dirname(filename), name); return resolved.endsWith('.json') ? JSON.parse(fs.readFileSync(resolved)) : load(resolved + '.js') },
    setTimeout: () => 0, clearTimeout() {}, console
  })
  cache.set(filename, module.exports)
  return module.exports
}
function open(route) {
  cache.delete(path.join(root, route + '.js'))
  load(route + '.js')
  const instance = Object.create(page)
  instance.data = JSON.parse(JSON.stringify(page.data || {}))
  instance.route = route
  instance.setData = function (values) { Object.assign(this.data, values) }
  return instance
}
function parse(query) {
  return Object.fromEntries(query.split('&').map(pair => pair.split('=').map(decodeURIComponent)))
}
// 页面在微信里依次触发的生命周期
async function enter(instance, options) {
  await instance.onLoad(options)
  for (const name of ['onShow', 'onReady']) if (typeof instance[name] === 'function') await instance[name]()
}

;(async () => {
  load('app.js')
  app.onLaunch({ query: { ch: 'mp', from: 'timeline', example: '1' } })

  // 模板：每页都先判断预览，再放原页面内容；预览组件全局注册，只展示不交互。
  const appJson = JSON.parse(fs.readFileSync(path.join(root, 'app.json')))
  assert.equal(appJson.usingComponents['timeline-preview'], '/components/timeline-preview/index')
  for (const route of pages) {
    const markup = fs.readFileSync(path.join(root, route + '.wxml'), 'utf8')
    assert.ok(markup.startsWith('<timeline-preview wx:if="{{timelinePreview}}" />\n<block wx:else>\n'), route)
    assert.ok(markup.endsWith('</block>\n'), route)
  }
  const previewMarkup = fs.readFileSync(path.join(root, 'components/timeline-preview/index.wxml'), 'utf8')
  assert.ok(!/bindtap|catchtap|open-type|<navigator|<button/.test(previewMarkup), '预览不放按钮和跳转')
  load('components/timeline-preview/index.js')
  const preview = component.data.preview
  assert.equal(preview.sample.score, 572)
  assert.ok(preview.sample.tiers.length >= 2 && preview.banner.includes('虚构成绩'))
  assert.ok(preview.hint.includes('前往小程序'))
  assert.ok(!/%|exam_id|secret/.test(JSON.stringify(preview)))

  // 1) 单页模式：每个页面都从自己的 onShareTimeline 产出 query，再落到同一页面。
  for (const route of pages) {
    scene = 1001; reset()
    const query = open(route).onShareTimeline().query
    assert.equal(query, 'example=1&ch=mp&from=timeline', route)
    scene = 1154
    const landed = open(route)
    await enter(landed, parse(query))
    assert.equal(landed.data.timelinePreview, true, route)
    assert.deepEqual(calls.requests, [], route + ' 不发请求')
    assert.deepEqual(calls.routes, [], route + ' 不跳转')
    assert.deepEqual(calls.menus, [], route + ' 不调用分享菜单接口')
    assert.deepEqual(calls.logins, [], route + ' 不登录')
    if (typeof landed.onUnload === 'function') landed.onUnload()
    // 单页模式里再转发，卡片仍是同一张示例卡
    assert.equal(landed.onShareAppMessage().path, '/pages/analysis/index?example=1&ch=mp&from=share', route)
  }

  // 2) 前往小程序：同一 query 在完整小程序打开。
  for (const route of pages) {
    scene = 1001; reset()
    const query = open(route).onShareTimeline().query
    const landed = open(route)
    await enter(landed, parse(query))
    if (route === 'pages/analysis/index') {
      assert.equal(landed.data.example, true)
      assert.equal(landed.data.latest.total_score, 572)
      assert.ok(landed.data.view.points.length > 0 && landed.data.groups.length === 2)
      assert.deepEqual(calls.routes, [], '报告页直接打开完整示例')
      assert.equal(calls.menus.length, 1)
      assert.ok(calls.requests.every(r => r.url.includes('/data/consumer/') && !(r.header && r.header.Authorization)), '只有公开查校请求')
    } else {
      assert.deepEqual(calls.routes, ['/pages/analysis/index?example=1&ch=mp&from=timeline'], route)
      assert.deepEqual(calls.requests, [], route + ' 不发请求')
      assert.deepEqual(calls.menus, [], route)
      assert.equal(landed.data.timelinePreview, true, route)
    }
  }

  // 3) 普通进入：原页面逻辑不变，分享菜单在普通生命周期里打开。
  scene = 1001
  reset(); const login = open('pages/login/index'); login.onLoad({})
  assert.deepEqual(calls.routes, ['/pages/home/index'], '登录页缺少 intent 仍回首页')
  assert.equal(calls.menus.length, 1)
  reset(); const login2 = open('pages/login/index'); login2.onLoad({ intent: 'entry' })
  assert.equal(login2.data.entry, true); assert.deepEqual(calls.routes, [])
  reset(); const detail = open('pages/school-detail/index'); await detail.onLoad({ name: encodeURIComponent('西安市西光中学'), year: '2027', region: encodeURIComponent('西安') })
  assert.ok(calls.requests.some(r => r.url.includes('/data/consumer/')), '学校详情照常查校')
  assert.ok(!detail.data.timelinePreview)
  reset(); const reports = open('pages/reports/index'); await enter(reports, {})
  assert.deepEqual(calls.routes, ['/pages/home/index'], '未登录打开报告列表仍回首页')
  reset(); const report = open('pages/report-web/index'); await enter(report, { id: '1' })
  assert.deepEqual(calls.routes, ['/pages/home/index'], '未登录打开报告网页仍回首页')
  reset(); const entry = open('pages/score-entry/index'); await entry.onLoad({})
  assert.equal(calls.menus.length, 1); assert.ok(!entry.data.timelinePreview)
  assert.deepEqual(calls.routes, ['/pages/home/index'], '未登录打开成绩录入仍回首页')
  reset(); const home = open('pages/home/index'); await enter(home, {})
  assert.equal(home.data.guest, true); assert.ok(home.data.sample); assert.deepEqual(calls.routes, [])
  reset(); const personal = open('pages/analysis/index'); await personal.onLoad({ exam_id: 'secret-exam' })
  assert.deepEqual(calls.routes, ['/pages/home/index'], '未登录打开个人报告仍回首页')
  assert.equal(calls.menus.length, 1)
  // 好友分享卡片不变
  assert.equal(personal.onShareAppMessage().path, '/pages/analysis/index?example=1&ch=mp&from=share')

  console.log(`Timeline share: ${pages.length} pages preview in single-page mode without requests or navigation, full app lands on the example report, normal entry unchanged`)
})().catch(error => { console.error(error); process.exitCode = 1 })
