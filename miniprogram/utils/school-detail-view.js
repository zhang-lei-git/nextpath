const {schoolLevel} = require('./report-view')
const {buildConfidenceView} = require('./confidence-guardrails')

const SCHOOL_DETAIL_FOOTER_DISCLOSURES = [
  '1. 西安城六区不公布单校官方统招线，分数整理自多渠道公开录取信息，随报考热度与招生计划存在小幅浮动。',
  '2. 2025 年（820 分制）与 2026 年（640 分制）满分不同，跨年对比以全区位次为准；历史位次依据对应年份全区一分一段表换算，正式填报请以官方招生简章为准。'
]

const FALLBACK_SAFE_ACTION_TIP = '该分数段正式保底校较少，建议多备一所分数更低的学校'

function formatApproxRank(rank) {
  const num = Number(rank)
  if (!Number.isFinite(num) || num <= 0) return ''
  const rounded = num < 100 ? Math.round(num) : Math.round(num / 100) * 100
  return `约 ${rounded.toLocaleString()} 名`
}

function resolveDisplayScoreBounds({ score, scoreRange, intervalOnly = false }) {
  const validRange = Array.isArray(scoreRange) && scoreRange.length === 2
    && scoreRange.every(v => v !== null && v !== undefined && Number.isFinite(Number(v)))
  if (intervalOnly) {
    let lo
    let hi
    if (validRange) {
      const a = Math.min(Number(scoreRange[0]), Number(scoreRange[1]))
      const b = Math.max(Number(scoreRange[0]), Number(scoreRange[1]))
      lo = Math.floor(a)
      hi = Math.ceil(b)
    } else if (score !== null && score !== undefined && Number.isFinite(Number(score))) {
      lo = Math.round(Number(score)) - 1
      hi = Math.round(Number(score)) + 1
    } else {
      return null
    }
    if (lo === hi) {
      lo = Math.max(0, lo - 1)
      hi = hi + 1
    }
    return [lo, hi]
  }
  if (validRange) {
    const a = Math.min(Number(scoreRange[0]), Number(scoreRange[1]))
    const b = Math.max(Number(scoreRange[0]), Number(scoreRange[1]))
    return [Math.round(a), Math.round(b)]
  }
  if (score !== null && score !== undefined && Number.isFinite(Number(score))) {
    const rounded = Math.round(Number(score))
    return [rounded, rounded]
  }
  return null
}

function formatRoundedScoreText({ score, scoreRange, intervalOnly = false }) {
  const bounds = resolveDisplayScoreBounds({ score, scoreRange, intervalOnly })
  if (!bounds) return ''
  const [lo, hi] = bounds
  return lo === hi ? `${lo} 分` : `${lo}–${hi} 分`
}

function inferFullMark(year, explicitFullMark) {
  if (explicitFullMark !== null && explicitFullMark !== undefined && Number.isFinite(Number(explicitFullMark)) && Number(explicitFullMark) > 0) {
    return Math.round(Number(explicitFullMark))
  }
  const yr = Number(year)
  if (yr >= 2026) return 640
  if (yr === 2025) return 820
  return null
}

function resolveRankFromEntry(entry) {
  if (Number.isFinite(Number(entry?.rank)) && Number(entry.rank) > 0) {
    return Number(entry.rank)
  }
  const range = entry?.rank_range
  if (Array.isArray(range) && range.length === 2 && range.every(v => Number.isFinite(Number(v)) && Number(v) > 0)) {
    return Math.round((Number(range[0]) + Number(range[1])) / 2)
  }
  return null
}

