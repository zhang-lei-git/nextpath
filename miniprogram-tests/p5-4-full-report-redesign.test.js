// 运行：node --test miniprogram-tests/p5-4-full-report-redesign.test.js
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const root = path.resolve(__dirname, '../miniprogram')
const formatUtils = require('../miniprogram/utils/format-utils')
const guardrails = require('../miniprogram/utils/confidence-guardrails')
const { buildReportView } = require('../miniprogram/utils/report-view')

function loadPage(relPath, { requestImpl, wxOverrides = {} } = {}) {
  let definition
  const pageWx = {
    showToast() {},
    showModal() {},
    navigateTo() {},
    redirectTo() {},
    reLaunch() {},
    getStorageSync() { return null },
    setStorageSync() {},
    removeStorageSync() {},
    ...wxOverrides
  }
  const recommendations = { exports: {} }
  vm.runInNewContext(fs.readFileSync(path.join(root, 'utils/recommendations.js'), 'utf8'), {
    module: recommendations,
    require: name => name.endsWith('/confidence-guardrails')
      ? require(path.join(root, 'utils/confidence-guardrails.js'))
      : require(path.join(root, 'utils/navigation.js')),
    wx: pageWx
  })
  const sandbox = {
    Page: p => { definition = p },
    Component: p => { definition = p },
    getApp: () => ({ isSignedIn: () => true, globalData: { accessToken: 'p54-token' } }),
    wx: pageWx,
    setTimeout: () => 0,
    clearTimeout: () => {},
    console,
    require: name => {
      if (String(name).endsWith('/share')) return require(path.join(root, 'utils/share.js'))
      if (String(name).endsWith('/onboarding')) return { signedIn: () => true, startEntry: () => {} }
      if (String(name).endsWith('/recommendations')) return recommendations.exports
      if (/\/(navigation|report-view|home-sample|confidence-guardrails|format-utils)$/.test(name)) {
        return require(path.join(root, 'utils', path.basename(name)))
      }
      if (String(name).endsWith('/guest-example')) return require(path.join(root, 'utils/guest-example.js'))
      return { request: requestImpl || (async () => ({})), track: () => {} }
    }
  }
  vm.runInNewContext(fs.readFileSync(path.join(root, relPath), 'utf8'), sandbox)
  definition.data = JSON.parse(JSON.stringify(definition.data || {}))
  definition.setData = function (values, cb) {
    for (const [key, value] of Object.entries(values)) {
      const parts = key.split('.')
      let obj = this.data
      for (const part of parts.slice(0, -1)) obj = obj[part] ||= {}
      obj[parts.at(-1)] = value
    }
    cb?.()
  }
  return definition
}

