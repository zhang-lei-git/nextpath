// 未登录首页示例卡的数据。全部取自示例数据文件，不在页面里另写一份。
// 规则见 docs/design/DES-HOME-018-guest-home-value-card.md（v1.2.0）。

// 排名范围、分数段的格式与登录后首页的结果卡共用同一组函数（pages/home/index.js 也从这里引用）。
function formatRange(range) {
  if (!range || range.length !== 2) return ''
  const [low, high] = range
  return low === high ? low.toLocaleString() : `${low.toLocaleString()}–${high.toLocaleString()}`
}

function estimateRank(scenario) {
  const range = scenario && scenario.estimated_rank_range
  return range && range[0] > 0 ? formatRange(range) : ''
}

function examLabel(name) {
  if (!name) return '本次成绩'
  return name.endsWith('成绩') ? name : `${name}成绩`
}

function rankOf(row) {
  if (!row) return null
  if (row.rank) return { scope: '年级', value: row.rank }
  if (row.class_rank) return { scope: '班级', value: row.class_rank }
  return null
}

function tierText(group) {
  const first = group.schools[0] || ''
  return group.count > 1 ? `${first} 等 ${group.count} 所` : first
}

function changeText(example, latest, previous) {
  const delta = example.change_summary && example.change_summary.total_delta
  if (!Number.isFinite(delta) || delta === 0) return ''
  const parts = [`比${previous.label}${delta > 0 ? '高' : '低'} ${Math.abs(delta)} 分`]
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
  const examName = String(exam.name || '').replace(/[（(]示例[）)]/g, '')
  return {
    examName,
    score: exam.total_score,
    fullMark: exam.total_full_mark,
    rankText: rank ? `${rank.scope}第 ${rank.value} 名` : '',
    current: { title: '按现在的成绩看', label: examLabel(examName), score: example.first_screen && example.first_screen.score != null ? example.first_screen.score : exam.total_score, rank: estimateRank(current) },
    projection: { title: '按中考预估看', label: '预计中考', score: formatRange(projection.total_range), rank: estimateRank(projection) },
    tiers: recommendationGroups(current).filter(group => group.count > 0)
      .map(group => ({ key: group.key, label: group.label, text: tierText(group) })),
    changeText: previous ? changeText(example, latest, previous) : ''
  }
}

module.exports = { buildHomeSample, formatRange, estimateRank, examLabel }
