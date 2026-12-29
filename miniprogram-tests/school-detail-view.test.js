// 运行：node --test miniprogram-tests/school-detail-view.test.js
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const {
  buildSchoolDetail,
  formatApproxRank,
  formatRoundedScoreText,
  SCHOOL_DETAIL_FOOTER_DISCLOSURES,
  FALLBACK_SAFE_ACTION_TIP
} = require('../miniprogram/utils/school-detail-view')
const {
  findParentJargonTerms,
  findProhibitedPromiseTerms
} = require('../miniprogram/utils/confidence-guardrails')

const FORBIDDEN_DETAIL_TERMS = [
  '当年',
  '本次分析参考排名',
  '分段表推算',
  '已预留年际波动',
  '波动偏大',
  '公开参考较少',
  '录取线待核实',
  '该校近年参考分数存在一定波动',
  '该校近年分数参考存在一定波动',
  '与学校参考范围有重叠',
  '各年录取分数按当年计分口径展示'
]

test('位次按百位取整与分数区间取整格式化规则', () => {
  assert.equal(formatApproxRank(38312), '约 38,300 名')
  assert.equal(formatApproxRank(33280), '约 33,300 名')
  assert.equal(formatApproxRank(85), '约 85 名')
  assert.equal(formatApproxRank(0), '')
  assert.equal(formatApproxRank(null), '')

  // 非 C 级：取整不保留 .1/.3 伪精确小数
  assert.equal(formatRoundedScoreText({ scoreRange: [543.1, 544.9], intervalOnly: false }), '543–545 分')
  assert.equal(formatRoundedScoreText({ scoreRange: [528.8, 529.2], intervalOnly: false }), '529 分')
  assert.equal(formatRoundedScoreText({ score: 676.3, intervalOnly: false }), '676 分')

  // C 级：严格保持区间形式，永不退化为单值精确线
  assert.equal(formatRoundedScoreText({ scoreRange: [543.2, 543.8], intervalOnly: true }), '543–544 分')
  assert.equal(formatRoundedScoreText({ scoreRange: [543.0, 543.0], intervalOnly: true }), '542–544 分')
})

