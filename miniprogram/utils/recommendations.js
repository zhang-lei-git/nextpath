const { admissionRegion } = require('./navigation')

const TIERS = [['reach', '冲'], ['match', '稳'], ['safe', '保']]

function recommendationGroups(scenario, preview = false) {
  const candidates = scenario?.school_candidates || scenario?.school_tiers || {}
  const seen = new Set()
  const groups = TIERS.map(([key, label]) => {
    const schools = (Array.isArray(candidates[key]) ? candidates[key] : []).filter(name => {
      if (!name || seen.has(name)) return false
      seen.add(name)
      return true
    })
    const fit = Object.fromEntries(schools.filter(name => scenario?.school_fit?.[name]).map(name => [name, scenario.school_fit[name]]))
    return { key, label, count: schools.length, schools, fit }
  })
  if (!preview) return groups
  return groups.map(group => ({
    ...group, schools: group.schools.slice(0, group.count * 5 >= seen.size * 2 ? 3 : 2)
  }))
}

function openRecommendations(scenario, context) {
  const { title = '', label = '', score = '', region, year } = context
  const range = scenario?.estimated_rank_range
  const interval = range?.[0] > 0 && range[1] >= range[0]
    ? `&rank_low=${range[0]}&rank_high=${range[1]}&rank=${Math.round((range[0] + range[1]) / 2)}` : ''
  const groups = recommendationGroups(scenario)
  const names = groups.flatMap(group => group.schools)
  const url = `/pages/schools/index?year=${year || 2027}&region=${encodeURIComponent(admissionRegion(region))}${interval}`
  if (!names.length && !title) return wx.navigateTo({ url })
  // Event channels avoid long URL payloads and keep results bound to this navigation.
  wx.navigateTo({
    url: url + '&recommendation=1',
    success(result) {
      result.eventChannel.emit('recommendations', { groups, title, label, score })
    }
  })
}

function openHistoricalSchools(context) {
  const { region, year, scenario, score } = context
  const fullMark = scenario?.total_full_mark
  const range = score != null ? [score, score] : scenario?.total_range
  const comparison = fullMark > 0 && range?.length === 2 && range.every(Number.isFinite)
    ? `&score_range=${range.join(',')}&full_mark=${fullMark}` : ''
  wx.navigateTo({
    url: `/pages/schools/index?year=${year || 2027}&region=${encodeURIComponent(admissionRegion(region))}&browse=1&historical=1${comparison}`
  })
}

module.exports = { recommendationGroups, openRecommendations, openHistoricalSchools }