function buildCloudSixExamDashboard() {
  return {
    report_id: 'rpt-2026-1207',
    profile_complete: true,
    cohort_year: 2027,
    admission_region: '西安城六区',
    junior_school: '西安市高新一中初级中学',
    class_type_standard: '平行',
    target_school: '高新区第四完全中学',
    preferred_zones: ['高新区'],
    latest_exam: {
      id: 'exam-7',
      name: '初三适应性训练7',
      exam_date: '2026-12-07',
      total_score: 478.25,
      inclusive_total_score: 538.25,
      physical_score: 60,
      score_includes_pe: false,
      total_full_mark: 640,
      class_rank: 29,
      analysis_status: 'completed',
      scores: { chinese: 101, math: 106, english: 96, physics: 66, politics: 63.25, history: 46, pe: 60 }
    },
    change_summary: { comparable: true, total_delta: 3.5, previous_exam_name: '初三适应性训练6' },
    forecast: {
      reference_year: 2026,
      projection_basis: 'junior_school_tier_prior',
      junior_tier_code: 'T1',
      has_distinct_views: true,
      preferred_commuter_zones: ['高新区'],
      inferred_commuter_zones: ['高新区'],
      position_channels: {
        junior_tier_prior: { canonical_school: '西安高新一中初级中学', class_type_applied: '平行' }
      },
      current_snapshot: {
        position_available: true,
        total_range: [538.25, 538.25],
        total_full_mark: 640,
        estimated_rank_range: [38276, 43294],
        estimated_percentile_range: [47.5, 53.8],
        safety_guardrail_warning: '卷面视角专属保底提示：建议多备一所分数更稳的学校。',
        school_candidates: { reach: ['西安东仪中学'], match: ['西安市第四十五中学'], safe: ['西安市东方中学'] },
        school_guardrails: {
          西安东仪中学: { confidence_grade: 'B_high', display_interval: [551, 551], commuter_zone: '雁塔区', school_nature: '公办', reference_rank: 35412 },
          西安市第四十五中学: { confidence_grade: 'B_high', display_interval: [539, 539], commuter_zone: '雁塔区', school_nature: '公办', reference_rank: 40500 },
          西安市东方中学: { confidence_grade: 'C_medium', display_interval: [528, 528], commuter_zone: '新城区', school_nature: '公办', reference_rank: 45100, is_provisional_safety: true }
        }
      },
      reasonable_projection: {
        position_available: true,
        total_range: [557.3, 583.5],
        total_full_mark: 640,
        estimated_rank_range: [18848, 32299],
        estimated_percentile_range: [23.4, 40.1],
        safety_guardrail_warning: '综合预估专属保底提示：建议多备一所分数更稳的学校。',
        school_candidates: {
          reach: ['高新区第四完全中学', '西安市雁塔区第二中学'],
          match: ['西安市阳光中学'],
          safe: ['西安东仪中学']
        },
        school_guardrails: {
          高新区第四完全中学: { confidence_grade: 'B_high', display_interval: [574, 576], commuter_zone: '高新区', school_nature: '公办', reference_rank: 23668 },
          西安市雁塔区第二中学: { confidence_grade: 'B_high', display_interval: [580, 580], commuter_zone: '雁塔区', school_nature: '公办', reference_rank: 20810 },
          西安市阳光中学: { confidence_grade: 'B_high', display_interval: [568, 568], commuter_zone: '雁塔区', school_nature: '公办', reference_rank: 27105 },
          西安东仪中学: { confidence_grade: 'B_high', display_interval: [551, 551], commuter_zone: '雁塔区', school_nature: '公办', reference_rank: 35412 }
        }
      },
      target_comparison: {
        school: '高新区第四完全中学',
        school_rank_range: [21775, 25561],
        reference_year: 2026,
        reference_score: 574.6,
        reference_rank: 23668,
        display_interval: [574, 576],
        confidence_grade: 'B_high',
        projected_score_gap: 3.7,
        projected_rank_gap: 1906,
        current_score_gap: 36.4,
        current_rank_gap: 17153,
        school_district: '高新区',
        school_nature: '公办'
      }
    },
    parent_analysis: {
      pe_status: { score: 60, full_mark: 60, is_full: true, label: '满分基线，日常保持' },
      trend_summary: '6 场趋势：总分自模考一 491 分升至训练7 538.25 分（+48 分）。训练5 卷面回落至 497 分但班排稳定在 27–30 名，属试卷难度波动，近期已回升。',
      history: [
        { id: 'e1', label: '模考一', exam_date: '2026-09-20', total_score: 490.5, class_rank: 30, projected_rank_center: 27400, current_rank_center: 54200, scores: { chinese: 90, math: 92, english: 91, physics: 60, politics: 57.5, history: 40, pe: 60 } },
        { id: 'e2', label: '二模', exam_date: '2026-10-12', total_score: 515.0, class_rank: 29, projected_rank_center: 26800, current_rank_center: 47800, scores: { chinese: 94, math: 98, english: 94, physics: 63, politics: 60, history: 46, pe: 60 } },
        { id: 'e3', label: '三模', exam_date: '2026-10-28', total_score: 529.5, class_rank: 28, projected_rank_center: 26200, current_rank_center: 43900, scores: { chinese: 97, math: 102, english: 96, physics: 65, politics: 62.5, history: 47, pe: 60 } },
        { id: 'e4', label: '训练5', exam_date: '2026-11-12', total_score: 496.5, class_rank: 29, projected_rank_center: 26500, current_rank_center: 52400, scores: { chinese: 95, math: 90, english: 93, physics: 59, politics: 58.5, history: 41, pe: 60 } },
        { id: 'e5', label: '训练6', exam_date: '2026-11-25', total_score: 534.75, class_rank: 27, projected_rank_center: 25900, current_rank_center: 42100, scores: { chinese: 98, math: 93, english: 95, physics: 65, politics: 64.75, history: 59, pe: 60 } },
        { id: 'e6', label: '训练7', exam_date: '2026-12-07', total_score: 538.25, class_rank: 29, projected_rank_center: 25600, current_rank_center: 40800, scores: { chinese: 101, math: 106, english: 96, physics: 66, politics: 63.25, history: 46, pe: 60 } }
      ],
      target_benchmark: {
        school: '高新区第四完全中学',
        commuter_zone: '高新区',
        school_nature: '公办',
        reference_year: 2026,
        reference_score_text: '574–576 分',
        reference_score_mid: 575,
        reference_rank_approx: 23700,
        reference_rank_text: '约 23,700 名',
        plan_2026: 425,
        plan_history: [
          { year: 2026, full_mark: 640, plan: 425, score_text: '574–576 分', rank_text: '约 23,700 名' },
          { year: 2025, full_mark: 820, plan: 200, score_text: '首次招生', rank_text: '—' }
        ],
        projected: { bridge_note: '距 2026 参考线中心差约 4 分，班排推进至前 25 名将切入稳妥带；2027 届具体录取走势待当年招生计划公布后复核。' },
        current: { bridge_note: '按卷面分直接对照，距 2026 参考线中心差约 36 分（约 17,200 名）；2027 届具体录取走势待当年招生计划公布后复核。' }
      },
      actions: [
        { title: '锁定 2 科提分重点', text: '历史复盘失分 13 分题型，英语专项突破阅读完形。' },
        { title: '盯住目标校冲刺线', text: '高新四完 2026 参考 574–576 分，待 2027 年招生计划公布后再复核当年名额变化。' },
        { title: '区统考补录全区名次', text: '下一次参加区/市统考后录入全区名次，可进一步收窄预估区间。' }
      ]
    }
  }
}

