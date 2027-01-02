const GRADE_META = {
  A_official: {
    grade: 'A_official',
    label: '官方公布',
    scoreTag: '官方公布',
    tone: 'official',
    mode: 'exact'
  },
  B_high: {
    grade: 'B_high',
    label: '多方核对',
    scoreTag: '近年参考',
    tone: 'high',
    mode: 'narrow_interval'
  },
  C_medium: {
    grade: 'C_medium',
    label: '区间参考',
    scoreTag: '参考范围',
    tone: 'medium',
    mode: 'interval_only'
  },
  D_low_lead: {
    grade: 'D_low_lead',
    label: '暂缺公开参考',
    scoreTag: '',
    tone: 'low',
    mode: 'hidden_unverified'
  }
}

const UNCALIBRATED_META = {
  grade: null,
  label: '历史资料参考',
  scoreTag: '',
  tone: 'uncalibrated',
  mode: 'uncalibrated'
}

const D_GRADE_EXCLUSION_NOTICE = '暂缺近年公开分数参考'
const PROVISIONAL_SAFETY_LABEL = '参考备选·建议核实当年招生要求'

const PROHIBITED_PROMISE_TERMS = [
  '稳录',
  '必录',
  '100%录取',
  '100% 录取',
  '百分之百录取',
  '保上',
  '内部准确线',
  '包录',
  '必上',
  '一定录取',
  '铁定录取'
]

const PARENT_PROHIBITED_JARGON_TERMS = [
  'A_official',
  'B_high',
  'C_medium',
  'D_low_lead',
  'A ·',
  'B ·',
  'C ·',
  'D ·',
  '校准区间',
  '真实校准区间',
  '已校准事实',
  '校准参考位次',
  '防呆',
  '保底护栏',
  '护栏提醒',
  '保底锚点',
  '多源交叉验证',
  '多源收敛区间',
  'N_eff',
  '有效独立样本',
  '独立平台',
  '线索待验证',
  '待验证线索',
  '高确定性保底门槛',
  '严防滑档',
  '已拦截'
]

function gradeMeta(grade) {
  return (grade && GRADE_META[grade]) || UNCALIBRATED_META
}

function formatNum(value) {
  if (!Number.isFinite(Number(value))) return ''
  const num = Math.round(Number(value) * 10) / 10
  return String(num)
}

function findParentJargonTerms(text) {
  if (typeof text !== 'string' || !text) return []
  return PARENT_PROHIBITED_JARGON_TERMS.filter(term => text.includes(term))
}

function stripScoreSuffix(scoreText) {
  if (typeof scoreText !== 'string') return ''
  return scoreText.replace(/（[^）]*）/g, '').trim()
}

function sanitizeLabel(grade, rawLabel) {
  const meta = gradeMeta(grade)
  if (rawLabel && findParentJargonTerms(rawLabel).length === 0 && !['参考区间（存在波动）', '官方发布'].includes(rawLabel)) {
    return rawLabel
  }
  return meta.label
}

function normalizeCaliberTags(source, fallback = {}) {
  const raw = source?.caliber_tags || source
  const grade = raw?.confidence_grade ?? source?.confidence_grade ?? fallback.confidence_grade ?? null
  const meta = gradeMeta(grade)
  const yearVal = raw?.reference_year ?? source?.reference_year ?? fallback.reference_year ?? null
  const yearLabel = yearVal ? `${yearVal}年` : '近年'
  const rawType = raw?.admission_type || source?.admission_type || fallback.admission_type || ''
  const admissionType = (!rawType || ['未知', '路径待核实', '历史参考', '历史录取参考'].includes(rawType))
    ? '录取参考'
    : rawType === '统招参考' ? '统招' : rawType
  const fullMarkVal = raw?.score_full_mark ?? source?.score_full_mark ?? fallback.score_full_mark ?? null
  const fullMarkLabel = (Number.isFinite(Number(fullMarkVal)) && Number(fullMarkVal) > 0)
    ? `${formatNum(fullMarkVal)}分制`
    : (raw?.full_mark_label && !raw.full_mark_label.includes('待核实') ? raw.full_mark_label : '满分待确认')
  const confidenceLabel = sanitizeLabel(grade, raw?.confidence_label || source?.confidence_label)
  return {
    reference_year: yearVal,
    year_label: yearLabel,
    admission_type: admissionType,
    score_full_mark: fullMarkVal,
    full_mark_label: fullMarkLabel,
    confidence_grade: meta.grade,
    confidence_label: confidenceLabel,
    tags: [yearLabel, admissionType, fullMarkLabel, confidenceLabel]
  }
}

function formatIntervalScore(interval, { intervalOnly = false } = {}) {
  if (!Array.isArray(interval) || interval.length !== 2) return ''
  const low = Number(interval[0])
  const high = Number(interval[1])
  if (!Number.isFinite(low) || !Number.isFinite(high)) return ''
  const lo = Math.min(low, high)
  const hi = Math.max(low, high)
  const loStr = formatNum(lo)
  const hiStr = formatNum(hi)
  if (lo === hi || loStr === hiStr) {
    if (intervalOnly) {
      const loR = Math.round(lo)
      return `${Math.max(0, loR - 1)}–${loR + 1} 分`
    }
    return `${loStr} 分`
  }
  return `${loStr}–${hiStr} 分`
}

