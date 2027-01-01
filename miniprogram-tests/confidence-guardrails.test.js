// 运行：node --test miniprogram-tests/confidence-guardrails.test.js
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

const {
  D_GRADE_EXCLUSION_NOTICE,
  PARENT_PROHIBITED_JARGON_TERMS,
  buildConfidenceView,
  formatCompactReference,
  collectSafetyGuardrailWarnings,
  findProhibitedPromiseTerms,
  findParentJargonTerms
} = require('../miniprogram/utils/confidence-guardrails')
const { buildSchoolDetail } = require('../miniprogram/utils/school-detail-view')
const { recommendationGroups } = require('../miniprogram/utils/recommendations')
const { buildReportView } = require('../miniprogram/utils/report-view')

test('家长端置信度视图去术语映射、紧凑参考文本与底层保底资格规则', () => {
  const viewA = buildConfidenceView({
    confidence_grade: 'A_official',
    confidence_label: '官方公布',
    display_value_mode: 'exact',
    display_point_estimate: 610.5,
    display_score_text: '610.5 分',
    display_rank_text: '第 3,200 名',
    caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640, tags: ['2026年', '统招', '640分制', '官方公布'] },
    safety_anchor_eligible: true,
    safety_guardrail_warning: null,
    evidence_disclosure: { publisher: '西安市教育考试中心', summary: '2026年统招 · 640分制 · 数据来自西安市教育考试中心公布，仅供志愿参考，以当年招生政策为准。' }
  })
  assert.equal(viewA.grade, 'A_official')
  assert.equal(viewA.label, '官方公布')
  assert.equal(viewA.hideScoreLine, false)
  assert.equal(viewA.displayScoreText, '610.5 分')
  assert.equal(viewA.compactReferenceText, '2026统招 参考 610.5 分')
  assert.equal(viewA.safetyAnchorEligible, true)
  assert.equal(viewA.softSafetyHint, '')
  assert.deepEqual(findParentJargonTerms(viewA.dataNoteLine), [])

  const viewB = buildConfidenceView({
    confidence_grade: 'B_high',
    confidence_label: '多源交叉验证', // 即使收到历史旧术语也自动洗净为口语
    display_value_mode: 'narrow_interval',
    display_interval: [581, 583],
    display_score_text: '581–583 分',
    caliber_tags: { reference_year: 2026, admission_type: '定转统', score_full_mark: 640 },
    safety_anchor_eligible: true,
    evidence_disclosure: { independent_platform_count: 3, effective_independent_samples: 6.5, summary: '多源交叉验证（3 个独立平台，有效独立样本量 N_eff=6.5）' }
  })
  assert.equal(viewB.mode, 'narrow_interval')
  assert.equal(viewB.label, '多方核对')
  assert.equal(viewB.displayScoreText, '581–583 分')
  assert.equal(viewB.compactReferenceText, '2026定转统 参考 581–583 分')
  assert.equal(viewB.safetyAnchorEligible, true)
  assert.deepEqual(findParentJargonTerms(viewB.dataNoteLine), [])
  assert.deepEqual(findParentJargonTerms(viewB.label), [])

  // C_medium 只展示区间，即使上游误传单点分或单点位次也不输出单点线（N2），且提示温和无术语
  const viewC = buildConfidenceView({
    confidence_grade: 'C_medium',
    confidence_label: '区间参考',
    display_value_mode: 'interval_only',
    display_point_estimate: 530,
    display_interval: [526, 534],
    display_rank_range: [25000, 25000],
    caliber_tags: { reference_year: 2025, admission_type: '定向', score_full_mark: 820 },
    safety_anchor_eligible: false,
    safety_guardrail_warning: '该校近年分数参考存在一定波动，正式填报建议再多备一所历史位次更稳的学校。'
  })
  assert.equal(viewC.mode, 'interval_only')
  assert.equal(viewC.hideScoreLine, false)
  assert.equal(viewC.displayScoreText, '526–534 分')
  assert.equal(viewC.compactReferenceText, '2025定向 参考 526–534 分')
  assert.equal(viewC.displayRankText, '')
  assert.equal(viewC.safetyAnchorEligible, false)
  assert.match(viewC.softSafetyHint, /多备一所/)
  assert.deepEqual(findParentJargonTerms(viewC.softSafetyHint), [])
  assert.deepEqual(findParentJargonTerms(viewC.dataNoteLine), [])
  assert.deepEqual(viewC.tags, ['2025年', '定向', '820分制', '区间参考'])

  // D_low_lead 必须隐藏确定线，展示温和的「暂缺近年公开分数参考」
  const viewD = buildConfidenceView({
    confidence_grade: 'D_low_lead',
    confidence_label: '线索待验证',
    display_value_mode: 'hidden_unverified',
    display_point_estimate: 515,
    display_interval: [510, 520],
    display_score_text: '515 分',
    display_rank_text: '第 25,000 名',
    caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
    safety_anchor_eligible: false,
    safety_guardrail_warning: '保底护栏提醒：严防滑档'
  })
  assert.equal(viewD.hideScoreLine, true)
  assert.equal(viewD.displayScoreText, '')
  assert.equal(viewD.displayRankText, '')
  assert.equal(viewD.compactReferenceText, D_GRADE_EXCLUSION_NOTICE)
  assert.equal(viewD.rankingExcluded, true)
  assert.equal(viewD.safetyAnchorEligible, false)
  assert.ok(viewD.dataNoteLine.includes(D_GRADE_EXCLUSION_NOTICE))
  assert.deepEqual(findParentJargonTerms(viewD.dataNoteLine), [])
  assert.deepEqual(findParentJargonTerms(viewD.softSafetyHint), [])

  // 无校准记录时优雅降级，且年份/满分制口径准确
  const viewUncal = buildConfidenceView({
    calibrated: false,
    confidence_grade: null,
    confidence_label: '暂无已校准事实',
    display_value_mode: 'uncalibrated',
    safety_anchor_eligible: false,
    safety_guardrail_warning: '该校近年公开分数参考较少，正式填报建议再多备一所历史位次更稳的学校。'
  }, { reference_year: 2025, admission_type: '统招', score_full_mark: 820 })
  assert.equal(viewUncal.calibrated, false)
  assert.equal(viewUncal.grade, null)
  assert.deepEqual(viewUncal.tags, ['2025年', '统招', '820分制', '历史资料参考'])
  assert.equal(viewUncal.compactReferenceText, '')
  assert.equal(viewUncal.safetyAnchorEligible, false)
  assert.deepEqual(findParentJargonTerms(viewUncal.dataNoteLine), [])
})

