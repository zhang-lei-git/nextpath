const { admissionRegion } = require('./navigation')
const { PROVISIONAL_SAFETY_LABEL, formatCompactReference, sanitizeSafetyTip } = require('./confidence-guardrails')

const TIERS = [['reach', '冲'], ['match', '稳'], ['safe', '保']]
const pendingLists = new Map()
let nextList = 0
function clearRecommendations() { pendingLists.clear() }

function takeRecommendations(id) {
  const payload = pendingLists.get(id)
  pendingLists.delete(id)
  return payload
}

function recommendationGroups(scenario, preview = false) {
  const candidates = scenario?.school_candidates || scenario?.school_tiers || {}
  const seen = new Set()
  const groups = TIERS.map(([key, label]) => {
    const schools = (Array.isArray(candidates[key]) ? candidates[key] : []).filter(name => {
      if (!name || seen.has(name)) return false
      const g = scenario?.school_guardrails?.[name] || scenario?.school_fit?.[name]
      if (g?.confidence_grade === 'D_low_lead' || g?.ranking_excluded === true) return false
      seen.add(name)
      return true
    })
    const fit = Object.fromEntries(schools.filter(name => scenario?.school_fit?.[name]).map(name => [name, scenario.school_fit[name]]))
    const guardrails = Object.fromEntries(schools.map(name => {
      const item = scenario?.school_guardrails?.[name] || scenario?.school_fit?.[name]
      return item ? [name, item] : null
    }).filter(Boolean))
    const schoolRefs = Object.fromEntries(schools.map(name => {
      const text = formatCompactReference(guardrails[name])
      return text ? [name, text] : null
    }).filter(Boolean))

    // Strict count isolation: when formal safe count == 0, keep `schools` and `count` strictly at 0,
    // and expose active C_medium fallback schools separately as `provisionalSchools` / `provisionalCount`.
    let provisionalSchools = []
    let provisionalLabel = ''
    if (key === 'safe' && schools.length === 0 && Array.isArray(scenario?.fallback_safe_schools)) {
      const provisionalSeen = new Set()
      for (const rawEntry of scenario.fallback_safe_schools) {
        const name = typeof rawEntry === 'string' ? rawEntry : rawEntry?.school
        if (!name || seen.has(name) || provisionalSeen.has(name)) continue
        const rawGuardrail = scenario?.school_guardrails?.[name]
          || (typeof rawEntry === 'object' ? rawEntry : null)
          || scenario?.school_fit?.[name]
        if (rawGuardrail?.confidence_grade === 'D_low_lead' || rawGuardrail?.ranking_excluded === true) continue
        provisionalSeen.add(name)
        provisionalSchools.push(name)
        if (scenario?.school_fit?.[name]) fit[name] = scenario.school_fit[name]
        const mergedGuardrail = {
          ...(rawGuardrail || {}),
          safety_anchor_eligible: false,
          is_provisional_safety: true,
          provisional_safety_label: rawGuardrail?.provisional_safety_label || PROVISIONAL_SAFETY_LABEL
        }
        guardrails[name] = mergedGuardrail
        const refText = formatCompactReference(mergedGuardrail)
        if (refText) schoolRefs[name] = refText
      }
      if (provisionalSchools.length) {
        provisionalLabel = PROVISIONAL_SAFETY_LABEL
      }
    }

    return {
      key,
      label,
      count: schools.length,
      schools,
      provisionalCount: provisionalSchools.length,
      provisionalSchools,
      provisionalLabel,
      fit,
      guardrails,
      schoolRefs
    }
  })
  if (!preview) return groups
  return groups.map(group => ({
    ...group,
    schools: group.schools.slice(0, group.count * 5 >= seen.size * 2 ? 3 : 2),
    provisionalSchools: group.provisionalSchools.slice(0, 2)
  }))
}