function normalizeScoreRangeText(scoreText, { intervalOnly = false } = {}) {
  const clean = stripScoreSuffix(scoreText)
  if (!clean) return clean
  const match = clean.match(/^(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)\s*分$/)
  if (!match) return clean
  const lo = Math.min(Number(match[1]), Number(match[2]))
  const hi = Math.max(Number(match[1]), Number(match[2]))
  const loStr = formatNum(lo)
  const hiStr = formatNum(hi)
  if (loStr && hiStr && loStr === hiStr) {
    if (intervalOnly) {
      const loR = Math.round(lo)
      return `${Math.max(0, loR - 1)}–${loR + 1} 分`
    }
    return `${loStr} 分`
  }
  return clean
}

function formatRankRange(range, { intervalOnly = false } = {}) {
  if (!Array.isArray(range) || range.length !== 2) return ''
  const low = Number(range[0])
  const high = Number(range[1])
  if (!Number.isFinite(low) || !Number.isFinite(high) || low <= 0 || high <= 0) return ''
  const lo = Math.min(low, high)
  const hi = Math.max(low, high)
  if (lo === hi) {
    return intervalOnly ? '' : `第 ${lo.toLocaleString()} 名`
  }
  return `第 ${lo.toLocaleString()}–${hi.toLocaleString()} 名`
}

function buildDataNoteLine({ grade, mode, hideScoreLine, caliberTags, publisher, rawSummary }) {
  if (rawSummary && findParentJargonTerms(rawSummary).length === 0 && !rawSummary.includes('单点精确线')) {
    return rawSummary
  }
  if (hideScoreLine || grade === 'D_low_lead' || mode === 'hidden_unverified') {
    return `${D_GRADE_EXCLUSION_NOTICE}，建议以学校招办当年公布为准。`
  }
  const headParts = [
    `${caliberTags.year_label}${caliberTags.admission_type}`,
    caliberTags.full_mark_label && !caliberTags.full_mark_label.includes('待确认') ? caliberTags.full_mark_label : ''
  ].filter(Boolean).join(' · ')
  if (grade === 'A_official' || mode === 'exact') {
    const pub = publisher || '教育考试院或学校官方'
    return `${headParts} · 数据来自${pub}公布，仅供志愿参考，以当年招生政策为准。`
  }
  if (grade === 'B_high' || mode === 'narrow_interval') {
    return `${headParts} · 数据来自多方公开信息整理，可供参考，建议以学校招办公布为准。`
  }
  if (grade === 'C_medium' || mode === 'interval_only') {
    return `${headParts} · 数据来自多方整理，存在一定波动，建议以学校招办公布为准。`
  }
  return `${headParts} · 依据往年公开资料整理，正式填报建议以学校招办当年公布为准。`
}

function sanitizeSafetyTip(rawWarning, { grade, safetyAnchorEligible }) {
  if (safetyAnchorEligible) return ''
  if (!rawWarning) return ''
  if (findParentJargonTerms(rawWarning).length === 0) return rawWarning
  if (grade === 'C_medium') {
    return '该校近年分数参考存在一定波动，正式填报建议再多备一所历史位次更稳的学校。'
  }
  return '该校近年公开分数参考较少，正式填报建议再多备一所历史位次更稳的学校。'
}

function formatCompactReference(source, fallback = {}) {
  if (!source) return ''
  const view = source.caliberTags && 'compactReferenceText' in source
    ? source
    : buildConfidenceView(source, fallback)
  if (!view) return ''
  return view.compactReferenceText || ''
}