test('学校详情视图在 D 级时隐藏确定分数线和位次，在 C 级时仅展示区间与温和提示', () => {
  const detailD = buildSchoolDetail({
    facts: [
      { field: '学校基本信息', value: { school_stage: 'senior', district: '碑林区', ownership: '公办' } },
      { field: '录取参考线', reference_year: 2026, scope: { admission_type: '统招' }, value: { score: 520, full_mark: 640 } }
    ],
    school_rank_range: [25000, 27000],
    confidence_grade: 'D_low_lead',
    confidence_label: '暂缺公开参考',
    display_value_mode: 'hidden_unverified',
    caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
    safety_anchor_eligible: false,
    safety_guardrail_warning: '该校近年公开分数参考较少，正式填报建议再多备一所历史位次更稳的学校。',
    calibrated_fact: {
      calibrated: true,
      confidence_grade: 'D_low_lead',
      confidence_label: '暂缺公开参考',
      display_value_mode: 'hidden_unverified',
      caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
      safety_anchor_eligible: false,
      safety_guardrail_warning: '该校近年公开分数参考较少，正式填报建议再多备一所历史位次更稳的学校。',
      evidence_disclosure: { summary: `${D_GRADE_EXCLUSION_NOTICE}，建议以学校招办当年公布为准。` }
    }
  }, { year: 2027 })
  assert.equal(detailD.confidence.hideScoreLine, true)
  assert.equal(detailD.rankText, undefined)
  assert.deepEqual(detailD.admissions, [])
  assert.ok(detailD.confidence.dataNoteLine.includes(D_GRADE_EXCLUSION_NOTICE))
  assert.match(detailD.confidence.softSafetyHint, /多备一所/)
  assert.deepEqual(findParentJargonTerms(detailD.confidence.dataNoteLine), [])
  assert.deepEqual(findParentJargonTerms(detailD.confidence.softSafetyHint), [])

  const detailC = buildSchoolDetail({
    facts: [
      { field: '学校基本信息', value: { school_stage: 'senior', district: '莲湖区', ownership: '公办' } },
      { field: '录取参考线', reference_year: 2026, scope: { admission_type: '统招' }, value: { score: 516, full_mark: 640 } }
    ],
    calibrated_fact: {
      calibrated: true,
      confidence_grade: 'C_medium',
      confidence_label: '区间参考',
      display_value_mode: 'interval_only',
      display_interval: [512, 520],
      caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
      safety_anchor_eligible: false,
      safety_guardrail_warning: '该校近年分数参考存在一定波动，正式填报建议再多备一所历史位次更稳的学校。',
      evidence_disclosure: { summary: '2026年统招 · 640分制 · 数据来自多方整理，存在一定波动，建议以学校招办公布为准。' }
    }
  }, { year: 2027 })
  assert.equal(detailC.confidence.mode, 'interval_only')
  assert.equal(detailC.confidence.displayScoreText, '512–520 分')
  assert.equal(detailC.confidence.safetyAnchorEligible, false)
  assert.deepEqual(detailC.admissions, [])
  assert.deepEqual(findParentJargonTerms(detailC.confidence.dataNoteLine), [])
  assert.deepEqual(findParentJargonTerms(detailC.confidence.softSafetyHint), [])
})

