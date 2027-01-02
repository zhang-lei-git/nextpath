const { withShare } = require('../../utils/share')
const { signedIn, startEntry } = require('../../utils/onboarding')
const { request, track } = require('../../utils/request')
const { admissionRegion } = require('../../utils/navigation')
const { buildHomeSample, formatRange, estimateRank, examLabel } = require('../../utils/home-sample')
const { recommendationGroups, openRecommendations, openHistoricalSchools, openResultSchool } = require('../../utils/recommendations')
const { buildConfidenceView } = require('../../utils/confidence-guardrails')

const MAX_HOME_TIER_SCHOOLS = 5

const HOME_FOOTER_DISCLOSURES = [
  '1. 「综合预估」结合公开校际升学水平与校内位置综合估算，「仅看卷面分」直接按本次卷面分对照 2026 年城六区一分一段表。',
  '2. 西安城六区不公布单校官方统招线，分数整理自多渠道公开录取信息；2025（820 制）与 2026（640 制）跨年对比以全区位次为准。'
]

function roundToHundred(value) {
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

function formatHeaderSchool(dashboard, forecast) {
  if (!dashboard?.profile_complete) return '完善孩子档案'
  const school = forecast?.position_channels?.junior_tier_prior?.canonical_school
    || dashboard.junior_school
    || ''
  const cls = resolveClassLabel(dashboard, forecast)
  if (school && cls) return `${school} · ${cls}`
  return school || '完善孩子档案'
}

function formatDeltaBadge(change) {
  if (!change?.comparable || change.total_delta == null || !Number.isFinite(Number(change.total_delta))) {
    return { text: '', cls: '' }
  }
  const delta = Math.round(Number(change.total_delta) * 100) / 100
  if (delta > 0) return { text: `较上次 +${delta}`, cls: 'delta-up' }
  if (delta < 0) return { text: `较上次 -${Math.abs(delta)}`, cls: 'delta-down' }
  return { text: '较上次持平', cls: 'delta-flat' }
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
        if (loR === hiR) return `${Math.round(lo * 10) / 10}–${Math.round(hi * 10) / 10} 分`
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

function buildSchoolRow(name, group, fallbackYear) {
  const guardrail = group.guardrails?.[name] || group.fit?.[name] || {}
  const view = buildConfidenceView(guardrail, { reference_year: fallbackYear || null, admission_type: '统招' })
  const hideScore = Boolean(view?.hideScoreLine || guardrail.confidence_grade === 'D_low_lead' || guardrail.ranking_excluded)
  const isCGrade = view?.grade === 'C_medium' || view?.mode === 'interval_only'
  const district = guardrail.commuter_zone || guardrail.district || ''
  const nature = guardrail.school_nature || guardrail.ownership || ''
  const areaText = [district, nature].filter(Boolean).join(' · ')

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

  return { name, areaText, scoreText, rankText }
}

function buildHeroView(dashboard, activeCard, hasDistinctViews) {
  const forecast = dashboard?.forecast
  const latest = dashboard?.latest_exam
  const scenario = activeCard?.scenario || null
  const activeKey = activeCard?.key || 'current'
  const refYear = forecast?.reference_year || 2026
  const observedScore = resolveObservedScore(dashboard)
  const delta = formatDeltaBadge(dashboard?.change_summary)

  let eyebrow = '全区参考位置'
  if (activeKey === 'projection') {
    if (forecast?.projection_basis === 'district_rank') eyebrow = '全区统考定位位置'
    else eyebrow = '全区综合预估位置'
  } else if (hasDistinctViews) {
    eyebrow = '全区卷面参考位置'
  } else {
    eyebrow = '全区卷面参考位置'
  }

  const rankDisplay = scenario?.position_available
    ? (formatApproxRankRange(scenario.estimated_rank_range) || '暂缺全区位次估算')
    : '暂缺全区位次估算'
  const pctPill = scenario?.position_available ? formatPctPill(scenario.estimated_percentile_range) : ''

  let equivText = ''
  if (activeKey === 'current') {
    const fm = Number(scenario?.total_full_mark || latest?.total_full_mark) || 640
    equivText = `按 ${refYear} 年 ${Math.round(fm)} 分制直算`
  } else if (scenario?.total_range?.length === 2) {
    const lo = Math.round(Number(scenario.total_range[0]))
    const hi = Math.round(Number(scenario.total_range[1]))
    if (Number.isFinite(lo) && Number.isFinite(hi)) {
      equivText = lo === hi ? `对应 ${refYear} 约 ${lo} 分` : `对应 ${refYear} 约 ${lo}–${hi} 分`
    }
  }

  const examName = latest?.name || '本次考试'
  let localRankPart = ''
  if (latest?.grade_rank) localRankPart = ` · 年排第 ${latest.grade_rank} 名`
  else if (latest?.class_rank) localRankPart = ` · 班排第 ${latest.class_rank} 名`
  else if (latest?.district_rank) localRankPart = ` · 全区第 ${Number(latest.district_rank).toLocaleString()} 名`
  const basisLine1Left = `${examName} 实考 ${observedScore} 分${localRankPart}`

  let basisLine2 = ''
  if (activeKey === 'current') {
    basisLine2 = observedScore ? `依据：仅按本次 ${observedScore} 卷面分直算` : '依据：按本次卷面成绩直算'
  } else if (forecast?.projection_basis === 'junior_school_tier_prior') {
    const schoolShort = forecast?.position_channels?.junior_tier_prior?.canonical_school || dashboard?.junior_school || '本校'
    const cls = resolveClassLabel(dashboard, forecast)
    const rankDetail = latest?.grade_rank
      ? `年级第 ${latest.grade_rank} 名`
      : latest?.class_rank
        ? `${cls || '班级'}第 ${latest.class_rank} 名`
        : '校内位置'
    basisLine2 = `依据：${schoolShort}升学水平与${rankDetail}`
  } else if (forecast?.projection_basis === 'district_rank' && latest?.district_rank) {
    basisLine2 = `依据：本次全区统考第 ${Number(latest.district_rank).toLocaleString()} 名直算`
  } else if (forecast?.projection_basis === 'paired_calibration') {
    basisLine2 = '依据：同校同阶段历史配对与校内位置'
  } else {
    basisLine2 = '依据：结合近期模考成绩综合估算'
  }

  return {
    eyebrow,
    rankDisplay,
    pctPill,
    equivText,
    basisLine1Left,
    deltaText: delta.text,
    deltaClass: delta.cls,
    basisLine2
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
      gapLabel: activeKey === 'projection' ? '当前综合差距' : '当前卷面差距',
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

  const isProjection = activeKey === 'projection'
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
    gapLabel: isProjection ? '当前综合差距' : '当前卷面差距',
    gapMain,
    gapMainClass,
    gapSub,
    footText
  }
}

function resolveDefaultTier(groups, preferredTier = '') {
  if (!Array.isArray(groups) || !groups.length) return 'match'
  if (preferredTier) {
    const kept = groups.find(item => item.key === preferredTier)
    if (kept && (kept.count > 0 || kept.provisionalCount > 0)) return kept.key
  }
  const matchGroup = groups.find(item => item.key === 'match')
  if (matchGroup && matchGroup.count > 0) return 'match'
  const firstNonEmpty = groups.find(item => item.count > 0)
  if (firstNonEmpty) return firstNonEmpty.key
  const firstProvisional = groups.find(item => item.provisionalCount > 0)
  if (firstProvisional) return firstProvisional.key
  return 'match'
}

function resolveActiveCard(cards, viewMode) {
  if (!Array.isArray(cards) || !cards.length) return null
  return cards.find(item => item.key === viewMode) || cards[0]
}

function resolveActiveTierGroup(card, tierKey) {
  if (!card || !Array.isArray(card.groups) || !card.groups.length) return null
  return card.groups.find(item => item.key === tierKey) || card.groups[0]
}

Page(withShare({
  data: {
    guest: false,
    sample: null,
    playing: true,
    dashboard: null,
    home: null,
    viewMode: 'current',
    activeTier: 'match',
    showDataNote: false,
    loading: true,
    loadError: false
  },

  onLoad(options = {}) {
    // 示例卡数据取自示例数据文件；示例报告页使用同一份。
    this.setData({ sample: buildHomeSample(require('../../utils/guest-example'), recommendationGroups) })
  },

  onShow() {
    this.visible = true
    this.setData({ playing: true })
    this.loadDashboard()
  },

  async loadDashboard() {
    clearTimeout(this.pollTimer)
    const ticket = (this.loadTicket || 0) + 1
    this.loadTicket = ticket
    if (!signedIn()) {
      this.viewTracked = false
      this.setData({ guest: true, dashboard: null, home: null, loading: false, loadError: false, loadErrorText: '' })
      return
    }
    this.setData({ guest: false, loading: true, loadError: false })
    try {
      const dashboard = await request({ path: '/dashboard', retryRead: true })
      if (ticket !== this.loadTicket) return
      if (!dashboard || typeof dashboard.profile_complete !== 'boolean') throw new Error('首页数据暂时无法读取')
      const home = this.buildHomeView(dashboard)
      this.setData({
        dashboard,
        home,
        viewMode: home.defaultViewMode,
        activeTier: home.defaultTier,
        loadError: false,
        loadErrorText: ''
      })
      if (dashboard.forecast && !this.viewTracked) {
        track('result_view')
        this.viewTracked = true
      }
      if (this.visible && ['pending', 'running'].includes(dashboard.latest_exam?.analysis_status)) {
        this.pollTimer = setTimeout(() => this.loadDashboard(), 2500)
      }
    } catch (error) {
      if (ticket === this.loadTicket && error.status !== 401) {
        const loadErrorText = error.retryable
          ? '暂时没有连接上，请重试。'
          : '暂时无法更新升学信息，请重试。'
        this.setData({ loadError: true, loadErrorText })
      }
    } finally {
      if (ticket === this.loadTicket) this.setData({ loading: false })
    }
  },

  buildHomeView(dashboard) {
    const forecast = dashboard.forecast
    const latest = dashboard.latest_exam
    const available = forecast?.prediction_level !== 'unavailable'
    const current = available ? forecast?.current_snapshot || null : null
    const projection = available ? forecast?.reasonable_projection || null : null
    const refYear = forecast?.reference_year || 2026
    const observed = resolveObservedScore(dashboard)
    const isSchoolCalibrated = forecast?.projection_basis === 'junior_school_tier_prior'
      || forecast?.projection_basis === 'paired_calibration'
    const hasDistinctViews = typeof forecast?.has_distinct_views === 'boolean'
      ? forecast.has_distinct_views
      : Boolean(isSchoolCalibrated && current?.position_available && projection?.position_available)
    const useDualPerspectiveLabels = Boolean(isSchoolCalibrated || hasDistinctViews)

    const cards = [
      {
        key: 'current',
        title: useDualPerspectiveLabels ? '仅看卷面分' : '按现在的成绩看',
        label: examLabel(latest?.name),
        score: observed,
        scenario: current
      },
      {
        key: 'projection',
        title: useDualPerspectiveLabels ? '综合预估' : '按中考预估看',
        label: useDualPerspectiveLabels ? '综合预估' : '预计中考',
        score: formatRange(projection?.total_range) || observed,
        scenario: projection
      }
    ].filter(card => card.key === 'current' ? latest : card.scenario?.position_available || card.score !== '')
      .map(card => {
        const fullGroups = card.scenario?.position_available ? recommendationGroups(card.scenario, false) : []
        const groups = fullGroups.map(group => {
          const shownSchools = group.schools.slice(0, MAX_HOME_TIER_SCHOOLS)
          const shownProvisional = group.provisionalSchools.slice(0, MAX_HOME_TIER_SCHOOLS)
          const remainingCount = Math.max(0, group.count - shownSchools.length)
          return {
            ...group,
            schools: shownSchools,
            provisionalSchools: shownProvisional,
            rows: shownSchools.map(name => buildSchoolRow(name, group, refYear)),
            provisionalRows: shownProvisional.map(name => buildSchoolRow(name, group, refYear)),
            remainingCount
          }
        })
        return {
          ...card,
          groups,
          fullList: Boolean(card.scenario?.school_candidates),
          count: groups.reduce((total, item) => total + item.count, 0),
          rank: estimateRank(card.scenario)
        }
      })

    const hasProjectionCard = cards.some(card => card.key === 'projection')
    const hasCurrentCard = cards.some(card => card.key === 'current')
    const distinctReady = Boolean(hasDistinctViews && hasProjectionCard && hasCurrentCard)
    const defaultViewMode = distinctReady && hasProjectionCard
      ? 'projection'
      : (hasCurrentCard ? 'current' : 'projection')
    const activeCard = resolveActiveCard(cards, defaultViewMode)
    const defaultTier = resolveDefaultTier(activeCard?.groups || [])
    const activeTierGroup = resolveActiveTierGroup(activeCard, defaultTier)

    const hero = activeCard ? buildHeroView(dashboard, activeCard, distinctReady) : null
    const target = buildTargetView(dashboard, activeCard?.key || defaultViewMode, distinctReady)

    return {
      headerSchool: formatHeaderSchool(dashboard, forecast),
      headerSub: `${dashboard.cohort_year || 2027} 届 · ${dashboard.admission_region || '西安城六区'}`,
      cards,
      activeCard,
      activeTierGroup,
      defaultViewMode,
      defaultTier,
      hasDistinctViews: distinctReady,
      isSchoolCalibrated,
      current,
      projection,
      hero,
      hasTarget: Boolean(dashboard.target_school),
      target,
      footerDisclosures: HOME_FOOTER_DISCLOSURES
    }
  },

  switchView(event) {
    const mode = event.currentTarget.dataset.mode
    const home = this.data.home
    const dashboard = this.data.dashboard
    if (!home || !home.hasDistinctViews || !['projection', 'current'].includes(mode)) return
    const activeCard = resolveActiveCard(home.cards, mode)
    if (!activeCard) return
    const nextTier = resolveDefaultTier(activeCard.groups, this.data.activeTier)
    const activeTierGroup = resolveActiveTierGroup(activeCard, nextTier)
    const hero = buildHeroView(dashboard, activeCard, home.hasDistinctViews)
    const target = buildTargetView(dashboard, mode, home.hasDistinctViews)
    this.setData({
      viewMode: mode,
      activeTier: nextTier,
      'home.activeCard': activeCard,
      'home.activeTierGroup': activeTierGroup,
      'home.hero': hero,
      'home.target': target
    })
  },

  switchTier(event) {
    const tier = event.currentTarget.dataset.tier
    const activeCard = this.data.home?.activeCard
    if (!activeCard || !['reach', 'match', 'safe'].includes(tier)) return
    const activeTierGroup = resolveActiveTierGroup(activeCard, tier)
    if (!activeTierGroup) return
    this.setData({
      activeTier: tier,
      'home.activeTierGroup': activeTierGroup
    })
  },

  toggleDataNote() {
    this.setData({ showDataNote: !this.data.showDataNote })
  },

  retry() { this.loadDashboard() },
  // 页面不可见时暂停示例动画，返回后接着播放。
  onHide() { this.visible = false; clearTimeout(this.pollTimer); this.setData({ playing: false }) },
  onUnload() { this.onHide(); this.loadTicket = (this.loadTicket || 0) + 1 },
  async retryAnalysis() {
    if (this.data.retrying) return
    this.setData({ retrying: true })
    try {
      await request({ path: `/exams/${this.data.dashboard.latest_exam.id}/retry`, method: 'POST' })
      await this.loadDashboard()
    } catch (_) {
      wx.showToast({ title: '暂时无法重试，请稍后再试', icon: 'none' })
    } finally {
      this.setData({ retrying: false })
    }
  },
  goToEntry() { return startEntry() },
  openExample() { wx.navigateTo({ url: '/pages/analysis/index?example=1' }) },
  goToAnalysis() {
    const id = this.data.dashboard?.latest_exam?.id
    wx.navigateTo({ url: '/pages/analysis/index' + (id ? '?exam_id=' + encodeURIComponent(id) : '') })
  },
  changeTarget() {
    wx.navigateTo({ url: '/pages/profile/index' })
  },
  openTarget() {
    const { target_school, cohort_year, admission_region, forecast } = this.data.dashboard
    const target = forecast?.target_comparison
    const boundary = target && target.school === target_school ? target.school_rank_range : null
    const useProjectionScenario = this.data.home?.hasDistinctViews
      ? this.data.viewMode !== 'current'
      : Boolean(this.data.home?.isSchoolCalibrated)
    const scenario = useProjectionScenario
      ? (forecast?.reasonable_projection || forecast?.current_snapshot)
      : forecast?.current_snapshot
    openResultSchool({
      name: target_school,
      year: cohort_year,
      region: admission_region,
      scenario,
      boundary,
      historical: !boundary
    })
  },
  openSchool(event) {
    const { cohort_year: year, admission_region: region } = this.data.dashboard
    const key = event.currentTarget.dataset.scenario || this.data.viewMode
    const scenario = key === 'projection' ? this.data.home?.projection : this.data.home?.current
    const name = event.currentTarget.dataset.name
    openResultSchool({ name, year, region, scenario, boundary: scenario?.school_fit?.[name]?.rank_range })
  },
  goSchools(event) {
    const key = event.currentTarget.dataset.scenario || this.data.viewMode
    const home = this.data.home
    const card = home.cards?.find(item => item.key === key)
    const scenario = card?.scenario || home[key]
    const { cohort_year: year, admission_region: region, forecast, preferred_zones: profileZones } = this.data.dashboard
    openRecommendations(scenario, {
      region,
      year,
      title: card?.title,
      label: card?.label,
      score: card?.score,
      preferredZones: forecast?.preferred_commuter_zones || profileZones || [],
      inferredZones: forecast?.inferred_commuter_zones || []
    })
  },
  goTierSchools(event) {
    const key = event.currentTarget.dataset.scenario || this.data.viewMode
    const tier = event.currentTarget.dataset.tier || this.data.activeTier
    const home = this.data.home
    const card = home.cards?.find(item => item.key === key)
    const scenario = card?.scenario || home[key]
    const { cohort_year: year, admission_region: region, forecast, preferred_zones: profileZones } = this.data.dashboard
    openRecommendations(scenario, {
      region,
      year,
      title: card?.title,
      label: card?.label,
      score: card?.score,
      initialTier: tier,
      preferredZones: forecast?.preferred_commuter_zones || profileZones || [],
      inferredZones: forecast?.inferred_commuter_zones || []
    })
  },
  findSchools() {
    const { cohort_year: year, admission_region: region } = this.data.dashboard || { cohort_year: 2027, admission_region: '西安城六区' }
    wx.navigateTo({ url: `/pages/schools/index?year=${year}&region=${encodeURIComponent(admissionRegion(region))}&browse=1` })
  },
  findHistoricalSchools(event) {
    const key = event.currentTarget.dataset.scenario || this.data.viewMode
    const card = this.data.home.cards.find(item => item.key === key) || this.data.home.activeCard
    if (!card) return
    const { cohort_year: year, admission_region: region } = this.data.dashboard
    openHistoricalSchools({ region, year, scenario: card.scenario, score: card.key === 'current' ? card.score : null })
  },
  goToScores() { wx.redirectTo({ url: '/pages/scores/index' }) },
  showProfile() {
    if (this.data.dashboard?.profile_complete) wx.redirectTo({ url: '/pages/profile/index' })
    else wx.navigateTo({ url: '/pages/profile/index' })
  }
}))
