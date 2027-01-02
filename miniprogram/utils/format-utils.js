const { buildConfidenceView } = require('./confidence-guardrails')

const VIEW_LABELS = {
  projection: '综合预估',
  projected: '综合预估',
  reasonable_projection: '综合预估',
  current: '仅看卷面分',
  current_snapshot: '仅看卷面分'
}

const FOOTER_DISCLOSURES = [
  '1. 「综合预估」结合所在初中往年升学水平与校内位置综合估算城六区区间；「仅看卷面分」直接按本次实考卷面分对照 2026 年城六区一分一段表。',
  '2. 西安城六区不公布单校官方统招线，参考分整理自多渠道公开录取信息；2025（820 制）与 2026（640 制）跨年对比以全区位次为准。'
]

function toFiniteNumber(value) {
  if (value === null || value === undefined || value === '') return null
  const num = Number(value)
  return Number.isFinite(num) ? num : null
}

function roundToHundred(value) {
  if (value === null || value === undefined || value === '') return null
  const num = Number(value)
  if (!Number.isFinite(num)) return null
  return Math.round(num / 100) * 100
}

function formatCleanNumber(value) {
  const num = Number(value)
  if (!Number.isFinite(num)) return ''
  return String(Math.round(num * 100) / 100)
}

function formatApproxRank(rank) {
  const rounded = roundToHundred(rank)
  if (rounded === null || rounded <= 0) return ''
  return `约 ${Math.max(100, rounded).toLocaleString()} 名`
}

function formatApproxRankRange(range) {
  if (!Array.isArray(range) || range.length !== 2) return ''
  const rawLo = Number(range[0])
  const rawHi = Number(range[1])
  if (!Number.isFinite(rawLo) || !Number.isFinite(rawHi) || rawLo <= 0 || rawHi <= 0) return ''
  const lo = Math.max(100, roundToHundred(Math.min(rawLo, rawHi)))
  const hi = Math.max(lo, roundToHundred(Math.max(rawLo, rawHi)))
  return lo === hi ? `约 ${lo.toLocaleString()} 名` : `约 ${lo.toLocaleString()}–${hi.toLocaleString()} 名`
}

function formatPctPill(range) {
  if (!Array.isArray(range) || range.length !== 2) return ''
  const rawLo = Number(range[0])
  const rawHi = Number(range[1])
  if (!Number.isFinite(rawLo) || !Number.isFinite(rawHi)) return ''
  const lo = Math.max(1, Math.round(Math.min(rawLo, rawHi)))
  const hi = Math.max(lo, Math.round(Math.max(rawLo, rawHi)))
  return lo === hi ? `全区前 ${lo}%` : `全区前 ${lo}%–${hi}%`
}

function formatTotalRangeInt(range) {
  if (!Array.isArray(range) || range.length !== 2) return ''
  const a = Number(range[0])
  const b = Number(range[1])
  if (!Number.isFinite(a) || !Number.isFinite(b)) return ''
  const lo = Math.round(Math.min(a, b))
  const hi = Math.round(Math.max(a, b))
  return lo === hi ? String(lo) : `${lo}–${hi}`
}

function resolveInclusiveTotalScore(exam) {
  if (!exam) return null
  const inclusive = toFiniteNumber(exam.inclusive_total_score)
  if (inclusive !== null) return inclusive
  const total = toFiniteNumber(exam.total_score)
  if (total === null) return null
  if (exam.score_includes_pe === false) {
    const pe = toFiniteNumber(exam.physical_score)
    if (pe !== null) return Math.round((total + pe) * 100) / 100
  }
  return total
}

function resolveObservedScore(dashboard) {
  const latest = dashboard?.latest_exam
  if (latest?.inclusive_total_score != null && Number.isFinite(Number(latest.inclusive_total_score))) {
    return formatCleanNumber(latest.inclusive_total_score)
  }
  if (dashboard?.first_screen?.score != null && dashboard.first_screen.score !== '') {
    const parsed = Number(dashboard.first_screen.score)
    return Number.isFinite(parsed) ? formatCleanNumber(parsed) : String(dashboard.first_screen.score)
  }
  if (latest?.total_score != null && Number.isFinite(Number(latest.total_score))) {
    const total = Number(latest.total_score) + (latest.score_includes_pe === false ? Number(latest.physical_score ?? 60) : 0)
    return formatCleanNumber(total)
  }
  return ''
}