function buildAdmissionRows(result, identity, confidence, hideUnverified) {
  if (hideUnverified) return []
  const byYear = new Map()
  const facts = result.facts || []
  const legacy = result.historical_school_reference || {}
  const maxYear = Number.isFinite(Number(identity?.year)) && Number(identity.year) > 2020 ? Number(identity.year) : 2027

  const structuredRefs = Array.isArray(result.admission_references) ? result.admission_references : []
  for (const ref of structuredRefs) {
    const year = Number(ref?.year)
    if (!Number.isFinite(year) || year <= 0 || byYear.has(year)) continue
    if (identity?.historical && year >= maxYear) continue
    const intervalOnly = ref.confidence_grade === 'C_medium' || ref.display_mode === 'interval_only'
    const bounds = resolveDisplayScoreBounds({
      score: ref.score,
      scoreRange: ref.score_range,
      intervalOnly
    })
    if (!bounds) continue
    const fullMark = inferFullMark(year, ref.full_mark)
    const rawRank = resolveRankFromEntry(ref)
    byYear.set(year, {
      key: `${year}:统招`,
      year,
      yearTitle: `${year} 统招`,
      fullMark,
      fullMarkText: fullMark ? `满分 ${fullMark} 分` : '',
      scoreText: bounds[0] === bounds[1] ? `${bounds[0]} 分` : `${bounds[0]}–${bounds[1]} 分`,
      rankText: formatApproxRank(rawRank),
      intervalOnly,
      bounds
    })
  }

  // Fallback builder for payloads without structured `admission_references` (e.g. unit test fixtures)
  if (byYear.size === 0) {
    const calFact = result.calibrated_fact || null
    if (confidence?.calibrated && !confidence.hideScoreLine && confidence.caliberTags?.reference_year) {
      const year = Number(confidence.caliberTags.reference_year)
      if (Number.isFinite(year) && (!identity?.historical || year < maxYear)) {
        const intervalOnly = confidence.grade === 'C_medium' || confidence.mode === 'interval_only'
        const scoreRange = calFact?.display_interval || null
        const score = intervalOnly ? null : (calFact?.display_point_estimate ?? null)
        const bounds = resolveDisplayScoreBounds({ score, scoreRange, intervalOnly })
        if (bounds) {
          const fullMark = inferFullMark(year, confidence.caliberTags.score_full_mark)
          const rawRank = resolveRankFromEntry({ rank_range: calFact?.display_rank_range })
          byYear.set(year, {
            key: `${year}:统招`,
            year,
            yearTitle: `${year} 统招`,
            fullMark,
            fullMarkText: fullMark ? `满分 ${fullMark} 分` : '',
            scoreText: bounds[0] === bounds[1] ? `${bounds[0]} 分` : `${bounds[0]}–${bounds[1]} 分`,
            rankText: formatApproxRank(rawRank),
            intervalOnly,
            bounds
          })
        }
      }
    }

    const allowedBatches = ['第一批次', '第二批次', '正常批', '普通批']
    for (const fact of facts.filter(row => row.field === '录取参考线')) {
      const year = Number(fact.reference_year)
      if (!Number.isFinite(year) || (identity?.historical && year >= maxYear)) continue
      const type = fact.scope?.admission_type || '历史参考'
      const batch = fact.scope?.batch
      const isUnified = type === '统招参考' || type === '历史参考'
        || (type === '统招' && (!batch || allowedBatches.includes(batch)))
        || (fact.scope?.canonical_admission && type === '历史录取参考')
      if (!isUnified) continue
      const validRank = Number.isSafeInteger(fact.value?.rank) && fact.value.rank > 0
        && ['curve_derived', 'verified_actual'].includes(fact.value?.rank_kind)
        ? fact.value.rank
        : null
      if (byYear.has(year)) {
        const existing = byYear.get(year)
        if (!existing.rankText && validRank) {
          existing.rankText = formatApproxRank(validRank)
        }
        continue
      }
      const intervalOnly = fact.value?.confidence_grade === 'C_medium' || fact.value?.interval_only_reference === true
      const bounds = resolveDisplayScoreBounds({
        score: fact.value?.score,
        scoreRange: fact.value?.score_range,
        intervalOnly
      })
      if (!bounds) continue
      const fullMark = inferFullMark(year, fact.value?.full_mark)
      byYear.set(year, {
        key: `${year}:统招`,
        year,
        yearTitle: `${year} 统招`,
        fullMark,
        fullMarkText: fullMark ? `满分 ${fullMark} 分` : '',
        scoreText: bounds[0] === bounds[1] ? `${bounds[0]} 分` : `${bounds[0]}–${bounds[1]} 分`,
        rankText: formatApproxRank(validRank),
        intervalOnly,
        bounds
      })
    }

    for (const [yearKey, rawScore] of Object.entries(legacy.lines || {})) {
      const year = Number(yearKey)
      if (!Number.isFinite(year) || byYear.has(year) || !Number.isFinite(Number(rawScore))) continue
      if (identity?.historical && year >= maxYear) continue
      const bounds = resolveDisplayScoreBounds({ score: Number(rawScore), intervalOnly: false })
      if (!bounds) continue
      const fullMark = inferFullMark(year, null)
      byYear.set(year, {
        key: `${year}:统招`,
        year,
        yearTitle: `${year} 统招`,
        fullMark,
        fullMarkText: fullMark ? `满分 ${fullMark} 分` : '',
        scoreText: `${bounds[0]} 分`,
        rankText: '',
        intervalOnly: false,
        bounds
      })
    }
  }

  const orderedYears = [...byYear.keys()].sort((a, b) => b - a)
  const recentYears = orderedYears.filter(yr => yr >= 2025)
  const selectedYears = recentYears.length ? recentYears : orderedYears.slice(0, 2)
  return selectedYears.map((year, index) => {
    const row = byYear.get(year)
    return {
      key: row.key,
      year: row.year,
      yearTitle: row.yearTitle,
      fullMark: row.fullMark,
      fullMarkText: row.fullMarkText,
      scoreText: row.scoreText,
      rankText: row.rankText,
      intervalOnly: row.intervalOnly,
      isPrimary: index === 0,
      bounds: row.bounds
    }
  })
}

