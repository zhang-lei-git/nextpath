const { buildConfidenceView, collectSafetyGuardrailWarnings } = require('./confidence-guardrails')

const subjects = [
  ['chinese', '语文', 120], ['math', '数学', 120], ['english', '英语', 120],
  ['physics', '物理', 80], ['history', '历史', 60], ['politics', '道法', 80]
]
const levels = {'省示范':'省级示范高中', '省标准':'省级标准化高中', '普通':'其他普通高中'}

function schoolLevel(level) { return levels[level] || level || '' }

function formatRange(range) {
  if (!range?.length || range[0] <= 0) return ''
  return range.map(value => String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ',')).filter((value, index, all) => index === 0 || value !== all[0]).join('–')
}

function toFiniteNumber(value) {
  if (value === null || value === undefined || value === '') return null
  const num = Number(value)
  return Number.isFinite(num) ? num : null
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

function median(values) {
  const sorted = [...values].sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  return !sorted.length ? null : sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
}

function buildReportView(result) {
  const exams = result.parent_analysis?.history || []
  const latest = exams[exams.length - 1]
  const classRanks = exams.filter(row => row.class_rank).length
  const gradeRanks = exams.filter(row => row.rank).length
  const rankScope = gradeRanks >= 2 || (gradeRanks && classRanks < 2) || (!exams.length && result.latest_exam?.grade_rank) ? 'grade' : 'class'
  const points = exams.map(row => ({
    label: row.label === '模考一' ? '一模' : row.label,
    exam_date: row.exam_date || '',
    total_score: row.total_score,
    grade_rank: row.rank,
    class_rank: row.class_rank,
    full_mark: row.full_mark
  }))
  const totals = points.map(row => row.total_score).filter(Number.isFinite)
  const ranks = points.map(row => row[rankScope + '_rank']).filter(Number.isFinite)
  const upward = values => values.length >= 2 && values.every((value, index) => index === 0 || value > values[index - 1])
  const scoreTitle = upward(totals) ? (totals.length > 2 ? '总分连续上涨' : '总分上涨') : ''
  const rankTitle = ranks.length === points.length && upward(ranks.map(rank => -rank))
    ? (rankScope === 'grade' ? '年级' : '班级') + '名次升到第 ' + ranks[ranks.length - 1] : ''
  const radar = subjects.flatMap(([key,name,fallback]) => {
    const subject = result.parent_analysis?.subjects?.find(item => item.name === name)
    const fullMark = subject?.full_mark || fallback
    const value = latest?.scores?.[key]
    if (!Number.isFinite(value) || value < 0 || value > fullMark) return []
    const prior = exams.slice(0,-1).map(row => row.scores?.[key]).filter(x => Number.isFinite(x) && x >= 0 && x <= fullMark)
    const base = median(prior)
    return [{ key, name, value, current:value / fullMark, prior:base === null ? null : base / fullMark,
      currentText:(value / fullMark * 100).toFixed(1) + '%',
      priorText:base === null ? '' : (base / fullMark * 100).toFixed(1) + '%',
      scores: [...exams.slice(0,-1).map(row => row.scores?.[key]), value],
      delta: Number.isFinite(exams[exams.length-2]?.scores?.[key]) ? value - exams[exams.length-2].scores[key] : null }]
  })
  const gains = radar.filter(row => row.delta > 0).sort((a,b) => b.delta - a.delta)
  const declines = radar.filter(row => row.delta < 0).sort((a,b) => a.delta - b.delta)
  const rising = radar.filter(row => row.scores.every(Number.isFinite) && row.scores.length >= 3 && upward(row.scores))
  const changeText = row => row.name + (row.delta > 0 ? ' +' : ' −') + Math.abs(row.delta) + ' 分'
  const subjectHeading = [gains[0] && gains[0].name + '拉高总分',declines[0] && declines[0].name + '少 ' + Math.abs(declines[0].delta) + ' 分'].filter(Boolean).join('，')
  const subjectTags = [gains[0] && changeText(gains[0]),rising[0] && rising[0].name + '逐场上涨',declines[0] && changeText(declines[0])].filter(Boolean)
  const subjectNotes = [
    gains.length && '比上一次多拿分的主要是' + gains.slice(0,3).map(changeText).join('、') + '。',
    rising.length && rising[0].name + '逐场上涨（' + rising[0].scores.join(' → ') + '）。',
    declines.length && declines[0].name + '近几次得分为 ' + declines[0].scores.map(value => value ?? '—').join('、') + ' 分。'
  ].filter(Boolean)
  const latestTotal = result.first_screen?.score ?? latest?.total_score ?? resolveInclusiveTotalScore(result.latest_exam)
  if (!points.length && Number.isFinite(Number(latestTotal)) && latestTotal != null) {
    points.push({label:result.latest_exam?.name || '本次', exam_date:result.latest_exam?.exam_date,
      total_score:Number(latestTotal), class_rank:result.latest_exam?.class_rank, grade_rank:result.latest_exam?.grade_rank})
  }
  const delta = result.change_summary?.total_delta
  const previous = result.change_summary?.previous_exam_name
  const scoreDetail = (latestTotal != null ? (result.latest_exam?.name || '本次') + ' ' + latestTotal + ' 分' : '') +
    (Number.isFinite(delta) && delta !== 0 && previous ? '，比' + previous + (delta > 0 ? '高 ' : '低 ') + Math.abs(delta) + ' 分。' : '。')
  const forecast = result.forecast?.reasonable_projection
  const target = result.forecast?.target_comparison
  const safetyGuardrailWarnings = collectSafetyGuardrailWarnings(result.forecast)
  const safetyGuardrailWarning = safetyGuardrailWarnings[0] || ''
  const targetGuardrail = target && (target.confidence_grade || target.caliber_tags || target.safety_guardrail_warning)
    ? buildConfidenceView(target, { reference_year: result.forecast?.reference_year || null, admission_type: '统招' })
    : null
  const scenarioWarnings = [
    result.forecast?.reasonable_projection?.safety_guardrail_warning,
    result.forecast?.current_snapshot?.safety_guardrail_warning
  ].filter(Boolean)
  const softSafetyTip = scenarioWarnings.length ? safetyGuardrailWarnings[0] || '' : ''
  const actions = []
  if (!result.latest_exam?.grade_rank || !result.latest_exam?.grade_size) actions.push({
    title:'跟老师确认孩子的年级排名',
    detail:'可以直接问：「老师，孩子这次年级排第几？年级一共有多少人？」'
  })
  if (forecast?.position_available) actions.push({title:'查看备选学校的招生范围和通勤',detail:'家长可以先查哪些学校能报、上学路上要多久。'})
  return {
    headline:[scoreTitle,rankTitle].filter(Boolean).join('，') || (latestTotal != null ? '本次模考 ' + latestTotal + ' 分' : '本次升学报告'),
    scoreDetail, scoreTitle, rankScope,
    rankTitle:rankScope === 'grade' ? '年级名次' : '班级名次', hasRank:points.some(row => Number.isFinite(row[rankScope + '_rank'])),
    points, fullMark:latest?.full_mark || result.latest_exam?.total_full_mark || 0, radar, subjectHeading, subjectTags, subjectNotes,
    hasBaseline:radar.filter(row => row.prior !== null).length >= 3,
    priorLabels:points.slice(0,-1).map(row => row.label).join('、'),
    forecastScore:formatRange(forecast?.total_range), forecastRank:formatRange(forecast?.estimated_rank_range),
    forecastNote: (totals.length ? '根据' + (totals.length > 1 ? '近期模考成绩' : '本次模考成绩') + '预估总分' : '') +
      (forecast?.position_available ? (totals.length ? '，' : '') + '结合往年' + (result.admission_region || '当地') + '中考成绩估算排名。' : '。'),
    targetRange:formatRange(target?.school_rank_range),
    currentRange:formatRange(result.forecast?.current_snapshot?.estimated_rank_range),
    currentGap:target?.current_gap_rank_range?.[0] > 0 ? '离目标至少还差 ' + formatRange([target.current_gap_rank_range[0]]) + ' 名。' : target?.current_relation || '',
    targetRelation:target?.projected_relation || '',
    safetyGuardrailWarning, safetyGuardrailWarnings, softSafetyTip, targetGuardrail, actions
  }
}

module.exports = { buildReportView, resolveInclusiveTotalScore, schoolLevel }