test('学校详情极简 2 层视图：统一 2026(640) + 2025(820) 两行、方向明确匹配条、零重复零焦虑', () => {
  const payload = {
    school_profile: {
      name: '西安市第八十六中学',
      ownership: '公办',
      batch: '第二批次',
      district: '碑林区',
      level: '省示范'
    },
    school_rank_range: [35276, 41412], // 2027 宽位次带绝不能混入 admissionRows
    admission_references: [
      {
        year: 2026,
        admission_type: '统招',
        full_mark: 640,
        score: 544.0,
        score_range: [543.2, 544.8],
        display_mode: 'narrow_interval',
        rank: 38312,
        confidence_grade: 'B_high'
      },
      {
        year: 2025,
        admission_type: '统招',
        full_mark: 820,
        score: 676.2,
        score_range: null,
        display_mode: 'historical',
        rank: 33280,
        confidence_grade: null
      }
    ],
    facts: [
      { field: '学校基本信息', value: { ownership: '公办', batch: '第二批次', district: '碑林区' } }
    ],
    calibrated_fact: {
      calibrated: true,
      confidence_grade: 'B_high',
      display_value_mode: 'narrow_interval',
      display_interval: [543.2, 544.8],
      caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
      safety_anchor_eligible: true
    }
  }

  // 1. 偏冲刺场景：538.25 vs 543–545 => 距 2026 参考分差约 5–7 分
  const reachDetail = buildSchoolDetail(payload, {
    year: 2027,
    savedResult: true,
    tier: 'reach',
    scoreRange: [538.25, 538.25],
    fullMark: 640,
    boundary: [35276, 41412],
    position: [38300, 43318]
  })
  assert.equal(reachDetail.admissionMeta, '公办 · 第二批次 · 碑林区')
  assert.deepEqual(reachDetail.matchBar, {
    badge: '偏冲刺',
    tone: 'reach',
    text: '距 2026 参考分差约 5–7 分'
  })
  assert.equal(reachDetail.fallbackActionTip, '')
  assert.equal(reachDetail.admissionRows.length, 2)
  assert.equal(reachDetail.admissionRows[0].yearTitle, '2026 统招')
  assert.equal(reachDetail.admissionRows[0].fullMarkText, '满分 640 分')
  assert.equal(reachDetail.admissionRows[0].scoreText, '543–545 分')
  assert.equal(reachDetail.admissionRows[0].rankText, '约 38,300 名')
  assert.equal(reachDetail.admissionRows[0].isPrimary, true)

  assert.equal(reachDetail.admissionRows[1].yearTitle, '2025 统招')
  assert.equal(reachDetail.admissionRows[1].fullMarkText, '满分 820 分')
  assert.equal(reachDetail.admissionRows[1].scoreText, '676 分')
  assert.equal(reachDetail.admissionRows[1].rankText, '约 33,300 名')
  assert.equal(reachDetail.admissionRows[1].isPrimary, false)

  // 2026 行仅出现一次，且不包含 2027 宽位次带 35276–41412
  assert.equal(reachDetail.admissionRows.filter(r => r.year === 2026).length, 1)
  const visibleText = JSON.stringify({
    admissionMeta: reachDetail.admissionMeta,
    matchBar: reachDetail.matchBar,
    fallbackActionTip: reachDetail.fallbackActionTip,
    admissionRows: reachDetail.admissionRows,
    footerDisclosures: reachDetail.footerDisclosures
  })
  assert.ok(!visibleText.includes('35276') && !visibleText.includes('35,276'))
  assert.ok(!visibleText.includes('41412') && !visibleText.includes('41,412'))
  for (const term of FORBIDDEN_DETAIL_TERMS) {
    assert.ok(!visibleText.includes(term), `school detail view leaked forbidden term: ${term}`)
  }
  assert.deepEqual(findParentJargonTerms(visibleText), [])
  assert.deepEqual(findProhibitedPromiseTerms(visibleText), [])

  // 2. 偏稳妥场景：544 vs 543–545 => 与 2026 参考分接近
  const matchDetail = buildSchoolDetail(payload, {
    year: 2027,
    savedResult: true,
    tier: 'match',
    scoreRange: [544, 544],
    fullMark: 640
  })
  assert.deepEqual(matchDetail.matchBar, {
    badge: '偏稳妥',
    tone: 'match',
    text: '与 2026 参考分接近'
  })

  // 3. 偏保底场景：538.25 vs 529 => 高于 2026 参考分约 9 分
  const safePayload = {
    ...payload,
    admission_references: [
      { year: 2026, admission_type: '统招', full_mark: 640, score: 529, score_range: null, display_mode: 'exact', rank: 44810, confidence_grade: 'A_official' }
    ]
  }
  const safeDetail = buildSchoolDetail(safePayload, {
    year: 2027,
    savedResult: true,
    tier: 'safe',
    scoreRange: [538.25, 538.25],
    fullMark: 640
  })
  assert.deepEqual(safeDetail.matchBar, {
    badge: '偏保底',
    tone: 'safe',
    text: '高于 2026 参考分约 9 分'
  })
  assert.equal(safeDetail.admissionRows[0].scoreText, '529 分')
  assert.equal(safeDetail.admissionRows[0].rankText, '约 44,800 名')

  // 4. 仅在 0 正式保底校触发 C 级备选兜底时：徽标标「备选保底」（非「偏保底」）并展示可执行动作建议
  const provisionalDetail = buildSchoolDetail(safePayload, {
    year: 2027,
    savedResult: true,
    fitTier: 'safe',
    scoreRange: [538.25, 538.25],
    fullMark: 640,
    provisionalSafe: true
  })
  assert.deepEqual(provisionalDetail.matchBar, {
    badge: '备选保底',
    tone: 'provisional',
    text: '高于 2026 参考分约 9 分'
  })
  assert.equal(provisionalDetail.fallbackActionTip, FALLBACK_SAFE_ACTION_TIP)
  assert.ok(provisionalDetail.fallbackActionTip.includes('建议多备一所分数更低的学校'))

  // 也兼容载荷直接携带 is_provisional_safety: true
  const provisionalByPayload = buildSchoolDetail({
    ...safePayload,
    calibrated_fact: {
      ...safePayload.calibrated_fact,
      confidence_grade: 'C_medium',
      display_value_mode: 'interval_only',
      display_interval: [528, 533],
      safety_anchor_eligible: false,
      is_provisional_safety: true
    }
  }, {
    year: 2027,
    savedResult: true,
    fitTier: 'safe',
    scoreRange: [538.25, 538.25],
    fullMark: 640
  })
  assert.equal(provisionalByPayload.matchBar.badge, '备选保底')
  assert.equal(provisionalByPayload.matchBar.tone, 'provisional')
  assert.equal(provisionalByPayload.fallbackActionTip, FALLBACK_SAFE_ACTION_TIP)

  // 5. 未录入成绩直接查校时不显示第一层匹配条，仅展示第二层对照表
  const browseDetail = buildSchoolDetail(payload, { year: 2027 })
  assert.equal(browseDetail.matchBar, null)
  assert.equal(browseDetail.admissionRows.length, 2)
  assert.equal(browseDetail.footerDisclosures.length, 2)
  assert.deepEqual(browseDetail.footerDisclosures, SCHOOL_DETAIL_FOOTER_DISCLOSURES)
})

