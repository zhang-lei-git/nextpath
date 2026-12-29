// 运行：node --test miniprogram-tests/school-detail-view.test.js
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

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

  // 4. 仅在 0 正式保底校触发备选兜底时展示可执行动作建议
  const provisionalDetail = buildSchoolDetail(safePayload, {
    year: 2027,
    savedResult: true,
    tier: 'safe',
    scoreRange: [538.25, 538.25],
    fullMark: 640,
    provisionalSafe: true
  })
  assert.equal(provisionalDetail.fallbackActionTip, FALLBACK_SAFE_ACTION_TIP)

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