test('推荐分组工具强制过滤 D 级学校并生成精简单行参考文案', () => {
  const scenario = {
    school_candidates: {
      reach: ['冲刺B校', '线索D冲刺校'],
      match: ['稳档C校'],
      safe: ['官方A保底校', '线索D保底校']
    },
    school_guardrails: {
      冲刺B校: {
        confidence_grade: 'B_high',
        display_value_mode: 'narrow_interval',
        display_score_text: '585–590 分',
        caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
      },
      线索D冲刺校: { confidence_grade: 'D_low_lead', ranking_excluded: true },
      稳档C校: {
        confidence_grade: 'C_medium',
        display_value_mode: 'interval_only',
        display_interval: [550, 558],
        caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
      },
      官方A保底校: {
        confidence_grade: 'A_official',
        display_value_mode: 'exact',
        display_score_text: '520 分',
        caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
        safety_anchor_eligible: true
      },
      线索D保底校: { confidence_grade: 'D_low_lead', ranking_excluded: true }
    }
  }
  const groups = recommendationGroups(scenario)
  const flatNames = groups.flatMap(g => g.schools)
  assert.ok(!flatNames.includes('线索D冲刺校'))
  assert.ok(!flatNames.includes('线索D保底校'))
  assert.deepEqual(groups.find(g => g.key === 'safe').schools, ['官方A保底校'])
  assert.equal(groups.find(g => g.key === 'reach').schoolRefs['冲刺B校'], '2026统招 参考 585–590 分')
  assert.equal(groups.find(g => g.key === 'match').schoolRefs['稳档C校'], '2026统招 参考 550–558 分')
  assert.equal(formatCompactReference(scenario.school_guardrails['官方A保底校']), '2026统招 参考 520 分')

  // P4-3: 温和降级参考备选保底校展示平实中文说明，safetyAnchorEligible 仍为 false 且零内部术语
  const provisionalSafeView = buildConfidenceView({
    confidence_grade: 'C_medium',
    confidence_label: '区间参考',
    display_value_mode: 'interval_only',
    display_interval: [528, 533],
    caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
    safety_anchor_eligible: false,
    is_provisional_safety: true,
    provisional_safety_label: '参考备选·建议核实当年招生要求'
  })
  assert.equal(provisionalSafeView.safetyAnchorEligible, false)
  assert.equal(provisionalSafeView.isProvisionalSafety, true)
  assert.equal(provisionalSafeView.compactReferenceText, '2026统招 参考 528–533 分 · 参考备选·建议核实当年招生要求')
  assert.deepEqual(findParentJargonTerms(provisionalSafeView.compactReferenceText), [])
  assert.deepEqual(findProhibitedPromiseTerms(provisionalSafeView.compactReferenceText), [])

  // P4-3 计数隔离：正式保底为 0 时，fallback_safe_schools 不得混入正式 safe.schools 或 safe.count
  const isolatedScenario = {
    school_candidates: {
      reach: ['冲刺B校'],
      match: ['稳档C校'],
      safe: []
    },
    school_guardrails: {
      冲刺B校: scenario.school_guardrails['冲刺B校'],
      稳档C校: scenario.school_guardrails['稳档C校'],
      备选C一中: {
        confidence_grade: 'C_medium',
        display_value_mode: 'interval_only',
        display_interval: [528, 533],
        caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
        safety_anchor_eligible: false,
        is_provisional_safety: true,
        provisional_safety_label: '参考备选·建议核实当年招生要求'
      },
      备选C二中: {
        confidence_grade: 'C_medium',
        display_value_mode: 'interval_only',
        display_interval: [525, 530],
        caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
        safety_anchor_eligible: false,
        is_provisional_safety: true,
        provisional_safety_label: '参考备选·建议核实当年招生要求'
      },
      备选C三中: {
        confidence_grade: 'C_medium',
        display_value_mode: 'interval_only',
        display_interval: [522, 527],
        caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
        safety_anchor_eligible: false,
        is_provisional_safety: true,
        provisional_safety_label: '参考备选·建议核实当年招生要求'
      }
    },
    fallback_safe_schools: [
      { school: '备选C一中', confidence_grade: 'C_medium', is_provisional_safety: true, safety_anchor_eligible: false },
      { school: '备选C二中', confidence_grade: 'C_medium', is_provisional_safety: true, safety_anchor_eligible: false },
      { school: '备选C三中', confidence_grade: 'C_medium', is_provisional_safety: true, safety_anchor_eligible: false },
      { school: '线索D保底校', confidence_grade: 'D_low_lead', ranking_excluded: true }
    ]
  }
  const fullGroups = recommendationGroups(isolatedScenario, false)
  const fullSafe = fullGroups.find(g => g.key === 'safe')
  assert.equal(fullSafe.count, 0)
  assert.deepEqual(fullSafe.schools, [])
  assert.equal(fullSafe.provisionalCount, 3)
  assert.deepEqual(fullSafe.provisionalSchools, ['备选C一中', '备选C二中', '备选C三中'])
  assert.equal(fullSafe.provisionalLabel, '参考备选·建议核实当年招生要求')
  assert.equal(fullSafe.schoolRefs['备选C一中'], '2026统招 参考 528–533 分 · 参考备选·建议核实当年招生要求')

  const previewGroups = recommendationGroups(isolatedScenario, true)
  const previewSafe = previewGroups.find(g => g.key === 'safe')
  assert.equal(previewSafe.count, 0)
  assert.deepEqual(previewSafe.schools, [])
  assert.equal(previewSafe.provisionalCount, 3)
  assert.deepEqual(previewSafe.provisionalSchools, ['备选C一中', '备选C二中'])
})

