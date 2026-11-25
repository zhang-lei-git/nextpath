const { request } = require('../../utils/request')

Page({
  data: { report: null, loading: true, loadError: false },
  async onLoad(options) {
    this.reportId = options.id
    await this.loadReport()
  },
  async loadReport() {
    this.setData({ loading: true, loadError: false })
    try {
      const report = await request({ path: `/reports/${this.reportId}` })
      if (report.report_type === 'exam' && report.exam_id) {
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
  openRevision(event) { wx.navigateTo({url: `/pages/report-web/index?id=${event.currentTarget.dataset.id}`}) }
})
