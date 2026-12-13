// 运行：node --test miniprogram-tests/*.test.js
const test = require('node:test')
const assert = require('node:assert')
const { shareMessage, shareTimeline, cleanChannel } = require('../miniprogram/utils/share')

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

test('首页：固定封面与标题，路径带 from，无渠道时不带 ch', () => {
  const r = shareMessage('home', {})
  assert.strictEqual(r.path, '/pages/home/index?from=share')
  assert.strictEqual(r.imageUrl, '/assets/share/home.png')
  assert.ok(r.title.includes('西安中考家长助手'))
})

test('渠道码：页面参数优先，其次沿用应用内存中的渠道，非法值丢弃', () => {
  assert.strictEqual(shareMessage('home', { ch: 'xhs' }).path, '/pages/home/index?ch=xhs&from=share')
  setApp('group')
  assert.strictEqual(shareMessage('home', {}).path, '/pages/home/index?ch=group&from=share')
  assert.strictEqual(shareMessage('home', { ch: 'xhs' }).path, '/pages/home/index?ch=xhs&from=share')
  assert.strictEqual(shareMessage('home', { ch: 'bad value' }).path, '/pages/home/index?ch=group&from=share')
})

test('朋友圈：只有 query，不含 path', () => {
  const r = shareTimeline('home', { ch: 'mp' })
  assert.strictEqual(r.query, 'ch=mp&from=timeline')
  assert.strictEqual('path' in r, false)
})

test('示例报告', () => {
  const r = shareMessage('example', { example: '1', exam_id: 'secret-exam-id' })
  assert.strictEqual(r.path, '/pages/analysis/index?example=1&from=share')
  assert.ok(!r.path.includes('secret'))
  assert.strictEqual(r.imageUrl, '/assets/share/example.png')
})

test('学校详情：丢弃来自个人结果的参数，保留公开参数', () => {
  const r = shareMessage('school', {
    name: encodeURIComponent('西安交大附中'), region: '西安城六区', year: '2027', code: 'A01', campus: '本部',
    position: '1200,1500', boundary: '1000,1300', score_range: '600,620', saved_result: '1', historical: '1', rank: '1234'
  })
  assert.ok(r.path.startsWith('/pages/school-detail/index?'))
  for (const key of ['position', 'boundary', 'score_range', 'saved_result', 'historical', 'rank']) assert.ok(!r.path.includes(key), key)
  assert.ok(r.path.includes('name=' + encodeURIComponent('西安交大附中')))
  assert.ok(r.path.includes('region=' + encodeURIComponent('西安')))
  assert.ok(r.path.includes('year=2027') && r.path.includes('code=A01'))
  assert.ok(r.title.startsWith('西安交大附中｜'))
  assert.strictEqual(r.imageUrl, '/assets/share/school.png')
})

test('学校详情没有学校名时转为通用查校入口', () => {
  const r = shareMessage('school', {})
  assert.ok(r.path.startsWith('/pages/schools/index?'))
  assert.strictEqual(r.imageUrl, '/assets/share/schools.png')
})

test('查校列表：不带排名等个人参数', () => {
  const r = shareMessage('schools', { rank_low: '100', rank_high: '200', rank: '150', score_range: '1,2', region: '西安城六区' })
  assert.ok(!/rank|score/.test(r.path))
  assert.ok(r.path.includes('browse=1') && r.path.includes('year=2027'))
})

test('卡片标题不含个人信息字样，且不使用承诺性表述', () => {
  for (const kind of ['home', 'example', 'schools', 'school']) {
    const t = shareMessage(kind, { name: '某中学' }).title
    assert.ok(!/保证|包过|必录/.test(t), t)
  }
})
