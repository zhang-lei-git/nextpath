const { withShare } = require('../../utils/share')
const { signedIn, startEntry } = require('../../utils/onboarding')
const { request } = require('../../utils/request')
const { openRecommendations, openHistoricalSchools, openResultSchool } = require('../../utils/recommendations')
const { buildReportView, resolveInclusiveTotalScore, schoolLevel } = require('../../utils/report-view')
const { VIEW_LABELS, formatTotalRangeInt } = require('../../utils/format-utils')

function resolveDefaultTier(groups, preferred = '') {
  if (!Array.isArray(groups) || !groups.length) return 'reach'
  if (preferred) {
    const kept = groups.find(item => item.key === preferred)
    if (kept && (kept.count > 0 || kept.provisionalCount > 0)) return kept.key
  }
  const reach = groups.find(item => item.key === 'reach')
  if (reach && reach.count > 0) return 'reach'
  const match = groups.find(item => item.key === 'match')
  if (match && match.count > 0) return 'match'
  const firstNonEmpty = groups.find(item => item.count > 0 || item.provisionalCount > 0)
  return firstNonEmpty ? firstNonEmpty.key : 'reach'
}

function buildActiveTierDisplay(activeView, tierKey, selectedZone) {
  const tiers = activeView?.tiers
  if (!tiers || !Array.isArray(tiers.groups) || !tiers.groups.length) {
    return { activeTierGroup: null, zonePills: [], visibleRows: [], visibleProvisionalRows: [], activeZone: '全部' }
  }
  const group = tiers.groups.find(item => item.key === tierKey) || tiers.groups[0]
  const zones = Array.isArray(group.zones) && group.zones.length ? group.zones : ['全部']
  const activeZone = zones.includes(selectedZone) ? selectedZone : '全部'
  const zonePills = zones.map(zone => ({ zone, active: zone === activeZone }))
  const filterFn = row => activeZone === '全部' || row.zone === activeZone
  const visibleRows = (group.rows || []).filter(filterFn)
  const visibleProvisionalRows = visibleRows.length === 0 ? (group.provisionalRows || []).filter(filterFn) : []
  return { activeTierGroup: group, zonePills, visibleRows, visibleProvisionalRows, activeZone }
}

