const { withShare } = require('../../utils/share')
const { request } = require('../../utils/request')
const {
  admissionRegion,
  decodeOption,
  buildOrderedZones,
  sanitizeCommuterZones,
  resolveSchoolCommuterZone
} = require('../../utils/navigation')
const { recommendationGroups, openResultSchool, takeRecommendations } = require('../../utils/recommendations')
const { formatCompactReference, sanitizeSafetyTip } = require('../../utils/confidence-guardrails')

Page(withShare({
  data: {
    rank: '', rankLow: null, rankHigh: null, query: '', band: 'nearby', region: '西安', year: 2027,
    schools: [], groups: [], total: 0, groupTitle: '', scoreLabel: '', score: '', rankText: '',
    softSafetyTip: '',
    recommendation: false, loading: false, failed: false, filtersOpen: false, message: '',
    filters: { district:'', ownership:'', tier:'' }, filterOptions: [], shownGroups: [], shownTotal:0,
    preferredZones: [], inferredZones: [], selectedZones: [], zonePills: [], zoneFilterEmpty: false,
    district:'', ownership:'', browseFilters:[
      { key:'district', label:'所在区', values:['不限'], index:0 },
      { key:'ownership', label:'办学性质', values:['不限'], index:0 }
    ]
  },

  onLoad(options = {}) {
    const region = admissionRegion(options.region)
    const year = Number(options.year) || 2027
    const rankLow = Number(options.rank_low) || null
    const rankHigh = Number(options.rank_high) || null
    const rankText = rankLow && rankHigh ? `${rankLow.toLocaleString()}–${rankHigh.toLocaleString()}` : ''
    const historical = options.historical === '1'
    this.setData({ region, year, historical, scoreRange: historical ? decodeOption(options.score_range) : '',
      fullMark: historical ? Number(options.full_mark) || 0 : 0, rank: options.rank || '', rankLow, rankHigh, rankText,
      band: options.browse === '1' ? 'all' : 'nearby', filtersOpen: options.browse === '1' })
    if (options.example === '1') {
      const result = require('../../utils/guest-example')
      const current = options.group !== 'reasonable_projection'
      const scenario = result.forecast[current ? 'current_snapshot' : 'reasonable_projection']
      this.showRecommendations({groups:recommendationGroups(scenario), example:true,
        title:current ? '示例 · 按现在的成绩看' : '示例 · 按中考预估看',
        label:current ? '本次成绩' : '预计中考',
        score:current ? result.latest_exam.total_score : scenario.total_range?.join('–')})
      return
    }
    if (options.recommendation === '1') {
      this.setData({ recommendation: true, loading: true })
      const payload = options.list_id && takeRecommendations(options.list_id)
      if (payload) {
        this.showRecommendations(payload)
        return
      }
      const channel = this.getOpenerEventChannel?.()
      if (channel?.once) {
        this.groupTimer = setTimeout(() => this.setData({ loading: false, message: '请从升学结果重新打开本组名单。' }), 3000)
        channel.once('recommendations', data => this.showRecommendations(data))
      } else {
        this.setData({ loading: false, message: '请从升学结果重新打开本组名单。' })
      }
      return
    }
    // Links issued by earlier versions still open the saved list.
    const legacyNames = decodeOption(options.names).split('|').filter(Boolean)
    if (legacyNames.length) {
      let schoolTiers = {}
      try { schoolTiers = JSON.parse(decodeOption(options.groups, '{}')) } catch (_) {}
      const groups = recommendationGroups({ school_tiers: schoolTiers })
      if (groups.every(group => !group.count)) groups.push({ key: 'other', label: '学校', count: legacyNames.length, schools: legacyNames })
      this.showRecommendations({ groups })
      return
    }
    return this.search()
  },

  showRecommendations({
    groups,
    title = '',
    label = '',
    score = '',
    initialTier = '',
    preferredZones = [],
    inferredZones = [],
    totalRange = null,
    fullMark = null,
    example = false,
    safetyGuardrailWarning = ''
  }) {
    clearTimeout(this.groupTimer)
    const total = groups.reduce((sum, group) => sum + group.schools.length, 0)
    const softSafetyTip = sanitizeSafetyTip(safetyGuardrailWarning, { grade: null, safetyAnchorEligible: false })
    let parsedRange = Array.isArray(totalRange) && totalRange.length === 2 && totalRange.every(Number.isFinite) ? totalRange : null
    if (!parsedRange && score !== '' && score !== null && score !== undefined) {
      const parts = String(score).split(/[–-]/).map(s => Number(s.trim())).filter(Number.isFinite)
      if (parts.length === 1) parsedRange = [parts[0], parts[0]]
      else if (parts.length === 2) parsedRange = parts
    }
    const matchedTier = initialTier
      ? (groups.find(group => group.key === initialTier || group.label === initialTier)?.label || '')
      : ''
    const cleanPreferred = sanitizeCommuterZones(preferredZones)
    const cleanInferred = sanitizeCommuterZones(inferredZones)
    this.setData({
      example, groups, groupTitle: title, scoreLabel: label, score,
      filters: { ...this.data.filters, tier: matchedTier },
      preferredZones: cleanPreferred,
      inferredZones: cleanInferred,
      selectedZones: [],
      recommendationScoreRange: parsedRange,
      recommendationFullMark: Number.isFinite(Number(fullMark)) && Number(fullMark) > 0 ? Number(fullMark) : (parsedRange ? 640 : 0),
      total,
      softSafetyTip,
      recommendation: true, loading: false, message: ''
    })
    this.applyGroupFilters()
    this.loadDirectory()
    if (title && wx.setNavigationBarTitle) wx.setNavigationBarTitle({ title })
  },

  async loadDirectory() {
    this.setData({ directoryFailed:false })
    try {
      const { region, year } = this.data
      const { schools, filters } = await request({ path:'/data/consumer/school-directory', data:{ region, reference_year:year } })
      if (this.closed) return
      this.directory = Object.create(null)
      for (const school of (schools || [])) {
        const entries = this.directory[school.name] ||= []
        entries.push(school)
      }
      this.directoryFilters = filters
      this.applyGroupFilters()
    } catch (_) { if (!this.closed) this.setData({ directoryFailed:true }) }
  },

  applyGroupFilters() {
    const { groups, filters, selectedZones = [], preferredZones = [], inferredZones = [] } = this.data
    const directory = this.directory || Object.create(null)
    const metadata = Object.values(directory).flat()
    const options = field => ['不限', ...(this.directoryFilters?.[field] || [...new Set(metadata.map(row => row[field]).filter(Boolean))])]
    const filterOptions = [
      { key:'district', label:'所在区', values:options('district') },
      { key:'ownership', label:'办学性质', values:options('ownership') },
      { key:'tier', label:'推荐档位', values:['不限', ...groups.map(group => group.label)] }
    ].map(option => ({ ...option, index:Math.max(0, option.values.indexOf(filters[option.key])) }))

    const orderedZones = buildOrderedZones(preferredZones, inferredZones)
    const pinnedSet = new Set([...preferredZones, ...inferredZones])
    const selectedSet = new Set(selectedZones)
    const zonePills = orderedZones.map(zone => ({
      zone,
      active: selectedSet.has(zone),
      pinned: pinnedSet.has(zone)
    }))

    const shownGroups = groups.filter(group => !filters.tier || group.label === filters.tier).map(group => {
      const toRows = list => (list || []).flatMap(school => {
        const records = directory[school] || []
        const baseGuardrail = group.guardrails?.[school] || group.fit?.[school] || null
        const resolvedZone = resolveSchoolCommuterZone(school, baseGuardrail, records)
        const matches = records.filter(row => {
          const rowZone = resolveSchoolCommuterZone(school, baseGuardrail, [row])
          const zoneOk = selectedSet.size
            ? selectedSet.has(rowZone)
            : (!filters.district || row.district === filters.district || rowZone === filters.district)
          const ownershipOk = !filters.ownership || row.ownership === filters.ownership
          return zoneOk && ownershipOk
        })
        if (selectedSet.size) {
          const fallbackZoneOk = selectedSet.has(resolvedZone)
          if (!matches.length && !fallbackZoneOk) return []
          if (filters.ownership && !matches.length) {
            const gOwner = baseGuardrail?.school_nature || baseGuardrail?.ownership || ''
            if (gOwner !== filters.ownership) return []
          }
        } else if (!matches.length && (filters.district || filters.ownership)) {
          const gOwner = baseGuardrail?.school_nature || baseGuardrail?.ownership || ''
          const districtOk = !filters.district || resolvedZone === filters.district || baseGuardrail?.district === filters.district
          const ownershipOk = !filters.ownership || gOwner === filters.ownership
          if (!(districtOk && ownershipOk && (resolvedZone || gOwner))) return []
        }
        const matched = matches.length === 1 ? matches[0] : null
        const guardrail = baseGuardrail || matched || null
        const dirSummaries = [...new Set(matches.map(row => [
          row.campus === '本部' ? '' : row.campus,
          row.commuter_zone || row.district || resolvedZone,
          row.ownership
        ].filter(Boolean).join(' · ')).filter(Boolean))]
        const fallbackSummary = [resolvedZone, baseGuardrail?.school_nature || baseGuardrail?.ownership || ''].filter(Boolean).join(' · ')
        const summary = dirSummaries.length ? dirSummaries.join(' / ') : fallbackSummary
        return [{
          name: school,
          zone: resolvedZone,
          summary,
          code: matched?.school_code,
          campus: matched?.campus,
          compactRef: formatCompactReference(guardrail)
        }]
      })
      const rows = toRows(group.schools)
      const provisionalRows = rows.length === 0 ? toRows(group.provisionalSchools) : []
      return { ...group, rows, count: rows.length, provisionalRows, provisionalCount: provisionalRows.length }
    })
    const shownTotal = shownGroups.reduce((sum, group) => sum + group.count, 0)
    const shownProvisionalTotal = shownGroups.reduce((sum, group) => sum + group.provisionalCount, 0)
    const zoneFilterEmpty = selectedSet.size > 0 && shownTotal === 0 && shownProvisionalTotal === 0
    this.setData({ shownGroups, filterOptions, zonePills, shownTotal, zoneFilterEmpty })
  },

  toggleZoneFilter(event) {
    const zone = event.currentTarget.dataset.zone
    if (!zone) return
    const current = Array.isArray(this.data.selectedZones) ? [...this.data.selectedZones] : []
    const idx = current.indexOf(zone)
    if (idx >= 0) current.splice(idx, 1)
    else current.push(zone)
    this.setData({
      selectedZones: current,
      filters: { ...this.data.filters, district: '' }
    }, () => this.applyGroupFilters())
  },

  clearZoneFilters() {
    this.setData({
      selectedZones: [],
      filters: { ...this.data.filters, district: '' }
    }, () => this.applyGroupFilters())
  },

  pickGroupFilter(event) {
    const key = event.currentTarget.dataset.key
    const option = this.data.filterOptions.find(item => item.key === key)
    const nextVal = Number(event.detail.value) ? option.values[event.detail.value] : ''
    const nextState = { filters: { ...this.data.filters, [key]: nextVal } }
    if (key === 'district') nextState.selectedZones = []
    this.setData(nextState, () => this.applyGroupFilters())
  },
  resetGroupFilters() {
    this.setData({
      selectedZones: [],
      filters: { district:'', ownership:'', tier:'' }
    }, () => this.applyGroupFilters())
  },

  onUnload() { this.closed = true; clearTimeout(this.groupTimer) },

  browseSchools() {
    const { region, year } = this.data
    wx.navigateTo({ url: `/pages/schools/index?region=${encodeURIComponent(region)}&year=${year}&browse=1` })
  },

  toggleFilters() { this.setData({ filtersOpen: !this.data.filtersOpen }) },
  input(event) {
    const field = event.currentTarget.dataset.field
    this.setData({ [field]: event.detail.value, ...(field === 'rank' ? { rankLow: null, rankHigh: null, rankText: '' } : {}) })
  },
  changeBand(event) {
    this.setData({ band: event.detail.value ? 'all' : 'nearby' }, () => this.search())
  },
  pickBrowseFilter(event) {
    const key = event.currentTarget.dataset.key
    const index = Number(event.detail.value)
    const browseFilters = this.data.browseFilters.map(option => option.key === key ? { ...option, index } : option)
    const option = browseFilters.find(item => item.key === key)
    if (option) this.setData({ browseFilters, [key]:index ? option.values[index] : '' }, () => this.search())
  },
  resetBrowseFilters() {
    this.setData({
      district:'', ownership:'', query:'', rank:'', rankLow:null, rankHigh:null, rankText:'', band:'all',
      browseFilters:this.data.browseFilters.map(option => ({ ...option, index:0 }))
    }, () => this.search())
  },
  async search() {
    const { region, year, query, band, rank, rankLow, rankHigh, district, ownership } = this.data
    if (rank && (!Number.isInteger(Number(rank)) || Number(rank) < 1)) {
      wx.showToast({ title: '请输入正确的全区排名', icon: 'none' })
      return
    }
    const requestId = (this.requestId || 0) + 1
    this.requestId = requestId
    this.setData({ loading: true, failed: false, message: '' })
    try {
      const data = { region, reference_year: year, query, band }
      if (district) data.district = district
      if (ownership) data.ownership = ownership
      if (!this.data.historical && rank) data.rank = Number(rank)
      if (!this.data.historical && rankLow && rankHigh) Object.assign(data, { rank_low: rankLow, rank_high: rankHigh })
      const result = await request({ path: '/data/consumer/school-options', data })
      if (requestId === this.requestId && !this.closed) {
        const browseFilters = this.data.browseFilters.map(option => {
          const values = ['不限', ...new Set([...(result.filters?.[option.key] || []), this.data[option.key]].filter(Boolean))]
          return { ...option, values, index:Math.max(0, values.indexOf(this.data[option.key])) }
        })
        const normalizedSchools = (result.schools || []).map(item => {
          const hideScoreLine = item.confidence_grade === 'D_low_lead' || item.display_value_mode === 'hidden_unverified' || item.ranking_excluded === true
          return {
            ...item,
            hideScoreLine,
            compactRef: hideScoreLine ? '' : formatCompactReference(item)
          }
        })
        this.setData({ schools: normalizedSchools, message:result.message || '', browseFilters })
      }
    } catch (_) {
      if (requestId === this.requestId) this.setData({ schools: [], failed: true, message: '暂时没有加载成功，请重试' })
    } finally {
      if (requestId === this.requestId) this.setData({ loading: false })
    }
  },
  open(event) {
    const {name, code, campus, tier} = event.currentTarget.dataset
    if (this.data.recommendation) {
      const {year, region, rankLow, rankHigh, recommendationScoreRange, recommendationFullMark} = this.data
      const targetGroup = this.data.groups.find(group => group.key === tier)
      const boundary = targetGroup?.fit?.[name]?.rank_range
      const provisionalSafe = Boolean(
        tier === 'safe'
        && (targetGroup?.count || 0) === 0
        && Array.isArray(targetGroup?.provisionalSchools)
        && targetGroup.provisionalSchools.includes(name)
      )
      return openResultSchool({name, year, region, code, campus, boundary, fitTier: tier,
        scoreRange: recommendationScoreRange, fullMark: recommendationFullMark, provisionalSafe,
        historical:this.data.example, scenario:{position_available:Boolean(rankLow && rankHigh),estimated_rank_range:[rankLow,rankHigh]}})
    }
    const identity = [code && 'code=' + encodeURIComponent(code), campus && 'campus=' + encodeURIComponent(campus)].filter(Boolean)
    const historical = this.data.historical
      ? '&historical=1&score_range=' + encodeURIComponent(this.data.scoreRange) + '&full_mark=' + this.data.fullMark : ''
    wx.navigateTo({ url: `/pages/school-detail/index?name=${encodeURIComponent(name)}&region=${encodeURIComponent(this.data.region)}&year=${this.data.year}${identity.length ? '&' + identity.join('&') : ''}${historical}` })
  }
}))