test('C 级校保持严格区间展示，D 级校严格隐藏确定分数线与匹配条', () => {
  const detailC = buildSchoolDetail({
    school_profile: { ownership: '公办', batch: '第二批次', district: '莲湖区' },
    admission_references: [
      { year: 2026, admission_type: '统招', full_mark: 640, score: null, score_range: [528.2, 532.7], display_mode: 'interval_only', rank: 44120, confidence_grade: 'C_medium' },
      { year: 2025, admission_type: '统招', full_mark: 820, score: 660, score_range: null, display_mode: 'historical', rank: 37910 }
    ],
    calibrated_fact: {
      calibrated: true,
      confidence_grade: 'C_medium',
      display_value_mode: 'interval_only',
      display_interval: [528.2, 532.7],
      caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
      safety_anchor_eligible: false,
      safety_guardrail_warning: '该校近年分数参考存在一定波动，正式填报建议再多备一所历史位次更稳的学校。'
    }
  }, { year: 2027, scoreRange: [538.25, 538.25], fullMark: 640, tier: 'safe' })

  assert.equal(detailC.admissionRows.length, 2)
  assert.equal(detailC.admissionRows[0].intervalOnly, true)
  assert.equal(detailC.admissionRows[0].scoreText, '528–533 分')
  assert.equal(detailC.admissionRows[0].rankText, '约 44,100 名')
  assert.equal(detailC.fallbackActionTip, '') // 非兜底场景不贴焦虑提示

  const detailD = buildSchoolDetail({
    school_profile: { ownership: '民办', batch: '第二批次', district: '未央区' },
    admission_references: [],
    calibrated_fact: {
      calibrated: true,
      confidence_grade: 'D_low_lead',
      display_value_mode: 'hidden_unverified',
      ranking_excluded: true,
      caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
      safety_anchor_eligible: false
    }
  }, { year: 2027, scoreRange: [538.25, 538.25], fullMark: 640, tier: 'match', provisionalSafe: true })

  assert.equal(detailD.confidence.hideScoreLine, true)
  assert.deepEqual(detailD.admissionRows, [])
  assert.equal(detailD.matchBar, null)
  assert.equal(detailD.fallbackActionTip, '')
})

test('学校详情页面 WXML 与 JS 零禁用词、零卡片内免责框、集中式页脚存在', () => {
  const root = path.resolve(__dirname, '../miniprogram')
  const wxml = fs.readFileSync(path.join(root, 'pages/school-detail/index.wxml'), 'utf8')
  const js = fs.readFileSync(path.join(root, 'utils/school-detail-view.js'), 'utf8')

  // 必须包含极简 2 层与集中式页脚入口
  assert.ok(wxml.includes('match-bar'))
  assert.ok(wxml.includes('admission-table'))
  assert.ok(wxml.includes('detail.admissionMeta'))
  assert.ok(wxml.includes('分数与位次仅供参考，查看数据来源与说明 ›'))
  assert.ok(wxml.includes('footer-note-panel'))
  assert.ok(wxml.includes('toggleDataNote'))

  // 禁止在录取参考卡片内保留旧的数据说明折叠块、灰色波动提示框和 2027 宽位次带
  assert.ok(!wxml.includes('data-note-box'))
  assert.ok(!wxml.includes('soft-tip'))
  assert.ok(!wxml.includes('rank-figure'))
  assert.ok(!wxml.includes('detail.rankText'))
  assert.ok(!wxml.includes('detail.comparison'))

  // 零禁用词、零内部工程术语、零绝对化承诺
  for (const term of FORBIDDEN_DETAIL_TERMS) {
    assert.ok(!wxml.includes(term), `school-detail/index.wxml contains forbidden term: ${term}`)
    assert.ok(!js.includes(term), `utils/school-detail-view.js contains forbidden term: ${term}`)
  }
  assert.deepEqual(findParentJargonTerms(wxml), [])
  assert.deepEqual(findProhibitedPromiseTerms(wxml), [])
  assert.deepEqual(findProhibitedPromiseTerms(js), [])
})

