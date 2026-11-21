const { request } = require('../../utils/request')
Page({
  data: { forecast: null, latest: null, targetSchool: null, referenceChange:null, year:2027, region:'西安', showBasis:false, loading: true },
  async onLoad(options = {}) {
    this.setData({showBasis:options.basis === '1'})
    try {
      const result = await request({ path: '/dashboard' })
      this.setData({ forecast: result.forecast, latest: result.latest_exam, targetSchool: result.target_school,
        referenceChange:result.change_summary && result.change_summary.reference_change,
        year:result.cohort_year || 2027, region:result.admission_region === '西安城六区' ? '西安' : result.admission_region || '西安' })
    } catch (_) { wx.showToast({ title: '暂时无法获取分析', icon: 'none' }) }
    finally { this.setData({ loading: false }) }
  },
  goToEntry() { wx.navigateTo({ url: '/pages/score-entry/index' }) },
  goToReports() { wx.navigateTo({ url: '/pages/reports/index' }) }
  ,toggleBasis() { this.setData({showBasis:!this.data.showBasis}) }
  ,openTarget() { this.openSchool({currentTarget:{dataset:{school:this.data.targetSchool}}}) }
  ,openSchool(event) { wx.navigateTo({ url: `/pages/school-detail/index?name=${encodeURIComponent(event.currentTarget.dataset.school)}&year=${this.data.year}&region=${encodeURIComponent(this.data.region)}` }) }
  ,openTier(event) {
    const schools = (this.data.forecast.current_snapshot.school_tiers[event.currentTarget.dataset.tier] || []).join('|')
    wx.navigateTo({ url: `/pages/school-detail/index?tier=${event.currentTarget.dataset.tier}&names=${encodeURIComponent(schools)}&year=${this.data.year}&region=${encodeURIComponent(this.data.region)}` })
  }
  ,openOutcomeSchools(event) {
    const outcome = (this.data.forecast.exam_outcomes || []).find((item) => item.key === event.currentTarget.dataset.key)
    this.openRange(outcome)
  }
  ,openCurrentSchools() { this.openRange(this.data.forecast.current_snapshot) }
  ,openRange(scenario) {
    const range=scenario && scenario.estimated_rank_range
    const interval=range && range[0]>0 ? `&rank_low=${range[0]}&rank_high=${range[1]}&rank=${Math.round((range[0]+range[1])/2)}` : ''
    wx.navigateTo({url:`/pages/schools/index?year=${this.data.year}&region=${encodeURIComponent(this.data.region)}${interval}`})
  }
})
