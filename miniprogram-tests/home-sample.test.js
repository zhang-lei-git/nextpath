// 运行：node --test miniprogram-tests/home-sample.test.js
// 规则见 docs/design/DES-HOME-018-guest-home-value-card.md（v1.2.0）
const test = require('node:test')
const assert = require('node:assert')
const fs = require('node:fs')
const path = require('node:path')
const { buildHomeSample, formatRange, estimateRank } = require('../miniprogram/utils/home-sample')
const { recommendationGroups } = require('../miniprogram/utils/recommendations')
const example = require('../miniprogram/utils/guest-example')

test('示例卡数据取自示例数据文件且不含“（示例）”', () => {
  const sample = buildHomeSample(example, recommendationGroups)
  assert.strictEqual(sample.examName, '三模')
  assert.strictEqual(sample.score, example.latest_exam.total_score)
  assert.strictEqual(sample.score, 581)
  assert.strictEqual(sample.fullMark, example.latest_exam.total_full_mark)
  assert.deepStrictEqual(sample.tiers.map(item => item.label), ['冲', '稳', '保'])
  assert.ok(sample.tiers.every(item => item.text.length > 0))
  assert.ok(sample.changeText.startsWith('比二模高 7 分'))
})

test('排名范围是模型原始范围，格式与首页真实结果卡一致，不用百分比替代（H08）', () => {
  const sample = buildHomeSample(example, recommendationGroups)
  const current = example.forecast.current_snapshot
  const projection = example.forecast.reasonable_projection
  assert.strictEqual(sample.current.rank, formatRange(current.estimated_rank_range))
  assert.strictEqual(sample.projection.rank, formatRange(projection.estimated_rank_range))
  assert.strictEqual(sample.projection.score, formatRange(projection.total_range))
  assert.strictEqual(sample.current.title, '仅看卷面分')
  assert.strictEqual(sample.projection.title, '综合预估')
  assert.ok(!/%/.test(JSON.stringify(sample)))
  assert.strictEqual(estimateRank({ estimated_rank_range: [0, 0] }), '')
  assert.strictEqual(estimateRank(null), '')
})

test('排名口径跟随数据：有年级排名用年级，否则用班级', () => {
  const clone = JSON.parse(JSON.stringify(example))
  assert.ok(buildHomeSample(clone, recommendationGroups).rankText.startsWith('班级第'))
  const history = clone.parent_analysis.history
  history[history.length - 2].rank = 189; history[history.length - 1].rank = 156
  const sample = buildHomeSample(clone, recommendationGroups)
  assert.strictEqual(sample.rankText, '年级第 156 名')
  assert.ok(sample.changeText.includes('年级 189 → 156 名'))
})

// UI01：示例样式只用 UI-001 令牌里的颜色（docs/design-system.md 视觉令牌）
test('示例样式没有令牌以外的颜色（UI01）', () => {
  const wxss = fs.readFileSync(path.join(__dirname, '../miniprogram/pages/home/index.wxss'), 'utf8')
  const sampleCss = wxss.slice(wxss.indexOf('未登录首页：动画示例'))
  const allowed = new Set(['#143F43', '#16766D', '#1C2828', '#566766', '#F5F7F5', '#FFFFFF', '#D8E1DE', '#2C6194', '#EDF4FA', '#9A6614', '#FFF6E8', '#146C43', '#EAF5EF', '#B42318', '#FEF0EE', '#FFF'])
  const colors = (sampleCss.match(/#[0-9a-fA-F]{3,8}\b/g) || []).map(c => c.toUpperCase())
  assert.deepStrictEqual(colors.filter(c => !allowed.has(c)), [])
})

test('示例样式的字号只用规范档位（UI01）', () => {
  const wxss = fs.readFileSync(path.join(__dirname, '../miniprogram/pages/home/index.wxss'), 'utf8')
  const sampleCss = wxss.slice(wxss.indexOf('未登录首页：动画示例'))
  const sizes = sampleCss.match(/font-size:\s*[^;]+/g) || []
  const allowed = ['max(17px, 34rpx)', 'max(15px, 30rpx)', 'max(13px, 26rpx)', 'clamp(17px, 5.2vw, 22px)', 'clamp(13px, 4.4vw, 18px)', '13px']
  assert.ok(sizes.length > 0)
  for (const size of sizes) assert.ok(allowed.some(item => size.endsWith(item)), size)
})

// 朋友圈单页预览（DES-SHARE-017 2.1.0）复用示例卡数据，样式同样只用令牌颜色和规范字号。
test('朋友圈单页预览：数据同首页示例卡，样式只用令牌颜色和规范字号（UI01）', () => {
  const { buildTimelinePreview } = require('../miniprogram/utils/timeline-preview')
  assert.deepStrictEqual(buildTimelinePreview().sample, buildHomeSample(example, recommendationGroups))
  const css = fs.readFileSync(path.join(__dirname, '../miniprogram/components/timeline-preview/index.wxss'), 'utf8')
  const allowedColors = new Set(['#143F43', '#16766D', '#1C2828', '#566766', '#F5F7F5', '#FFFFFF', '#D8E1DE', '#2C6194', '#EDF4FA', '#9A6614', '#FFF6E8', '#146C43', '#EAF5EF', '#B42318', '#FEF0EE', '#FFF'])
  assert.deepStrictEqual((css.match(/#[0-9a-fA-F]{3,8}\b/g) || []).map(c => c.toUpperCase()).filter(c => !allowedColors.has(c)), [])
  const allowedSizes = ['max(17px, 34rpx)', 'max(15px, 30rpx)', 'max(13px, 26rpx)', 'clamp(17px, 5.2vw, 22px)', 'clamp(13px, 4.4vw, 18px)', '13px']
  for (const size of css.match(/font-size:\s*[^;]+/g) || []) assert.ok(allowedSizes.some(item => size.endsWith(item)), size)
})

// 3B：底部两个按钮必须显式通栏，否则原生 button 会缩成居中窄条
test('底部主按钮与查高中行显式通栏（UI03）', () => {
  const wxss = fs.readFileSync(path.join(__dirname, '../miniprogram/pages/home/index.wxss'), 'utf8')
  const rule = wxss.match(/\.home-page\s+button\.home-primary,\s*\.home-page\s+button\.find-row\s*\{[^}]*\}/)
  assert.ok(rule, '缺少通栏规则')
  for (const part of ['width: 100%', 'max-width: none', 'margin-left: 0', 'margin-right: 0']) assert.ok(rule[0].includes(part), part)
})