test('报告视图聚合温和提示与目标校轻量数据说明', () => {
  const view = buildReportView({
    latest_exam: { name: '二模', total_score: 540, total_full_mark: 640 },
    forecast: {
      reference_year: 2026,
      safety_guardrail_warning: '部分备选校近年公开分数参考偏少，正式填报建议再多备一所历史位次更稳的学校。',
      reasonable_projection: {
        position_available: true,
        total_range: [535, 550],
        estimated_rank_range: [17000, 21000],
        safety_guardrail_warning: '部分备选校近年公开分数参考偏少，正式填报建议再多备一所历史位次更稳的学校。'
      },
      target_comparison: {
        school: '波动目标高中',
        confidence_grade: 'C_medium',
        confidence_label: '区间参考',
        display_value_mode: 'interval_only',
        display_interval: [545, 553],
        caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 },
        safety_anchor_eligible: false,
        safety_guardrail_warning: '波动目标高中近年分数参考存在一定波动，正式填报建议再多备一所历史位次更稳的学校。'
      }
    }
  })
  assert.match(view.softSafetyTip, /多备一所/)
  assert.equal(view.safetyGuardrailWarnings.length, 2)
  assert.equal(view.targetGuardrail.compactReferenceText, '2026统招 参考 545–553 分')
  assert.deepEqual(findParentJargonTerms(view.softSafetyTip), [])
  assert.deepEqual(findParentJargonTerms(view.targetGuardrail.dataNoteLine), [])
  assert.deepEqual(findParentJargonTerms(view.targetGuardrail.softSafetyHint), [])
  assert.equal(collectSafetyGuardrailWarnings(null).length, 0)
})