function buildConfidenceView(source, fallback = {}) {
  if (!source) {
    return null
  }
  const calibratedFact = source.calibrated_fact || source
  const grade = calibratedFact.confidence_grade ?? source.confidence_grade ?? null
  const meta = gradeMeta(grade)
  const mode = calibratedFact.display_value_mode || source.display_value_mode || meta.mode
  const caliberTags = normalizeCaliberTags(
    calibratedFact.caliber_tags || source.caliber_tags || calibratedFact,
    { ...fallback, confidence_grade: grade, confidence_label: calibratedFact.confidence_label || source.confidence_label }
  )
  const hideScoreLine = grade === 'D_low_lead' || mode === 'hidden_unverified' || calibratedFact.ranking_excluded === true

  let displayScoreText = ''
  let displayRankText = ''
  if (!hideScoreLine) {
    if (grade === 'C_medium' || mode === 'interval_only') {
      // C-grade MUST show interval only, never a single-point exact cutoff.
      const cleanRaw = stripScoreSuffix(calibratedFact.display_score_text)
      displayScoreText = formatIntervalScore(calibratedFact.display_interval, { intervalOnly: true })
        || (cleanRaw.includes('–') ? cleanRaw : '')
    } else if (grade === 'B_high' || mode === 'narrow_interval') {
      displayScoreText = normalizeScoreRangeText(calibratedFact.display_score_text)
        || formatIntervalScore(calibratedFact.display_interval)
    } else if (grade === 'A_official' || mode === 'exact') {
      displayScoreText = normalizeScoreRangeText(calibratedFact.display_score_text)
        || (Number.isFinite(Number(calibratedFact.display_point_estimate))
          ? `${formatNum(calibratedFact.display_point_estimate)} 分`
          : formatIntervalScore(calibratedFact.display_interval))
    }
    if (grade === 'C_medium' || mode === 'interval_only') {
      displayRankText = (typeof calibratedFact.display_rank_text === 'string' && calibratedFact.display_rank_text.includes('–'))
        ? calibratedFact.display_rank_text
        : formatRankRange(calibratedFact.display_rank_range, { intervalOnly: true })
    } else {
      displayRankText = calibratedFact.display_rank_text || formatRankRange(calibratedFact.display_rank_range)
    }
  }

  const disclosure = calibratedFact.evidence_disclosure || source.evidence_disclosure || {}
  const dataNoteLine = buildDataNoteLine({
    grade,
    mode,
    hideScoreLine,
    caliberTags,
    publisher: disclosure.publisher || '',
    rawSummary: disclosure.summary || ''
  })

  const safetyAnchorEligible = Boolean(
    (calibratedFact.safety_anchor_eligible ?? source.safety_anchor_eligible) === true
    && !hideScoreLine
    && (grade === 'A_official' || grade === 'B_high')
  )
  const rawWarning = calibratedFact.safety_guardrail_warning || source.safety_guardrail_warning || ''
  const softSafetyHint = sanitizeSafetyTip(rawWarning, { grade, safetyAnchorEligible })

  const isProvisionalSafety = Boolean(
    !safetyAnchorEligible
    && !hideScoreLine
    && (calibratedFact.is_provisional_safety ?? source.is_provisional_safety) === true
  )
  const rawProvisionalLabel = calibratedFact.provisional_safety_label || source.provisional_safety_label || ''
  const provisionalSafetyLabel = isProvisionalSafety
    ? (rawProvisionalLabel && findParentJargonTerms(rawProvisionalLabel).length === 0 ? rawProvisionalLabel : PROVISIONAL_SAFETY_LABEL)
    : ''

  let compactReferenceText = ''
  if (hideScoreLine) {
    compactReferenceText = D_GRADE_EXCLUSION_NOTICE
  } else if (displayScoreText) {
    const cleanType = caliberTags.admission_type && caliberTags.admission_type !== '录取参考'
      ? caliberTags.admission_type
      : ''
    const prefix = caliberTags.reference_year
      ? `${caliberTags.reference_year}${cleanType || '年'}`
      : '近年'
    compactReferenceText = isProvisionalSafety
      ? `${prefix} 参考 ${displayScoreText} · ${provisionalSafetyLabel}`
      : `${prefix} 参考 ${displayScoreText}`
  } else if (isProvisionalSafety) {
    compactReferenceText = provisionalSafetyLabel
  }

  return {
    calibrated: Boolean(calibratedFact.calibrated ?? Boolean(grade)),
    grade,
    label: sanitizeLabel(grade, calibratedFact.confidence_label || source.confidence_label),
    scoreTag: meta.scoreTag,
    tone: meta.tone,
    mode,
    hideScoreLine,
    displayScoreText,
    displayRankText,
    compactReferenceText,
    caliberTags,
    tags: caliberTags.tags,
    safetyAnchorEligible,
    isProvisionalSafety,
    provisionalSafetyLabel,
    safetyGuardrailWarning: softSafetyHint,
    softSafetyHint,
    dataNoteLine,
    disclosureSummary: dataNoteLine,
    rankingExcluded: hideScoreLine,
    independentPlatformCount: disclosure.independent_platform_count ?? null,
    effectiveIndependentSamples: disclosure.effective_independent_samples ?? null,
    publisher: disclosure.publisher || ''
  }
}

function collectSafetyGuardrailWarnings(forecast) {
  if (!forecast) return []
  const items = [
    forecast.safety_guardrail_warning,
    forecast.reasonable_projection?.safety_guardrail_warning,
    forecast.current_snapshot?.safety_guardrail_warning,
    forecast.target_comparison?.safety_guardrail_warning
  ]
    .map(raw => sanitizeSafetyTip(raw, { grade: null, safetyAnchorEligible: false }))
    .filter(Boolean)
  return [...new Set(items)]
}

function findProhibitedPromiseTerms(text) {
  if (typeof text !== 'string' || !text) return []
  return PROHIBITED_PROMISE_TERMS.filter(term => text.includes(term))
}

module.exports = {
  GRADE_META,
  UNCALIBRATED_META,
  D_GRADE_EXCLUSION_NOTICE,
  PROVISIONAL_SAFETY_LABEL,
  PROHIBITED_PROMISE_TERMS,
  PARENT_PROHIBITED_JARGON_TERMS,
  gradeMeta,
  normalizeCaliberTags,
  formatCompactReference,
  sanitizeSafetyTip,
  buildConfidenceView,
  collectSafetyGuardrailWarnings,
  findProhibitedPromiseTerms,
  findParentJargonTerms
}
