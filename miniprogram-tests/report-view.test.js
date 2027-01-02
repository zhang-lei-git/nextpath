// 运行：node --test miniprogram-tests/report-view.test.js
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const { buildReportView, resolveInclusiveTotalScore } = require('../miniprogram/utils/report-view')

const miniprogramRoot = path.resolve(__dirname, '../miniprogram')

function loadAnalysisPage(dashboardResponse) {
  let definition
  const sandbox = {
    Page: def => { definition = def },
    require: name => {
      if (String(name).endsWith('/share')) return require(path.join(miniprogramRoot, 'utils/share.js'))
      if (String(name).endsWith('/onboarding')) return { signedIn: () => true, startEntry: () => {} }
      if (String(name).endsWith('/request')) return { request: async () => dashboardResponse }
      if (String(name).endsWith('/recommendations')) {
        return {
          recommendationGroups: () => [],
          openRecommendations: () => {},
          openHistoricalSchools: () => {},
          openResultSchool: () => {}
        }
      }
      if (String(name).endsWith('/report-view')) return require(path.join(miniprogramRoot, 'utils/report-view.js'))
      if (String(name).endsWith('/format-utils')) return require(path.join(miniprogramRoot, 'utils/format-utils.js'))
      throw new Error(`Unexpected require: ${name}`)
    },
    wx: {},
    setTimeout: () => 0,
    clearTimeout: () => {},
    console
  }
  vm.runInNewContext(fs.readFileSync(path.join(miniprogramRoot, 'pages/analysis/index.js'), 'utf8'), sandbox)
  definition.data = JSON.parse(JSON.stringify(definition.data || {}))
  definition.setData = function (values) {
    Object.assign(this.data, values)
  }
  definition.closed = true
  return definition
}

test('resolveInclusiveTotalScore 优先读取 inclusive_total_score，并在旧数据缺少该字段时按 score_includes_pe 回退换算', () => {
  assert.equal(resolveInclusiveTotalScore({
    total_score: 478.25,
    inclusive_total_score: 538.25,
    score_includes_pe: false,
    physical_score: 60
  }), 538.25)

  // 后端旧数据缺少 inclusive_total_score 且 score_includes_pe === false
  assert.equal(resolveInclusiveTotalScore({
    total_score: 478.25,
    score_includes_pe: false,
    physical_score: 60
  }), 538.25)

  // score_includes_pe === true 不重复加体育分
  assert.equal(resolveInclusiveTotalScore({
    total_score: 529.5,
    score_includes_pe: true,
    physical_score: 60
  }), 529.5)

  // physical_score === 0 保留 0，不误加 60
  assert.equal(resolveInclusiveTotalScore({
    total_score: 520,
    score_includes_pe: false,
    physical_score: 0
  }), 520)

  // 浮点精度四舍五入到两位小数
  assert.equal(resolveInclusiveTotalScore({
    total_score: 478.1,
    score_includes_pe: false,
    physical_score: 59.2
  }), 537.3)

  assert.equal(resolveInclusiveTotalScore(null), null)
})

test('buildReportView 在 first_screen 为空时回退显示含体育总分（新旧后端与 score_includes_pe=true 场景）', () => {
  const newBackendResult = {
    first_screen: null,
    latest_exam: {
      name: '初三适应性训练7',
      exam_date: '2026-12-07',
      total_score: 478.25,
      inclusive_total_score: 538.25,
      total_full_mark: 640,
      physical_score: 60,
      score_includes_pe: false,
      analysis_status: 'pending'
    }
  }
  const newView = buildReportView(newBackendResult)
  assert.equal(newView.headline, '本次模考 538.25 分')
  assert.equal(newView.scoreDetail, '初三适应性训练7 538.25 分。')
  assert.equal(newView.points[0].total_score, 538.25)

  const legacyExcludedPeResult = {
    first_screen: null,
    latest_exam: {
      name: '初三适应性训练7',
      exam_date: '2026-12-07',
      total_score: 478.25,
      total_full_mark: 640,
      physical_score: 60,
      score_includes_pe: false,
      analysis_status: 'running'
    }
  }
  const legacyView = buildReportView(legacyExcludedPeResult)
  assert.equal(legacyView.headline, '本次模考 538.25 分')
  assert.equal(legacyView.scoreDetail, '初三适应性训练7 538.25 分。')
  assert.equal(legacyView.points[0].total_score, 538.25)

  const includedPeResult = {
    first_screen: null,
    latest_exam: {
      name: '三模',
      exam_date: '2026-04-20',
      total_score: 529.5,
      total_full_mark: 640,
      physical_score: 60,
      score_includes_pe: true,
      analysis_status: 'pending'
    }
  }
  const includedView = buildReportView(includedPeResult)
  assert.equal(includedView.headline, '本次模考 529.5 分')
  assert.equal(includedView.scoreDetail, '三模 529.5 分。')
  assert.equal(includedView.points[0].total_score, 529.5)
})

test('analysis 页面在 first_screen 为空时 observed 与视图均使用含体育总分', async () => {
  const legacyPage = loadAnalysisPage({
    cohort_year: 2027,
    admission_region: '西安城六区',
    first_screen: null,
    forecast: null,
    latest_exam: {
      name: '初三适应性训练7',
      exam_date: '2026-12-07',
      total_score: 478.25,
      total_full_mark: 640,
      physical_score: 60,
      score_includes_pe: false,
      analysis_status: 'pending'
    }
  })
  await legacyPage.loadResult()
  assert.equal(legacyPage.data.groups[0].observed, 538.25)
  assert.equal(legacyPage.data.groups[1].observed, null)
  assert.equal(legacyPage.data.view.headline, '本次模考 538.25 分')

  const inclusiveFieldPage = loadAnalysisPage({
    cohort_year: 2027,
    admission_region: '西安城六区',
    first_screen: null,
    forecast: null,
    latest_exam: {
      name: '初三适应性训练7',
      exam_date: '2026-12-07',
      total_score: 478.25,
      inclusive_total_score: 538.25,
      total_full_mark: 640,
      physical_score: 60,
      score_includes_pe: false,
      analysis_status: 'failed'
    }
  })
  await inclusiveFieldPage.loadResult()
  assert.equal(inclusiveFieldPage.data.groups[0].observed, 538.25)
  assert.equal(inclusiveFieldPage.data.view.headline, '本次模考 538.25 分')

  const includedPePage = loadAnalysisPage({
    cohort_year: 2027,
    admission_region: '西安城六区',
    first_screen: null,
    forecast: null,
    latest_exam: {
      name: '三模',
      exam_date: '2026-04-20',
      total_score: 529.5,
      total_full_mark: 640,
      physical_score: 60,
      score_includes_pe: true,
      analysis_status: 'pending'
    }
  })
  await includedPePage.loadResult()
  assert.equal(includedPePage.data.groups[0].observed, 529.5)
  assert.equal(includedPePage.data.view.headline, '本次模考 529.5 分')
})
