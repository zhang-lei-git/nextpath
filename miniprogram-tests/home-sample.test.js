// 运行：node --test miniprogram-tests/home-sample.test.js
const test = require('node:test')
const assert = require('node:assert')
const { buildHomeSample, percentWithin } = require('../miniprogram/utils/home-sample')
const { recommendationGroups } = require('../miniprogram/utils/recommendations')
const example = require('../miniprogram/utils/guest-example')

test('位置百分比只放宽不收窄：向上取整到 5%', () => {
  assert.strictEqual(percentWithin([23.04, 39.04]), 40)
  assert.strictEqual(percentWithin([17.7, 34.72]), 35)
  assert.strictEqual(percentWithin([10, 35]), 35)
  assert.strictEqual(percentWithin([10, 35.1]), 40)
  assert.strictEqual(percentWithin(null), 0)
  assert.strictEqual(percentWithin([0, 120]), 100)
})

test('示例卡数据取自示例数据文件且不含“（示例）”', () => {
  const sample = buildHomeSample(example, recommendationGroups)
  assert.strictEqual(sample.examName, '二模')
  assert.strictEqual(sample.score, example.latest_exam.total_score)
  assert.strictEqual(sample.fullMark, example.latest_exam.total_full_mark)
  assert.ok(sample.currentPct >= example.forecast.current_snapshot.estimated_percentile_range[1])
  assert.ok(sample.projectionPct >= example.forecast.reasonable_projection.estimated_percentile_range[1])
  assert.strictEqual(sample.projectionScore, '566–592')
  assert.deepStrictEqual(sample.tiers.map(item => item.label), ['冲', '稳', '保'])
  assert.ok(sample.tiers.every(item => item.text.length > 0))
  assert.strictEqual(sample.changeLabel, '较上次（一模）')
  assert.ok(sample.changeText.startsWith('多 12 分'))
})

test('排名口径跟随数据：有年级排名用年级，否则用班级', () => {
  const clone = JSON.parse(JSON.stringify(example))
  assert.ok(buildHomeSample(clone, recommendationGroups).rankText.startsWith('班级第'))
  const history = clone.parent_analysis.history
  history[0].rank = 189; history[1].rank = 156
  const sample = buildHomeSample(clone, recommendationGroups)
  assert.strictEqual(sample.rankText, '年级第 156 名')
  assert.ok(sample.changeText.includes('年级 189 → 156 名'))
})

test('页面不出现万名级排名数字', () => {
  const sample = buildHomeSample(example, recommendationGroups)
  assert.ok(!/万|\d{4,}/.test(JSON.stringify([sample.rankText, sample.currentPct, sample.projectionPct, sample.changeText])))
})
