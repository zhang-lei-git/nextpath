const { buildConfidenceView, sanitizeSafetyTip, collectSafetyGuardrailWarnings } = require('./confidence-guardrails')
const { recommendationGroups } = require('./recommendations')
const { buildOrderedZones } = require('./navigation')
const {
  VIEW_LABELS,
  FOOTER_DISCLOSURES,
  roundToHundred,
  formatCleanNumber,
  formatApproxRank,
  formatApproxRankRange,
  formatPctPill,
  formatTotalRangeInt,
  resolveInclusiveTotalScore,
  resolveObservedScore,
  resolveClassLabel,
  buildSchoolRow,
  buildTargetView
} = require('./format-utils')

const CULTURAL_SUBJECTS = [
  ['chinese', '语文', 120],
  ['math', '数学', 120],
  ['english', '英语', 120],
  ['physics', '物理', 80],
  ['politics', '道德与法治', 80],
  ['history', '历史', 60]
]
const LEVELS = { '省示范': '省级示范高中', '省标准': '省级标准化高中', '普通': '其他普通高中' }

function parsePositiveNumber(value) {
  if (value === null || value === undefined || value === '') return null
  const num = Number(value)
  return Number.isFinite(num) && num > 0 ? num : null
}

function schoolLevel(level) {
  return LEVELS[level] || level || ''
}

function formatRange(range) {
  if (!range?.length || range[0] <= 0) return ''
  return range
    .map(value => String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ','))
    .filter((value, index, all) => index === 0 || value !== all[0])
    .join('–')
}

function shortExamLabel(name) {
  const clean = String(name || '本次').replace(/^初三适应性/, '').replace(/[（(]示例[）)]/g, '')
  if (clean === '模考一') return '一模'
  return clean.length > 5 ? clean.slice(-4) : clean
}

function buildRangeStrip(viewKey, scenario, forecast, observedNum) {
  if (viewKey === 'projected') {
    const outcomes = Array.isArray(forecast?.exam_outcomes) ? forecast.exam_outcomes : []
    const varOut = outcomes.find(item => item.key === 'variable')
    const steadyOut = outcomes.find(item => item.key === 'steady')
    const strongOut = outcomes.find(item => item.key === 'strong')
    const range = scenario?.total_range
    let low = null
    let mid = null
    let high = null
    if (Array.isArray(range) && range.length === 2 && Number.isFinite(Number(range[0])) && Number.isFinite(Number(range[1]))) {
      low = Math.round(Math.min(Number(range[0]), Number(range[1])))
      high = Math.round(Math.max(Number(range[0]), Number(range[1])))
      mid = Math.round((Number(range[0]) + Number(range[1])) / 2)
    } else if (varOut?.total_range && strongOut?.total_range) {
      low = Math.round(Number(varOut.total_range[0]))
      high = Math.round(Number(strongOut.total_range[1]))
      mid = steadyOut?.total_range ? Math.round((Number(steadyOut.total_range[0]) + Number(steadyOut.total_range[1])) / 2) : Math.round((low + high) / 2)
    }
    if (low === null || high === null) return null
    return {
      title: '考场发挥参考区间',
      centerTag: `中心约 ${mid} 分`,
      lowText: `保守 ${low} 分`,
      midText: `正常 ${mid} 分`,
      highText: `较好 ${high} 分`,
      low,
      mid,
      high
    }
  }
  const base = Number.isFinite(observedNum) ? Math.round(observedNum) : null
  if (base === null) return null
  const low = Math.max(0, base - 9)
  const high = base + 10
  return {
    title: '卷面分参考区间',
    centerTag: `卷面中心 ${base} 分`,
    lowText: `下沿 ${low} 分`,
    midText: `本次 ${base} 分`,
    highText: `上沿 ${high} 分`,
    low,
    mid: base,
    high
  }
}