test('模块 1：首页默认激活档位为 reach（冲），reach 为空时优雅回退 match', () => {
  const home = loadPage('pages/home/index.js')
  assert.equal(home.data.activeTier, 'reach')

  const dashboard = buildCloudSixExamDashboard()
  const view = home.buildHomeView(dashboard)
  assert.equal(view.defaultTier, 'reach')
  assert.equal(view.activeTierGroup.key, 'reach')
  assert.equal(view.activeTierGroup.label, '冲')

  // Fallback when reach is empty
  const noReachDash = JSON.parse(JSON.stringify(dashboard))
  noReachDash.forecast.reasonable_projection.school_candidates.reach = []
  const noReachView = home.buildHomeView(noReachDash)
  assert.equal(noReachView.defaultTier, 'match')
})

test('模块 4.1：共享 format-utils 与 confidence-guardrails 同端点防 X–X 分', () => {
  assert.equal(formatUtils.roundToHundred(23668), 23700)
  assert.equal(formatUtils.formatApproxRank(23668), '约 23,700 名')
  assert.equal(formatUtils.formatApproxRankRange([18848, 32299]), '约 18,800–32,300 名')
  assert.equal(formatUtils.formatRoundedScoreValue({ display_interval: [555.0, 555.1] }, { isCGrade: false }), '555 分')
  assert.equal(formatUtils.formatRoundedScoreValue({ display_interval: [555.0, 555.0] }, { isCGrade: true }), '554–556 分')

  // confidence-guardrails.js intervalOnly 同端点防御
  const cView = guardrails.buildConfidenceView({
    confidence_grade: 'C_medium',
    display_value_mode: 'interval_only',
    display_interval: [555, 555],
    caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
  })
  assert.equal(cView.displayScoreText, '554–556 分')
  assert.ok(!cView.displayScoreText.includes('555–555'))
})