function buildMatchBar(admissionRows, identity, hideUnverified, isProvisionalSafe = false) {
  if (hideUnverified) return null
  const tierMap = {
    reach: { badge: '偏冲刺', tone: 'reach' },
    match: { badge: '偏稳妥', tone: 'match' },
    safe: { badge: '偏保底', tone: 'safe' }
  }
  const provisionalBadge = { badge: '备选保底', tone: 'provisional' }
  const requestedTier = identity?.fitTier || identity?.tier || ''
  const explicitTier = isProvisionalSafe
    ? provisionalBadge
    : (requestedTier && tierMap[requestedTier] ? tierMap[requestedTier] : null)

  const rawScoreRange = Array.isArray(identity?.scoreRange) && identity.scoreRange.length === 2
    && identity.scoreRange.every(v => Number.isFinite(Number(v)) && Number(v) > 0)
    ? identity.scoreRange.map(Number)
    : null
  const studentFullMark = Number.isFinite(Number(identity?.fullMark)) && Number(identity.fullMark) > 0
    ? Math.round(Number(identity.fullMark))
    : (rawScoreRange ? 640 : null)

  const refRow = rawScoreRange
    ? (admissionRows.find(row => row.fullMark && row.fullMark === studentFullMark) || null)
    : null

  if (rawScoreRange && refRow && Array.isArray(refRow.bounds)) {
    const studentCenter = (rawScoreRange[0] + rawScoreRange[1]) / 2
    const studentRounded = Math.round(studentCenter)
    const [refLo, refHi] = refRow.bounds
    const diffLow = studentRounded - refHi
    const diffHigh = studentRounded - refLo

    let badgeInfo = explicitTier
    if (!badgeInfo) {
      if (diffHigh < -2) badgeInfo = tierMap.reach
      else if (diffLow > 4) badgeInfo = tierMap.safe
      else badgeInfo = tierMap.match
    }

    let text
    if (studentRounded < refLo) {
      const gapMin = refLo - studentRounded
      const gapMax = refHi - studentRounded
      if (gapMin === gapMax) {
        text = gapMin <= 2 && badgeInfo.tone === 'match'
          ? `与 ${refRow.year} 参考分接近`
          : `距 ${refRow.year} 参考分差约 ${gapMin} 分`
      } else {
        text = `距 ${refRow.year} 参考分差约 ${gapMin}–${gapMax} 分`
      }
    } else if (studentRounded > refHi) {
      const leadMin = studentRounded - refHi
      const leadMax = studentRounded - refLo
      if (leadMin === leadMax) {
        text = leadMin <= 2 && badgeInfo.tone === 'match'
          ? `与 ${refRow.year} 参考分接近`
          : `高于 ${refRow.year} 参考分约 ${leadMin} 分`
      } else {
        text = `高于 ${refRow.year} 参考分约 ${leadMin}–${leadMax} 分`
      }
    } else {
      text = `与 ${refRow.year} 参考分接近`
    }

    return { badge: badgeInfo.badge, tone: badgeInfo.tone, text }
  }

  // Fallback when opened from rank-only result context without scoreRange
  if (explicitTier) {
    const fallbackText = {
      reach: '高于当前成绩位置，适合作为冲刺目标',
      match: '与当前成绩位置接近',
      safe: '低于当前成绩位置，有一定余量',
      provisional: '低于当前成绩位置，可作备选参考'
    }[explicitTier.tone]
    return { badge: explicitTier.badge, tone: explicitTier.tone, text: fallbackText }
  }

  const pos = identity?.position
  const bound = identity?.boundary
  const validPos = Array.isArray(pos) && pos.length === 2 && pos.every(v => Number.isFinite(Number(v)) && Number(v) > 0)
  const validBound = Array.isArray(bound) && bound.length === 2 && bound.every(v => Number.isFinite(Number(v)) && Number(v) > 0)
  if (validPos && validBound) {
    if (pos[0] > bound[1]) {
      return { badge: '偏冲刺', tone: 'reach', text: '高于当前成绩位置，适合作为冲刺目标' }
    }
    if (pos[1] < bound[0]) {
      return { badge: '偏保底', tone: 'safe', text: '低于当前成绩位置，有一定余量' }
    }
    return { badge: '偏稳妥', tone: 'match', text: '与当前成绩位置接近' }
  }

  return null
}

