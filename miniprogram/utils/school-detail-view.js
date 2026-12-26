const {schoolLevel} = require('./report-view')
const {buildConfidenceView} = require('./confidence-guardrails')

function buildSchoolDetail(result, identity) {
  const facts = result.facts || []
  const basics = facts.filter(row => ['学校基本信息','学校档案'].includes(row.field))
  const basic = basics[0]?.value || {}
  const legacy = result.historical_school_reference || {}
  const unique = rows => rows.filter((row,index) => rows.findIndex(other => other.label === row.label && other.value === row.value) === index)
  const metric = (label,value,unit = '') => value === undefined || value === null || value === '' ? null : {label,value:String(value) + unit}
  const compact = items => items.filter(Boolean)
  const factData = field => facts.find(row => row.field === field)
  const district = basic.district === '雁塔区' && legacy.district === '高新区' ? legacy.district : basic.district || legacy.district
  const info = [...new Set([schoolLevel(basic.level),basic.ownership,district,
    basic.campus || identity.campus || legacy.campus, basic.batch || legacy.batch,
    basic.school_code || identity.code || legacy.code].filter(Boolean))].join(' · ')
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
        entry.rank = '第 ' + fact.value.rank.toLocaleString() + ' 名'
        entry.rankNote = fact.value.rank_kind === 'curve_derived' ? '分段表推算，' : '已核实录取位次，'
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
      else entry.gap = minGap === 0 && maxGap === 0 ? '与往年参考分数相同' : '与往年参考分数有重叠'
    }
    admissions.set(key,entry)
  }
  const savedBoundary = identity.boundary
  const validBoundary = savedBoundary?.length === 2 && savedBoundary.every(rank => Number.isSafeInteger(rank) && rank > 0)
    && savedBoundary[0] <= savedBoundary[1]
  const ranks = identity.historical ? null : identity.savedResult ? (validBoundary ? savedBoundary : null) : result.school_rank_range
  const targetRanks = identity.position
  const rankText = ranks?.join('–')
  const comparison = rankText && targetRanks?.[0] > 0 ? (targetRanks[0] > ranks[1]
    ? '至少还差 ' + (targetRanks[0] - ranks[1]).toLocaleString() + ' 名'
    : targetRanks[1] <= ranks[0] ? '已达到学校参考范围' : '与学校参考范围有重叠') : ''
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
  const estimate = legacy.estimate
  const reference = !identity.historical && estimate?.range?.every(Number.isFinite) ? estimate.range.join('–') + ' 分' : ''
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
  const effectiveComparison = hideUnverified ? '' : comparison
  const effectiveAdmissions = hideUnverified
    ? []
    : [...admissions.values()]
        .filter(entry => !(
          confidence?.mode === 'interval_only'
          && confidence?.caliberTags?.reference_year
          && Number(entry.year) === Number(confidence.caliberTags.reference_year)
        ))
        .sort((a,b)=>Number(b.year)-Number(a.year))
  return {info, overview:basic.summary, tags, rankText: effectiveRankText, comparison: effectiveComparison,
    historical:identity.historical, savedResult:identity.savedResult,
    admissions: effectiveAdmissions,
    confidence,
    planRows:unique(planRows), planYear, classes, classNote:classData?.note,
    historicalClasses:!publishedClasses && classes.length > 0,
    outcomeRows:unique(outcomeRows), outcomeYear:outcome?.cohort_year || outcome?.year,
    outcomeNote:outcome?.note, historicalOutcome:!publishedOutcome && outcomeRows.length > 0,
    conditions, reference: hideUnverified ? '' : reference, referenceDate:estimate?.publishedAt, referenceNote:estimate?.note,
    feederQuotas, quotaYear:legacy.quotaYear,
    hasInfo:Boolean(info || facts.length || result.historical_school_reference || confidence?.calibrated)}
}
module.exports = {buildSchoolDetail}