test('模块 4.2：pages/analysis 全量 6 章联动、默认 projected+reach、openTarget 跟随当前视角、板块筛选与分享入口', async () => {
  const routes = []
  const dashboard = buildCloudSixExamDashboard()
  const analysis = loadPage('pages/analysis/index.js', {
    requestImpl: async opts => {
      if (opts.path.startsWith('/dashboard')) return dashboard
      if (opts.path === '/exams/trend') return { points: [] }
      return {}
    },
    wxOverrides: {
      navigateTo: ({ url }) => routes.push(url)
    }
  })

  await analysis.onLoad({ exam_id: 'exam-7' })

  // 默认 projected + reach + 全部
  assert.equal(analysis.data.viewMode, 'projected')
  assert.equal(analysis.data.activeTier, 'reach')
  assert.equal(analysis.data.activeZone, '全部')
  assert.equal(analysis.data.activeView.cover.rankValue, '约 18,800–32,300 名')
  assert.equal(analysis.data.activeView.cover.pctPill, '全区前 23%–40%')
  assert.equal(analysis.data.activeView.cover.scoreEqPill, '对应 2026 约 557–584 分')
  assert.ok(analysis.data.activeView.cover.footLine2.includes('西安高新一中初级中学'))
  assert.equal(analysis.data.activeView.tiers.isolatedSafetyTip, '综合预估专属保底提示：建议多备一所分数更稳的学校。')

  // 第 2 章：6 场走势 + 总分/全区位次切换
  assert.equal(analysis.data.activeView.trendCharts.scorePoints.length, 6)
  assert.equal(analysis.data.activeView.trendCharts.rankPoints.length, 6)
  assert.equal(analysis.data.activeView.trendCharts.rankPoints[5].rankWanText, '2.56万')
  analysis.switchTrendMode({ currentTarget: { dataset: { mode: 'rank' } } })
  assert.equal(analysis.data.trendMode, 'rank')

  // 第 3 章：体育剥离 + 6 科文化课按得分率降序 + 动态标签
  assert.equal(analysis.data.view.subjectsSection.peStrip.scoreText, '体育 60 / 60 分')
  assert.equal(analysis.data.view.subjectsSection.rows.length, 6)
  assert.equal(analysis.data.view.subjectsSection.rows[0].name, '数学')
  const histRow = analysis.data.view.subjectsSection.rows.find(r => r.name === '历史')
  assert.equal(histRow.role, '波动预警')

  // 第 4 章：P0-3 openTarget 在 projected 视角传入 reasonable_projection
  analysis.openTarget()
  assert.ok(routes.at(-1).includes('position=18848,32299'), `Expected projected rank in openTarget, got ${routes.at(-1)}`)

  // 第 5 章：板块筛选（高新区）
  assert.deepEqual(analysis.data.zonePills.map(z => z.zone), ['全部', '高新区', '雁塔区'])
  analysis.selectZone({ currentTarget: { dataset: { zone: '高新区' } } })
  assert.equal(analysis.data.visibleRows.length, 1)
  assert.equal(analysis.data.visibleRows[0].name, '高新区第四完全中学')
  assert.equal(analysis.data.visibleRows[0].isTarget, true)

  // 切换全局视角至 current（仅看卷面分）：全页 6 章同步切换，cover.footLine2 严格清空！
  analysis.switchView({ currentTarget: { dataset: { mode: 'current' } } })
  assert.equal(analysis.data.viewMode, 'current')
  assert.equal(analysis.data.activeView.cover.rankValue, '约 38,300–43,300 名')
  assert.equal(analysis.data.activeView.cover.footLine2, '')
  assert.equal(analysis.data.activeView.trendCharts.rankPoints[5].rankWanText, '4.08万')
  assert.equal(analysis.data.activeView.target.gapMain, '差约 36 分')
  assert.equal(analysis.data.activeView.tiers.isolatedSafetyTip, '卷面视角专属保底提示：建议多备一所分数更稳的学校。')

  // 切换后 openTarget 传入 current_snapshot！
  analysis.openTarget()
  assert.ok(routes.at(-1).includes('position=38276,43294'), `Expected current rank in openTarget, got ${routes.at(-1)}`)

  // 分享按钮打开 report-web 分享视图
  analysis.openShareReport()
  assert.equal(routes.at(-1), '/pages/report-web/index?id=rpt-2026-1207&snapshot=1&share=1')

  // 页脚折叠切换
  assert.equal(analysis.data.showFooterNote, false)
  analysis.toggleFooterNote()
  assert.equal(analysis.data.showFooterNote, true)
})