function openRecommendations(scenario, context) {
  const {
    title = '',
    label = '',
    score = '',
    region,
    year,
    example = false,
    initialTier = '',
    preferredZones = [],
    inferredZones = []
  } = context
  const range = scenario?.estimated_rank_range
  const interval = range?.[0] > 0 && range[1] >= range[0]
    ? `&rank_low=${range[0]}&rank_high=${range[1]}&rank=${Math.round((range[0] + range[1]) / 2)}` : ''
  const groups = recommendationGroups(scenario)
  const hasAnySchools = groups.some(group => group.schools.length > 0 || (group.provisionalSchools && group.provisionalSchools.length > 0))
  const url = `/pages/schools/index?year=${year || 2027}&region=${encodeURIComponent(admissionRegion(region))}${interval}`
  if (!hasAnySchools && !title) return wx.navigateTo({ url })
  const payload = {
    groups,
    title: example ? '示例 · ' + title : title,
    label,
    score,
    initialTier,
    preferredZones: Array.isArray(preferredZones) ? preferredZones : [],
    inferredZones: Array.isArray(inferredZones) ? inferredZones : [],
    totalRange: Array.isArray(scenario?.total_range) && scenario.total_range.length === 2 ? scenario.total_range : null,
    fullMark: Number.isFinite(Number(scenario?.total_full_mark)) && Number(scenario.total_full_mark) > 0 ? Number(scenario.total_full_mark) : null,
    example,
    safetyGuardrailWarning: sanitizeSafetyTip(scenario?.safety_guardrail_warning || '', { grade: null, safetyAnchorEligible: false }),
    safetyInterceptedSchools: scenario?.safety_intercepted_schools || [],
    fallbackSafeSchools: scenario?.fallback_safe_schools || [],
    excludedUnverifiedSchools: scenario?.excluded_unverified_schools || []
  }
  const id = String(++nextList)
  pendingLists.set(id, payload)
  if (pendingLists.size > 8) pendingLists.delete(pendingLists.keys().next().value)
  // Pair each list with its navigation without putting school data in the URL.
  wx.navigateTo({
    url: url + '&recommendation=1&list_id=' + id,
    success(result) {
      result.eventChannel?.emit('recommendations', payload)
    },
    fail() { pendingLists.delete(id) }
  })
}

function openHistoricalSchools(context) {
  const { region, year, scenario, score } = context
  const fullMark = scenario?.total_full_mark
  const observed = typeof score === 'string' ? (score.trim() ? Number(score) : NaN) : score
  const range = Number.isFinite(observed) ? [observed, observed] : scenario?.total_range
  const comparison = fullMark > 0 && range?.length === 2 && range.every(Number.isFinite)
    ? `&score_range=${range.join(',')}&full_mark=${fullMark}` : ''
  wx.navigateTo({
    url: `/pages/schools/index?year=${year || 2027}&region=${encodeURIComponent(admissionRegion(region))}&browse=1&historical=1${comparison}`
  })
}

function inferTierFromScenario(scenario, name) {
  if (!scenario || !name) return { tier: '', provisionalSafe: false }
  const candidates = scenario.school_candidates || scenario.school_tiers || {}
  for (const key of ['reach', 'match', 'safe']) {
    if (Array.isArray(candidates[key]) && candidates[key].includes(name)) {
      return { tier: key, provisionalSafe: false }
    }
  }
  const formalSafe = Array.isArray(candidates.safe) ? candidates.safe : []
  if (formalSafe.length === 0 && Array.isArray(scenario.fallback_safe_schools)) {
    const matched = scenario.fallback_safe_schools.some(entry => (typeof entry === 'string' ? entry : entry?.school) === name)
    if (matched) return { tier: 'safe', provisionalSafe: true }
  }
  return { tier: '', provisionalSafe: false }
}

function openResultSchool({ name, region, year, code, campus, scenario, boundary, historical = false, fitTier = '', tier = '', scoreRange = null, fullMark = null, provisionalSafe = false }) {
  if (!name) return
  const params = [`name=${encodeURIComponent(name)}`, `region=${encodeURIComponent(admissionRegion(region))}`, `year=${year || 2027}`]
  if (code) params.push('code=' + encodeURIComponent(code))
  if (campus) params.push('campus=' + encodeURIComponent(campus))
  const resolvedScoreRange = Array.isArray(scoreRange) && scoreRange.length === 2 && scoreRange.every(Number.isFinite)
    ? scoreRange
    : (Array.isArray(scenario?.total_range) && scenario.total_range.length === 2 && scenario.total_range.every(Number.isFinite)
      ? scenario.total_range
      : null)
  const resolvedFullMark = Number.isFinite(Number(fullMark)) && Number(fullMark) > 0
    ? Number(fullMark)
    : (Number.isFinite(Number(scenario?.total_full_mark)) && Number(scenario.total_full_mark) > 0 ? Number(scenario.total_full_mark) : null)
  const inferred = inferTierFromScenario(scenario, name)
  const resolvedFitTier = fitTier || tier || inferred.tier
  const resolvedProvisionalSafe = Boolean(provisionalSafe || inferred.provisionalSafe)
  if (historical) params.push('historical=1')
  else {
    params.push('saved_result=1')
    const position = scenario?.estimated_rank_range
    if (scenario?.position_available && position?.[0] > 0) params.push('position=' + position.join(','))
    if (boundary?.[0] > 0 && boundary[1] >= boundary[0]) params.push('boundary=' + boundary.join(','))
  }
  if (resolvedScoreRange) params.push('score_range=' + resolvedScoreRange.join(','))
  if (resolvedFullMark) params.push('full_mark=' + resolvedFullMark)
  if (resolvedFitTier) params.push('fit_tier=' + encodeURIComponent(resolvedFitTier))
  if (resolvedProvisionalSafe) params.push('provisional_safe=1')
  wx.navigateTo({url: '/pages/school-detail/index?' + params.join('&')})
}

module.exports = { recommendationGroups, openRecommendations, openHistoricalSchools, openResultSchool, takeRecommendations, clearRecommendations }