function resolveClassLabel(dashboard, forecast) {
  const std = dashboard?.class_type_standard
    || forecast?.position_channels?.junior_tier_prior?.class_type_applied
    || ''
  if (['创新', '重点', '平行'].includes(std)) return `${std}班`
  return ''
}

function formatRoundedScoreValue(source, { isCGrade = false } = {}) {
  if (!source) return ''
  const interval = source.display_interval
  if (Array.isArray(interval) && interval.length === 2) {
    const a = Number(interval[0])
    const b = Number(interval[1])
    if (Number.isFinite(a) && Number.isFinite(b)) {
      const lo = Math.min(a, b)
      const hi = Math.max(a, b)
      const loR = Math.round(lo)
      const hiR = Math.round(hi)
      if (isCGrade) {
        if (loR === hiR) {
          const lo1 = Math.round(lo * 10) / 10
          const hi1 = Math.round(hi * 10) / 10
          return lo1 === hi1 ? `${Math.max(0, loR - 1)}–${hiR + 1} 分` : `${lo1}–${hi1} 分`
        }
        return `${loR}–${hiR} 分`
      }
      return loR === hiR ? `${loR} 分` : `${loR}–${hiR} 分`
    }
  }
  if (!isCGrade && source.display_point_estimate != null && Number.isFinite(Number(source.display_point_estimate))) {
    return `${Math.round(Number(source.display_point_estimate))} 分`
  }
  if (typeof source.display_score_text === 'string' && source.display_score_text.trim()) {
    const clean = source.display_score_text.replace(/（[^）]*）/g, '').trim()
    const rangeMatch = clean.match(/^(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)\s*分$/)
    if (rangeMatch) {
      const lo = Math.min(Number(rangeMatch[1]), Number(rangeMatch[2]))
      const hi = Math.max(Number(rangeMatch[1]), Number(rangeMatch[2]))
      const loR = Math.round(lo)
      const hiR = Math.round(hi)
      if (isCGrade) {
        if (loR === hiR) {
          const lo1 = Math.round(lo * 10) / 10
          const hi1 = Math.round(hi * 10) / 10
          return lo1 === hi1 ? `${Math.max(0, loR - 1)}–${hiR + 1} 分` : `${lo1}–${hi1} 分`
        }
        return `${loR}–${hiR} 分`
      }
      return loR === hiR ? `${loR} 分` : `${loR}–${hiR} 分`
    }
    const singleMatch = clean.match(/^(\d+(?:\.\d+)?)\s*分$/)
    if (singleMatch && !isCGrade) {
      return `${Math.round(Number(singleMatch[1]))} 分`
    }
    return clean
  }
  if (!isCGrade && source.reference_score != null && Number.isFinite(Number(source.reference_score))) {
    return `${Math.round(Number(source.reference_score))} 分`
  }
  return ''
}

function buildSchoolRow(name, group, fallbackYear, { targetSchool = '', provisional = false } = {}) {
  const guardrail = group.guardrails?.[name] || group.fit?.[name] || {}
  const view = buildConfidenceView(guardrail, { reference_year: fallbackYear || null, admission_type: '统招' })
  const hideScore = Boolean(view?.hideScoreLine || guardrail.confidence_grade === 'D_low_lead' || guardrail.ranking_excluded)
  const isCGrade = view?.grade === 'C_medium' || view?.mode === 'interval_only'
  const zone = guardrail.commuter_zone || guardrail.district || ''
  const nature = guardrail.school_nature || guardrail.ownership || ''
  const areaText = [zone, nature].filter(Boolean).join(' · ')

  let scoreText = ''
  if (!hideScore) {
    const scoreVal = formatRoundedScoreValue(guardrail, { isCGrade })
    if (scoreVal) {
      const refYear = view?.caliberTags?.reference_year || guardrail.reference_year || fallbackYear
      const typeLabel = view?.caliberTags?.admission_type && view.caliberTags.admission_type !== '录取参考'
        ? view.caliberTags.admission_type
        : '统招'
      scoreText = `${refYear ? `${refYear} ` : ''}${typeLabel} ${scoreVal}`
    }
  }

  let rankText = ''
  if (!hideScore) {
    let refRank = Number(guardrail.reference_rank)
    if (!Number.isFinite(refRank) || refRank <= 0) {
      const fitRange = group.fit?.[name]?.rank_range
      if (Array.isArray(fitRange) && fitRange.length === 2 && fitRange[0] > 0) {
        refRank = Math.round((Number(fitRange[0]) + Number(fitRange[1])) / 2)
      }
    }
    if (Number.isFinite(refRank) && refRank > 0) {
      rankText = formatApproxRank(refRank)
    }
  }

  const isProvisional = Boolean(provisional || guardrail.is_provisional_safety)
  return {
    name,
    zone,
    nature,
    areaText,
    scoreText,
    rankText,
    isTarget: Boolean(targetSchool && name === targetSchool),
    provisional: isProvisional,
    provisionalNote: isProvisional ? '建议多备一所分数更稳的学校' : ''
  }
}

