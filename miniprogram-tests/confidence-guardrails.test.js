// 运行：node --test miniprogram-tests/confidence-guardrails.test.js
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

const {
  D_GRADE_EXCLUSION_NOTICE,
  buildConfidenceView,
  collectSafetyGuardrailWarnings,
  findProhibitedPromiseTerms
} = require('../miniprogram/utils/confidence-guardrails')
const { buildSchoolDetail } = require('../miniprogram/utils/school-detail-view')
const { recommendationGroups } = require('../miniprogram/utils/recommendations')
const { buildReportView } = require('../miniprogram/utils/report-view')

test('A/B/C/D 置信度分级视图映射、四要素口径标签与保底资格规则', () => {
  const viewA = buildConfidenceView({
    confidence_grade: 'A_official',
    confidence_label: '官方发布',
    display_value_mode: 'exact',
    display_point_estimate: 610.5,
    display_score_text: '610.5 分',
    display_rank_text: '第 3,200 名',
    caliber_tags: { tags: ['2026年', '统招', '640分制', '官方发布'] },
    safety_anchor_eligible: true,
    safety_guardrail_warning: null,
    evidence_disclosure: { publisher: '西安市教育考试中心', summary: '官方发布（西安市教育考试中心 · 2026年 · 统招 · 640分制），可展示精确分数与官方位次参考。' }
  })
  assert.equal(viewA.grade, 'A_official')
  assert.equal(viewA.label, '官方发布')
  assert.equal(viewA.hideScoreLine, false)
  assert.equal(viewA.displayScoreText, '610.5 分')
  assert.deepEqual(viewA.tags, ['2026年', '统招', '640分制', '官方发布'])
  assert.equal(viewA.safetyAnchorEligible, true)
  assert.equal(viewA.safetyGuardrailWarning, '')

  const viewB = buildConfidenceView({
    confidence_grade: 'B_high',
    confidence_label: '多源交叉验证',
    display_value_mode: 'narrow_interval',
    display_interval: [581, 583],
    display_score_text: '581–583 分',
    caliber_tags: { tags: ['2026年', '定转统', '640分制', '多源交叉验证'] },
    safety_anchor_eligible: true,
    evidence_disclosure: { independent_platform_count: 3, effective_independent_samples: 6.5, summary: '多源交叉验证（3 个独立平台，有效独立样本量 N_eff=6.5）' }
  })
  assert.equal(viewB.mode, 'narrow_interval')
  assert.equal(viewB.displayScoreText, '581–583 分')
  assert.equal(viewB.independentPlatformCount, 3)
  assert.equal(viewB.effectiveIndependentSamples, 6.5)
  assert.equal(viewB.safetyAnchorEligible, true)

  // C_medium 只展示区间，即使上游误传单点分或单点位次也不输出单点线（N2）
  const viewC = buildConfidenceView({
    confidence_grade: 'C_medium',
    confidence_label: '参考区间（存在波动）',
    display_value_mode: 'interval_only',
    display_point_estimate: 530,
    display_interval: [526, 534],
    display_rank_range: [25000, 25000],
    caliber_tags: { tags: ['2025年', '定向', '820分制', '参考区间（存在波动）'] },
    safety_anchor_eligible: false,
    safety_guardrail_warning: '该校未达到高确定性保底门槛，建议追加至少 1 所历史位次稳定的高确定性保底校，严防滑档。'
  })
  assert.equal(viewC.mode, 'interval_only')
  assert.equal(viewC.hideScoreLine, false)
  assert.equal(viewC.displayScoreText, '526–534 分（区间参考）')
  assert.equal(viewC.displayRankText, '')
  assert.equal(viewC.safetyAnchorEligible, false)
  assert.match(viewC.safetyGuardrailWarning, /严防滑档/)
  assert.equal(viewC.tags.length, 4)

  // D_low_lead 必须隐藏确定线并展示不可纳入匹配说明
  const viewD = buildConfidenceView({
    confidence_grade: 'D_low_lead',
    confidence_label: '线索待验证',
    display_value_mode: 'hidden_unverified',
    display_point_estimate: 515,
    display_interval: [510, 520],
    display_score_text: '515 分',
    display_rank_text: '第 25,000 名',
    caliber_tags: { tags: ['2026年', '统招', '640分制', '线索待验证'] },
    safety_anchor_eligible: false,
    safety_guardrail_warning: '严防滑档提醒'
  })
  assert.equal(viewD.hideScoreLine, true)
  assert.equal(viewD.displayScoreText, '')
  assert.equal(viewD.displayRankText, '')
  assert.equal(viewD.rankingExcluded, true)
  assert.equal(viewD.safetyAnchorEligible, false)
  assert.ok(viewD.disclosureSummary.includes(D_GRADE_EXCLUSION_NOTICE))

  // 无校准记录时优雅降级
  const viewUncal = buildConfidenceView({
    calibrated: false,
    confidence_grade: null,
    confidence_label: '暂无已校准事实',
    display_value_mode: 'uncalibrated',
    safety_anchor_eligible: false,
    safety_guardrail_warning: '暂无已校准事实，建议追加高确定性保底校，严防滑档。'
  }, { reference_year: 2025, admission_type: '统招', score_full_mark: 820 })
  assert.equal(viewUncal.calibrated, false)
  assert.equal(viewUncal.grade, null)
  assert.deepEqual(viewUncal.tags, ['2025年', '统招', '820分制', '暂无已校准事实'])
  assert.equal(viewUncal.safetyAnchorEligible, false)
})