function buildTrendCharts(historyRows, viewKey, targetBenchmark) {
  const validScoreRows = historyRows.filter(item => item.total_score !== null && item.total_score !== undefined && item.total_score !== '' && Number.isFinite(Number(item.total_score)))
  const targetMid = targetBenchmark && !targetBenchmark.hide_score
    ? parsePositiveNumber(targetBenchmark.reference_score_mid)
    : null
  const targetRankApprox = targetBenchmark && !targetBenchmark.hide_score
    ? parsePositiveNumber(targetBenchmark.reference_rank_approx)
    : null
  const targetShort = targetBenchmark?.school ? String(targetBenchmark.school).slice(0, 6) : '目标校'

  let scorePoints = []
  let scoreTargetLine = null
  if (validScoreRows.length) {
    const vals = validScoreRows.map(item => Number(item.total_score))
    const allVals = targetMid !== null ? [...vals, targetMid] : vals
    const minVal = Math.max(0, Math.floor((Math.min(...allVals) - 18) / 5) * 5)
    const maxVal = Math.ceil((Math.max(...allVals) + 18) / 5) * 5
    const span = Math.max(20, maxVal - minVal)
    scorePoints = validScoreRows.map((item, idx) => {
      const score = Number(item.total_score)
      const heightPct = Math.max(12, Math.min(94, Math.round(((score - minVal) / span) * 82 + 12)))
      return {
        label: item.label || `考试${idx + 1}`,
        shortLabel: shortExamLabel(item.label),
        exam_date: item.exam_date || '',
        total_score: score,
        scoreDisplay: String(Math.round(score)),
        heightPct,
        class_rank: item.class_rank || null,
        grade_rank: item.rank || item.grade_rank || null,
        isLatest: idx === validScoreRows.length - 1
      }
    })
    if (targetMid !== null) {
      const bottomPct = Math.max(10, Math.min(92, Math.round(((targetMid - minVal) / span) * 82 + 12)))
      scoreTargetLine = {
        bottomPct,
        label: `${targetShort}参考 ${Math.round(targetMid)} 分`
      }
    }
  }

  const rankFieldRange = viewKey === 'projected' ? 'projected_rank_range' : 'current_rank_range'
  const rankFieldCenter = viewKey === 'projected' ? 'projected_rank_center' : 'current_rank_center'
  const rankCandidates = historyRows.map((item, idx) => {
    let center = parsePositiveNumber(item[rankFieldCenter])
    if (center === null) {
      const rng = item[rankFieldRange] || item.estimated_rank_range
      const lo = Array.isArray(rng) && rng.length === 2 ? parsePositiveNumber(rng[0]) : null
      const hi = Array.isArray(rng) && rng.length === 2 ? parsePositiveNumber(rng[1]) : null
      if (lo !== null && hi !== null) {
        center = Math.round((lo + hi) / 2)
      }
    }
    const rounded = center !== null ? roundToHundred(center) : null
    return {
      label: item.label || `考试${idx + 1}`,
      shortLabel: shortExamLabel(item.label),
      rankCenter: rounded && rounded > 0 ? rounded : null,
      rankWanText: rounded && rounded > 0 ? `${(rounded / 10000).toFixed(2)}万` : '',
      isLatest: idx === historyRows.length - 1
    }
  }).filter(item => item.rankCenter !== null)

  let rankPoints = []
  let rankTargetLine = null
  if (rankCandidates.length) {
    const vals = rankCandidates.map(item => item.rankCenter)
    const minR = Math.max(500, Math.min(...vals) - 4000)
    const maxR = Math.max(...vals) + 4000
    const span = Math.max(4000, maxR - minR)
    // Smaller rank number = better = taller bar / higher dot!
    rankPoints = rankCandidates.map(item => ({
      ...item,
      heightPct: Math.max(14, Math.min(92, Math.round(((maxR - item.rankCenter) / span) * 78 + 14)))
    }))
    if (targetRankApprox && targetRankApprox >= minR && targetRankApprox <= maxR) {
      const bottomPct = Math.max(12, Math.min(92, Math.round(((maxR - targetRankApprox) / span) * 78 + 14)))
      rankTargetLine = {
        bottomPct,
        label: `${targetShort}约 ${(targetRankApprox / 10000).toFixed(2)}万名`
      }
    }
  }

  return {
    scorePoints,
    scoreTargetLine,
    rankPoints,
    rankTargetLine,
    hasRankPoints: rankPoints.length > 0,
    rankAxisNote: `越靠上名次越高（${viewKey === 'projected' ? '综合预估中心位次' : '仅看卷面分中心位次'}）`
  }
}

