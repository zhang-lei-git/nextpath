const { withShare } = require('../../utils/share')
const { signedIn, startEntry } = require('../../utils/onboarding')
const { request } = require('../../utils/request')
const { recommendationGroups, openRecommendations, openHistoricalSchools, openResultSchool } = require('../../utils/recommendations')
const { buildReportView, resolveInclusiveTotalScore, schoolLevel } = require('../../utils/report-view')
Page(withShare({
  data: {
    example: false,
    forecast: null,
    latest: null,
    targetSchool: null,
    schoolDetails: {},
    year: 2027,
    region: '西安',
    loading: true,
    loadError: false,
    showTargetDataNote: false,
    feedbackExpanded: false,
    feedbackSubmitting: false,
    feedbackVerdict: '',
    feedbackSubmittedMessage: '',
    feedbackError: ''
  },
  async onLoad(options = {}) {
    this.setData({example:options.example === '1', first:options.first === '1' && options.example !== '1'})
    // 分享菜单由 utils/share.js 的 withShare 在普通模式统一打开，朋友圈单页模式跳过。
    if (!this.data.example && !signedIn()) { wx.reLaunch({url:'/pages/home/index'}); return }
    this.examId=options.exam_id || ''
    await this.loadResult()
  },
  async loadResult() {
    clearTimeout(this.pollTimer)
    try {
      const result = this.data.example ? require('../../utils/guest-example') : await request({ path: '/dashboard'+(this.examId ? '?exam_id='+encodeURIComponent(this.examId) : ''), retryRead:true })
      const useDualLabels = Boolean(
        result.forecast?.has_distinct_views
        || ['junior_school_tier_prior', 'paired_calibration'].includes(result.forecast?.projection_basis)
      )
      const groups = ['current_snapshot', 'reasonable_projection'].map((key, index) => {
        const scenario = result.forecast?.[key]
        const tiers = recommendationGroups(scenario)
        return { key, title: index ? (useDualLabels ? '综合预估' : '按中考预估看') : (useDualLabels ? '仅看卷面分' : '按现在的成绩看'), scenario,
          observed:index ? null : result.first_screen?.score ?? resolveInclusiveTotalScore(result.latest_exam),
          groups:tiers.map(tier => ({
            ...tier,
            schools:tier.schools.slice(0,2),
            provisionalSchools:(tier.provisionalSchools || []).slice(0,2)
          })),
          total:tiers.reduce((sum,tier) => sum + tier.count,0) }
      })
      const view = buildReportView(result)
      if (this.data.example) view.actions = [{title:'继续记录班级名次',detail:'这次分数与班级名次都改善了。下次模考继续记录，看看这种变化能不能保持。'}]
      this.setData({ groups, result, forecast: result.forecast, latest: result.latest_exam, targetSchool: result.target_school,
        analysis: result.parent_analysis, view, loadError:false,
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
  recordNext() { return startEntry() },
  toggleRates() { this.setData({showRates:!this.data.showRates}) },
  toggleTargetDataNote() { this.setData({showTargetDataNote:!this.data.showTargetDataNote}) },
  toggleJuniorFeedback() { this.setData({ feedbackExpanded: !this.data.feedbackExpanded }) },
  async submitJuniorFeedback(event) {
    const verdict = event.currentTarget.dataset.verdict
    const examId = this.data.latest?.id
    if (this.data.example || !examId || this.data.feedbackSubmitting) return
    if (!['aligned', 'too_conservative', 'too_optimistic'].includes(verdict)) return
    this.setData({ feedbackSubmitting: true, feedbackError: '' })
    try {
      const resp = await request({
        path: '/evidence/junior-calibration-feedback',
        method: 'POST',
        data: { exam_id: examId, verdict }
      })
      this.setData({
        feedbackVerdict: verdict,
        feedbackSubmittedMessage: resp?.message || '已记录反馈，将汇总用于持续改进本校参考（不影响本次报告结果）',
        feedbackError: ''
      })
    } catch (error) {
      this.setData({ feedbackError: error?.message || '暂时无法提交反馈，请稍后再试' })
    } finally {
      this.setData({ feedbackSubmitting: false })
    }
  },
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
  // 示例报告是分享落地页，底部“开始使用”回到首页。
  startUsing() { wx.reLaunch({ url: '/pages/home/index' }) },
  openTarget() {
    const {targetSchool: name, schoolDetails, year, region, forecast} = this.data
    const details = schoolDetails[name]
    const target = forecast?.target_comparison
    const boundary = target && target.school === name ? target.school_rank_range : null
    openResultSchool({name, year, region, code:details?.school_code, campus:details?.campus,
      scenario:forecast?.current_snapshot, boundary, historical:this.data.example || !boundary})
  },
  openSchool(event) {
    const {school, group} = event.currentTarget.dataset
    const details = this.data.schoolDetails?.[school]
    const scenario = this.data.forecast?.[group || 'current_snapshot']
    openResultSchool({name:school, year:this.data.year, region:this.data.region, code:details?.school_code,
      campus:details?.campus, scenario, boundary:scenario?.school_fit?.[school]?.rank_range, historical:this.data.example})
  },
  openGroupSchools(event) {
    const group = this.data.groups.find(item => item.key === event.currentTarget.dataset.key)
    if (!group) return
    if (this.data.example) {
      wx.navigateTo({url:'/pages/schools/index?example=1&group=' + group.key})
      return
    }
    openRecommendations(group.scenario, {
      region: this.data.region, year: this.data.year, title: group.title,
      label: group.key === 'current_snapshot' ? '本次成绩' : '预计中考',
      score: group.observed ?? group.scenario?.total_range?.join('–'),
      preferredZones: this.data.forecast?.preferred_commuter_zones || [],
      inferredZones: this.data.forecast?.inferred_commuter_zones || []
    })
  },
  findHistoricalSchools(event) {
    const group = this.data.groups.find(item => item.key === event.currentTarget.dataset.key)
    if (!group) return
    openHistoricalSchools({ region: this.data.region, year: this.data.year, scenario: group.scenario, score: group.observed })
  }
}, { exampleReport:true }))