test('学校详情视图在 D 级时隐藏确定分数线和位次，在 C 级时展示区间与保底风险横幅', () => {
  const detailD = buildSchoolDetail({
    facts: [
      { field: '学校基本信息', value: { school_stage: 'senior', district: '碑林区', ownership: '公办' } },
      { field: '录取参考线', reference_year: 2026, scope: { admission_type: '统招' }, value: { score: 520, full_mark: 640 } }
    ],
    school_rank_range: [25000, 27000],
    confidence_grade: 'D_low_lead',
    confidence_label: '线索待验证',
    display_value_mode: 'hidden_unverified',
    caliber_tags: { tags: ['2026年', '统招', '640分制', '线索待验证'] },
    safety_anchor_eligible: false,
    safety_guardrail_warning: '该校为线索待验证，请勿据此安排保底志愿，严防滑档。',
    calibrated_fact: {
      calibrated: true,
      confidence_grade: 'D_low_lead',
      confidence_label: '线索待验证',
      display_value_mode: 'hidden_unverified',
      caliber_tags: { tags: ['2026年', '统招', '640分制', '线索待验证'] },
      safety_anchor_eligible: false,
      safety_guardrail_warning: '该校为线索待验证，请勿据此安排保底志愿，严防滑档。',
      evidence_disclosure: { summary: `${D_GRADE_EXCLUSION_NOTICE}。` }
    }
  }, { year: 2027 })
  assert.equal(detailD.confidence.hideScoreLine, true)
  assert.equal(detailD.rankText, undefined)
  assert.deepEqual(detailD.admissions, [])
  assert.ok(detailD.confidence.disclosureSummary.includes(D_GRADE_EXCLUSION_NOTICE))
  assert.match(detailD.confidence.safetyGuardrailWarning, /严防滑档/)

  const detailC = buildSchoolDetail({
    facts: [
      { field: '学校基本信息', value: { school_stage: 'senior', district: '莲湖区', ownership: '公办' } },
      { field: '录取参考线', reference_year: 2026, scope: { admission_type: '统招' }, value: { score: 516, full_mark: 640 } }
    ],
    calibrated_fact: {
      calibrated: true,
      confidence_grade: 'C_medium',
      confidence_label: '参考区间（存在波动）',
      display_value_mode: 'interval_only',
      display_interval: [512, 520],
      caliber_tags: { reference_year: 2026, tags: ['2026年', '统招', '640分制', '参考区间（存在波动）'] },
      safety_anchor_eligible: false,
      safety_guardrail_warning: '该校未达到高确定性保底门槛，建议追加至少 1 所高确定性保底校，严防滑档。',
      evidence_disclosure: { summary: '参考区间（存在波动）：仅展示区间、不提供单点精确线，请以学校招办核实为准。' }
    }
  }, { year: 2027 })
  assert.equal(detailC.confidence.mode, 'interval_only')
  assert.equal(detailC.confidence.displayScoreText, '512–520 分（区间参考）')
  assert.equal(detailC.confidence.safetyAnchorEligible, false)
  assert.deepEqual(detailC.admissions, [])
  assert.deepEqual(detailC.confidence.tags, ['2026年', '统招', '640分制', '参考区间（存在波动）'])
})

test('推荐分组工具强制过滤 D 级学校并透传护栏信息', () => {
  const scenario = {
    school_candidates: {
      reach: ['冲刺B校', '线索D冲刺校'],
      match: ['稳档C校'],
      safe: ['官方A保底校', '线索D保底校']
    },
    school_guardrails: {
      冲刺B校: { confidence_grade: 'B_high', confidence_label: '多源交叉验证', caliber_tags: { tags: ['2026年', '统招', '640分制', '多源交叉验证'] } },
      线索D冲刺校: { confidence_grade: 'D_low_lead', confidence_label: '线索待验证', ranking_excluded: true },
      稳档C校: { confidence_grade: 'C_medium', confidence_label: '参考区间（存在波动）' },
      官方A保底校: { confidence_grade: 'A_official', confidence_label: '官方发布', safety_anchor_eligible: true },
      线索D保底校: { confidence_grade: 'D_low_lead', confidence_label: '线索待验证', ranking_excluded: true }
    }
  }
  const groups = recommendationGroups(scenario)
  const flatNames = groups.flatMap(g => g.schools)
  assert.ok(!flatNames.includes('线索D冲刺校'))
  assert.ok(!flatNames.includes('线索D保底校'))
  assert.deepEqual(groups.find(g => g.key === 'safe').schools, ['官方A保底校'])
  assert.equal(groups.find(g => g.key === 'reach').guardrails['冲刺B校'].confidence_grade, 'B_high')
})