function buildCulturalSubjects(result, historyRows) {
  const latest = historyRows[historyRows.length - 1] || null
  const latestScores = latest?.scores || result.latest_exam?.scores || {}
  const backendSubs = Array.isArray(result.parent_analysis?.subjects) ? result.parent_analysis.subjects : []
  const peStatus = result.parent_analysis?.pe_status || (() => {
    const peScore = Number.isFinite(Number(latestScores.pe))
      ? Number(latestScores.pe)
      : (Number.isFinite(Number(result.latest_exam?.physical_score)) ? Number(result.latest_exam.physical_score) : null)
    if (peScore === null) return null
    return {
      score: Math.round(peScore * 100) / 100,
      full_mark: 60,
      is_full: peScore >= 60,
      label: peScore >= 60 ? '满分基线，日常保持' : '关注体测提分空间'
    }
  })()

  const rows = CULTURAL_SUBJECTS.flatMap(([key, displayName, fallbackMax]) => {
    const shortName = displayName === '道德与法治' ? '道法' : displayName
    const bSub = backendSubs.find(item => item.key === key || item.name === shortName || item.name === displayName)
    const fullMark = Number(bSub?.full_mark) || fallbackMax
    const rawVal = bSub?.score != null ? Number(bSub.score) : Number(latestScores[key])
    if (!Number.isFinite(rawVal) || rawVal < 0 || rawVal > fullMark) return []
    const score = Math.round(rawVal * 100) / 100
    const ratePct = Math.round((score / fullMark) * 100)
    const lost = Math.round((fullMark - score) * 10) / 10
    const prevRow = historyRows.length >= 2 ? historyRows[historyRows.length - 2] : null
    const prevVal = prevRow?.scores?.[key]
    const delta = bSub?.change != null
      ? Number(bSub.change)
      : (Number.isFinite(Number(prevVal)) ? Math.round((score - Number(prevVal)) * 10) / 10 : null)
    const recent3 = historyRows.slice(-3).map(r => r.scores?.[key]).filter(Number.isFinite)
    const isConsecutiveRise = recent3.length >= 3 && recent3[2] > recent3[1] && recent3[1] > recent3[0]

    let role = bSub?.role || ''
    let roleKey = bSub?.role_key || ''
    if (!role || !roleKey || role === '持续观察') {
      if ((delta !== null && delta <= -Math.max(5, fullMark * 0.08)) || bSub?.trend === '连续回落') {
        role = '波动预警'
        roleKey = 'watch'
      } else if (isConsecutiveRise || bSub?.trend === '连续上升') {
        role = '连续上升'
        roleKey = 'strong'
      } else if (ratePct >= 82) {
        role = '优势稳分'
        roleKey = 'strong'
      } else {
        role = '重点提分'
        roleKey = 'lever'
      }
    }

    const deltaText = bSub?.delta_text || (
      roleKey === 'watch' && delta !== null
        ? `较上次 −${Math.abs(delta)}`
        : role === '连续上升'
          ? '近3场连涨'
          : roleKey === 'strong'
            ? (delta !== null && delta > 0 ? `较上次 +${delta}` : '发挥平稳')
            : `失分 ${lost} 分`
    )
    return [{
      key,
      name: displayName,
      score,
      fullMark,
      ratePct,
      lost,
      delta,
      role,
      roleClass: roleKey === 'watch' ? 'role-watch' : roleKey === 'lever' ? 'role-lever' : 'role-strong',
      fillClass: roleKey === 'watch' ? 'fill-watch' : roleKey === 'lever' ? 'fill-lever' : 'fill-strong',
      scoreMeta: `${score} / ${fullMark}（${ratePct}%）· ${deltaText}`
    }]
  }).sort((a, b) => b.ratePct - a.ratePct || b.fullMark - a.fullMark)

  const cultureSum = rows.length ? Math.round(rows.reduce((acc, r) => acc + r.score, 0) * 100) / 100 : null
  const cultureFull = rows.length ? rows.reduce((acc, r) => acc + r.fullMark, 0) : 580

  let leverPoints = Array.isArray(result.parent_analysis?.lever_points) && result.parent_analysis.lever_points.length
    ? result.parent_analysis.lever_points
    : []
  if (!leverPoints.length && rows.length) {
    const levers = rows.filter(r => r.roleClass !== 'role-strong')
    const strongs = rows.filter(r => r.roleClass === 'role-strong')
    const built = []
    if (levers.length) {
      const top = [...levers].sort((a, b) => (a.roleClass === 'role-watch' ? -1 : 0) - (b.roleClass === 'role-watch' ? -1 : 0) || b.lost - a.lost).slice(0, 2)
      const txt = top.map(r => r.roleClass === 'role-watch' && r.delta !== null ? `${r.name}（单场回落 ${Math.abs(r.delta)} 分）` : `${r.name}（失分 ${r.lost} 分）`).join(' + ')
      built.push(`提分优先：${txt}，拿回 6–8 分即可明显上移区间。`)
    }
    if (strongs.length) {
      built.push(`稳分底盘：${strongs.slice(0, 2).map(r => r.name).join('与')}保持当前节奏，控制选填用时、守住压轴题得分率。`)
    }
    leverPoints = built
  }

  return {
    cultureBadge: cultureSum !== null ? `文化 ${cultureSum} / ${cultureFull}` : '',
    peStrip: peStatus
      ? {
          scoreText: `体育 ${peStatus.score} / ${peStatus.full_mark || 60} 分`,
          desc: peStatus.label || (peStatus.is_full ? '满分基线，日常保持' : '关注体测提分空间'),
          tag: '不计入文化排名'
        }
      : null,
    rows,
    leverPoints
  }
}

