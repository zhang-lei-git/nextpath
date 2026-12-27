const { withShare } = require('../../utils/share')
const { request } = require('../../utils/request')
const { openResultSchool } = require('../../utils/recommendations')
const { buildConfidenceView, formatCompactReference, sanitizeSafetyTip } = require('../../utils/confidence-guardrails')

function enrichReportForParent(report) {
  const content = report?.content || {}
  const targetRaw = content.confidence_guardrails?.target_guardrail || content.target_guardrail || null
  const targetView = targetRaw
    ? buildConfidenceView(targetRaw, { reference_year: content.reference_year || null, admission_type: '统招' })
    : null
  const outcomes = (content.outcomes || []).map(item => {
    const schoolRefs = {}
    for (const [school, g] of Object.entries(item.school_guardrails || {})) {
      const refText = formatCompactReference(g)
      if (refText) schoolRefs[school] = refText
    }
    const softSafetyTip = sanitizeSafetyTip(item.safety_guardrail_warning || '', { grade: null, safetyAnchorEligible: false })
    return { ...item, schoolRefs, softSafetyTip }
  })
  const firstOutcomeTip = outcomes.find(item => item.softSafetyTip)?.softSafetyTip
    || sanitizeSafetyTip(content.safety_guardrail_warning || '', { grade: null, safetyAnchorEligible: false })
  return {
    ...report,
    content: {
      ...content,
      outcomes,
      targetDataNote: targetView?.dataNoteLine || '',
      targetSafetyTip: targetView?.softSafetyHint || '',
      outcomeSafetyTip: firstOutcomeTip
    }
  }
}

Page(withShare({
  data: { report: null, loading: true, loadError: false, showTargetDataNote: false },
  async onLoad(options) {
    if (!getApp().isSignedIn()) { wx.reLaunch({url:'/pages/home/index'}); return }
    this.reportId = options.id
    this.showSnapshot = options.snapshot === '1'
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
      this.setData({ report: enrichReportForParent(report), loadError: false, showTargetDataNote: false })
    } catch (error) {
      this.setData({ report: null, loadError: true })
      wx.showToast({ title: error.message, icon: 'none' })
    } finally { this.setData({ loading: false }) }
  },
  toggleTargetDataNote() { this.setData({ showTargetDataNote: !this.data.showTargetDataNote }) },
  retry() { this.loadReport() },
  openTargetHistory() {
    const target = this.data.report?.content?.target_location
    if (target) openResultSchool({...target, historical:true})
  },
  openRevision(event) { wx.navigateTo({url: `/pages/report-web/index?id=${encodeURIComponent(event.currentTarget.dataset.id)}&snapshot=1`}) }
}))
