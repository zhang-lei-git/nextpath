const GRADE_META = {
  A_official: {
    grade: 'A_official',
    label: '官方发布',
    shortLabel: 'A · 官方发布',
    tone: 'official',
    mode: 'exact'
  },
  B_high: {
    grade: 'B_high',
    label: '多源交叉验证',
    shortLabel: 'B · 多源交叉验证',
    tone: 'high',
    mode: 'narrow_interval'
  },
  C_medium: {
    grade: 'C_medium',
    label: '参考区间（存在波动）',
    shortLabel: 'C · 参考区间（存在波动）',
    tone: 'medium',
    mode: 'interval_only'
  },
  D_low_lead: {
    grade: 'D_low_lead',
    label: '线索待验证',
    shortLabel: 'D · 线索待验证',
    tone: 'low',
    mode: 'hidden_unverified'
  }
}

const UNCALIBRATED_META = {
  grade: null,
  label: '暂无已校准事实',
  shortLabel: '暂无已校准事实',
  tone: 'uncalibrated',
  mode: 'uncalibrated'
}

const D_GRADE_EXCLUSION_NOTICE = '有效独立样本不足，暂未纳入录取匹配计算，请勿据此安排保底志愿'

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

function gradeMeta(grade) {
  return (grade && GRADE_META[grade]) || UNCALIBRATED_META
}

function formatNum(value) {
  if (!Number.isFinite(Number(value))) return ''
  const num = Math.round(Number(value) * 10) / 10
  return String(num)
}

function normalizeCaliberTags(source, fallback = {}) {
  const raw = source?.caliber_tags || source
  const meta = gradeMeta(raw?.confidence_grade || source?.confidence_grade || fallback.confidence_grade)
  const yearVal = raw?.reference_year ?? source?.reference_year ?? fallback.reference_year ?? null
  const yearLabel = raw?.year_label || (yearVal ? `${yearVal}年` : '年份待核实')
  const rawType = raw?.admission_type || source?.admission_type || fallback.admission_type || ''
  const admissionType = (!rawType || rawType === '未知') ? '路径待核实' : rawType === '统招参考' ? '统招' : rawType
  const fullMarkVal = raw?.score_full_mark ?? source?.score_full_mark ?? fallback.score_full_mark ?? null
  const fullMarkLabel = raw?.full_mark_label || (Number.isFinite(Number(fullMarkVal)) && Number(fullMarkVal) > 0
    ? `${formatNum(fullMarkVal)}分制` : '满分制待核实')
  const confidenceLabel = raw?.confidence_label || source?.confidence_label || meta.label
  const tags = Array.isArray(raw?.tags) && raw.tags.length === 4
    ? raw.tags
    : [yearLabel, admissionType, fullMarkLabel, confidenceLabel]
  return {
    reference_year: yearVal,
    year_label: yearLabel,
    admission_type: admissionType,
    score_full_mark: fullMarkVal,
    full_mark_label: fullMarkLabel,
    confidence_grade: meta.grade,
    confidence_label: confidenceLabel,
    tags
  }
}

function formatIntervalScore(interval, suffix = '') {
  if (!Array.isArray(interval) || interval.length !== 2) return ''
  const low = Number(interval[0])
  const high = Number(interval[1])
  if (!Number.isFinite(low) || !Number.isFinite(high)) return ''
  const lo = Math.min(low, high)
  const hi = Math.max(low, high)
  return `${formatNum(lo)}–${formatNum(hi)} 分${suffix}`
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

function buildConfidenceView(source, fallback = {}) {
  if (!source) {
    return null
  }
  const calibratedFact = source.calibrated_fact || source
  const grade = calibratedFact.confidence_grade ?? source.confidence_grade ?? null
  const meta = gradeMeta(grade)
  const mode = calibratedFact.display_value_mode || source.display_value_mode || meta.mode
  const caliberTags = normalizeCaliberTags(calibratedFact.caliber_tags || source.caliber_tags || calibratedFact, fallback)
  const hideScoreLine = grade === 'D_low_lead' || mode === 'hidden_unverified' || calibratedFact.ranking_excluded === true

  let displayScoreText = ''
  let displayRankText = ''
  if (!hideScoreLine) {
    if (grade === 'C_medium' || mode === 'interval_only') {
      // C-grade MUST show interval only, never a single-point exact cutoff.
      displayScoreText = formatIntervalScore(calibratedFact.display_interval, '（区间参考）')
        || (typeof calibratedFact.display_score_text === 'string' && calibratedFact.display_score_text.includes('–')
          ? calibratedFact.display_score_text : '')
    } else if (grade === 'B_high' || mode === 'narrow_interval') {
      displayScoreText = calibratedFact.display_score_text
        || formatIntervalScore(calibratedFact.display_interval)
    } else if (grade === 'A_official' || mode === 'exact') {
      displayScoreText = calibratedFact.display_score_text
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
  const disclosureSummary = disclosure.summary || (
    hideScoreLine
      ? `${D_GRADE_EXCLUSION_NOTICE}。`
      : grade === 'C_medium'
        ? '参考区间（存在波动）：仅展示区间、不提供单点精确线，请以学校招办核实为准。'
        : grade === 'B_high'
          ? '多源交叉验证收敛窄区间，可供参考。'
          : grade === 'A_official'
            ? '官方发布，允许展示精确分数与官方位次参考。'
            : '暂无已校准事实记录，当前仅基于历史公开资料参考，请以学校招办当年公告为准。'
  )

  const safetyAnchorEligible = Boolean(
    (calibratedFact.safety_anchor_eligible ?? source.safety_anchor_eligible) === true
    && !hideScoreLine
    && (grade === 'A_official' || grade === 'B_high')
  )
  const safetyGuardrailWarning = calibratedFact.safety_guardrail_warning
    || source.safety_guardrail_warning
    || (safetyAnchorEligible ? '' : '')

  return {
    calibrated: Boolean(calibratedFact.calibrated ?? Boolean(grade)),
    grade,
    label: calibratedFact.confidence_label || source.confidence_label || meta.label,
    shortLabel: meta.shortLabel,
    tone: meta.tone,
    mode,
    hideScoreLine,
    displayScoreText,
    displayRankText,
    caliberTags,
    tags: caliberTags.tags,
    safetyAnchorEligible,
    safetyGuardrailWarning,
    disclosureSummary,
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
  ].filter(Boolean)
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
  PROHIBITED_PROMISE_TERMS,
  gradeMeta,
  normalizeCaliberTags,
  buildConfidenceView,
  collectSafetyGuardrailWarnings,
  findProhibitedPromiseTerms
}
