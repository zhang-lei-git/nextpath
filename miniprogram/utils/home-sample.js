// 未登录首页示例卡的数据。全部取自示例数据文件，不在页面里另写一份。
// 规则见 docs/design/DES-HOME-018-guest-home-value-card.md。

// 把模型给出的位置区间上限向上取整到 5%，表达为“前 X% 以内”。只放宽不收窄，不改变模型范围。
function percentWithin(range) {
  const upper = Number(range && range[1])
  return upper > 0 ? Math.min(100, Math.ceil(upper / 5) * 5) : 0
}

function rankOf(row) {
  if (!row) return null
  if (row.rank) return { scope: '年级', value: row.rank }
  if (row.class_rank) return { scope: '班级', value: row.class_rank }
  return null
}

function scoreRange(range) {
  if (!Array.isArray(range) || range.length !== 2) return ''
  const [low, high] = range.map(value => Math.round(value))
  return low === high ? String(low) : `${low}–${high}`
}

function tierText(group) {
  const first = group.schools[0] || ''
  return group.count > 1 ? `${first} 等 ${group.count} 所` : first
}

function changeText(example, latest, previous) {
  const delta = example.change_summary && example.change_summary.total_delta
  if (!Number.isFinite(delta) || delta === 0) return ''
  const parts = [`${delta > 0 ? '多' : '少'} ${Math.abs(delta)} 分`]
  const now = rankOf(latest)
  const before = rankOf(previous)
  if (now && before && now.scope === before.scope) parts.push(`${now.scope} ${before.value} → ${now.value} 名`)
  return parts.join(' · ')
}

function buildHomeSample(example, recommendationGroups) {
  const history = (example.parent_analysis && example.parent_analysis.history) || []
  const latest = history[history.length - 1]
  const previous = history.length > 1 ? history[history.length - 2] : null
  const current = example.forecast.current_snapshot
  const projection = example.forecast.reasonable_projection
  const rank = rankOf(latest)
  const exam = example.latest_exam
  return {
    examName: String(exam.name || '').replace(/[（(]示例[）)]/g, ''),
    score: exam.total_score,
    fullMark: exam.total_full_mark,
    rankText: rank ? `${rank.scope}第 ${rank.value} 名` : '',
    currentPct: percentWithin(current.estimated_percentile_range),
    projectionScore: scoreRange(projection.total_range),
    projectionPct: percentWithin(projection.estimated_percentile_range),
    tiers: recommendationGroups(current).filter(group => group.count > 0)
      .map(group => ({ key: group.key, label: group.label, text: tierText(group) })),
    changeLabel: previous ? `较上次（${previous.label}）` : '',
    changeText: previous ? changeText(example, latest, previous) : ''
  }
}

module.exports = { buildHomeSample, percentWithin }
