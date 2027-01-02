// 运行：node --test miniprogram-tests/p5-2-home-v4-redesign.test.js
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const root = path.resolve(__dirname, '../miniprogram')
const { buildConfidenceView, formatCompactReference } = require('../miniprogram/utils/confidence-guardrails')

function loadPage(relPath, { requestImpl, wxOverrides = {} } = {}) {
  let definition
  const pageWx = {
    showToast() {},
    showModal() {},
    navigateTo() {},
    redirectTo() {},
    reLaunch() {},
    setNavigationBarTitle() {},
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
    getApp: () => ({ isSignedIn: () => true, globalData: { accessToken: 'test-token-p5-2' } }),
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
  definition.setData = function (values, cb) {
    for (const [key, value] of Object.entries(values)) {
      const parts = key.split('.')
      let obj = this.data
      for (const part of parts.slice(0, -1)) obj = obj[part] ||= {}
      obj[parts.at(-1)] = value
    }
    cb?.()
  }
  return { page: definition, recommendations: recommendations.exports }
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

function buildV4DashboardFixture() {
  return {
    profile_complete: true,
    cohort_year: 2027,
    admission_region: '西安城六区',
    junior_school: '西安市高新一中初级中学',
    class_type_standard: '平行',
    target_school: '高新区第四完全中学',
    latest_exam: {
      id: 'exam-7',
      name: '训练7',
      total_score: 478.25,
      inclusive_total_score: 538.25,
      total_full_mark: 640,
      physical_score: 60,
      score_includes_pe: false,
      class_rank: 29,
      analysis_status: 'completed'
    },
    change_summary: {
      comparable: true,
      previous_exam_name: '训练6',
      total_delta: 3.5,
      reference_change: '参考资料或估算方法已更新' // 即使旧记录存在，首页也绝不渲染
    },
    forecast: {
      projection_basis: 'junior_school_tier_prior',
      junior_tier_code: 'T1',
      has_distinct_views: true,
      reference_year: 2026,
      position_channels: {
        junior_tier_prior: {
          canonical_school: '高新一中初中',
          tier_code: 'T1',
          class_type_applied: '平行'
        }
      },
      current_snapshot: {
        position_available: true,
        total_range: [538.25, 538.25],
        total_full_mark: 640,
        estimated_rank_range: [38312, 43289],
        estimated_percentile_range: [47.6, 53.7],
        school_candidates: {
          reach: ['西安太白学校', '西安工业大学附中', '西安市第五十八中学'],
          match: ['西安市第八十六中学', '西安市第四十五中学', '西安市第四十四中学', '西安市第四十六中学', '西安电子科技中学', '卷面稳6'],
          safe: ['西安市东方中学', '西安市第五十三中学', '西安市第二十五中学', '西安市第六十二中学']
        },
        school_guardrails: {
          西安市东方中学: {
            confidence_grade: 'B_high',
            display_value_mode: 'narrow_interval',
            display_score_text: '529.5–529.5 分',
            display_interval: [529.5, 529.5],
            district: '新城区',
            school_nature: '公办',
            reference_rank: 44312,
            caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
          }
        }
      },
      reasonable_projection: {
        position_available: true,
        total_range: [557.2, 584.1],
        total_full_mark: 640,
        estimated_rank_range: [18848, 32299],
        estimated_percentile_range: [23.4, 40.1],
        school_candidates: {
          reach: ['高新区第四完全中学', '陕师大陆港高级中学', '西安国际港务区实验中学', '雁塔区第二中学', '西航一中', '冲6'],
          match: ['西安市庆安高级中学', '西安市第八十二中学', '西安市远东第二中学', '西安市阳光中学', '西安市远东第一中学', '稳6', '稳7', '稳8', '稳9'],
          safe: ['西安市西电中学', '西安市经开第二中学', '西安市第十一中学', '西安市第十中学', '西安东仪中学']
        },
        school_guardrails: {
          高新区第四完全中学: {
            confidence_grade: 'B_high',
            display_value_mode: 'narrow_interval',
            display_score_text: '574.6 分',
            display_interval: [574.6, 574.6],
            district: '高新区',
            school_nature: '公办',
            reference_rank: 23668,
            caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
          },
          西安市庆安高级中学: {
            confidence_grade: 'C_medium',
            display_value_mode: 'interval_only',
            display_score_text: '570–572 分',
            display_interval: [570, 572],
            district: '莲湖区',
            school_nature: '公办',
            reference_rank: 25512,
            caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
          },
          西安市西电中学: {
            confidence_grade: 'B_high',
            display_value_mode: 'narrow_interval',
            display_score_text: '556–558 分',
            display_interval: [556, 558],
            district: '莲湖区',
            school_nature: '公办',
            reference_rank: 32018,
            caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
          }
        }
      },
      target_comparison: {
        school: '高新区第四完全中学',
        school_rank_range: [21775, 25561],
        current_gap_rank_range: [12751, 21514],
        projected_gap_rank_range: [-6713, 10524],
        risk: '边界冲刺',
        current_relation: '距目标仍有较大差距',
        projected_relation: '较好发挥可以争取',
        confidence_grade: 'B_high',
        display_value_mode: 'narrow_interval',
        display_score_text: '574.6 分',
        display_interval: [574.6, 574.6],
        reference_year: 2026,
        reference_score: 574.6,
        reference_rank: 23668,
        current_score_gap: 36.4,
        current_rank_gap: 17132,
        projected_score_gap: 4.0,
        projected_rank_gap: 1906,
        school_district: '高新区',
        school_nature: '公办',
        caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
      }
    }
  }
}

test('P5-2 首页 v4：全局「综合预估｜仅看卷面分」联动三卡 + 对称量化目标卡 + 冲/稳/保 Tab 与 >5 诚实截断行', () => {
  const routes = []
  let lastPayload = null
  const { page: home, recommendations } = loadPage('pages/home/index.js', {
    wxOverrides: {
      navigateTo({ url, success }) {
        routes.push(url)
        success?.({ eventChannel: { emit: (_, payload) => { lastPayload = payload } } })
      }
    }
  })

  const dashboard = buildV4DashboardFixture()
  const view = home.buildHomeView(dashboard)
  home.setData({ dashboard, home: view, viewMode: view.defaultViewMode, activeTier: view.defaultTier })

  // 1. 顶部极简单行页头 & 彻底删除旧残留/死变量
  assert.equal(view.headerSchool, '高新一中初中 · 平行班')
  assert.equal(view.headerSub, '2027 届 · 西安城六区')
  assert.equal(Object.hasOwn(view, 'referenceChange'), false)
  assert.equal(Object.hasOwn(view, 'projectionRank'), false)
  assert.equal(Object.hasOwn(view, 'isTierPrior'), false)

  // 2. 全局开关默认激活「综合预估」
  assert.equal(view.hasDistinctViews, true)
  assert.equal(view.defaultViewMode, 'projection')
  assert.equal(home.data.viewMode, 'projection')

  // 3. 卡片 1：Hero 定位总览卡
  assert.equal(home.data.home.hero.eyebrow, '全区综合预估位置')
  assert.equal(home.data.home.hero.rankDisplay, '约 18,800–32,300 名')
  assert.equal(home.data.home.hero.pctPill, '全区前 23%–40%')
  assert.equal(home.data.home.hero.equivText, '对应 2026 约 557–584 分')
  assert.equal(home.data.home.hero.basisLine1Left, '训练7 实考 538.25 分 · 班排第 29 名')
  assert.equal(home.data.home.hero.deltaText, '较上次 +3.5')
  assert.equal(home.data.home.hero.basisLine2, '依据：高新一中初中升学水平与平行班第 29 名')

  // 4. 卡片 2：对称量化目标高中卡（无 21,775–25,561 宽边界，无“较好发挥可以争取”空话）
  assert.equal(home.data.home.target.name, '高新区第四完全中学')
  assert.equal(home.data.home.target.chipText, '偏冲 · 接近参考线')
  assert.equal(home.data.home.target.refLabel, '2026 统招参考')
  assert.equal(home.data.home.target.refScoreText, '575 分')
  assert.equal(home.data.home.target.refRankText, '约 23,700 名')
  assert.equal(home.data.home.target.gapLabel, '当前综合差距')
  assert.equal(home.data.home.target.gapMain, '差约 4 分')
  assert.equal(home.data.home.target.gapSub, '中心位次差约 1,900 名')
  assert.equal(home.data.home.target.footText, '已进入参考区间，班排进前 25 名更稳')
  assert.ok(!JSON.stringify(home.data.home.target).includes('21,775'))
  assert.ok(!JSON.stringify(home.data.home.target).includes('较好发挥可以争取'))

  // 更换目标与学校详情入口严格分离
  home.changeTarget()
  assert.equal(routes.at(-1), '/pages/profile/index')
  home.openTarget()
  assert.ok(routes.at(-1).startsWith('/pages/school-detail/index?'))
  assert.ok(routes.at(-1).includes('position=18848,32299'))

  // 5. 卡片 3：P5-4 默认激活「冲」Tab（6 所 -> 展示 5 所 + remainingCount = 1）
  assert.equal(home.data.activeTier, 'reach')
  assert.equal(home.data.home.activeCard.count, 20)
  assert.equal(home.data.home.activeTierGroup.label, '冲')
  assert.equal(home.data.home.activeTierGroup.count, 6)
  assert.equal(home.data.home.activeTierGroup.rows.length, 5)
  assert.equal(home.data.home.activeTierGroup.remainingCount, 1)
  assert.equal(home.data.home.activeTierGroup.rows[0].scoreText, '2026 统招 575 分')

  // 切到「稳」Tab（9 所 -> 展示 5 所 + remainingCount = 4）
  home.switchTier({ currentTarget: { dataset: { tier: 'match' } } })
  assert.equal(home.data.activeTier, 'match')
  assert.equal(home.data.home.activeTierGroup.label, '稳')
  assert.equal(home.data.home.activeTierGroup.count, 9)
  assert.equal(home.data.home.activeTierGroup.rows.length, 5)
  assert.equal(home.data.home.activeTierGroup.remainingCount, 4)
  assert.equal(home.data.home.activeTierGroup.rows[0].areaText, '莲湖区 · 公办')
  assert.equal(home.data.home.activeTierGroup.rows[0].scoreText, '2026 统招 570–572 分')
  assert.equal(home.data.home.activeTierGroup.rows[0].rankText, '约 25,500 名')

  // 点击溢出提示行：打开 schools 列表页并带 initialTier = 'match'
  home.goTierSchools({ currentTarget: { dataset: { scenario: 'projection', tier: 'match' } } })
  assert.equal(lastPayload.initialTier, 'match')
  assert.equal(lastPayload.title, '综合预估')
  const listId = new URL('https://local' + routes.at(-1)).searchParams.get('list_id')
  const taken = recommendations.takeRecommendations(listId)
  assert.equal(taken.initialTier, 'match')

  // 切到「保」Tab（共 5 所 -> remainingCount = 0，严禁显示截断行！）
  home.switchTier({ currentTarget: { dataset: { tier: 'safe' } } })
  assert.equal(home.data.activeTier, 'safe')
  assert.equal(home.data.home.activeTierGroup.count, 5)
  assert.equal(home.data.home.activeTierGroup.rows.length, 5)
  assert.equal(home.data.home.activeTierGroup.remainingCount, 0)

  // 切回「冲」Tab（共 6 所 -> 展 5 所，remainingCount = 1）
  home.switchTier({ currentTarget: { dataset: { tier: 'reach' } } })
  assert.equal(home.data.home.activeTierGroup.count, 6)
  assert.equal(home.data.home.activeTierGroup.rows.length, 5)
  assert.equal(home.data.home.activeTierGroup.remainingCount, 1)
  assert.equal(home.data.home.activeTierGroup.rows[0].scoreText, '2026 统招 575 分')

  // 6. 点击顶部全局切换至「仅看卷面分」：三卡 100% 同步刷新！
  home.switchView({ currentTarget: { dataset: { mode: 'current' } } })
  assert.equal(home.data.viewMode, 'current')
  assert.equal(home.data.home.hero.eyebrow, '全区卷面参考位置')
  assert.equal(home.data.home.hero.rankDisplay, '约 38,300–43,300 名')
  assert.equal(home.data.home.hero.pctPill, '全区前 48%–54%')
  assert.equal(home.data.home.hero.equivText, '按 2026 年 640 分制直算')
  assert.equal(home.data.home.hero.basisLine2, '依据：仅按本次 538.25 卷面分直算')

  assert.equal(home.data.home.target.chipText, '卷面差距较大')
  assert.equal(home.data.home.target.gapLabel, '当前卷面差距')
  assert.equal(home.data.home.target.gapMain, '差约 36 分')
  assert.equal(home.data.home.target.gapSub, '中心位次差约 17,100 名')
  assert.equal(home.data.home.target.footText, '纯按卷面差距较大，可切回综合预估')

  // 卷面视角「保」档 4 所，且旧缓存的 529.5–529.5 分自动净化为 530 分（绝无重复区间）
  home.switchTier({ currentTarget: { dataset: { tier: 'safe' } } })
  assert.equal(home.data.home.activeTierGroup.count, 4)
  assert.equal(home.data.home.activeTierGroup.remainingCount, 0)
  assert.equal(home.data.home.activeTierGroup.rows[0].scoreText, '2026 统招 530 分')
  assert.ok(!home.data.home.activeTierGroup.rows[0].scoreText.includes('–'))

  // 切换后 openTarget / findHistoricalSchools 跟随当前激活视角
  home.openTarget()
  assert.ok(routes.at(-1).includes('position=38312,43289'))
})

test('P5-2 安全护栏：目标校为 D_low_lead 时严格隐藏分数/位次/差距，且前端护栏自动折叠重复 B_high 区间', () => {
  const { page: home } = loadPage('pages/home/index.js')
  const dashboard = buildV4DashboardFixture()
  dashboard.forecast.target_comparison = {
    school: '高新区第四完全中学',
    risk: '数据不足',
    confidence_grade: 'D_low_lead',
    display_value_mode: 'hidden_unverified',
    school_rank_range: null,
    display_score_text: null,
    reference_score: null,
    reference_rank: null,
    current_score_gap: null,
    projected_score_gap: null
  }
  const view = home.buildHomeView(dashboard)
  assert.equal(view.target.hideScoreLine, true)
  assert.equal(view.target.chipText, '暂缺公开参考')
  assert.equal(view.target.refScoreText, '')
  assert.equal(view.target.refRankText, '')
  assert.equal(view.target.gapMain, '')

  // confidence-guardrails.js 折叠 B_high 重复区间，C_medium 保持区间
  const bEq = buildConfidenceView({
    confidence_grade: 'B_high',
    display_value_mode: 'narrow_interval',
    display_score_text: '529.5–529.5 分',
    display_interval: [529.5, 529.5],
    caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
  })
  assert.equal(bEq.displayScoreText, '529.5 分')
  assert.equal(formatCompactReference(bEq), '2026统招 参考 529.5 分')

  const cRange = buildConfidenceView({
    confidence_grade: 'C_medium',
    display_value_mode: 'interval_only',
    display_interval: [570, 572],
    caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
  })
  assert.equal(cRange.displayScoreText, '570–572 分')
})

test('P5-2 静态合同审计：WXML 条件链合法、零残留 referenceChange、零禁用/旧术语、schools 支持 initialTier', () => {
  const homeWxml = fs.readFileSync(path.join(root, 'pages/home/index.wxml'), 'utf8')
  const homeJs = fs.readFileSync(path.join(root, 'pages/home/index.js'), 'utf8')
  const schoolsWxml = fs.readFileSync(path.join(root, 'pages/schools/index.wxml'), 'utf8')
  const analysisWxml = fs.readFileSync(path.join(root, 'pages/analysis/index.wxml'), 'utf8')

  validateWxmlConditionalChains(homeWxml, 'pages/home/index.wxml')
  validateWxmlConditionalChains(schoolsWxml, 'pages/schools/index.wxml')
  validateWxmlConditionalChains(analysisWxml, 'pages/analysis/index.wxml')

  assert.ok(!homeWxml.includes('referenceChange'))
  assert.ok(!homeWxml.includes('home-change'))
  assert.ok(!homeWxml.includes('data-scenario="current"'))
  assert.ok(homeWxml.includes('综合预估'))
  assert.ok(homeWxml.includes('仅看卷面分'))
  assert.ok(homeWxml.includes('更换目标 ›'))
  assert.ok(homeWxml.includes('学校详情 ›'))
  assert.ok(homeWxml.includes('overflow-row'))
  assert.ok(homeWxml.includes('分数与位次仅供参考，查看 '))

  const combinedHome = homeWxml + '\n' + homeJs
  for (const banned of [
    '结合本校层次',
    '仅按卷面分',
    '冲一冲',
    '稳一稳',
    '保一保',
    '波动偏大',
    '公开参考较少',
    '录取线待核实',
    '保底按保守下沿测算',
    '正式填报保底前',
    '较好发挥可以争取'
  ]) {
    assert.ok(!combinedHome.includes(banned), `home page must not contain legacy/banned term: ${banned}`)
  }

  // schools 页收到 initialTier 时自动预选对应档位
  const { page: schools } = loadPage('pages/schools/index.js', {
    requestImpl: async () => ({ schools: [], filters: {} })
  })
  schools.showRecommendations({
    title: '综合预估',
    initialTier: 'match',
    groups: [
      { key: 'reach', label: '冲', count: 2, schools: ['冲A', '冲B'], provisionalSchools: [], fit: {}, guardrails: {} },
      { key: 'match', label: '稳', count: 6, schools: ['稳1', '稳2', '稳3', '稳4', '稳5', '稳6'], provisionalSchools: [], fit: {}, guardrails: {} },
      { key: 'safe', label: '保', count: 3, schools: ['保1', '保2', '保3'], provisionalSchools: [], fit: {}, guardrails: {} }
    ]
  })
  assert.equal(schools.data.filters.tier, '稳')
  assert.equal(schools.data.shownGroups.length, 1)
  assert.equal(schools.data.shownGroups[0].label, '稳')
  assert.equal(schools.data.shownTotal, 6)
})
