const { request } = require('../../utils/request')
Page({
  data: { forecast: null, latest: null, targetSchool: null, referenceChange:null, year:2027, region:'西安', showBasis:false, loading: true },
  async onLoad(options = {}) {
    this.examId=options.exam_id || ''
    this.setData({showBasis:options.basis === '1'})
    await this.loadResult()
  },
  async loadResult() {
    clearTimeout(this.pollTimer)
    try {
      const result = await request({ path: '/dashboard'+(this.examId ? '?exam_id='+encodeURIComponent(this.examId) : '') })
      const labels={match:'稳',reach:'冲',safe:'保'}
      const groups=result.forecast ? ['current_snapshot','reasonable_projection'].map((key,index)=>({key,title:index===0?'按现在的成绩看':'按中考预估看',scenario:result.forecast[key],observed:index===0?result.first_screen?.score:null,groups:['match','reach','safe'].map(tier=>({key:tier,label:labels[tier],schools:result.forecast[key]?.school_tiers?.[tier]||[]}))})) : []
      this.setData({ groups, result, forecast: result.forecast, latest: result.latest_exam, targetSchool: result.target_school,
        referenceChange:result.change_summary && result.change_summary.reference_change,
        change:result.change_summary, year:result.cohort_year || 2027, region:result.admission_region === '西安城六区' ? '西安' : result.admission_region || '西安' })
    } catch (_) { wx.showToast({ title: '暂时无法获取分析', icon: 'none' }) }
    finally { this.setData({ loading: false }) }
    if (this.data.latest && ['pending','running'].includes(this.data.latest.analysis_status)) this.pollTimer=setTimeout(()=>this.loadResult(),2500)
  },
  onUnload() { clearTimeout(this.pollTimer) },
  async retryAnalysis() { if(this.data.latest) await request({path:`/exams/${this.data.latest.id}/retry`,method:'POST'}); this.loadResult() },
  retry() { this.loadResult() },
  openReport() { if(this.data.result?.report_id) wx.navigateTo({url:`/pages/report-web/index?id=${this.data.result.report_id}`}) },
  goToEntry() { wx.navigateTo({ url: '/pages/score-entry/index' }) },
  goToReports() { wx.navigateTo({ url: '/pages/reports/index' }) }
  ,toggleBasis() { this.setData({showBasis:!this.data.showBasis}) }
  ,openTarget() { this.openSchool({currentTarget:{dataset:{school:this.data.targetSchool}}}) }
  ,openSchool(event) { wx.navigateTo({ url: `/pages/school-detail/index?name=${encodeURIComponent(event.currentTarget.dataset.school)}&year=${this.data.year}&region=${encodeURIComponent(this.data.region)}` }) }
  ,openTier(event) {
    const schools = (this.data.forecast.current_snapshot.school_tiers[event.currentTarget.dataset.tier] || []).join('|')
    wx.navigateTo({ url: `/pages/school-detail/index?tier=${event.currentTarget.dataset.tier}&names=${encodeURIComponent(schools)}&year=${this.data.year}&region=${encodeURIComponent(this.data.region)}` })
  }
  ,openGroupSchools(event) { this.openRange(this.data.forecast[event.currentTarget.dataset.key]) }
  ,openOutcomeSchools(event) {
    const outcome = (this.data.forecast.exam_outcomes || []).find((item) => item.key === event.currentTarget.dataset.key)
    this.openRange(outcome)
  }
  ,openCurrentSchools() { this.openRange(this.data.forecast.current_snapshot) }
  ,openRange(scenario) {
    const range=scenario && scenario.estimated_rank_range
    const names=scenario?.school_tiers ? Object.values(scenario.school_tiers).reduce((all,rows)=>all.concat(rows),[]) : []
    const interval=range && range[0]>0 ? `&rank_low=${range[0]}&rank_high=${range[1]}&rank=${Math.round((range[0]+range[1])/2)}` : ''
    wx.navigateTo({url:`/pages/schools/index?year=${this.data.year}&region=${encodeURIComponent(this.data.region)}${interval}${names.length?`&names=${encodeURIComponent(names.join("|"))}&groups=${encodeURIComponent(JSON.stringify(scenario.school_tiers))}`:""}`})
  }
})