function buildSchoolDetail(result, identity = {}) {
  const facts = result.facts || []
  const basics = facts.filter(row => ['学校基本信息','学校档案'].includes(row.field))
  const basic = basics[0]?.value || {}
  const legacy = result.historical_school_reference || {}
  const profile = result.school_profile || {}
  const unique = rows => rows.filter((row,index) => rows.findIndex(other => other.label === row.label && other.value === row.value) === index)
  const metric = (label,value,unit = '') => value === undefined || value === null || value === '' ? null : {label,value:String(value) + unit}
  const compact = items => items.filter(Boolean)
  const factData = field => facts.find(row => row.field === field)
  const district = profile.district
    || (basic.district === '雁塔区' && legacy.district === '高新区' ? legacy.district : basic.district || legacy.district)
  const ownership = profile.ownership || basic.ownership || legacy.plan?.source
  const batch = profile.batch || basic.batch || legacy.batch || ''
  const admissionMeta = [...new Set([ownership, batch, district].filter(Boolean))].join(' · ')
  const info = [...new Set([schoolLevel(profile.level || basic.level), ownership, district,
    profile.campus || basic.campus || identity.campus || legacy.campus, batch,
    profile.school_code || basic.school_code || identity.code || legacy.code].filter(Boolean))].join(' · ')

  const admissions = new Map()
  const canonicalYears = new Set(facts.filter(row => row.field === '录取参考线' &&
    row.scope?.canonical_admission).map(row => String(row.reference_year)))
  for (const [year,score] of Object.entries(legacy.lines || {})) {
    if (!identity.historical && !canonicalYears.has(year) && Number.isFinite(score)) admissions.set(year + ':历史参考', {key:year + ':历史参考', year, label:'历史录取参考', score})
  }
  for (const fact of facts.filter(row => row.field === '录取参考线')) {
    if (!Number.isFinite(fact.value.score)) continue
    const type = fact.scope?.admission_type || '历史参考'
    const unified = type === '统招参考' || (type === '统招' && ['正常批', '普通批', '第一批次', '第二批次'].includes(fact.scope?.batch))
    const scopedHistory = fact.scope?.canonical_admission && type === '历史录取参考'
    if (identity.historical && (!(unified || scopedHistory) || fact.reference_year >= identity.year)) continue
    const key = fact.scope?.canonical_admission ? fact.id : fact.reference_year + ':' + type
    const observed = fact.value.score_range
    const validObserved = observed?.length === 2 && observed.every(Number.isFinite) && observed[0] <= observed[1]
    const score = identity.historical && validObserved && observed[0] !== observed[1] ? observed.join('–') : fact.value.score
    const entry = {key,year:fact.reference_year,label:type === '历史参考' ? '历史录取参考' : type,score}
    if (fact.scope?.canonical_admission) {
      entry.label = [fact.scope.batch, type === '统招' ? '统招参考' : type].filter(Boolean).join(' · ')
      if (Number.isSafeInteger(fact.value.rank) && fact.value.rank > 0 &&
          ['curve_derived', 'verified_actual'].includes(fact.value.rank_kind)) {
        entry.rank = formatApproxRank(fact.value.rank)
      }
    }
    const {scoreRange, fullMark} = identity
    if (identity.historical && unified && fullMark > 0 && fullMark === fact.value.full_mark &&
        scoreRange?.length === 2 && scoreRange.every(value => Number.isFinite(value) && value >= 0 && value <= fullMark)) {
      const [low, high] = validObserved ? observed : [fact.value.score, fact.value.score]
      const minGap = Math.round((Math.min(...scoreRange) - high) * 10) / 10
      const maxGap = Math.round((Math.max(...scoreRange) - low) * 10) / 10
      if (minGap > 0) entry.gap = '高于往年参考 ' + (minGap === maxGap ? minGap : minGap + '–' + maxGap) + ' 分'
      else if (maxGap < 0) entry.gap = '低于往年参考 ' + (minGap === maxGap ? -maxGap : -maxGap + '–' + -minGap) + ' 分'
      else entry.gap = minGap === 0 && maxGap === 0 ? '与往年参考分数相同' : '与往年参考分数接近'
    }
    admissions.set(key,entry)
  }
  const savedBoundary = identity.boundary
  const validBoundary = savedBoundary?.length === 2 && savedBoundary.every(rank => Number.isSafeInteger(rank) && rank > 0)
    && savedBoundary[0] <= savedBoundary[1]
  const ranks = identity.historical ? null : identity.savedResult ? (validBoundary ? savedBoundary : null) : result.school_rank_range
  const rankText = ranks?.join('–')
  const publishedPlan = facts.filter(row => row.field === '招生计划').sort((a,b) => b.reference_year - a.reference_year)[0]
  const plan = publishedPlan && publishedPlan.reference_year >= (legacy.planYear || 0) ? publishedPlan.value : legacy.plan
  const planYear = plan === publishedPlan?.value ? publishedPlan?.reference_year : legacy.planYear
  const seats = plan?.enrollment ?? plan?.plan ?? plan?.count
  const planRows = plan ? compact([
    metric('招生人数',seats,' 人'),metric('统招生',plan.unified,' 人'),metric('定向生',plan.directional,' 人'),
    metric('指标到校',plan.quotaToSchool ?? plan.quota_to_school,' 人'),metric('特色班',plan.featuredQuota ?? plan.featured_quota,' 人'),
    (plan.specialSports || plan.specialArts) && metric('特长生','体育 ' + (plan.specialSports || 0) + ' · 艺术 ' + (plan.specialArts || 0)),
    metric('其他单列',plan.otherPlan),metric('特色班说明',plan.featuredDescription),metric('体育项目',plan.sports),metric('艺术项目',plan.arts),
    (plan === legacy.plan && Number.isFinite(legacy.previousPlan) && Number.isFinite(seats)) ?
      metric('较上年', (seats - legacy.previousPlan > 0 ? '+' : '') + (seats - legacy.previousPlan) + ' 人') : null
  ]) : []
  const publishedOutcome = factData('升学表现')
  const outcome = publishedOutcome?.value || legacy.outcome
  const formatRate = value => Number.isFinite(value) ? (value <= 1 ? value * 100 : value).toFixed(1) + '%' : ''
  const outcomeRows = outcome ? compact([
    metric('一本率',formatRate(outcome.first_tier_rate ?? outcome.firstTierRate)),
    metric('600 分及以上比例',formatRate(outcome.six_hundred_rate ?? outcome.sixHundredRate)),
    metric('600 分及以上人数',outcome.high_score_count ?? outcome.highScoreCount,' 人'),
    metric('双一流／重点去向',formatRate(outcome.double_first_class_rate ?? outcome.doubleFirstClassRate)),
    metric('本科率',formatRate(outcome.undergraduate_rate ?? outcome.undergraduateRate)),
    metric('统计范围',outcome.statistical_scope)
  ]) : []
  const publishedClasses = factData('班型与培养')
  const classData = publishedClasses?.value || legacy.classes
  const classes = compact((classData?.classes || []).map(row => typeof row === 'string'
    ? metric(row,'') || {label:row,value:''}
    : row?.name && {label:row.name,value:Number.isFinite(row.count) ? row.count + ' 个班' : ''}))
  const condition = { ...basic, ...factData('就读条件')?.value }
  const conditions = compact([metric('地址',condition.address),metric('交通',condition.transport),metric('住宿',condition.boarding),
    metric('学费',condition.tuition),metric('管理',condition.management),metric('联系电话',condition.phone)])
  const tags = [...new Set([...(basic.tags || []),...(legacy.tags || [])])].filter(Boolean).join(' · ')
  const feederQuotas = (legacy.feederQuotas || []).filter(row => row[0] && Number.isFinite(row[1]) && row[1] > 0)
    .map(([name,count]) => ({name,count}))
  const hasGuardrailPayload = Boolean(
    result.calibrated_fact || result.confidence_grade || result.caliber_tags || result.safety_guardrail_warning
  )
  const confidence = hasGuardrailPayload
    ? buildConfidenceView(result, { reference_year: identity.year ? identity.year - 1 : null, admission_type: '统招' })
    : null
  const hideUnverified = Boolean(confidence?.hideScoreLine)
  const effectiveRankText = hideUnverified ? undefined : rankText
  const effectiveAdmissions = hideUnverified
    ? []
    : [...admissions.values()]
        .filter(entry => !(
          confidence?.mode === 'interval_only'
          && confidence?.caliberTags?.reference_year
          && Number(entry.year) === Number(confidence.caliberTags.reference_year)
        ))
        .sort((a,b)=>Number(b.year)-Number(a.year))
  const isProvisionalSafe = !hideUnverified && Boolean(
    identity.provisionalSafe === true
    || identity.isProvisionalSafety === true
    || confidence?.isProvisionalSafety === true
    || result.calibrated_fact?.is_provisional_safety === true
    || result.is_provisional_safety === true
  )
  const admissionRows = buildAdmissionRows(result, identity, confidence, hideUnverified)
  const matchBar = buildMatchBar(admissionRows, identity, hideUnverified, isProvisionalSafe)
  const fallbackActionTip = isProvisionalSafe ? FALLBACK_SAFE_ACTION_TIP : ''

  return {
    info,
    admissionMeta,
    overview: basic.summary,
    tags,
    rankText: effectiveRankText,
    historical: identity.historical,
    savedResult: identity.savedResult,
    admissions: effectiveAdmissions,
    admissionRows,
    matchBar,
    fallbackActionTip,
    footerDisclosures: SCHOOL_DETAIL_FOOTER_DISCLOSURES,
    confidence,
    planRows: unique(planRows),
    planYear,
    classes,
    classNote: classData?.note,
    historicalClasses: !publishedClasses && classes.length > 0,
    outcomeRows: unique(outcomeRows),
    outcomeYear: outcome?.cohort_year || outcome?.year,
    outcomeNote: outcome?.note,
    historicalOutcome: !publishedOutcome && outcomeRows.length > 0,
    conditions,
    feederQuotas,
    quotaYear: legacy.quotaYear,
    hasInfo: Boolean(info || facts.length || result.historical_school_reference || confidence?.calibrated || admissionRows.length)
  }
}

module.exports = {
  buildSchoolDetail,
  formatApproxRank,
  formatRoundedScoreText,
  SCHOOL_DETAIL_FOOTER_DISCLOSURES,
  FALLBACK_SAFE_ACTION_TIP
}