test('小程序文案审计：零绝对化录取承诺 + 零内部工程治理术语', () => {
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
      // Exclude detector constant arrays when auditing copy.
      content = content
        .replace(/const PROHIBITED_PROMISE_TERMS = \[[\s\S]*?\]/, '')
        .replace(/const PARENT_PROHIBITED_JARGON_TERMS = \[[\s\S]*?\]/, '')
    }
    const foundPromise = findProhibitedPromiseTerms(content)
    assert.deepEqual(foundPromise, [], `${rel} contains prohibited promise terms: ${foundPromise.join(', ')}`)

    if (rel.endsWith('.wxml')) {
      // Every WXML file must have ZERO internal jargon terms anywhere in visible markup.
      const foundJargon = findParentJargonTerms(content)
      assert.deepEqual(foundJargon, [], `${rel} leaks internal jargon in WXML: ${foundJargon.join(', ')}`)
    } else {
      // JS files must never embed parent-facing Chinese jargon phrases (machine grade enum keys in logic are allowed).
      const chineseJargon = PARENT_PROHIBITED_JARGON_TERMS.filter(t => !/^[A-D]_/.test(t))
      const leaked = chineseJargon.filter(term => content.includes(term))
      assert.deepEqual(leaked, [], `${rel} contains parent-facing jargon: ${leaked.join(', ')}`)
    }
  }
  assert.deepEqual(findProhibitedPromiseTerms('今年稳录必上'), ['稳录', '必上'])
  assert.ok(findParentJargonTerms('保底护栏 C_medium 校准区间 防呆 保底锚点').length >= 5)
})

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
        `${fileLabel}: detached ${hasElse ? 'wx:else' : 'wx:elif'} without immediately preceding wx:if/wx:elif (prev=${prev})`
      )
    }
    prevCondByDepth[depth] = hasIf ? 'if' : hasElif ? 'elif' : hasElse ? 'else' : null
    if (!selfClose) {
      prevCondByDepth.push(null)
    }
  }
}

test('WXML 条件链合法性与家长端界面精简结构检查', () => {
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
    // All heavy P1-3 warning banners and 4-pill caliber tag blocks are removed from parent WXML.
    assert.ok(!content.includes('guardrail-banner'), `${rel} should not render heavy guardrail-banner`)
    assert.ok(!content.includes('caliber-tags'), `${rel} should not render 4-pill caliber-tags`)
    assert.ok(!content.includes('confidence-badge'), `${rel} should not render confidence-badge`)
  }

  // P5-1: home/index.wxml 合并为单张主选校卡（选校参考 + 动态双视角切换 + 集中式页脚），移除卡片内噪点提示
  const homeWxml = fs.readFileSync(path.join(root, 'pages/home/index.wxml'), 'utf8')
  assert.match(
    homeWxml,
    /<view class="home-tiers" wx:if="\{\{home\.activeCard\.groups\.length\}\}">[\s\S]*?<\/view>\s*<view class="result-unavailable" wx:else>/
  )
  assert.ok(homeWxml.includes('tier.schoolRefs[school]'))
  assert.ok(homeWxml.includes('所有分数与位次仅供参考，查看数据来源与说明 ›'))
  assert.ok(!homeWxml.includes('soft-tip'))

  // 学校详情页采用极简 2 层录取参考卡片 + 集中式页脚说明入口
  const detailWxml = fs.readFileSync(path.join(root, 'pages/school-detail/index.wxml'), 'utf8')
  assert.ok(detailWxml.includes('分数与位次仅供参考，查看数据来源与说明 ›'))
  assert.ok(detailWxml.includes('toggleDataNote'))
  assert.ok(detailWxml.includes('暂缺近年公开分数参考'))
  assert.ok(detailWxml.includes('admission-table'))
  assert.ok(!detailWxml.includes('data-note-box'))
  assert.ok(!detailWxml.includes('soft-tip'))

  const analysisWxml = fs.readFileSync(path.join(root, 'pages/analysis/index.wxml'), 'utf8')
  assert.ok(analysisWxml.includes('数据说明'))
  assert.ok(analysisWxml.includes('toggleTargetDataNote'))

  const reportWebWxml = fs.readFileSync(path.join(root, 'pages/report-web/index.wxml'), 'utf8')
  assert.ok(reportWebWxml.includes('数据说明'))
  assert.ok(reportWebWxml.includes('toggleTargetDataNote'))
  assert.ok(reportWebWxml.includes('report.content.targetSafetyTip'))
  assert.ok(reportWebWxml.includes('item.schoolRefs[school]'))
})
