// 运行：node --test miniprogram-tests/p5-1-dual-view-and-feedback.test.js
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const root = path.resolve(__dirname, '../miniprogram')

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
    getApp: () => ({ isSignedIn: () => true, globalData: { accessToken: 'test-token-123456' } }),
    wx: pageWx,
    setTimeout: fn => { fn(); return 0 },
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
      return { request: requestImpl || (async () => ({})), track: () => {}, uploadScoreImage: async () => ({}) }
    }
  }
  vm.runInNewContext(fs.readFileSync(path.join(root, relPath), 'utf8'), sandbox)
  definition.data = JSON.parse(JSON.stringify(definition.data || {}))
  definition.setData = function (values) {
    for (const [key, value] of Object.entries(values)) {
      const parts = key.split('.')
      let obj = this.data
      for (const part of parts.slice(0, -1)) obj = obj[part] ||= {}
      obj[parts.at(-1)] = value
    }
  }
  return definition
}

function validateWxmlConditionalChains(wxml, fileLabel) {
  const cleaned = wxml.replace(/<!--[\s\S]*?-->/g, '')
  const tokenRe = /<(\/)?([a-zA-Z][\w-]*)([^>]*?)(\/)?>/g
  const prevCondByDepth = [null]
  let match
  while ((match = tokenRe.exec(cleaned)) !== null) {
    const [, isClose, , attrs, selfClose] = match
    if (isClose) {
      prevCondByDepth.pop()
      continue
    }
    const hasIf = /\bwx:if\s*=/.test(attrs)
    const hasElif = /\bwx:elif\s*=/.test(attrs)
    const hasElse = /\bwx:else(?:\b|=|\s|$)/.test(attrs)
    const depth = prevCondByDepth.length - 1
    if (hasElif || hasElse) {
      const prev = prevCondByDepth[depth]
      assert.ok(
        prev === 'if' || prev === 'elif',
        `${fileLabel}: detached ${hasElse ? 'wx:else' : 'wx:elif'} (prev=${prev})`
      )
    }
    prevCondByDepth[depth] = hasIf ? 'if' : hasElif ? 'elif' : hasElse ? 'else' : null
    if (!selfClose) prevCondByDepth.push(null)
  }
}

test('首页全局双视角切换（强校触发默认「综合预估」，点击就地切换「仅看卷面分」）与无差异隐藏切换', () => {
  const home = loadPage('pages/home/index.js')

  // 1. 强校先验触发：has_distinct_views = true -> 默认综合预估，可就地切换仅看卷面分
  const dualDashboard = {
    profile_complete: true,
    cohort_year: 2027,
    admission_region: '西安城六区',
    junior_school: '西安市高新一中初级中学',
    target_school: '西安高新区第四完全中学',
    latest_exam: { id: 'e1', name: '适应性训练', total_score: 478.25, physical_score: 60, score_includes_pe: false, analysis_status: 'completed' },
    forecast: {
      projection_basis: 'junior_school_tier_prior',
      junior_tier_code: 'T1',
      has_distinct_views: true,
      reference_year: 2026,
      current_snapshot: {
        position_available: true,
        total_range: [538.25, 538.25],
        estimated_rank_range: [38300, 43300],
        school_candidates: { reach: ['卷面冲校'], match: ['卷面稳校'], safe: ['卷面保校'] }
      },
      reasonable_projection: {
        position_available: true,
        total_range: [560.5, 582.0],
        estimated_rank_range: [18848, 32299],
        school_candidates: { reach: ['层次冲校'], match: ['层次稳校'], safe: ['层次保校'] }
      },
      target_comparison: {
        school: '西安高新区第四完全中学',
        school_rank_range: [22800, 24500],
        current_gap_rank_range: [13800, 20500],
        projected_gap_rank_range: [-5652, 9499],
        reference_year: 2026,
        reference_score: 574.6,
        reference_rank: 23668,
        current_score_gap: 36.4,
        current_rank_gap: 17132,
        projected_score_gap: 4.0,
        projected_rank_gap: 1906,
        current_relation: '距目标仍有较大差距',
        projected_relation: '较好发挥可以争取'
      }
    }
  }

  const dualView = home.buildHomeView(dualDashboard)
  home.setData({ dashboard: dualDashboard, home: dualView, viewMode: dualView.defaultViewMode, activeTier: dualView.defaultTier })
  assert.equal(dualView.hasDistinctViews, true)
  assert.equal(dualView.defaultViewMode, 'projection')
  assert.equal(home.data.home.activeCard.key, 'projection')
  assert.equal(home.data.home.activeCard.rank, '18,848–32,299')
  assert.deepEqual(Array.from(home.data.home.activeCard.groups, g => g.label), ['冲', '稳', '保'])
  assert.deepEqual(Array.from(home.data.home.activeCard.groups[0].schools), ['层次冲校'])
  assert.equal(dualView.target.gapLabel, '当前综合差距')
  assert.equal(dualView.target.gapMain, '差约 4 分')

  // 点击切换到「仅看卷面分」
  home.switchView({ currentTarget: { dataset: { mode: 'current' } } })
  assert.equal(home.data.viewMode, 'current')
  assert.equal(home.data.home.activeCard.key, 'current')
  assert.equal(home.data.home.activeCard.rank, '38,300–43,300')
  assert.deepEqual(Array.from(home.data.home.activeCard.groups[0].schools), ['卷面冲校'])
  assert.equal(home.data.home.target.gapLabel, '当前卷面差距')
  assert.equal(home.data.home.target.gapMain, '差约 36 分')

  // 2. 无实质差异（普通校或已填全区名次）：has_distinct_views = false -> 彻底隐藏切换条
  const singleDashboard = {
    ...dualDashboard,
    forecast: {
      ...dualDashboard.forecast,
      projection_basis: 'district_rank',
      junior_tier_code: null,
      has_distinct_views: false
    }
  }
  const singleView = home.buildHomeView(singleDashboard)
  assert.equal(singleView.hasDistinctViews, false)
  assert.equal(singleView.defaultViewMode, 'current')
  assert.ok(singleView.footerDisclosures.some(line => line.includes('综合预估')))
  assert.ok(singleView.footerDisclosures.some(line => line.includes('仅看卷面分')))

  // 3. N4: paired_calibration 且 has_distinct_views = true 时，标签与 openTarget 视角完全一致
  let openedUrl = ''
  const pairedHome = loadPage('pages/home/index.js', {
    wxOverrides: { navigateTo: ({ url }) => { openedUrl = url } }
  })
  const pairedDashboard = {
    ...dualDashboard,
    forecast: {
      ...dualDashboard.forecast,
      projection_basis: 'paired_calibration',
      has_distinct_views: true
    }
  }
  const pairedView = pairedHome.buildHomeView(pairedDashboard)
  pairedHome.setData({ dashboard: pairedDashboard, home: pairedView, viewMode: pairedView.defaultViewMode, activeTier: pairedView.defaultTier })
  assert.equal(pairedView.hasDistinctViews, true)
  assert.equal(pairedView.defaultViewMode, 'projection')
  assert.equal(pairedView.activeCard.label, '综合预估')
  assert.equal(pairedView.target.gapLabel, '当前综合差距')
  pairedHome.openTarget()
  assert.ok(openedUrl.includes('position=18848,32299'), `Expected projection position in openTarget, got ${openedUrl}`)
  pairedHome.switchView({ currentTarget: { dataset: { mode: 'current' } } })
  pairedHome.openTarget()
  assert.ok(openedUrl.includes('position=38300,43300'), `Expected current position after view switch, got ${openedUrl}`)
})