test('模块 4.3 & P0-5：report-web 分享态不重定向、高亮综合预估；scores/trend-chart 优先使用 projected_rank_range', async () => {
  let redirected = ''
  const reportWeb = loadPage('pages/report-web/index.js', {
    requestImpl: async () => ({
      id: 'rpt-1',
      report_type: 'exam',
      exam_id: 'exam-7',
      content: {
        is_latest_revision: true,
        title: '初三适应性训练7升学分析报告',
        reference_year: 2026,
        outcomes: [
          { key: 'reasonable_projection', title: '综合预估', is_primary: true, score: '约 557–584 分', rank: '城六区 约 18,800–32,300 名', groups: [] },
          { key: 'current_snapshot', title: '仅看卷面分', is_primary: false, score: '538.25 分', rank: '城六区 约 38,300–43,300 名', groups: [] }
        ]
      }
    }),
    wxOverrides: { redirectTo: ({ url }) => { redirected = url } }
  })
  await reportWeb.onLoad({ id: 'rpt-1', snapshot: '1', share: '1' })
  assert.equal(redirected, '')
  assert.equal(reportWeb.data.report.content.primaryOutcome.title, '综合预估')

  // P0-5: scores & trend-chart
  const scores = loadPage('pages/scores/index.js', {
    requestImpl: async ({ path: p }) => {
      if (p === '/exams/trend') {
        return {
          points: [
            { exam_id: 'e1', exam_date: '2026-11-25', total_score: 534.75, full_mark: 640, has_distinct_views: true, projected_rank_range: [19000, 32500], current_rank_range: [39500, 44500], estimated_rank_range: [19000, 32500] },
            { exam_id: 'e2', exam_date: '2026-12-07', total_score: 538.25, full_mark: 640, has_distinct_views: true, projected_rank_range: [18848, 32299], current_rank_range: [38276, 43294], estimated_rank_range: [18848, 32299] }
          ]
        }
      }
      return []
    }
  })
  await scores.load()
  assert.equal(scores.data.hasDistinctCityViews, true)
  assert.equal(scores.data.cityViewMode, 'projected')
  scores.switchTab({ currentTarget: { dataset: { tab: 'city' } } })
  assert.equal(scores.data.chartTitle, '全区位次估算（综合预估）')
  scores.switchCityViewMode({ currentTarget: { dataset: { mode: 'current' } } })
  assert.equal(scores.data.cityViewMode, 'current')
  assert.equal(scores.data.chartTitle, '全区位次估算（仅看卷面分）')

  const trendChart = loadPage('components/trend-chart/index.js')
  const inst = { data: { mode: 'city', cityViewMode: 'projected' }, ...trendChart.methods }
  const pt = scores.data.points[1]
  assert.deepEqual(inst.getCityRange(pt), [18848, 32299])
  inst.data.cityViewMode = 'current'
  assert.deepEqual(inst.getCityRange(pt), [38276, 43294])
})

test('B2 回归：未收录自由文本目标校（reference_score_mid=null）不画 0 分伪参考线，hasTargetLine=false 且 scoreTargetLine=null', () => {
  assert.equal(formatUtils.roundToHundred(null), null)
  assert.equal(formatUtils.roundToHundred(''), null)
  assert.equal(formatUtils.roundToHundred(undefined), null)

  const unknownDash = buildCloudSixExamDashboard()
  unknownDash.target_school = '不存在的目标中学'
  unknownDash.forecast.target_comparison = {
    school: '不存在的目标中学',
    school_rank_range: null,
    reference_year: 2026,
    reference_score: null,
    reference_rank: null,
    risk: '数据不足'
  }
  unknownDash.parent_analysis.target_benchmark = {
    school: '不存在的目标中学',
    commuter_zone: '',
    school_nature: '',
    reference_year: 2026,
    has_reference: false,
    hide_score: true,
    reference_score_text: '',
    reference_score_mid: null,
    reference_rank_approx: null,
    reference_rank_text: '',
    scale: {
      projected_low: 557,
      projected_mid: 571,
      projected_high: 584,
      target_mid: null
    }
  }

  const view = buildReportView(unknownDash)
  for (const mode of ['projected', 'current']) {
    const v = view.views[mode]
    assert.equal(v.trendCharts.scoreTargetLine, null)
    assert.equal(v.trendCharts.rankTargetLine, null)
    assert.equal(v.target.hideScoreLine, true)
    assert.equal(v.target.scale.hasTargetLine, false)
    assert.equal(v.target.scale.targetLabel, '')
    assert.ok(!v.target.bridgeNote.includes('0 分'))
    assert.ok(v.target.bridgeNote.includes('暂缺该校近年公开参考分'))
  }

  // Even when hide_score is accidentally omitted/false with reference_score_mid: null, strict positive parser still blocks 0-score line
  unknownDash.parent_analysis.target_benchmark.hide_score = false
  const defensiveView = buildReportView(unknownDash)
  assert.equal(defensiveView.views.projected.trendCharts.scoreTargetLine, null)
  assert.equal(defensiveView.views.projected.target.scale.hasTargetLine, false)
})