Page(withShare({
  data: {
    example: false,
    first: false,
    result: null,
    forecast: null,
    latest: null,
    targetSchool: null,
    reportId: '',
    groups: [],
    view: null,
    viewMode: 'projected',
    trendMode: 'score',
    activeTier: 'reach',
    activeZone: '全部',
    activeView: null,
    activeTierGroup: null,
    zonePills: [],
    visibleRows: [],
    visibleProvisionalRows: [],
    schoolDetails: {},
    year: 2027,
    region: '西安',
    rankRegion: '西安城六区',
    loading: true,
    loadError: false,
    showFooterNote: false,
    feedbackExpanded: false,
    feedbackSubmitting: false,
    feedbackVerdict: '',
    feedbackSubmittedMessage: '',
    feedbackError: ''
  },

  async onLoad(options = {}) {
    this.setData({ example: options.example === '1', first: options.first === '1' && options.example !== '1' })
    if (!this.data.example && !signedIn()) {
      wx.reLaunch({ url: '/pages/home/index' })
      return
    }
    this.examId = options.exam_id || ''
    await this.loadResult()
  },

  async loadResult() {
    clearTimeout(this.pollTimer)
    try {
      const result = this.data.example
        ? require('../../utils/guest-example')
        : await request({ path: '/dashboard' + (this.examId ? '?exam_id=' + encodeURIComponent(this.examId) : ''), retryRead: true })

      let trendPoints = []
      if (!this.data.example) {
        try {
          const trendResp = await request({ path: '/exams/trend', retryRead: true })
          trendPoints = Array.isArray(trendResp?.points) ? trendResp.points : []
        } catch (_) {
          trendPoints = []
        }
      }

      const view = buildReportView(result, { trendPoints })
      const viewMode = view.defaultViewMode
      const activeView = view.views[viewMode]
      const activeTier = resolveDefaultTier(activeView?.tiers?.groups, 'reach')
      const tierDisplay = buildActiveTierDisplay(activeView, activeTier, '全部')

      // Backward-compatible groups structure (comprehensive & current scenarios)
      const observedVal = result.first_screen?.score ?? resolveInclusiveTotalScore(result.latest_exam)
      const groups = [
        {
          key: 'current_snapshot',
          title: VIEW_LABELS.current,
          scenario: result.forecast?.current_snapshot || null,
          observed: observedVal,
          groups: view.views.current.tiers.groups,
          total: view.views.current.tiers.total
        },
        {
          key: 'reasonable_projection',
          title: VIEW_LABELS.projected,
          scenario: result.forecast?.reasonable_projection || null,
          observed: null,
          groups: view.views.projected.tiers.groups,
          total: view.views.projected.tiers.total
        }
      ]

      this.setData({
        result,
        forecast: result.forecast || null,
        latest: result.latest_exam || null,
        targetSchool: result.target_school || null,
        reportId: result.report_id || '',
        analysis: result.parent_analysis || null,
        groups,
        view,
        viewMode,
        trendMode: 'score',
        activeTier,
        activeView,
        activeTierGroup: tierDisplay.activeTierGroup,
        zonePills: tierDisplay.zonePills,
        visibleRows: tierDisplay.visibleRows,
        visibleProvisionalRows: tierDisplay.visibleProvisionalRows,
        activeZone: tierDisplay.activeZone,
        year: result.cohort_year || 2027,
        region: result.admission_region === '西安城六区' ? '西安' : result.admission_region || '西安',
        rankRegion: result.admission_region || '西安城六区',
        loadError: false
      })
    } catch (_) {
      this.setData({ loadError: true })
    } finally {
      this.setData({ loading: false })
    }
    if (!this.closed && this.data.latest && ['pending', 'running'].includes(this.data.latest.analysis_status)) {
      this.pollTimer = setTimeout(() => this.loadResult(), 2500)
    }
  },

  switchView(event) {
    const mode = event.currentTarget.dataset.mode
    if (!['projected', 'current'].includes(mode) || !this.data.view?.views?.[mode]) return
    const activeView = this.data.view.views[mode]
    const nextTier = resolveDefaultTier(activeView?.tiers?.groups, this.data.activeTier)
    const tierDisplay = buildActiveTierDisplay(activeView, nextTier, '全部')
    this.setData({
      viewMode: mode,
      activeView,
      activeTier: nextTier,
      activeTierGroup: tierDisplay.activeTierGroup,
      zonePills: tierDisplay.zonePills,
      visibleRows: tierDisplay.visibleRows,
      visibleProvisionalRows: tierDisplay.visibleProvisionalRows,
      activeZone: tierDisplay.activeZone
    })
  },

  switchTrendMode(event) {
    const mode = event.currentTarget.dataset.mode
    if (!['score', 'rank'].includes(mode)) return
    this.setData({ trendMode: mode })
  },

  switchTier(event) {
    const tier = event.currentTarget.dataset.tier
    if (!['reach', 'match', 'safe'].includes(tier) || !this.data.activeView) return
    const tierDisplay = buildActiveTierDisplay(this.data.activeView, tier, '全部')
    this.setData({
      activeTier: tier,
      activeTierGroup: tierDisplay.activeTierGroup,
      zonePills: tierDisplay.zonePills,
      visibleRows: tierDisplay.visibleRows,
      visibleProvisionalRows: tierDisplay.visibleProvisionalRows,
      activeZone: tierDisplay.activeZone
    })
  },

  selectZone(event) {
    const zone = event.currentTarget.dataset.zone
    if (!zone || !this.data.activeView) return
    const tierDisplay = buildActiveTierDisplay(this.data.activeView, this.data.activeTier, zone)
    this.setData({
      activeZone: tierDisplay.activeZone,
      zonePills: tierDisplay.zonePills,
      visibleRows: tierDisplay.visibleRows,
      visibleProvisionalRows: tierDisplay.visibleProvisionalRows
    })
  },

  toggleFooterNote() {
    this.setData({ showFooterNote: !this.data.showFooterNote })
  },

  toggleJuniorFeedback() {
    this.setData({ feedbackExpanded: !this.data.feedbackExpanded })
  },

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
        feedbackSubmittedMessage: resp?.message || '已记录，将用于持续优化本校往届参考口径。',
        feedbackError: ''
      })
    } catch (error) {
      this.setData({ feedbackError: error?.message || '暂时无法提交反馈，请稍后再试' })
    } finally {
      this.setData({ feedbackSubmitting: false })
    }
  },

  openShareReport() {
    if (this.data.example) {
      wx.showToast({ title: '录入孩子成绩后可生成分享版报告', icon: 'none' })
      return
    }
    const id = this.data.reportId || this.data.result?.report_id
    if (!id) {
      wx.showToast({ title: '报告生成完成后即可打开分享版', icon: 'none' })
      return
    }
    wx.navigateTo({ url: `/pages/report-web/index?id=${encodeURIComponent(id)}&snapshot=1&share=1` })
  },

  _activeScenario() {
    const forecast = this.data.forecast
    if (!forecast) return null
    if (this.data.viewMode === 'current') {
      return forecast.current_snapshot || forecast.reasonable_projection || null
    }
    return forecast.reasonable_projection || forecast.current_snapshot || null
  },

  openTarget() {
    const { targetSchool: name, schoolDetails, year, region, forecast } = this.data
    const details = schoolDetails?.[name]
    const target = forecast?.target_comparison
    const boundary = target && target.school === name ? target.school_rank_range : null
    const scenario = this._activeScenario()
    openResultSchool({
      name,
      year,
      region,
      code: details?.school_code,
      campus: details?.campus,
      scenario,
      boundary,
      historical: this.data.example || !boundary
    })
  },

  openSchool(event) {
    const { school, tier, provisional } = event.currentTarget.dataset
    const details = this.data.schoolDetails?.[school]
    const scenario = this._activeScenario()
    openResultSchool({
      name: school,
      year: this.data.year,
      region: this.data.region,
      code: details?.school_code,
      campus: details?.campus,
      scenario,
      boundary: scenario?.school_fit?.[school]?.rank_range,
      fitTier: tier || this.data.activeTier,
      provisionalSafe: provisional === true || provisional === '1',
      historical: this.data.example
    })
  },

  openGroupSchools(event) {
    const key = event?.currentTarget?.dataset?.key
      || (this.data.viewMode === 'current' ? 'current_snapshot' : 'reasonable_projection')
    const group = this.data.groups.find(item => item.key === key)
    if (!group) return
    if (this.data.example) {
      wx.navigateTo({ url: '/pages/schools/index?example=1&group=' + group.key })
      return
    }
    const isCurrent = group.key === 'current_snapshot'
    const scoreStr = isCurrent
      ? (group.observed != null ? String(group.observed) : '')
      : formatTotalRangeInt(group.scenario?.total_range)
    openRecommendations(group.scenario, {
      region: this.data.region,
      year: this.data.year,
      title: isCurrent ? VIEW_LABELS.current : VIEW_LABELS.projected,
      label: isCurrent ? VIEW_LABELS.current : VIEW_LABELS.projected,
      score: scoreStr,
      initialTier: this.data.activeTier,
      preferredZones: this.data.forecast?.preferred_commuter_zones || [],
      inferredZones: this.data.forecast?.inferred_commuter_zones || []
    })
  },

  findHistoricalSchools(event) {
    const key = event?.currentTarget?.dataset?.key
      || (this.data.viewMode === 'current' ? 'current_snapshot' : 'reasonable_projection')
    const group = this.data.groups.find(item => item.key === key)
    if (!group) return
    openHistoricalSchools({ region: this.data.region, year: this.data.year, scenario: group.scenario, score: group.observed })
  },

  recordNext() { return startEntry() },
  startUsing() { wx.reLaunch({ url: '/pages/home/index' }) },
  retry() { this.loadResult() },
  async retryAnalysis() {
    if (!this.data.latest || this.data.retrying) return
    this.setData({ retrying: true })
    try {
      await request({ path: `/exams/${this.data.latest.id}/retry`, method: 'POST' })
      await this.loadResult()
    } catch (_) {
      wx.showToast({ title: '暂时无法重试', icon: 'none' })
    } finally {
      this.setData({ retrying: false })
    }
  },
  onUnload() { this.closed = true; clearTimeout(this.pollTimer) }
}, { exampleReport: true }))