function buildTargetChapter(result, viewKey, hasDistinctViews) {
  const targetSchool = result.target_school
  const forecast = result.forecast
  if (!targetSchool || !forecast) return null
  const activeKey = viewKey === 'projected' ? 'projection' : 'current'
  const baseTarget = buildTargetView(result, activeKey, hasDistinctViews)
  if (!baseTarget) return null

  const backendBench = result.parent_analysis?.target_benchmark || null
  const side = backendBench ? (viewKey === 'projected' ? backendBench.projected : backendBench.current) : null
  const targetComp = forecast.target_comparison || {}
  const guardrailEntry = forecast.reasonable_projection?.school_guardrails?.[targetSchool]
    || forecast.current_snapshot?.school_guardrails?.[targetSchool]
    || {}
  const zone = backendBench?.commuter_zone || guardrailEntry.commuter_zone || targetComp.school_district || ''
  const nature = backendBench?.school_nature || guardrailEntry.school_nature || targetComp.school_nature || ''
  const plan2026 = backendBench?.plan_2026 || null
  const metaParts = [zone, nature, plan2026 ? `2026 招生计划 ${plan2026} 人` : ''].filter(Boolean)

  // Position scale coordinates (0..100%)
  const scenario = viewKey === 'projected' ? forecast.reasonable_projection : forecast.current_snapshot
  const observed = Number(resolveObservedScore(result))
  const range = scenario?.total_range
  let low = null
  let mid = null
  let high = null
  if (viewKey === 'projected' && Array.isArray(range) && range.length === 2 && Number.isFinite(Number(range[0]))) {
    low = Math.round(Math.min(Number(range[0]), Number(range[1])))
    high = Math.round(Math.max(Number(range[0]), Number(range[1])))
    mid = Math.round((Number(range[0]) + Number(range[1])) / 2)
  } else if (Number.isFinite(observed) && observed > 0) {
    mid = Math.round(observed)
    low = Math.max(0, mid - 9)
    high = mid + 10
  }
  const refScoreMid = !baseTarget.hideScoreLine && !backendBench?.hide_score
    ? (parsePositiveNumber(backendBench?.reference_score_mid) ?? parsePositiveNumber(targetComp.reference_score))
    : null
  const missingTargetRef = Boolean(baseTarget.hideScoreLine || backendBench?.hide_score || (refScoreMid === null && !baseTarget.refRankText?.startsWith('约')))

  let scale = null
  if (mid !== null) {
    const vals = [low, mid, high]
    if (refScoreMid !== null) vals.push(refScoreMid)
    const minS = Math.max(0, Math.floor((Math.min(...vals) - 16) / 5) * 5)
    const maxS = Math.ceil((Math.max(...vals) + 16) / 5) * 5
    const span = Math.max(20, maxS - minS)
    const toPct = v => Math.max(4, Math.min(96, Math.round(((v - minS) / span) * 92 + 4)))
    const bandLeftPct = toPct(low)
    const bandRightPct = toPct(high)
    scale = {
      bandLeftPct,
      bandWidthPct: Math.max(6, bandRightPct - bandLeftPct),
      studentPct: toPct(mid),
      studentLabel: `孩子约 ${mid} 分`,
      hasTargetLine: refScoreMid !== null,
      targetPct: refScoreMid !== null ? toPct(refScoreMid) : 50,
      targetLabel: refScoreMid !== null ? `${targetSchool.slice(0, 6)} ${baseTarget.refScoreText}` : ''
    }
  }

  const historyRows = Array.isArray(backendBench?.plan_history)
    ? backendBench.plan_history.map(row => ({
        yearLabel: `${row.year}（${row.full_mark || (row.year >= 2026 ? 640 : 820)} 分制）`,
        planText: row.plan ? `${row.plan} 人` : '—',
        scoreText: row.score_text || '—',
        rankText: row.rank_text || '—'
      }))
    : []

  const cohort = result.cohort_year || 2027
  const bridgeNote = missingTargetRef
    ? '暂缺该校近年公开参考分，正式填报建议以学校招办当年公布为准。'
    : (side?.bridge_note || (
        viewKey === 'projected'
          ? `距 ${baseTarget.refYear || 2026} 参考线中心${baseTarget.gapMain}，${baseTarget.footText}；${cohort} 届具体录取走势待当年招生计划公布后复核。`
          : `按卷面分直接对照，距 ${baseTarget.refYear || 2026} 参考线中心${baseTarget.gapMain}；${cohort} 届具体录取走势待当年招生计划公布后复核。`
      ))

  return {
    ...baseTarget,
    hideScoreLine: missingTargetRef,
    gapLabel: viewKey === 'projected' ? '综合预估差距' : '仅看卷面差距',
    metaLine: metaParts.join(' · '),
    scale,
    historyRows,
    bridgeNote
  }
}