test('报告视图聚合保底护栏提醒与目标校四要素标签', () => {
  const view = buildReportView({
    latest_exam: { name: '二模', total_score: 540, total_full_mark: 640 },
    forecast: {
      reference_year: 2026,
      safety_guardrail_warning: '保底护栏提醒：建议追加至少 1 所历史位次稳定的高确定性保底校，严防滑档。',
      reasonable_projection: { position_available: true, total_range: [535, 550], estimated_rank_range: [17000, 21000] },
      target_comparison: {
        school: '波动目标高中',
        confidence_grade: 'C_medium',
        confidence_label: '参考区间（存在波动）',
        display_value_mode: 'interval_only',
        caliber_tags: { tags: ['2026年', '统招', '640分制', '参考区间（存在波动）'] },
        safety_anchor_eligible: false,
        safety_guardrail_warning: '目标校波动提示，严防滑档。'
      }
    }
  })
  assert.match(view.safetyGuardrailWarning, /严防滑档/)
  assert.equal(view.safetyGuardrailWarnings.length, 2)
  assert.deepEqual(view.targetGuardrail.tags, ['2026年', '统招', '640分制', '参考区间（存在波动）'])
  assert.equal(collectSafetyGuardrailWarnings(null).length, 0)
})

test('小程序文案审计：禁止出现稳录、必录、100%录取、保上、内部准确线等绝对化承诺用语', () => {
  const root = path.resolve(__dirname, '../miniprogram')
  const filesToScan = [
    'utils/confidence-guardrails.js',
    'utils/school-detail-view.js',
    'utils/report-view.js',
    'utils/recommendations.js',
    'pages/home/index.js',
    'pages/home/index.wxml',
    'pages/schools/index.js',
    'pages/schools/index.wxml',
    'pages/school-detail/index.js',
    'pages/school-detail/index.wxml',
    'pages/analysis/index.js',
    'pages/analysis/index.wxml',
    'pages/report-web/index.js',
    'pages/report-web/index.wxml'
  ]
  for (const rel of filesToScan) {
    let content = fs.readFileSync(path.join(root, rel), 'utf8')
    if (rel === 'utils/confidence-guardrails.js') {
      // Exclude the PROHIBITED_PROMISE_TERMS constant definition itself when auditing copy.
      content = content.replace(/const PROHIBITED_PROMISE_TERMS = \[[\s\S]*?\]/, '')
    }
    const found = findProhibitedPromiseTerms(content)
    assert.deepEqual(found, [], `${rel} contains prohibited promise terms: ${found.join(', ')}`)
  }
  assert.deepEqual(findProhibitedPromiseTerms('今年稳录必上'), ['稳录', '必上'])
})

function validateWxmlConditionalChains(wxml, fileLabel) {
  const cleaned = wxml.replace(/<!--[\s\S]*?-->/g, '')
  const tokenRe = /<(\/)?([a-zA-Z][\w-]*)([^>]*?)(\/)?>/g
  // Track previous sibling conditional attribute at each nesting depth.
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
        `${fileLabel}: detached ${hasElse ? 'wx:else' : 'wx:elif'} without immediately preceding wx:if/wx:elif (prev=${prev})`
      )
    }
    prevCondByDepth[depth] = hasIf ? 'if' : hasElif ? 'elif' : hasElse ? 'else' : null
    if (!selfClose) {
      prevCondByDepth.push(null)
    }
  }
}

test('WXML 条件链完整性（B1）与 report-web 四要素/目标护栏绑定（B3）', () => {
  const root = path.resolve(__dirname, '../miniprogram')
  const wxmlFiles = [
    'pages/home/index.wxml',
    'pages/report-web/index.wxml',
    'pages/analysis/index.wxml',
    'pages/schools/index.wxml',
    'pages/school-detail/index.wxml'
  ]
  for (const rel of wxmlFiles) {
    const content = fs.readFileSync(path.join(root, rel), 'utf8')
    validateWxmlConditionalChains(content, rel)
  }

  // B1: home/index.wxml 的 home-tiers 与 result-unavailable 必须直接紧邻，护栏横幅位于其后
  const homeWxml = fs.readFileSync(path.join(root, 'pages/home/index.wxml'), 'utf8')
  assert.match(
    homeWxml,
    /<view class="home-tiers" wx:if="\{\{result\.groups\.length\}\}">[\s\S]*?<\/view>\s*<view class="result-unavailable" wx:else>[\s\S]*?<\/view>\s*<view class="guardrail-banner"[^>]*wx:if="\{\{result\.safetyGuardrailWarning\}\}"/
  )

  // B3: report-web/index.wxml 必须渲染目标校四要素、目标校护栏提醒与分组学校四要素标签
  const reportWebWxml = fs.readFileSync(path.join(root, 'pages/report-web/index.wxml'), 'utf8')
  assert.ok(reportWebWxml.includes('confidence_guardrails.target_guardrail.caliber_tags.tags'))
  assert.ok(reportWebWxml.includes('confidence_guardrails.target_guardrail.safety_guardrail_warning'))
  assert.ok(reportWebWxml.includes('report.content.guardrail_warnings'))
  assert.ok(reportWebWxml.includes('item.school_guardrails[school].caliber_tags.tags'))
})
