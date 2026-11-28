const { request } = require('../../utils/request')
const { recommendationGroups, openRecommendations, openHistoricalSchools, openResultSchool } = require('../../utils/recommendations')
const { buildReportView, schoolLevel } = require('../../utils/report-view')
Page({
  data: { forecast: null, latest: null, targetSchool: null, schoolDetails:{}, year:2027, region:'西安', loading: true, loadError:false },
  async onLoad(options = {}) {
    this.examId=options.exam_id || ''
    await this.loadResult()
  },
  async loadResult() {
    clearTimeout(this.pollTimer)
    try {
      const result = await request({ path: '/dashboard'+(this.examId ? '?exam_id='+encodeURIComponent(this.examId) : ''), retryRead:true })
      const groups = ['current_snapshot', 'reasonable_projection'].map((key, index) => {
        const scenario = result.forecast?.[key]
        const tiers = recommendationGroups(scenario)
        return { key, title:index ? '按中考预估看' : '按现在的成绩看', scenario,
          observed:index ? null : result.first_screen?.score ?? result.latest_exam?.total_score ?? null,
          groups:tiers.map(tier => ({...tier, schools:tier.schools.slice(0,2)})),
          total:tiers.reduce((sum,tier) => sum + tier.count,0) }
      })
      this.setData({ groups, result, forecast: result.forecast, latest: result.latest_exam, targetSchool: result.target_school,
        analysis: result.parent_analysis, view:buildReportView(result), loadError:false,
        selectedPoint:null, year:result.cohort_year || 2027,
        region:result.admission_region === '西安城六区' ? '西安' : result.admission_region || '西安',
        rankRegion:result.admission_region || '西安城六区' })
      if (groups.some(group => group.scenario?.position_available) || result.target_school) this.loadSchools()
    } catch (_) { this.setData({ loadError:true }) }
    finally { this.setData({ loading: false }) }
    if (!this.closed && this.data.latest && ['pending','running'].includes(this.data.latest.analysis_status)) this.pollTimer=setTimeout(()=>this.loadResult(),2500)
  },
  async loadSchools() {
    const {region, year} = this.data
    try {
      const {schools} = await request({path:'/data/consumer/school-directory', data:{region, reference_year:year}})
      if (this.closed) return
      const details = {}
      for (const school of schools || []) {
        if (!details[school.name]) details[school.name] = { ...school, level:schoolLevel(school.level) }
      }
      this.setData({ schoolDetails:details })
    } catch (_) {}
  },
  section(event) { wx.pageScrollTo({selector:'#' + event.currentTarget.dataset.section, duration:250, offsetTop:-52}) },
  recordNext() { wx.navigateTo({ url: '/pages/score-entry/index' }) },
  toggleRates() { this.setData({showRates:!this.data.showRates}) },
  selectPoint(event) { this.setData({ selectedPoint:event.detail.point }) },
  onUnload() { this.closed = true; clearTimeout(this.pollTimer) },
  async retryAnalysis() {
    if (!this.data.latest || this.data.retrying) return
    this.setData({ retrying:true })
    try {
      await request({path:`/exams/${this.data.latest.id}/retry`,method:'POST'})
      await this.loadResult()
    } catch (_) { wx.showToast({title:'暂时无法重试',icon:'none'}) }
    finally { this.setData({ retrying:false }) }
  },
  retry() { this.loadResult() },
  openTarget() {
    const {targetSchool: name, schoolDetails, year, region, forecast} = this.data
    const details = schoolDetails[name]
    const target = forecast?.target_comparison
    const boundary = target && target.school === name ? target.school_rank_range : null
    openResultSchool({name, year, region, code:details?.school_code, campus:details?.campus,
      scenario:forecast?.current_snapshot, boundary, historical:!boundary})
  },
  openSchool(event) {
    const {school, group} = event.currentTarget.dataset
    const details = this.data.schoolDetails?.[school]
    const scenario = this.data.forecast?.[group || 'current_snapshot']
    openResultSchool({name:school, year:this.data.year, region:this.data.region, code:details?.school_code,
      campus:details?.campus, scenario, boundary:scenario?.school_fit?.[school]?.rank_range})
  },
  openGroupSchools(event) {
    const group = this.data.groups.find(item => item.key === event.currentTarget.dataset.key)
    if (!group) return
    openRecommendations(group.scenario, {
      region: this.data.region, year: this.data.year, title: group.title,
      label: group.key === 'current_snapshot' ? '本次成绩' : '预计中考',
      score: group.observed ?? group.scenario?.total_range?.join('–')
    })
  },
  findHistoricalSchools(event) {
    const group = this.data.groups.find(item => item.key === event.currentTarget.dataset.key)
    if (!group) return
    openHistoricalSchools({ region: this.data.region, year: this.data.year, scenario: group.scenario, score: group.observed })
  }
})