function buildTiersChapter(result, viewKey) {
  const forecast = result.forecast
  const scenario = viewKey === 'projected' ? forecast?.reasonable_projection : forecast?.current_snapshot
  const refYear = forecast?.reference_year || 2026
  const targetSchool = result.target_school || ''
  const preferredZones = forecast?.preferred_commuter_zones || result.preferred_zones || []
  const inferredZones = forecast?.inferred_commuter_zones || []
  const pinnedOrder = buildOrderedZones(preferredZones, inferredZones)

  const rawGroups = scenario?.position_available ? recommendationGroups(scenario, false) : []
  let total = 0
  let publicCount = 0
  let privateCount = 0

  const groups = rawGroups.map(group => {
    const rows = group.schools.map(name => buildSchoolRow(name, group, refYear, { targetSchool, provisional: false }))
    const provisionalRows = group.provisionalSchools.map(name => buildSchoolRow(name, group, refYear, { targetSchool, provisional: true }))
    total += rows.length
    for (const r of rows) {
      if (r.nature === '民办') privateCount += 1
      else if (r.nature === '公办') publicCount += 1
    }
    const zoneSet = new Set([...rows, ...provisionalRows].map(r => r.zone).filter(Boolean))
    const orderedZones = [
      ...pinnedOrder.filter(z => zoneSet.has(z)),
      ...[...zoneSet].filter(z => !pinnedOrder.includes(z))
    ]
    return {
      key: group.key,
      label: group.label,
      count: rows.length,
      provisionalCount: provisionalRows.length,
      rows,
      provisionalRows,
      zones: orderedZones.length ? ['全部', ...orderedZones] : ['全部']
    }
  })

  const reachCnt = groups.find(g => g.key === 'reach')?.count || 0
  const matchCnt = groups.find(g => g.key === 'match')?.count || 0
  const safeCnt = groups.find(g => g.key === 'safe')?.count || 0
  const naturePart = (publicCount || privateCount) ? ` ｜ 公办 ${publicCount} · 民办 ${privateCount}` : ''
  const overviewText = `共 ${total} 所：冲 ${reachCnt} · 稳 ${matchCnt} · 保 ${safeCnt}${naturePart}`
  const isolatedSafetyTip = sanitizeSafetyTip(scenario?.safety_guardrail_warning || '', { grade: null, safetyAnchorEligible: false })

  return {
    viewKey,
    viewBadge: viewKey === 'projected' ? VIEW_LABELS.projected : VIEW_LABELS.current,
    positionAvailable: Boolean(scenario?.position_available),
    total,
    overviewText,
    groups,
    isolatedSafetyTip,
    discoveryMessage: scenario?.school_discovery_message || '这组成绩暂缺可换算的区域位次，冲稳保暂无法判断。',
    representativeSchools: Array.isArray(scenario?.representative_schools) ? scenario.representative_schools : []
  }
}

