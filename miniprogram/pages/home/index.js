const { signedIn, startEntry } = require('../../utils/onboarding')
const { request, track } = require('../../utils/request')
const { admissionRegion } = require('../../utils/navigation')
const { shareMessage, shareTimeline } = require('../../utils/share')
const { buildHomeSample } = require('../../utils/home-sample')
const { recommendationGroups, openRecommendations, openHistoricalSchools, openResultSchool } = require('../../utils/recommendations')

function formatRange(range) {
  if (!range || range.length !== 2) return ''
  const [low, high] = range
  return low === high ? low.toLocaleString() : `${low.toLocaleString()}–${high.toLocaleString()}`
}

function estimateRank(scenario) {
  const range = scenario?.estimated_rank_range
  return range?.[0] > 0 ? formatRange(range) : ''
}

function targetReadout(gap, relation) {
  if (gap?.[0] > 0) return `至少还差 ${gap[0].toLocaleString()} 名`
  if (gap?.[1] <= 0) return '已达到参考范围'
  if (gap?.[0] <= 0 && gap[1] > 0) return relation || '接近录取参考'
  return relation || '暂无对比数据'
}

function examLabel(name) {
  if (!name) return '本次成绩'
  return name.endsWith('成绩') ? name : `${name}成绩`
}

Page({
  data: { guest:false, sample:null, playing:true, dashboard: null, home: null, loading: true, loadError: false },

  onLoad(options = {}) {
    this.shareOptions = options
    // 示例卡数据取自示例数据文件；示例报告页使用同一份。
    this.setData({ sample: buildHomeSample(require('../../utils/guest-example'), recommendationGroups) })
  },
  onShareAppMessage() { return shareMessage('home', this.shareOptions) },
  onShareTimeline() { return shareTimeline('home', this.shareOptions) },

  onShow() {
    this.visible = true
    this.setData({ playing: true })
    this.loadDashboard()
  },

  async loadDashboard() {
    clearTimeout(this.pollTimer)
    const ticket = (this.loadTicket || 0) + 1
    this.loadTicket = ticket
    if (!signedIn()) {
      this.viewTracked = false
      this.setData({guest:true,dashboard:null,home:null,loading:false,loadError:false,loadErrorText:''})
      return
    }
    this.setData({ guest:false, loading: true, loadError: false })
    try {
      const dashboard = await request({ path: '/dashboard', retryRead: true })
      if (ticket !== this.loadTicket) return
      if (!dashboard || typeof dashboard.profile_complete !== 'boolean') throw new Error('首页数据暂时无法读取')
      this.setData({ dashboard, home: this.buildHomeView(dashboard), loadError: false, loadErrorText: '' })
      if (dashboard.forecast && !this.viewTracked) {
        track('result_view')
        this.viewTracked = true
      }
      if (this.visible && ['pending', 'running'].includes(dashboard.latest_exam?.analysis_status)) {
        this.pollTimer = setTimeout(() => this.loadDashboard(), 2500)
      }
    } catch (error) {
      if (ticket === this.loadTicket && error.status !== 401) {
        const loadErrorText = error.retryable
          ? '暂时没有连接上，请重试。'
          : '暂时无法更新升学信息，请重试。'
        this.setData({ loadError: true, loadErrorText })
      }
    } finally {
      if (ticket === this.loadTicket) this.setData({ loading: false })
    }
  },

  buildHomeView(dashboard) {
    const forecast = dashboard.forecast
    const latest = dashboard.latest_exam
    const available = forecast?.prediction_level !== 'unavailable'
    const current = available ? forecast?.current_snapshot || null : null
    const projection = available ? forecast?.reasonable_projection || null : null
    const change = dashboard.change_summary
    const target = forecast?.target_comparison
    const activeTarget = target?.school === dashboard.target_school ? target : null
    const observed = dashboard.first_screen?.score ?? (latest?.total_score != null
      ? Number(latest.total_score) + (latest.score_includes_pe === false ? latest.physical_score ?? 60 : 0)
      : '')
    const cards = [
      { key: 'current', title: '按现在的成绩看', label: examLabel(latest?.name), score: observed, scenario: current },
      { key: 'projection', title: '按中考预估看', label: '预计中考', score: formatRange(projection?.total_range), scenario: projection }
    ].filter(card => card.key === 'current' ? latest : card.scenario?.position_available || card.score !== '')
      .map(card => {
        const groups = card.scenario?.position_available ? recommendationGroups(card.scenario, true) : []
        return { ...card, groups, fullList: Boolean(card.scenario?.school_candidates),
          count: groups.reduce((total, item) => total + item.count, 0),
          rank: estimateRank(card.scenario) }
      })
    return {
      cards, current, projection,
      projectionRank: estimateRank(projection) ? `预估全区排名：约第 ${estimateRank(projection)} 名` : '暂无估算排名',
      changeText: change?.comparable && change.previous_exam_name && change.total_delta != null
        ? (change.total_delta === 0 ? `与${change.previous_exam_name}分数相同`
          : `比${change.previous_exam_name}${change.total_delta > 0 ? '高' : '低'} ${Math.abs(change.total_delta)} 分`) : '',
      schoolChange: change?.school_scope_changed ? '学校建议范围和上次不同' : '',
      referenceChange: change?.reference_change || dashboard.report_update || '',
      hasTarget: Boolean(dashboard.target_school),
      targetCurrent: targetReadout(activeTarget?.current_gap_rank_range, activeTarget?.current_relation),
      targetRelation: targetReadout(activeTarget?.projected_gap_rank_range, activeTarget?.projected_relation),
      targetRank: formatRange(activeTarget?.school_rank_range)
    }
  },

  retry() { this.loadDashboard() },
  // 页面不可见时暂停示例动画，返回后接着播放。
  onHide() { this.visible = false; clearTimeout(this.pollTimer); this.setData({ playing: false }) },
  onUnload() { this.onHide(); this.loadTicket = (this.loadTicket || 0) + 1 },
  async retryAnalysis() {
    if (this.data.retrying) return
    this.setData({ retrying: true })
    try {
      await request({ path: `/exams/${this.data.dashboard.latest_exam.id}/retry`, method: 'POST' })
      await this.loadDashboard()
    } catch (_) {
      wx.showToast({ title: '暂时无法重试，请稍后再试', icon: 'none' })
    } finally {
      this.setData({ retrying: false })
    }
  },
  goToEntry() { return startEntry() },
  openExample() { wx.navigateTo({url:'/pages/analysis/index?example=1'}) },
  goToAnalysis() {
    const id = this.data.dashboard?.latest_exam?.id
    wx.navigateTo({ url: '/pages/analysis/index' + (id ? '?exam_id=' + encodeURIComponent(id) : '') })
  },
  openTarget() {
    const {target_school, cohort_year, admission_region, forecast} = this.data.dashboard
    const target = forecast?.target_comparison
    const boundary = target && target.school === target_school ? target.school_rank_range : null
    openResultSchool({name:target_school, year:cohort_year, region:admission_region,
      scenario:forecast?.current_snapshot, boundary, historical:!boundary})
  },
  openSchool(event) {
    const { cohort_year: year, admission_region: region } = this.data.dashboard
    const key = event.currentTarget.dataset.scenario
    const scenario = key === 'projection' ? this.data.home?.projection : this.data.home?.current
    const name = event.currentTarget.dataset.name
    openResultSchool({name, year, region, scenario, boundary:scenario?.school_fit?.[name]?.rank_range})
  },
  goSchools(event) {
    const key = event.currentTarget.dataset.scenario
    const home = this.data.home
    const card = home.cards?.find(item => item.key === key)
    const scenario = card?.scenario || home[key]
    const { cohort_year: year, admission_region: region } = this.data.dashboard
    openRecommendations(scenario, { region, year, title: card?.title, label: card?.label, score: card?.score })
  },
  findSchools() {
    const { cohort_year: year, admission_region: region } = this.data.dashboard || {cohort_year:2027,admission_region:'西安城六区'}
    wx.navigateTo({ url: `/pages/schools/index?year=${year}&region=${encodeURIComponent(admissionRegion(region))}&browse=1` })
  },
  findHistoricalSchools(event) {
    const card = this.data.home.cards.find(item => item.key === event.currentTarget.dataset.scenario)
    if (!card) return
    const { cohort_year: year, admission_region: region } = this.data.dashboard
    openHistoricalSchools({ region, year, scenario: card.scenario, score: card.key === 'current' ? card.score : null })
  },
  goToScores() { wx.redirectTo({ url: '/pages/scores/index' }) },
  showProfile() {
    if (this.data.dashboard?.profile_complete) wx.redirectTo({ url: '/pages/profile/index' })
    else wx.navigateTo({ url: '/pages/profile/index' })
  }
})