test('铁律红线扫描：P5-4 全部面向家长文件零禁用词', () => {
  const banned = [
    '脱敏',
    '通勤策略',
    '结合本校层次',
    '校准事实',
    '分段表推算',
    '已预留年际波动',
    '规划通道',
    '波动偏大',
    '公开参考较少',
    '录取线待核实',
    '慎作保底',
    '较好发挥可以争取',
    '处于目标边界',
    '按现在的成绩看',
    '按中考预估看',
    '1 人班'
  ]
  const files = [
    'pages/home/index.js',
    'pages/home/index.wxml',
    'pages/analysis/index.js',
    'pages/analysis/index.wxml',
    'pages/report-web/index.js',
    'pages/report-web/index.wxml',
    'pages/scores/index.js',
    'pages/scores/index.wxml',
    'pages/schools/index.js',
    'utils/format-utils.js',
    'utils/report-view.js',
    'utils/home-sample.js',
    'utils/guest-example.js'
  ]
  for (const rel of files) {
    const content = fs.readFileSync(path.join(root, rel), 'utf8')
    for (const term of banned) {
      assert.ok(!content.includes(term), `${rel} contains banned term: ${term}`)
    }
  }
})

function assertCssRuleContains(wxss, selector, expectedProps, label) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const re = new RegExp(`${escaped}\\s*\\{([^}]*)\\}`)
  const match = wxss.match(re)
  assert.ok(match, `${label}: missing CSS rule for "${selector}"`)
  const body = match[1]
  for (const prop of expectedProps) {
    assert.ok(body.includes(prop), `${label}: "${selector}" missing "${prop}"`)
  }
}