function buildViewPerspective(result, viewKey, hasDistinctViews, historyRows, culturalSubjects) {
  const forecast = result.forecast
  const latest = result.latest_exam
  const scenario = viewKey === 'projected' ? forecast?.reasonable_projection : forecast?.current_snapshot
  const refYear = forecast?.reference_year || 2026
  const observedStr = resolveObservedScore(result)
  const observedNum = Number(observedStr)
  const delta = result.change_summary?.comparable ? result.change_summary?.total_delta : null
  const deltaText = Number.isFinite(Number(delta)) && Number(delta) !== 0
    ? ` · 较上次 ${Number(delta) > 0 ? '+' : '−'}${Math.abs(Math.round(Number(delta) * 100) / 100)} 分`
    : ''

  const priorSchool = forecast?.position_channels?.junior_tier_prior?.canonical_school
    || result.junior_school
    || ''
  const clsLabel = resolveClassLabel(result, forecast)
  const localRankPart = latest?.grade_rank
    ? `年排第 ${latest.grade_rank} 名`
    : latest?.class_rank
      ? `班排第 ${latest.class_rank} 名`
      : latest?.district_rank
        ? `全区第 ${Number(latest.district_rank).toLocaleString()} 名`
        : ''
  const studentMeta = [priorSchool, clsLabel, localRankPart].filter(Boolean).join(' · ')

  const rankLabel = viewKey === 'projected'
    ? (forecast?.projection_basis === 'district_rank' ? '全区统考 · 城六区位次参考' : '综合预估 · 城六区位次参考')
    : '仅看卷面分 · 城六区位次参考'
  const rankValue = scenario?.position_available
    ? (formatApproxRankRange(scenario.estimated_rank_range) || '暂缺位次参考')
    : '暂缺位次参考'
  const pctPill = scenario?.position_available ? formatPctPill(scenario.estimated_percentile_range) : ''
  const fullMark = Math.round(Number(scenario?.total_full_mark || latest?.total_full_mark) || 640)
  let scoreEqPill = ''
  if (viewKey === 'projected' && scenario?.total_range?.length === 2) {
    const intRange = formatTotalRangeInt(scenario.total_range)
    if (intRange) scoreEqPill = `对应 ${refYear} 约 ${intRange} 分`
  } else if (observedStr) {
    scoreEqPill = `实考 ${observedStr} 分 · ${fullMark} 分制`
  }

  const cultureVal = culturalSubjects.rows.length
    ? Math.round(culturalSubjects.rows.reduce((s, r) => s + r.score, 0) * 100) / 100
    : null
  const peVal = culturalSubjects.peStrip ? (result.parent_analysis?.pe_status?.score ?? latest?.physical_score ?? 60) : null
  const breakdown = cultureVal !== null && peVal !== null ? `（文化 ${cultureVal} + 体育 ${peVal}）` : ''
  const footLine1 = observedStr ? `实考卷面 ${observedStr} 分${breakdown}${deltaText}` : ''

  // Strictly NO redundant system explanation in 'current' view!
  let footLine2 = ''
  if (viewKey === 'projected') {
    if (forecast?.projection_basis === 'junior_school_tier_prior') {
      const rankDesc = latest?.grade_rank
        ? `年级第 ${latest.grade_rank} 名`
        : latest?.class_rank
          ? `${clsLabel || '班级'}第 ${latest.class_rank} 名`
          : '校内位置'
      footLine2 = `依据：${priorSchool || '所在初中'}往年升学水平与${rankDesc}`
    } else if (forecast?.projection_basis === 'district_rank' && latest?.district_rank) {
      footLine2 = `依据：本次全区统考第 ${Number(latest.district_rank).toLocaleString()} 名`
    } else if (forecast?.projection_basis === 'paired_calibration') {
      footLine2 = '依据：同校同阶段往年升学水平与校内位置'
    } else {
      footLine2 = '依据：结合近期模考成绩综合预估'
    }
  }

  const target = buildTargetChapter(result, viewKey, hasDistinctViews)
  const trendCharts = buildTrendCharts(historyRows, viewKey, result.parent_analysis?.target_benchmark || (target && !target.hideScoreLine ? {
    school: target.name,
    reference_score_mid: forecast?.target_comparison?.reference_score,
    reference_rank_approx: roundToHundred(forecast?.target_comparison?.reference_rank)
  } : null))
  const tiers = buildTiersChapter(result, viewKey)

  return {
    viewKey,
    cover: {
      examDate: latest?.exam_date || '',
      examName: latest?.name || '升学分析',
      studentMeta,
      rankLabel,
      rankValue,
      pctPill,
      scoreEqPill,
      rangeStrip: buildRangeStrip(viewKey, scenario, forecast, observedNum),
      footLine1,
      footLine2
    },
    trendCharts,
    target,
    tiers
  }
}

