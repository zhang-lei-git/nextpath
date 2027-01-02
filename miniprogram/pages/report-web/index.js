const { withShare } = require('../../utils/share')
const { request } = require('../../utils/request')
const { openResultSchool } = require('../../utils/recommendations')
const { buildConfidenceView, sanitizeSafetyTip } = require('../../utils/confidence-guardrails')
const { formatRoundedScoreValue, formatApproxRank } = require('../../utils/format-utils')

function sanitizeParentLabel(text) {
  if (typeof text !== 'string' || !text) return ''
  return text.trim()
}

function buildOutcomeSchoolRows(group, item, refYear) {
  if (Array.isArray(group.school_rows) && group.school_rows.length) {
    return group.school_rows.map(row => ({
      name: row.name,
      meta: [[row.commuter_zone, row.school_nature].filter(Boolean).join(' · '), row.score_text, row.rank_text].filter(Boolean).join(' · '),
      isTarget: Boolean(row.is_target),
      isProvisional: Boolean(row.is_provisional_safety)
    }))
  }
  const guardrails = item.school_guardrails || {}
  return (group.schools || []).map(name => {
    const g = guardrails[name] || {}
    if (g.confidence_grade === 'D_low_lead' || g.ranking_excluded === true) return null
    const isC = g.confidence_grade === 'C_medium' || g.display_value_mode === 'interval_only'
    const score = formatRoundedScoreValue(g, { isCGrade: isC })
    const rank = g.reference_rank ? formatApproxRank(g.reference_rank) : ''
    const area = [g.commuter_zone || g.district, g.school_nature || g.ownership].filter(Boolean).join(' · ')
    return {
      name,
      meta: [area, score ? `${refYear || 2026} 统招 ${score}` : '', rank].filter(Boolean).join(' · '),
      isTarget: false,
      isProvisional: Boolean(g.is_provisional_safety)
    }
  }).filter(Boolean)
}

function enrichReportForParent(report) {
  const content = report?.content || {}
  const refYear = content.reference_year || 2026
  const targetRaw = content.confidence_guardrails?.target_guardrail || content.target_guardrail || null
  const targetView = targetRaw
    ? buildConfidenceView(targetRaw, { reference_year: refYear, admission_type: '统招' })
    : null

  const outcomes = (content.outcomes || []).map((item, idx) => {
    const title = sanitizeParentLabel(item.title || '')
    const isPrimary = Boolean(item.is_primary || item.key === 'reasonable_projection' || title === '综合预估' || (idx === 0 && !content.outcomes.some(o => o.is_primary || o.title === '综合预估')))
    const groups = (item.groups || []).map(group => {
      const rows = buildOutcomeSchoolRows(group, item, refYear)
      let provisionalRows = []
      if (group.key === 'safe' && rows.length === 0) {
        if (Array.isArray(group.provisional_rows) && group.provisional_rows.length) {
          provisionalRows = group.provisional_rows.map(row => ({
            name: row.name,
            meta: [[row.commuter_zone, row.school_nature].filter(Boolean).join(' · '), row.score_text, row.rank_text].filter(Boolean).join(' · '),
            isProvisional: true
          }))
        } else if (Array.isArray(item.fallback_safe_schools)) {
          provisionalRows = item.fallback_safe_schools
            .map(entry => {
              const name = typeof entry === 'string' ? entry : entry?.school
              if (!name) return null
              const g = item.school_guardrails?.[name] || (typeof entry === 'object' ? entry : {})
              if (g.confidence_grade === 'D_low_lead' || g.ranking_excluded === true) return null
              const score = formatRoundedScoreValue(g, { isCGrade: true })
              const area = [g.commuter_zone || g.district, g.school_nature || g.ownership].filter(Boolean).join(' · ')
              return { name, meta: [area, score].filter(Boolean).join(' · '), isProvisional: true }
            })
            .filter(Boolean)
        }
      }
      return { ...group, rows, provisionalRows }
    })
    const softSafetyTip = sanitizeSafetyTip(item.safety_guardrail_warning || '', { grade: null, safetyAnchorEligible: false })
    return {
      ...item,
      title,
      isPrimary,
      target: sanitizeParentLabel(item.target || ''),
      groups,
      softSafetyTip
    }
  })

  const primaryOutcome = outcomes.find(o => o.isPrimary) || outcomes[0] || null
  return {
    ...report,
    content: {
      ...content,
      title: sanitizeParentLabel(content.title || '升学分析报告'),
      verdict: sanitizeParentLabel(content.verdict || ''),
      takeaway: sanitizeParentLabel(content.takeaway || ''),
      outcomes,
      primaryOutcome,
      targetDataNote: targetView?.dataNoteLine || '',
      targetSafetyTip: targetView?.softSafetyHint || ''
    }
  }
}

Page(withShare({
  data: { report: null, loading: true, loadError: false, showFooterNote: false },
  async onLoad(options = {}) {
    if (!getApp().isSignedIn()) {
      wx.reLaunch({ url: '/pages/home/index' })
      return
    }
    this.reportId = options.id
    this.showSnapshot = options.snapshot === '1' || options.share === '1'
    await this.loadReport()
  },
  async loadReport() {
    this.setData({ loading: true, loadError: false })
    try {
      const report = await request({ path: `/reports/${this.reportId}` })
      if (report.report_type === 'exam' && report.exam_id && !this.showSnapshot && report.content?.is_latest_revision !== false) {
        wx.redirectTo({ url: `/pages/analysis/index?exam_id=${encodeURIComponent(report.exam_id)}` })
        return
      }
      this.setData({ report: enrichReportForParent(report), loadError: false })
    } catch (error) {
      this.setData({ report: null, loadError: true })
      wx.showToast({ title: error.message || '报告暂时无法打开', icon: 'none' })
    } finally {
      this.setData({ loading: false })
    }
  },
  toggleFooterNote() { this.setData({ showFooterNote: !this.data.showFooterNote }) },
  retry() { this.loadReport() },
  openTargetHistory() {
    const target = this.data.report?.content?.target_location
    if (target) openResultSchool({ ...target, historical: true })
  }
}))
