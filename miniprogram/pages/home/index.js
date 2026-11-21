const { request, track } = require('../../utils/request')

Page({
  data: {
    dashboard: null, home: null, firstScreen: null,
    loading: true, loadError: false, showOtherOutcomes: false
  },
  onShow() { this.loadDashboard() },
  async loadDashboard() {
    this.setData({ loading: true })
    try {
      const dashboard = await request({ path: '/dashboard' })
      const firstScreen = dashboard.first_screen || null
      this.setData({ dashboard, firstScreen, loadError: false })
      this.setData({ home: this.buildHomeView(dashboard) })
      if (dashboard.forecast && !this.viewTracked) { track('result_view'); this.viewTracked=true }
      const latest = dashboard.latest_exam
      if (latest && ['pending', 'running'].includes(latest.analysis_status)) {
        clearTimeout(this.pollTimer)
        this.pollTimer = setTimeout(() => this.loadDashboard(), 2500)
      }
    } catch (_) {
      this.setData({ dashboard: null, home: null, firstScreen: null, loadError: true })
    } finally { this.setData({ loading: false }) }
  },
  buildHomeView(dashboard) {
    const forecast = dashboard.forecast
    if (!forecast) return null
    const current = forecast.current_snapshot || null
    const projection = forecast.reasonable_projection || null
    const schoolGroups = (tiers) => {
      const labels = { reach: '冲', match: '稳', safe: '保' }
      return ['match', 'reach', 'safe'].map((key) => ({
        key,
        label: labels[key],
        schools: (tiers && tiers[key] || []).slice(0, 2)
      }))
    }
    return {
      hasTarget: Boolean(dashboard.target_school),
      targetCurrent: forecast.target_comparison && forecast.target_comparison.current_relation,
      targetRelation: projection && projection.target_relation || forecast.target_comparison && forecast.target_comparison.projected_relation,
      positionLabel: dashboard.latest_exam && dashboard.latest_exam.grade_rank && dashboard.latest_exam.grade_size
        ? `年级第 ${dashboard.latest_exam.grade_rank} / ${dashboard.latest_exam.grade_size} 名`
        : dashboard.latest_exam && dashboard.latest_exam.class_rank
          ? `班级第 ${dashboard.latest_exam.class_rank} 名`
          : '排名信息待补充',
      current,
      projection,
      otherOutcomes: [],
      currentExamples: current && current.representative_schools || [],
      projectionExamples: projection && projection.representative_schools || [],
      currentSchoolMessage: current && current.school_discovery_message || '这个预估范围内暂未找到对应学校，可扩大范围或按学校名称查找。',
      projectionSchoolMessage: projection && projection.school_discovery_message || '这个预估范围内暂未找到对应学校，可扩大范围或按学校名称查找。',
      currentSchoolGroups: schoolGroups(current && current.school_tiers),
      projectionSchoolGroups: schoolGroups(projection && projection.school_tiers),
      projectionRange: projection && projection.total_range && `${projection.total_range[0]}–${projection.total_range[1]}`,
      projectionRank: projection && projection.estimated_rank_range && projection.estimated_rank_range[0] > 0
        ? `预估全区排名：约第 ${projection.estimated_rank_range[0].toLocaleString()}–${projection.estimated_rank_range[1].toLocaleString()} 名`
        : '位次仍需补充信息后估算'
    }
  },
  retry() { this.loadDashboard() },
  onHide() { clearTimeout(this.pollTimer) },
  onUnload() { clearTimeout(this.pollTimer) },
  async retryAnalysis() {
    await request({path: `/exams/${this.data.dashboard.latest_exam.id}/retry`, method:'POST'})
    this.loadDashboard()
  },
  goToEntry() {
    if (!this.data.dashboard.profile_complete) { wx.navigateTo({ url: '/pages/profile/index' }); return }
    wx.navigateTo({ url: '/pages/score-entry/index' })
  },
  goToAnalysis() { wx.navigateTo({ url: '/pages/analysis/index' }) },
  openTarget() { this.openSchool({currentTarget:{dataset:{name:this.data.dashboard.target_school}}}) },
  async refreshAssessment() { await request({path:'/dashboard/refresh',method:'POST'}); this.loadDashboard() },
  goToBasis() { wx.navigateTo({ url: '/pages/analysis/index?basis=1' }) },
  toggleOutcomes() { this.setData({showOtherOutcomes:!this.data.showOtherOutcomes}) },
  openSchool(event) {
    const dashboard = this.data.dashboard
    const region = dashboard.admission_region === '西安城六区' ? '西安' : dashboard.admission_region || '西安'
    wx.navigateTo({ url: `/pages/school-detail/index?name=${encodeURIComponent(event.currentTarget.dataset.name)}&year=${dashboard.cohort_year}&region=${encodeURIComponent(region)}` })
  },
  goSchools(event) {
    const key=event.currentTarget.dataset.scenario
    const scenario=key === 'projection' ? this.data.home.projection : key === 'current' ? this.data.home.current
      : (this.data.home.otherOutcomes || []).find(item => item.key === key)
    const range=scenario && scenario.estimated_rank_range
    const groups=scenario && scenario.school_tiers || {}
    const names=scenario && scenario.school_tiers ? Object.values(scenario.school_tiers).reduce((all,rows)=>all.concat(rows),[]) : []
    const rank=range && range[0]>0 ? Math.round((range[0]+range[1])/2) : ''
    const dashboard=this.data.dashboard
    const interval = rank ? `&rank_low=${range[0]}&rank_high=${range[1]}` : ''
    wx.navigateTo({url:`/pages/schools/index?rank=${rank}${interval}${names.length ? `&names=${encodeURIComponent(names.join("|"))}&groups=${encodeURIComponent(JSON.stringify(groups))}` : ""}&year=${dashboard.cohort_year || 2027}&region=${encodeURIComponent(dashboard.admission_region === '西安城六区' ? '西安' : dashboard.admission_region || '西安')}`})
  },
  goToScores() { wx.navigateTo({ url: '/pages/scores/index' }) },
  goToTrend() { wx.navigateTo({ url: '/pages/scores/index' }) },
  goToReports() { wx.navigateTo({ url: '/pages/reports/index' }) },
  goSchool(event) { wx.navigateTo({ url: `/pages/school-detail/index?name=${encodeURIComponent(event.currentTarget.dataset.name)}` }) },
  showProfile() { wx.navigateTo({ url: '/pages/profile/index' }) },
  completeLatestExam() {
    const latest = this.data.dashboard && this.data.dashboard.latest_exam
    if (latest) wx.navigateTo({ url: `/pages/score-entry/index?id=${latest.id}` })
  }
})