function buildReportView(result, { trendPoints = [] } = {}) {
  const forecast = result.forecast || null
  const latest = result.latest_exam || null
  const rawHistory = Array.isArray(result.parent_analysis?.history) ? result.parent_analysis.history : []
  const trendById = Object.fromEntries((Array.isArray(trendPoints) ? trendPoints : []).map(p => [p.exam_id, p]))

  const historyRows = rawHistory.map(row => {
    const t = trendById[row.id] || {}
    return {
      ...row,
      projected_rank_range: row.projected_rank_range || t.projected_rank_range || null,
      projected_rank_center: row.projected_rank_center || t.projected_rank_center || null,
      current_rank_range: row.current_rank_range || t.current_rank_range || null,
      current_rank_center: row.current_rank_center || t.current_rank_center || null
    }
  })

  const latestTotal = result.first_screen?.score ?? historyRows[historyRows.length - 1]?.total_score ?? resolveInclusiveTotalScore(latest)
  if (!historyRows.length && Number.isFinite(Number(latestTotal)) && latestTotal != null) {
    historyRows.push({
      id: latest?.id || 'latest',
      label: latest?.name || '本次',
      exam_date: latest?.exam_date || '',
      total_score: Number(latestTotal),
      class_rank: latest?.class_rank || null,
      rank: latest?.grade_rank || null,
      full_mark: latest?.total_full_mark || 640,
      scores: latest?.scores || {},
      projected_rank_range: forecast?.reasonable_projection?.position_available ? forecast.reasonable_projection.estimated_rank_range : null,
      current_rank_range: forecast?.current_snapshot?.position_available ? forecast.current_snapshot.estimated_rank_range : null
    })
  } else if (historyRows.length && forecast) {
    const last = historyRows[historyRows.length - 1]
    if (!last.projected_rank_range && forecast.reasonable_projection?.position_available) {
      last.projected_rank_range = forecast.reasonable_projection.estimated_rank_range
    }
    if (!last.current_rank_range && forecast.current_snapshot?.position_available) {
      last.current_rank_range = forecast.current_snapshot.estimated_rank_range
    }
  }

  const culturalSubjects = buildCulturalSubjects(result, historyRows)
  const currentScenario = forecast?.current_snapshot || null
  const projScenario = forecast?.reasonable_projection || null
  const isSchoolCalibrated = ['junior_school_tier_prior', 'paired_calibration'].includes(forecast?.projection_basis)
  const hasDistinctViews = typeof forecast?.has_distinct_views === 'boolean'
    ? Boolean(forecast.has_distinct_views && currentScenario?.position_available && projScenario?.position_available)
    : Boolean(isSchoolCalibrated && currentScenario?.position_available && projScenario?.position_available)
  const defaultViewMode = (hasDistinctViews || projScenario?.position_available) ? 'projected' : 'current'

  const projectedView = buildViewPerspective(result, 'projected', hasDistinctViews, historyRows, culturalSubjects)
  const currentView = buildViewPerspective(result, 'current', hasDistinctViews, historyRows, culturalSubjects)

  // Trend insight text (never misreporting mid-way dip as continuous rise!)
  let trendInsight = result.parent_analysis?.trend_summary || ''
  if (!trendInsight) {
    const totals = historyRows.map(r => Number(r.total_score)).filter(Number.isFinite)
    if (totals.length >= 2) {
      const first = historyRows[0]
      const last = historyRows[historyRows.length - 1]
      const diff = Math.round(totals[totals.length - 1] - totals[0])
      const sign = diff > 0 ? '+' : ''
      trendInsight = `${totals.length} 场趋势：总分自${shortExamLabel(first.label)} ${Math.round(totals[0])} 分变化至${shortExamLabel(last.label)} ${totals[totals.length - 1]} 分（${sign}${diff} 分）。`
    } else if (totals.length === 1) {
      trendInsight = `本次实考 ${totals[0]} 分，继续录入后续模考即可呈现多场走势。`
    }
  }

  // Actions (Chapter 6): 3 concrete actions
  let actions = Array.isArray(result.parent_analysis?.actions) && result.parent_analysis.actions.length
    ? result.parent_analysis.actions.slice(0, 3).map((item, idx) => ({
        index: idx + 1,
        title: item.title || `行动 ${idx + 1}`,
        detail: item.text || item.detail || ''
      }))
    : []
  if (!actions.length) {
    if (culturalSubjects.rows.length) {
      const levers = culturalSubjects.rows.filter(r => r.roleClass !== 'role-strong').slice(0, 2)
      if (levers.length) {
        actions.push({
          index: actions.length + 1,
          title: '锁定 2 科提分重点',
          detail: `优先复盘${levers.map(r => r.name).join('与')}的失分题型，稳步拉升文化课总分。`
        })
      }
    }
    if (projectedView.target && !projectedView.target.hideScoreLine) {
      actions.push({
        index: actions.length + 1,
        title: '盯住目标校冲刺线',
        detail: `${projectedView.target.name} ${projectedView.target.refYear || 2026} 参考 ${projectedView.target.refScoreText}（${projectedView.target.refRankText}），持续跟踪校内位次推进。`
      })
    }
    if (!latest?.district_rank) {
      actions.push({
        index: actions.length + 1,
        title: '区统考补录全区名次',
        detail: '下一次参加区/市统考后录入全区名次，可进一步收窄预估区间。'
      })
    }
  }

  // Backward-compatible summary fields
  const totals = historyRows.map(r => Number(r.total_score)).filter(Number.isFinite)
  const delta = result.change_summary?.total_delta
  const previous = result.change_summary?.previous_exam_name
  const scoreDetail = (latestTotal != null ? `${latest?.name || '本次'} ${latestTotal} 分` : '') +
    (Number.isFinite(delta) && delta !== 0 && previous ? `，比${previous}${delta > 0 ? '高 ' : '低 '}${Math.abs(delta)} 分。` : '。')
  const forecastScore = projScenario?.total_range ? formatTotalRangeInt(projScenario.total_range) : ''
  const forecastRank = projScenario?.position_available ? formatApproxRankRange(projScenario.estimated_rank_range) : ''
  const headline = result.parent_analysis?.headline || (latestTotal != null ? `本次模考 ${latestTotal} 分` : '本次升学报告')

  const targetRaw = forecast?.target_comparison
  const targetGuardrail = targetRaw && (targetRaw.confidence_grade || targetRaw.caliber_tags || targetRaw.safety_guardrail_warning)
    ? buildConfidenceView(targetRaw, { reference_year: forecast?.reference_year || null, admission_type: '统招' })
    : null

  return {
    hasDistinctViews,
    defaultViewMode,
    views: {
      projected: projectedView,
      current: currentView
    },
    trendInsight,
    examCount: historyRows.length,
    subjectsSection: culturalSubjects,
    actions,
    footerDisclosures: FOOTER_DISCLOSURES,
    // Backward-compatible fields
    headline,
    scoreDetail,
    points: historyRows.map(row => ({
      label: shortExamLabel(row.label),
      exam_date: row.exam_date || '',
      total_score: row.total_score,
      grade_rank: row.rank || row.grade_rank || null,
      class_rank: row.class_rank || null,
      full_mark: row.full_mark
    })),
    fullMark: historyRows[historyRows.length - 1]?.full_mark || latest?.total_full_mark || 0,
    forecastScore,
    forecastRank,
    forecastNote: projectedView.cover.footLine2 || forecast?.position_note || '',
    radar: culturalSubjects.rows,
    targetGuardrail,
    safetyGuardrailWarning: projectedView.tiers.isolatedSafetyTip,
    safetyGuardrailWarnings: collectSafetyGuardrailWarnings(forecast),
    softSafetyTip: projectedView.tiers.isolatedSafetyTip
  }
}

module.exports = { buildReportView, resolveInclusiveTotalScore, schoolLevel }
