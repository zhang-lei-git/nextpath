// 运行：node --test miniprogram-tests/*.test.js
const test = require('node:test')
const assert = require('node:assert')
const { shareMessage, shareTimeline, cleanChannel, withShare } = require('../miniprogram/utils/share')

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

test('朋友圈：只有 query，落在报告页并打开示例', () => {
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

test('withShare：给任意页面加上统一的转发和朋友圈处理函数，覆盖页面自带的同名函数', () => {
  setApp('xhs')
  const page = withShare({ data: { a: 1 }, onLoad() {}, onShareAppMessage() { return { path: '/pages/home/index' } } })
  assert.strictEqual(typeof page.onLoad, 'function')
  assert.deepStrictEqual(page.data, { a: 1 })
  const card = page.onShareAppMessage.call({ options: { exam_id: 'secret' } })
  assert.strictEqual(card.path, '/pages/analysis/index?example=1&ch=xhs&from=share')
  assert.strictEqual(page.onShareTimeline().query, 'example=1&ch=xhs&from=timeline')
})