test('回归 B1 & N1：从推荐列表打开单校详情标题始终为真实校名、不显示列表 intro，并兼容列表模式与备选保底徽标', async () => {
  const root = path.resolve(__dirname, '../miniprogram')
  const navigation = require(path.join(root, 'utils/navigation'))
  const wxml = fs.readFileSync(path.join(root, 'pages/school-detail/index.wxml'), 'utf8')
  assert.ok(wxml.includes('{{name ? name : (tier ?'))
  assert.ok(wxml.includes('wx:if="{{!name && (tier || scope)}}"'))

  let navigatedUrl = ''
  let emittedPayload = null
  const pageWx = {
    navigateTo({ url, success }) {
      navigatedUrl = url
      success?.({
        eventChannel: {
          emit(event, payload) {
            if (event === 'recommendations') emittedPayload = payload
          }
        }
      })
    },
    redirectTo({ url }) { navigatedUrl = url },
    showToast() {},
    showShareMenu() {},
    hideShareMenu() {}
  }

  const recommendationsMod = { exports: {} }
  vm.runInNewContext(fs.readFileSync(path.join(root, 'utils/recommendations.js'), 'utf8'), {
    module: recommendationsMod,
    require: req => req.endsWith('/confidence-guardrails')
      ? require(path.join(root, 'utils/confidence-guardrails.js'))
      : require(path.join(root, 'utils/navigation.js')),
    wx: pageWx
  })

  function loadPage(pageName, requestFn) {
    let def
    vm.runInNewContext(fs.readFileSync(path.join(root, `pages/${pageName}/index.js`), 'utf8'), {
      Page: value => { def = value },
      getApp: () => ({ isSignedIn: () => true }),
      require: req => {
        if (String(req).endsWith('/share')) return require(path.join(root, 'utils/share.js'))
        if (req.endsWith('/recommendations')) return recommendationsMod.exports
        if (req.endsWith('/navigation')) return navigation
        if (/\/(report-view|school-detail-view|confidence-guardrails)$/.test(req)) {
          return require(path.join(root, 'utils', path.basename(req)))
        }
        return { request: requestFn }
      },
      wx: pageWx,
      setTimeout: () => 0,
      clearTimeout: () => {},
      console
    })
    def.data = JSON.parse(JSON.stringify(def.data))
    def.setData = function (values, cb) {
      for (const [k, v] of Object.entries(values)) {
        const [field, nested] = k.split('.')
        if (nested) this.data[field][nested] = v
        else this.data[field] = v
      }
      cb?.()
    }
    return def
  }

  function evalPageHeader(data) {
    const title = data.name
      ? data.name
      : (data.tier ? (data.tier === 'reach' ? '冲刺范围' : data.tier === 'match' ? '匹配范围' : '保底范围')
        : (data.scope ? '中考预估范围' : ''))
    const showListIntro = Boolean(!data.name && (data.tier || data.scope))
    return { title, showListIntro }
  }

  // 1. 从推荐列表打开稳档单校（带 name 与 fit_tier=match）
  const scenario = {
    total_range: [538.2, 538.2],
    total_full_mark: 640,
    position_available: true,
    estimated_rank_range: [38300, 43318],
    school_candidates: { reach: ['冲刺校'], match: ['西安市第八十六中学'], safe: [] },
    school_fit: {
      西安市第八十六中学: { rank_range: [37000, 41000] },
      兜底C校: { rank_range: [43000, 46000] }
    },
    fallback_safe_schools: [
      { school: '兜底C校', confidence_grade: 'C_medium', is_provisional_safety: true, safety_anchor_eligible: false }
    ]
  }
  recommendationsMod.exports.openRecommendations(scenario, {
    region: '西安城六区', year: 2027, title: '按现在的成绩看', label: '本次成绩', score: 538.25
  })
  const schoolsPage = loadPage('schools', async () => ({ schools: [] }))
  schoolsPage.getOpenerEventChannel = () => ({ once: (_, cb) => cb(emittedPayload) })
  schoolsPage.onLoad(Object.fromEntries(new URL('https://local' + navigatedUrl).searchParams))

  schoolsPage.open({ currentTarget: { dataset: { name: '西安市第八十六中学', tier: 'match' } } })
  const matchParams = Object.fromEntries(new URL('https://local' + navigatedUrl).searchParams)
  assert.equal(matchParams.fit_tier, 'match')
  assert.equal(matchParams.tier, undefined)

  const detailPage = loadPage('school-detail', async () => ({
    school_profile: { name: '西安市第八十六中学', ownership: '公办', batch: '第二批次', district: '碑林区' },
    admission_references: [
      { year: 2026, admission_type: '统招', full_mark: 640, score: 538, score_range: [537, 539], display_mode: 'narrow_interval', rank: 40880, confidence_grade: 'B_high' }
    ],
    facts: [{ field: '学校基本信息', value: { ownership: '公办', batch: '第二批次', district: '碑林区' } }]
  }))
  await detailPage.onLoad(matchParams)
  const matchHeader = evalPageHeader(detailPage.data)
  assert.equal(matchHeader.title, '西安市第八十六中学')
  assert.equal(matchHeader.showListIntro, false)
  assert.equal(detailPage.data.tier, '')
  assert.equal(detailPage.data.fitTier, 'match')
  assert.deepEqual(detailPage.data.detail.matchBar, {
    badge: '偏稳妥',
    tone: 'match',
    text: '与 2026 参考分接近'
  })

  // 2. 防御性兼容：即使直接传入 name + 旧 tier=reach 参数，单校模式下标题仍为真实校名、不显示列表 intro
  await detailPage.onLoad({
    name: encodeURIComponent('西安市第八十六中学'),
    tier: 'reach',
    score_range: '530,530',
    full_mark: '640',
    year: '2027',
    region: encodeURIComponent('西安')
  })
  const legacyHeader = evalPageHeader(detailPage.data)
  assert.equal(legacyHeader.title, '西安市第八十六中学')
  assert.equal(legacyHeader.showListIntro, false)
  assert.equal(detailPage.data.tier, '')
  assert.equal(detailPage.data.fitTier, 'reach')
  assert.equal(detailPage.data.detail.matchBar.badge, '偏冲刺')

  // 3. 从推荐列表打开 0 正式保底触发的 C 级备选保底校 -> 标题为真实校名 + 徽标为「备选保底」+ 保留动作提示
  schoolsPage.open({ currentTarget: { dataset: { name: '兜底C校', tier: 'safe' } } })
  const provParams = Object.fromEntries(new URL('https://local' + navigatedUrl).searchParams)
  assert.equal(provParams.fit_tier, 'safe')
  assert.equal(provParams.provisional_safe, '1')
  assert.equal(provParams.tier, undefined)

  const provDetailPage = loadPage('school-detail', async () => ({
    school_profile: { name: '兜底C校', ownership: '公办', batch: '第二批次', district: '莲湖区' },
    admission_references: [
      { year: 2026, admission_type: '统招', full_mark: 640, score: null, score_range: [528, 533], display_mode: 'interval_only', rank: 44100, confidence_grade: 'C_medium' }
    ],
    facts: [{ field: '学校基本信息', value: { ownership: '公办', batch: '第二批次', district: '莲湖区' } }]
  }))
  await provDetailPage.onLoad(provParams)
  const provHeader = evalPageHeader(provDetailPage.data)
  assert.equal(provHeader.title, '兜底C校')
  assert.equal(provHeader.showListIntro, false)
  assert.equal(provDetailPage.data.detail.matchBar.badge, '备选保底')
  assert.equal(provDetailPage.data.detail.matchBar.tone, 'provisional')
  assert.ok(provDetailPage.data.detail.fallbackActionTip.includes('建议多备一所分数更低的学校'))

  // 4. 列表模式兼容：无 name 且带 names + tier=match 时，保留「匹配范围」标题与列表 intro
  const listPage = loadPage('school-detail', async () => ({ facts: [] }))
  await listPage.onLoad({
    names: encodeURIComponent('校A|校B'),
    tier: 'match',
    year: '2027',
    region: encodeURIComponent('西安')
  })
  const listHeader = evalPageHeader(listPage.data)
  assert.equal(listHeader.title, '匹配范围')
  assert.equal(listHeader.showListIntro, true)
  assert.equal(listPage.data.schools.length, 2)
})
