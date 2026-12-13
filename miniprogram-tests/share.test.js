// 运行：node --test miniprogram-tests/*.test.js
const test = require('node:test')
const assert = require('node:assert')
const { shareMessage, shareTimeline, cleanChannel, withShare, shareMode } = require('../miniprogram/utils/share')

function setApp(channel) { global.getApp = () => ({ globalData: { channel } }) }
test.beforeEach(() => { delete global.getApp })

test('渠道码清洗：只接受小写字母数字下划线连字符，最长 24 位', () => {
  assert.strictEqual(cleanChannel('XHS'), 'xhs')
  assert.strictEqual(cleanChannel('group-1_a'), 'group-1_a')
  assert.strictEqual(cleanChannel('a'.repeat(25)), '')
  assert.strictEqual(cleanChannel('x h'), '')
  assert.strictEqual(cleanChannel('<script>'), '')
  assert.strictEqual(cleanChannel(undefined), '')
})

test('报告转发：固定封面和标题，打开示例报告', () => {
  const r = shareMessage({})
  assert.strictEqual(r.path, '/pages/analysis/index?example=1&from=share')
  assert.strictEqual(r.imageUrl, '/assets/share/example.png')
  assert.ok(r.title.includes('模考分析示例'))
})

test('个人报告转发：不带考试编号等个人参数', () => {
  const r = shareMessage({ exam_id: 'secret-exam-id', first: '1', rank: '1234', score_range: '600,620' })
  assert.strictEqual(r.path, '/pages/analysis/index?example=1&from=share')
  assert.ok(!/secret|rank|score|first/.test(r.path))
})

test('渠道码：只取应用内存中的渠道，页面参数里的 ch 不再生效', () => {
  assert.strictEqual(shareMessage({ ch: 'xhs' }).path, '/pages/analysis/index?example=1&from=share')
  setApp('group')
  assert.strictEqual(shareMessage({}).path, '/pages/analysis/index?example=1&ch=group&from=share')
  assert.strictEqual(shareMessage({ ch: 'xhs' }).path, '/pages/analysis/index?example=1&ch=group&from=share')
  setApp('bad value')
  assert.strictEqual(shareMessage({}).path, '/pages/analysis/index?example=1&from=share')
})

test('朋友圈：只有 query，带示例和朋友圈标记', () => {
  setApp('mp')
  const r = shareTimeline({ exam_id: 'secret' })
  assert.strictEqual(r.query, 'example=1&ch=mp&from=timeline')
  assert.strictEqual('path' in r, false)
  assert.strictEqual(r.imageUrl, '/assets/share/example.png')
})

test('卡片标题不含“家长群”和承诺性表述', () => {
  for (const r of [shareMessage({}), shareTimeline({})]) {
    assert.ok(!/保证|包过|必录|家长群/.test(r.title), r.title)
  }
})

function setScene(scene, log = []) {
  global.wx = {
    getEnterOptionsSync: () => ({ scene }),
    showShareMenu: options => log.push(['menu', options]),
    reLaunch: ({ url }) => log.push(['reLaunch', url])
  }
  return log
}
function instance(page) {
  const self = Object.create(page)
  self.data = {}
  self.setData = values => Object.assign(self.data, values)
  return self
}

test('shareMode：1154 为单页预览；完整小程序里带朋友圈标记的非报告页转报告；其余照常', () => {
  try {
    setScene(1154)
    assert.strictEqual(shareMode({}), 'preview')
    assert.strictEqual(shareMode({ example: '1', from: 'timeline' }, true), 'preview')
    setScene(1001)
    assert.strictEqual(shareMode({ example: '1', from: 'timeline' }), 'landing')
    assert.strictEqual(shareMode({ example: '1', from: 'timeline' }, true), 'normal')
    assert.strictEqual(shareMode({ example: '1', from: 'share' }), 'normal')
    assert.strictEqual(shareMode({ intent: 'entry' }), 'normal')
    delete global.wx
    assert.strictEqual(shareMode({}), 'normal')
  } finally { delete global.wx }
})

test('withShare：单页模式不执行原生命周期、不开分享菜单；普通模式先开菜单再执行原 onLoad', async () => {
  try {
    const ran = []
    const config = { onLoad(o) { ran.push(['onLoad', o]); return 'loaded' }, onShow() { ran.push(['onShow']) }, onUnload() { ran.push(['onUnload']) } }
    let log = setScene(1154)
    const preview = instance(withShare(config))
    preview.onLoad({ example: '1', from: 'timeline' }); preview.onShow(); preview.onUnload()
    assert.deepStrictEqual(ran, []); assert.deepStrictEqual(log, [])
    assert.strictEqual(preview.data.timelinePreview, true)

    setApp('mp'); log = setScene(1001)
    const landing = instance(withShare(config))
    landing.onLoad({ example: '1', from: 'timeline' }); landing.onShow()
    assert.deepStrictEqual(ran, [])
    assert.deepStrictEqual(log, [['reLaunch', '/pages/analysis/index?example=1&ch=mp&from=timeline']])

    log = setScene(1001)
    const normal = instance(withShare(config))
    assert.strictEqual(await normal.onLoad({ intent: 'entry' }), 'loaded'); normal.onShow()
    assert.deepStrictEqual(ran, [['onLoad', { intent: 'entry' }], ['onShow']])
    assert.deepStrictEqual(log, [['menu', { menus: ['shareAppMessage', 'shareTimeline'] }]])
    assert.ok(!normal.data.timelinePreview)

    const page = withShare({}); assert.strictEqual(typeof page.onLoad, 'function'); assert.strictEqual(page.onShow, undefined)
  } finally { delete global.wx }
})

test('withShare：给任意页面加上统一的转发和朋友圈处理函数，覆盖页面自带的同名函数', () => {
  setApp('xhs')
  const page = withShare({ data: { a: 1 }, onLoad() {}, onShareAppMessage() { return { path: '/pages/home/index' } } })
  assert.strictEqual(typeof page.onLoad, 'function')
  assert.deepStrictEqual(page.data, { a: 1 })
  const card = page.onShareAppMessage.call({ options: { exam_id: 'secret' } })
  assert.strictEqual(card.path, '/pages/analysis/index?example=1&ch=xhs&from=share')
  assert.strictEqual(page.onShareTimeline().query, 'example=1&ch=xhs&from=timeline')
})