function buildTargetView(dashboard, activeKey, hasDistinctViews) {
  const targetSchool = dashboard?.target_school
  const forecast = dashboard?.forecast
  if (!targetSchool || !forecast) return null
  const rawTarget = forecast.target_comparison
  const activeTarget = rawTarget && rawTarget.school === targetSchool ? rawTarget : null
  const refYear = activeTarget?.reference_year || forecast.reference_year || 2026
  const latest = dashboard?.latest_exam
  const isProjection = activeKey === 'projection' || activeKey === 'projected'

  const confView = activeTarget
    ? buildConfidenceView(activeTarget, { reference_year: refYear, admission_type: '统招' })
    : null
  const hideScoreLine = Boolean(
    confView?.hideScoreLine
    || activeTarget?.confidence_grade === 'D_low_lead'
    || activeTarget?.display_value_mode === 'hidden_unverified'
  )

  if (hideScoreLine) {
    return {
      name: targetSchool,
      hideScoreLine: true,
      chipText: '暂缺公开参考',
      chipClass: 'st-gap',
      refLabel: `${refYear} 统招参考`,
      refScoreText: '',
      refRankText: '',
      gapLabel: isProjection ? '当前综合差距' : '当前卷面差距',
      gapMain: '',
      gapMainClass: 'tm-val',
      gapSub: '',
      footText: '暂缺近年公开参考，建议核实当年招生要求'
    }
  }

  const isCGrade = confView?.grade === 'C_medium' || confView?.mode === 'interval_only'
  const refScoreText = formatRoundedScoreValue(activeTarget, { isCGrade }) || '暂缺分数参考'

  let refRank = Number(activeTarget?.reference_rank)
  if (!Number.isFinite(refRank) || refRank <= 0) {
    const schoolRange = activeTarget?.school_rank_range
    if (Array.isArray(schoolRange) && schoolRange.length === 2 && schoolRange[0] > 0) {
      refRank = Math.round((Number(schoolRange[0]) + Number(schoolRange[1])) / 2)
    }
  }
  const refRankText = Number.isFinite(refRank) && refRank > 0 ? formatApproxRank(refRank) : '暂缺参考位次'

  const scoreGapRaw = isProjection ? activeTarget?.projected_score_gap : activeTarget?.current_score_gap
  const rankGapRaw = isProjection ? activeTarget?.projected_rank_gap : activeTarget?.current_rank_gap
  const scoreGap = scoreGapRaw != null && Number.isFinite(Number(scoreGapRaw)) ? Number(scoreGapRaw) : null
  let rankGap = rankGapRaw != null && Number.isFinite(Number(rankGapRaw)) ? Number(rankGapRaw) : null
  if (rankGap === null) {
    const legacyGap = isProjection ? activeTarget?.projected_gap_rank_range : activeTarget?.current_gap_rank_range
    if (Array.isArray(legacyGap) && legacyGap.length === 2 && legacyGap.every(Number.isFinite)) {
      rankGap = Math.round((legacyGap[0] + legacyGap[1]) / 2)
    }
  }

  let chipText = '参考对比中'
  let chipClass = 'st-gap'
  let gapMainClass = 'tm-val'
  if (scoreGap === null && rankGap === null) {
    chipText = '暂缺对比数据'
    chipClass = 'st-gap'
  } else if (!isProjection && ((rankGap !== null && rankGap > 6000) || (scoreGap !== null && scoreGap >= 15))) {
    chipText = '卷面差距较大'
    chipClass = 'st-gap'
  } else if ((scoreGap !== null && scoreGap <= -3) || (scoreGap === null && rankGap !== null && rankGap <= -1500)) {
    chipText = '高于参考线'
    chipClass = 'st-safe'
    gapMainClass = 'tm-val safe'
  } else if ((scoreGap !== null && scoreGap <= 1) || (scoreGap === null && rankGap !== null && rankGap <= 500)) {
    chipText = '已达参考区间'
    chipClass = 'st-match'
    gapMainClass = 'tm-val safe'
  } else if ((scoreGap !== null && scoreGap <= 10) || (rankGap !== null && rankGap <= 5000)) {
    chipText = '偏冲 · 接近参考线'
    chipClass = 'st-reach'
    gapMainClass = 'tm-val accent'
  } else {
    chipText = isProjection ? '仍有一定差距' : '卷面差距较大'
    chipClass = 'st-gap'
  }

  let gapMain = '暂缺对比'
  let gapSub = ''
  if (scoreGap !== null) {
    const roundedScoreGap = Math.round(scoreGap)
    if (roundedScoreGap > 0) gapMain = `差约 ${roundedScoreGap} 分`
    else if (roundedScoreGap < 0) gapMain = `高约 ${Math.abs(roundedScoreGap)} 分`
    else gapMain = '基本持平'

    if (rankGap !== null) {
      const r100 = roundToHundred(rankGap)
      if (r100 > 0) gapSub = `中心位次差约 ${r100.toLocaleString()} 名`
      else if (r100 < 0) gapSub = `中心位次领先约 ${Math.abs(r100).toLocaleString()} 名`
      else gapSub = '中心位次基本持平'
    }
  } else if (rankGap !== null) {
    const r100 = roundToHundred(rankGap)
    if (r100 > 0) gapMain = `差约 ${r100.toLocaleString()} 名`
    else if (r100 < 0) gapMain = `领先约 ${Math.abs(r100).toLocaleString()} 名`
    else gapMain = '基本持平'
    gapSub = '按中心位次估算'
  } else {
    gapSub = '补全成绩后可测算'
  }

  let footText = ''
  if (!isProjection && hasDistinctViews && chipClass === 'st-gap') {
    footText = '纯按卷面差距较大，可切回综合预估'
  } else if (chipClass === 'st-reach') {
    if (isProjection && latest?.class_rank && Number(latest.class_rank) > 5) {
      const aimRank = Math.max(1, Math.floor((Number(latest.class_rank) - 1) / 5) * 5)
      footText = `已进入参考区间，班排进前 ${aimRank} 名更稳`
    } else if (isProjection && latest?.grade_rank) {
      footText = '已进入参考区间，稳住年排可重点冲刺'
    } else {
      footText = '接近参考线，稳步提升更有把握'
    }
  } else if (chipClass === 'st-safe') {
    footText = '当前高于参考线，保持节奏即可稳妥应对'
  } else if (chipClass === 'st-match') {
    footText = '已达参考区间，持续关注后续模考稳定度'
  } else if (scoreGap === null && rankGap === null) {
    footText = '查看该校往年录取资料与招生要求'
  } else {
    footText = '距目标尚有空间，建议同步备选稳保学校'
  }

  return {
    name: targetSchool,
    hideScoreLine: false,
    chipText,
    chipClass,
    refLabel: `${refYear} 统招参考`,
    refScoreText,
    refRankText,
    refYear,
    gapLabel: isProjection ? '当前综合差距' : '当前卷面差距',
    gapMain,
    gapMainClass,
    gapSub,
    scoreGap,
    rankGap,
    footText
  }
}

module.exports = {
  VIEW_LABELS,
  FOOTER_DISCLOSURES,
  toFiniteNumber,
  roundToHundred,
  formatCleanNumber,
  formatApproxRank,
  formatApproxRankRange,
  formatPctPill,
  formatTotalRangeInt,
  resolveInclusiveTotalScore,
  resolveObservedScore,
  resolveClassLabel,
  formatRoundedScoreValue,
  buildSchoolRow,
  buildTargetView
}