test('首页 WXML v4 三卡结构、目标高中卡无问卷、严禁啰嗦与禁词文案', () => {
  const homeWxml = fs.readFileSync(path.join(root, 'pages/home/index.wxml'), 'utf8')
  const homeJs = fs.readFileSync(path.join(root, 'pages/home/index.js'), 'utf8')
  validateWxmlConditionalChains(homeWxml, 'pages/home/index.wxml')

  assert.ok(!homeWxml.includes('wx:for="{{home.cards}}"'))
  assert.ok(homeWxml.includes('选校参考'))
  assert.ok(homeWxml.includes('综合预估'))
  assert.ok(homeWxml.includes('仅看卷面分'))
  assert.ok(homeWxml.includes('wx:if="{{home.hasDistinctViews}}"'))
  assert.ok(homeWxml.includes('数据来源与说明 ›'))

  // 目标高中卡绝不放任何问卷/反馈
  const targetCardMatch = homeWxml.match(/<view class="v4-card target-card"[\s\S]*?<view class="v4-card school-card"/)
  assert.ok(targetCardMatch, 'target-card should precede school-card')
  const targetCardBlock = targetCardMatch[0]
  assert.ok(targetCardBlock.includes('target-title-row'))
  assert.ok(targetCardBlock.includes('target-metrics'))
  assert.ok(targetCardBlock.includes('target-foot'))
  assert.ok(!targetCardBlock.includes('反馈'))
  assert.ok(!targetCardBlock.includes('问卷'))
  assert.ok(!targetCardBlock.includes('偏保守'))
  assert.ok(!targetCardBlock.includes('偏乐观'))

  // 严禁禁用与旧术语文案
  const combinedHome = homeWxml + '\n' + homeJs
  for (const banned of [
    '结合本校层次',
    '仅按卷面分',
    '冲一冲',
    '稳一稳',
    '保一保',
    '保底按保守下沿测算',
    '正式填报保底前',
    '波动偏大',
    '公开参考较少',
    '录取线待核实'
  ]) {
    assert.ok(!combinedHome.includes(banned), `home page must not contain banned copy: ${banned}`)
  }
})

