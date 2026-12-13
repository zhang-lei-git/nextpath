const { withShare } = require('../../utils/share')
const { request } = require('../../utils/request')
const { openResultSchool } = require('../../utils/recommendations')

Page(withShare({
  data: { report: null, loading: true, loadError: false },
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
      this.setData({ report, loadError: false })
    } catch (error) {
      this.setData({ report: null, loadError: true })
      wx.showToast({ title: error.message, icon: 'none' })
    } finally { this.setData({ loading: false }) }
  },
  retry() { this.loadReport() },
  openTargetHistory() {
    const target = this.data.report?.content?.target_location
    if (target) openResultSchool({...target, historical:true})
  },
  openRevision(event) { wx.navigateTo({url: `/pages/report-web/index?id=${encodeURIComponent(event.currentTarget.dataset.id)}&snapshot=1`}) }
}))