test('P5-4 UI 微调回归：完整报告分享文案 + 微信 button 与双切换/双卡片严格居中（analysis/report-web/home）', () => {
  const analysisWxml = fs.readFileSync(path.join(root, 'pages/analysis/index.wxml'), 'utf8')
  const analysisWxss = fs.readFileSync(path.join(root, 'pages/analysis/index.wxss'), 'utf8')
  const reportWebWxss = fs.readFileSync(path.join(root, 'pages/report-web/index.wxss'), 'utf8')
  const homeWxss = fs.readFileSync(path.join(root, 'pages/home/index.wxss'), 'utf8')

  // 1. 完整报告页底部主分享按钮文案更新为「生成长图，分享给家人」
  assert.ok(analysisWxml.includes('>生成长图，分享给家人</button>'))
  assert.ok(!analysisWxml.includes('生成分享长图 · 发给家人'))

  // 2. analysis/index.wxss 所有居中 button 必须具备 (0,2,1) 选择器、flex 水平垂直居中、微信默认边距/宽度重置及 ::after 清除
  const flexCenterProps = ['align-items: center', 'justify-content: center', 'text-align: center', 'margin-left: 0', 'margin-right: 0', 'box-sizing: border-box']
  const afterResetProps = ['border: none', 'content: none', 'display: none']

  for (const sel of [
    '.global-switch button.g-tab',
    '.mini-seg button.mini-seg-btn',
    '.tier-tabs button.tier-tab',
    '.zone-pills button.z-pill',
    '.fb-opts button.fb-opt',
    '.p54-canvas button.share-cta',
    '.p54-canvas button.secondary-cta',
    '.footer-wrap button.footer-link'
  ]) {
    assertCssRuleContains(analysisWxss, sel, flexCenterProps, 'analysis/index.wxss')
    assertCssRuleContains(analysisWxss, `${sel}::after`, afterResetProps, 'analysis/index.wxss')
  }
  assertCssRuleContains(analysisWxss, '.target-metrics', ['minmax(0, 1fr) minmax(0, 1fr)', 'gap: 0'], 'analysis/index.wxss')
  assertCssRuleContains(analysisWxss, '.tm-col', ['align-items: center', 'justify-content: center', 'text-align: center'], 'analysis/index.wxss')

  // 3. report-web/index.wxss 分享按钮严格居中
  assertCssRuleContains(reportWebWxss, '.rw-page button.share-btn', [...flexCenterProps, 'display: flex', 'width: 100%'], 'report-web/index.wxss')
  assertCssRuleContains(reportWebWxss, '.rw-page button.share-btn::after', afterResetProps, 'report-web/index.wxss')

  // 4. home/index.wxss 同款双切换/目标双栏/冲稳保/记成绩/溢出与遗留链接/行按钮保持 (0,2,1) + ::after 清除
  for (const sel of [
    '.mp-header button.btn-record',
    '.global-switch button.g-tab',
    '.tier-tabs button.tier-tab',
    '.school-card button.overflow-row'
  ]) {
    assertCssRuleContains(homeWxss, sel, flexCenterProps, 'home/index.wxss')
    assertCssRuleContains(homeWxss, `${sel}::after`, afterResetProps, 'home/index.wxss')
  }
  assertCssRuleContains(homeWxss, '.v4-card button.hero-link,\n.v4-card button.card-action', ['width: auto', 'margin-left: 0', 'margin-right: 0', 'box-sizing: border-box'], 'home/index.wxss')
  assertCssRuleContains(homeWxss, '.v4-card button.hero-link::after,\n.v4-card button.card-action::after', afterResetProps, 'home/index.wxss')
  assertCssRuleContains(homeWxss, '.school-card button.school-row', ['width: 100%', 'margin-left: 0', 'margin-right: 0', 'box-sizing: border-box'], 'home/index.wxss')
  assertCssRuleContains(homeWxss, '.school-card button.school-row::after', afterResetProps, 'home/index.wxss')
  assertCssRuleContains(homeWxss, '.home-page button.home-primary, .home-page button.find-row', ['width: 100%', 'max-width: none', 'margin-left: 0', 'margin-right: 0', 'box-sizing: border-box'], 'home/index.wxss')
  assertCssRuleContains(homeWxss, '.home-page button.home-primary::after, .home-page button.find-row::after', afterResetProps, 'home/index.wxss')
  assert.ok(!/(?:^|\n)button\.(?:home-primary|find-row)\b/.test(homeWxss), 'home/index.wxss must not retain legacy (0,1,1) home-primary/find-row rules')
  assertCssRuleContains(homeWxss, '.target-metrics', ['minmax(0, 1fr) minmax(0, 1fr)', 'gap: 0'], 'home/index.wxss')
  assertCssRuleContains(homeWxss, '.tm-col', ['align-items: center', 'justify-content: center', 'text-align: center'], 'home/index.wxss')

  // 5. app.wxss 中 action-link 全部并入 (0,2,1) 选择器 + ::after 清除，无遗留 (0,1,1) 规则
  const appWxss = fs.readFileSync(path.join(root, 'app.wxss'), 'utf8')
  assertCssRuleContains(appWxss, '.action-row button.action-link,\nbutton.action-link.action-link', ['width:auto', 'margin:0 !important', 'color:var(--brand-action)', 'text-align:right', 'box-sizing:border-box'], 'app.wxss')
  assertCssRuleContains(appWxss, '.action-row button.action-link::after,\nbutton.action-link.action-link::after', ['border:none', 'content:none', 'display:none'], 'app.wxss')
  assert.ok(!/(?:^|\n)button\.action-link\s*\{/.test(appWxss), 'app.wxss must not retain (0,1,1) button.action-link rule')

  // 6. score-entry/index.wxss 中 upload-card 与 delete-score 全部升级为 >= (0,2,1) + ::after 清除，无遗留 (0,1,1) 规则
  const scoreEntryWxss = fs.readFileSync(path.join(root, 'pages/score-entry/index.wxss'), 'utf8')
  assertCssRuleContains(scoreEntryWxss, '.page button.upload-card', ['width: 100%', 'max-width: none', 'margin-left: 0', 'margin-right: 0', 'box-sizing: border-box'], 'score-entry/index.wxss')
  assertCssRuleContains(scoreEntryWxss, '.page button.upload-card::after', afterResetProps, 'score-entry/index.wxss')
  assert.ok(!/(?:^|\n)button\.[a-zA-Z0-9_-]+(?:\s*\{|\s*\+)/.test(scoreEntryWxss), 'score-entry/index.wxss must not retain bare (0,1,1) button.cls rules')
})

test('P5-4 未登录示例数据校准：566 → 574 → 581 分科严格自洽、2026 约 2 万名位次与仓库 31 校真实发布包 100% 对齐', () => {
  const guestExample = require('../miniprogram/utils/guest-example')
  const rawGuestText = fs.readFileSync(path.join(root, 'utils/guest-example.js'), 'utf8')
  const history = guestExample.parent_analysis.history
  assert.equal(history.length, 3)
  assert.deepEqual(history.map(h => h.total_score), [566, 574, 581])
  assert.equal(guestExample.latest_exam.total_score, 581)
  assert.equal(guestExample.first_screen.score, '581')
  assert.equal(guestExample.change_summary.total_delta, 7)

  // 严禁出现已剔除的离群值（高新区第四完全中学 583 分）或冲突/单源校
  assert.ok(!rawGuestText.includes('高新区第四完全中学'), 'guest-example must not contain outlier 高新区第四完全中学 583')
  assert.ok(!rawGuestText.includes('西安市含光中学'), 'guest-example must not contain source-conflict 西安市含光中学')
  assert.ok(!rawGuestText.includes('西安市第六中学分校'), 'guest-example must not contain source-conflict 西安市第六中学分校')

  // 西安市第六中学 2025 历史位次严格对齐仓库 2025 曲线（728.4 -> 18,045 -> 约 18,000 名）
  const hist2025 = guestExample.parent_analysis.target_benchmark.plan_history.find(row => row.year === 2025)
  assert.equal(hist2025.score_text, '728 分')
  assert.equal(hist2025.rank_text, '约 18,000 名')

  // 每场考试分科相加严格等于总分（文化 6 科 + 体育 60）
  for (const exam of history) {
    const sum = Object.values(exam.scores).reduce((acc, v) => acc + Number(v), 0)
    assert.equal(sum, exam.total_score, `${exam.label} subject sum ${sum} !== total_score ${exam.total_score}`)
    assert.equal(exam.full_mark, 640)
  }
  const latestSum = Object.values(guestExample.latest_exam.scores).reduce((acc, v) => acc + Number(v), 0)
  assert.equal(latestSum, guestExample.latest_exam.total_score)

  // 2026 城六区 640 分制位次与学校护栏完整（整数参考分 + 百位取整位次 + 板块与公/民办标签 + 跨档严格单调无重叠）
  assert.deepEqual(guestExample.forecast.current_snapshot.estimated_rank_range, [18100, 22300])
  assert.deepEqual(guestExample.forecast.reasonable_projection.estimated_rank_range, [13800, 21200])
  for (const [scenName, scenario] of [
    ['current_snapshot', guestExample.forecast.current_snapshot],
    ['reasonable_projection', guestExample.forecast.reasonable_projection]
  ]) {
    const reachRanks = scenario.school_candidates.reach.map(n => scenario.school_guardrails[n].reference_rank)
    const matchRanks = scenario.school_candidates.match.map(n => scenario.school_guardrails[n].reference_rank)
    const safeRanks = scenario.school_candidates.safe.map(n => scenario.school_guardrails[n].reference_rank)
    assert.ok(Math.max(...reachRanks) < Math.min(...matchRanks), `${scenName}: max(reach) ${Math.max(...reachRanks)} must be strictly < min(match) ${Math.min(...matchRanks)}`)
    assert.ok(Math.max(...matchRanks) < Math.min(...safeRanks), `${scenName}: max(match) ${Math.max(...matchRanks)} must be strictly < min(safe) ${Math.min(...safeRanks)}`)

    const allSchools = [
      ...scenario.school_candidates.reach,
      ...scenario.school_candidates.match,
      ...scenario.school_candidates.safe
    ]
    assert.ok(allSchools.length >= 9)
    let prevRank = 0
    for (const name of allSchools) {
      const g = scenario.school_guardrails[name]
      assert.ok(g, `missing guardrail for ${name}`)
      assert.ok(g.commuter_zone, `missing commuter_zone for ${name}`)
      assert.ok(['公办', '民办'].includes(g.school_nature), `invalid school_nature for ${name}`)
      assert.equal(g.reference_rank % 100, 0, `reference_rank for ${name} should be hundred-rounded`)
      if (scenName === 'current_snapshot') {
        assert.ok(g.reference_rank > prevRank, `current_snapshot ranks must be strictly increasing (${name}: ${g.reference_rank} <= ${prevRank})`)
      } else {
        assert.ok(g.reference_rank >= prevRank, `ranks should be monotonic across reach -> match -> safe (${name}: ${g.reference_rank} < ${prevRank})`)
      }
      prevRank = g.reference_rank
      assert.ok(Array.isArray(g.display_interval) && g.display_interval.every(Number.isInteger), `integer display_interval required for ${name}`)
    }
  }

  // buildReportView 完整示例报告渲染自洽
  const view = buildReportView(guestExample)
  assert.equal(view.hasDistinctViews, true)
  assert.equal(view.defaultViewMode, 'projected')
  assert.equal(view.views.projected.trendCharts.scorePoints.length, 3)
  assert.equal(view.views.projected.trendCharts.rankPoints.length, 3)
  assert.equal(view.subjectsSection.rows.length, 6)
  assert.equal(view.views.current.cover.rankValue, '约 18,100–22,300 名')
  assert.equal(view.views.projected.cover.rankValue, '约 13,800–21,200 名')
  assert.equal(view.views.projected.target.name, '西安市第六中学')
  assert.ok(view.views.projected.tiers.groups.every(g => g.count >= 3))
})