test('录分页保持原结构、无开关不重问班型、仅在底部新增选填「全区名次」并校验提交回显', async () => {
  const entryWxml = fs.readFileSync(path.join(root, 'pages/score-entry/index.wxml'), 'utf8')
  validateWxmlConditionalChains(entryWxml, 'pages/score-entry/index.wxml')

  assert.ok(!entryWxml.includes('校内模考/区统考'))
  assert.ok(!entryWxml.includes('class_type'))
  assert.ok(!entryWxml.includes('班型'))
  assert.match(
    entryWxml,
    /年级人数[\s\S]*?全区名次 <text>选填<\/text>[\s\S]*?例如：25600（区统考有则填）[\s\S]*?填写后将直接按全区统考定位，不填默认按校内模考分析/
  )

  const sent = []
  const entry = loadPage('pages/score-entry/index.js', {
    requestImpl: async opts => {
      if (opts.path === '/profile/scoring-scheme') {
        return { total_full_mark: 640, counted_subjects: { chinese: 120, math: 120, pe: 60 } }
      }
      if (opts.path === '/exams/exam-42' && !opts.method) {
        return {
          id: 'exam-42',
          name: '区统考',
          exam_date: '2026-12-20',
          total_score: 500,
          score_includes_pe: false,
          physical_score: 60,
          class_rank: 15,
          grade_rank: 120,
          grade_size: 680,
          district_rank: 25600,
          scores: { pe: 60 }
        }
      }
      sent.push(opts)
      return { id: 'saved-1' }
    }
  })

  // 编辑回显 district_rank
  await entry.onLoad({ id: 'exam-42' })
  assert.equal(entry.data.form.district_rank, 25600)

  // 非法 district_rank 拦截
  entry.updateField({ currentTarget: { dataset: { key: 'district_rank' } }, detail: { value: '0' } })
  assert.ok(entry.validateAnomalies().length > 0)

  // 合法 district_rank 正常提交
  entry.updateField({ currentTarget: { dataset: { key: 'district_rank' } }, detail: { value: '24800' } })
  assert.equal(entry.validateAnomalies().length, 0)
  await entry.submit()
  assert.equal(sent.length, 1)
  assert.equal(sent[0].data.district_rank, 24800)
})

test('升学报告页底部折叠弱反馈入口提交后仅原地确认，绝不刷新或改写报告结果', async () => {
  const analysisWxml = fs.readFileSync(path.join(root, 'pages/analysis/index.wxml'), 'utf8')
  validateWxmlConditionalChains(analysisWxml, 'pages/analysis/index.wxml')
  assert.ok(analysisWxml.includes('结合今年校情，微调本校测算'))
  assert.ok(analysisWxml.includes('基本吻合'))
  assert.ok(analysisWxml.includes('略偏保守'))
  assert.ok(analysisWxml.includes('略偏乐观'))

  const calls = []
  const dashboardPayload = {
    cohort_year: 2027,
    admission_region: '西安城六区',
    junior_school: '西安市高新一中初级中学',
    latest_exam: { id: 'exam-99', name: '模考', total_score: 538.25, analysis_status: 'completed' },
    forecast: {
      projection_basis: 'junior_school_tier_prior',
      current_snapshot: { position_available: true, estimated_rank_range: [38300, 43300], school_tiers: { reach: [], match: [], safe: [] } },
      reasonable_projection: { position_available: true, estimated_rank_range: [18848, 32299], school_tiers: { reach: ['校A'], match: ['校B'], safe: ['校C'] } }
    }
  }
  const analysis = loadPage('pages/analysis/index.js', {
    requestImpl: async opts => {
      calls.push(opts)
      if (opts.path.startsWith('/dashboard')) return dashboardPayload
      if (opts.path === '/evidence/junior-calibration-feedback') {
        return {
          recorded: true,
          updated: false,
          message: '已记录反馈，将汇总用于持续改进本校参考（不影响本次报告结果）'
        }
      }
      return { schools: [] }
    }
  })

  await analysis.onLoad({ exam_id: 'exam-99' })
  const forecastBefore = JSON.stringify(analysis.data.forecast)
  assert.equal(analysis.data.feedbackExpanded, false)

  analysis.toggleJuniorFeedback()
  assert.equal(analysis.data.feedbackExpanded, true)

  const dashboardCallsBefore = calls.filter(c => c.path.startsWith('/dashboard')).length
  await analysis.submitJuniorFeedback({ currentTarget: { dataset: { verdict: 'too_conservative' } } })

  const fbCall = calls.find(c => c.path === '/evidence/junior-calibration-feedback')
  assert.ok(fbCall)
  assert.equal(fbCall.method, 'POST')
  assert.deepEqual(JSON.parse(JSON.stringify(fbCall.data)), { exam_id: 'exam-99', verdict: 'too_conservative' })
  assert.equal(analysis.data.feedbackVerdict, 'too_conservative')
  assert.equal(
    analysis.data.feedbackSubmittedMessage,
    '已记录反馈，将汇总用于持续改进本校参考（不影响本次报告结果）'
  )
  // 确认未重新拉取 /dashboard，也未改写任何本次报告结果
  assert.equal(calls.filter(c => c.path.startsWith('/dashboard')).length, dashboardCallsBefore)
  assert.equal(JSON.stringify(analysis.data.forecast), forecastBefore)
})
