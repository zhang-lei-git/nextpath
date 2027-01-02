// 运行：node --test miniprogram-tests/p5-3-commuter-zone-and-login-home.test.js
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const root = path.resolve(__dirname, '../miniprogram')
const navigation = require('../miniprogram/utils/navigation')

function loadPage(relPath, { requestImpl, wxOverrides = {}, appOverrides = {}, currentPages = [] } = {}) {
  let definition
  const pageWx = {
    showToast() {},
    showModal() {},
    navigateTo() {},
    redirectTo() {},
    reLaunch() {},
    setNavigationBarTitle() {},
    getStorageSync() { return null },
    setStorageSync() {},
    removeStorageSync() {},
    ...wxOverrides
  }
  const appInstance = {
    isSignedIn: () => true,
    login: async () => {},
    clearIdentity: () => {},
    globalData: { accessToken: 'test-token-p5-3', privacyAccepted: true },
    ...appOverrides
  }
  const recommendations = { exports: {} }
  vm.runInNewContext(fs.readFileSync(path.join(root, 'utils/recommendations.js'), 'utf8'), {
    module: recommendations,
    require: name => name.endsWith('/confidence-guardrails')
      ? require(path.join(root, 'utils/confidence-guardrails.js'))
      : navigation,
    wx: pageWx
  })
  const sandbox = {
    Page: p => { definition = p },
    Component: p => { definition = p },
    getApp: () => appInstance,
    getCurrentPages: () => currentPages,
    wx: pageWx,
    setTimeout: fn => { fn(); return 0 },
    clearTimeout: () => {},
    console,
    require: name => {
      if (String(name).endsWith('/share')) return require(path.join(root, 'utils/share.js'))
      if (String(name).endsWith('/onboarding')) return { signedIn: () => appInstance.isSignedIn(), startEntry: () => {} }
      if (String(name).endsWith('/recommendations')) return recommendations.exports
      if (String(name).endsWith('/navigation')) return navigation
      if (/\/(report-view|home-sample|confidence-guardrails|format-utils)$/.test(name)) {
        return require(path.join(root, 'utils', path.basename(name)))
      }
      if (String(name).endsWith('/guest-example')) return require(path.join(root, 'utils/guest-example.js'))
      return { request: requestImpl || (async () => ({})), track: () => {}, uploadScoreImage: async () => ({}) }
    }
  }
  vm.runInNewContext(fs.readFileSync(path.join(root, relPath), 'utf8'), sandbox)
  definition.data = JSON.parse(JSON.stringify(definition.data || {}))
  definition.setData = function (values, cb) {
    for (const [key, value] of Object.entries(values)) {
      const parts = key.split('.')
      let obj = this.data
      for (const part of parts.slice(0, -1)) obj = obj[part] ||= {}
      obj[parts.at(-1)] = value
    }
    cb?.()
  }
  return { page: definition, recommendations: recommendations.exports }
}

function validateWxmlConditionalChains(wxml, fileLabel) {
  const cleaned = wxml.replace(/<!--[\s\S]*?-->/g, '')
  const tokenRe = /<(\/)?([a-zA-Z][\w-]*)([^>]*?)(\/)?>/g
  const prevCondByDepth = [null]
  let match
  while ((match = tokenRe.exec(cleaned)) !== null) {
    const [, isClose, , attrs, selfClose] = match
    if (isClose) {
      prevCondByDepth.pop()
      continue
    }
    const hasIf = /\bwx:if\s*=/.test(attrs)
    const hasElif = /\bwx:elif\s*=/.test(attrs)
    const hasElse = /\bwx:else(?:\b|=|\s|$)/.test(attrs)
    const depth = prevCondByDepth.length - 1
    if (hasElif || hasElse) {
      const prev = prevCondByDepth[depth]
      assert.ok(
        prev === 'if' || prev === 'elif',
        `${fileLabel}: detached ${hasElse ? 'wx:else' : 'wx:elif'} (prev=${prev})`
      )
    }
    prevCondByDepth[depth] = hasIf ? 'if' : hasElif ? 'elif' : hasElse ? 'else' : null
    if (!selfClose) prevCondByDepth.push(null)
  }
}

test('P5-3 登录后自动跳转首页（不留在「我的」页面），首页在未建档与已建档均流畅展示', async () => {
  // 1. 从「我的」(intent=profile) 登录成功后，直接 wx.reLaunch 跳转 /pages/home/index
  const launches = []
  const redirects = []
  const { page: loginFromProfile } = loadPage('pages/login/index.js', {
    wxOverrides: {
      reLaunch: ({ url }) => launches.push(url),
      redirectTo: ({ url }) => redirects.push(url)
    }
  })
  loginFromProfile.onLoad({ intent: 'profile' })
  loginFromProfile.data.agreed = true
  await loginFromProfile.login()
  assert.deepEqual(launches, ['/pages/home/index'])
  assert.deepEqual(redirects, [])

  // 2. 从普通入口 (intent=home) 登录成功后，直接 wx.reLaunch 跳转 /pages/home/index
  launches.length = 0
  const { page: loginFromHome } = loadPage('pages/login/index.js', {
    wxOverrides: {
      reLaunch: ({ url }) => launches.push(url),
      redirectTo: ({ url }) => redirects.push(url)
    }
  })
  loginFromHome.onLoad({ intent: 'home' })
  loginFromHome.data.agreed = true
  await loginFromHome.login()
  assert.deepEqual(launches, ['/pages/home/index'])

  // 3. 明确点击「录入成绩」(intent=entry) 保持原引导链路：未建档跳 profile?intent=entry，已建档跳 score-entry
  launches.length = 0
  redirects.length = 0
  const { page: loginEntryNew } = loadPage('pages/login/index.js', {
    requestImpl: async () => ({ student_name: '', junior_school: '', grade: '初三' }),
    wxOverrides: {
      reLaunch: ({ url }) => launches.push(url),
      redirectTo: ({ url }) => redirects.push(url)
    },
    currentPages: [{}, {}]
  })
  loginEntryNew.onLoad({ intent: 'entry' })
  loginEntryNew.data.agreed = true
  await loginEntryNew.login()
  assert.deepEqual(redirects, ['/pages/profile/index?intent=entry'])

  redirects.length = 0
  const { page: loginEntryDone } = loadPage('pages/login/index.js', {
    requestImpl: async () => ({ student_name: '小远', junior_school: '西安高新一中初级中学', grade: '初三' }),
    wxOverrides: {
      reLaunch: ({ url }) => launches.push(url),
      redirectTo: ({ url }) => redirects.push(url)
    },
    currentPages: [{}, {}]
  })
  loginEntryDone.onLoad({ intent: 'entry' })
  loginEntryDone.data.agreed = true
  await loginEntryDone.login()
  assert.deepEqual(redirects, ['/pages/score-entry/index'])

  // 4. 首页在未建档时流畅引导建档
  const { page: homeIncomplete } = loadPage('pages/home/index.js', {
    requestImpl: async () => ({
      profile_complete: false,
      student_name: '',
      cohort_year: 2027,
      admission_region: '西安城六区',
      latest_exam: null,
      forecast: null
    })
  })
  await homeIncomplete.loadDashboard()
  assert.equal(homeIncomplete.data.guest, false)
  assert.equal(homeIncomplete.data.dashboard.profile_complete, false)
  assert.equal(homeIncomplete.data.home.headerSchool, '完善孩子档案')
})

test('P5-3 首页保持 v4 极简（零区域筛选栏）、优先展示 commuter_zone，并向列表页透传偏好板块', () => {
  const routes = []
  let emittedPayload = null
  const { page: home } = loadPage('pages/home/index.js', {
    wxOverrides: {
      navigateTo({ url, success }) {
        routes.push(url)
        success?.({ eventChannel: { emit: (_, payload) => { emittedPayload = payload } } })
      }
    }
  })

  const dashboard = {
    profile_complete: true,
    cohort_year: 2027,
    admission_region: '西安城六区',
    junior_school: '西安高新一中初级中学',
    class_type_standard: '平行',
    target_school: '高新区第四完全中学',
    preferred_zones: [],
    latest_exam: {
      id: 'exam-1',
      name: '训练7',
      total_score: 478.25,
      inclusive_total_score: 538.25,
      total_full_mark: 640,
      class_rank: 29,
      analysis_status: 'completed'
    },
    forecast: {
      projection_basis: 'junior_school_tier_prior',
      junior_tier_code: 'T1',
      has_distinct_views: true,
      reference_year: 2026,
      preferred_commuter_zones: ['高新区'],
      inferred_commuter_zones: ['高新区'],
      current_snapshot: {
        position_available: true,
        total_range: [538.25, 538.25],
        total_full_mark: 640,
        estimated_rank_range: [38300, 43300],
        estimated_percentile_range: [47.6, 53.7],
        school_candidates: { reach: ['A'], match: ['B'], safe: ['C'] },
        school_guardrails: {}
      },
      reasonable_projection: {
        position_available: true,
        total_range: [557.2, 584.1],
        total_full_mark: 640,
        estimated_rank_range: [18800, 32300],
        estimated_percentile_range: [23.4, 40.1],
        school_candidates: {
          reach: ['西安市雁塔区第二中学'],
          match: ['西安高新第三中学', '西安市经开第二中学'],
          safe: ['西安市西电中学']
        },
        school_guardrails: {
          西安高新第三中学: {
            confidence_grade: 'B_high',
            display_value_mode: 'narrow_interval',
            display_score_text: '572 分',
            display_interval: [572, 572],
            district: '雁塔区',
            commuter_zone: '高新区',
            school_nature: '公办',
            reference_rank: 25100,
            caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
          },
          西安市经开第二中学: {
            confidence_grade: 'B_high',
            display_value_mode: 'narrow_interval',
            display_score_text: '555 分',
            display_interval: [555, 555],
            district: '未央区',
            commuter_zone: '经开区',
            school_nature: '公办',
            reference_rank: 33200,
            caliber_tags: { reference_year: 2026, admission_type: '统招', score_full_mark: 640 }
          }
        }
      }
    }
  }

  const view = home.buildHomeView(dashboard)
  home.setData({ dashboard, home: view, viewMode: view.defaultViewMode, activeTier: view.defaultTier })

  // P5-4 默认激活「冲」档，切到「稳」档校验左侧区域标签优先展示精准 commuter_zone（高新区/经开区，而非旧行政区雁塔/未央）
  assert.equal(home.data.activeTier, 'reach')
  home.switchTier({ currentTarget: { dataset: { tier: 'match' } } })
  assert.equal(home.data.home.activeTierGroup.rows[0].areaText, '高新区 · 公办')
  assert.equal(home.data.home.activeTierGroup.rows[1].areaText, '经开区 · 公办')

  // 点击「全部 N 所」与「查看该档全部」均透传 preferredZones / inferredZones
  home.goSchools({ currentTarget: { dataset: { scenario: 'projection' } } })
  assert.deepEqual(emittedPayload.preferredZones, ['高新区'])
  assert.deepEqual(emittedPayload.inferredZones, ['高新区'])

  home.goTierSchools({ currentTarget: { dataset: { scenario: 'projection', tier: 'match' } } })
  assert.equal(emittedPayload.initialTier, 'match')
  assert.deepEqual(emittedPayload.preferredZones, ['高新区'])
  assert.deepEqual(emittedPayload.inferredZones, ['高新区'])

  // 首页 WXML 绝不出现区域筛选胶囊
  const homeWxml = fs.readFileSync(path.join(root, 'pages/home/index.wxml'), 'utf8')
  assert.ok(!homeWxml.includes('zone-pill'))
  assert.ok(!homeWxml.includes('全部区域'))
  assert.ok(!homeWxml.includes('toggleZoneFilter'))
})

test('P5-3 二级列表页平级多选区域胶囊：系统推断板块置顶首位、支持多选/取消/重置与温和空态', () => {
  const { page: schools } = loadPage('pages/schools/index.js', {
    requestImpl: async () => ({ schools: [], filters: {} })
  })

  schools.showRecommendations({
    title: '综合预估',
    preferredZones: ['高新区'],
    inferredZones: ['高新区'],
    groups: [
      {
        key: 'reach',
        label: '冲',
        count: 2,
        schools: ['西安市雁塔区第二中学', '陕西师范大学陆港高级中学'],
        provisionalSchools: [],
        fit: {},
        guardrails: {
          西安市雁塔区第二中学: { commuter_zone: '雁塔区', district: '雁塔区', school_nature: '公办' },
          陕西师范大学陆港高级中学: { commuter_zone: '浐灞国际港', district: '浐灞国际港', school_nature: '公办' }
        }
      },
      {
        key: 'match',
        label: '稳',
        count: 3,
        schools: ['西安高新第三中学', '西安市第八十二中学', '西安市曲江第一中学'],
        provisionalSchools: [],
        fit: {},
        guardrails: {
          西安高新第三中学: { commuter_zone: '高新区', district: '高新区', school_nature: '公办' },
          西安市第八十二中学: { commuter_zone: '碑林区', district: '碑林区', school_nature: '公办' },
          西安市曲江第一中学: { commuter_zone: '曲江新区', district: '曲江新区', school_nature: '公办' }
        }
      },
      {
        key: 'safe',
        label: '保',
        count: 1,
        schools: ['西安市经开第二中学'],
        provisionalSchools: [],
        fit: {},
        guardrails: {
          西安市经开第二中学: { commuter_zone: '经开区', district: '经开区', school_nature: '公办' }
        }
      }
    ]
  })

  // 11 个平级西安板块完整存在，且系统推断板块「高新区」自动置顶排在第一位
  assert.equal(schools.data.zonePills.length, 11)
  assert.equal(schools.data.zonePills[0].zone, '高新区')
  assert.equal(schools.data.zonePills[0].pinned, true)
  for (const dev of ['高新区', '曲江新区', '经开区', '航天基地', '浐灞国际港']) {
    assert.ok(schools.data.zonePills.some(p => p.zone === dev), `Missing flat dev zone: ${dev}`)
  }
  assert.deepEqual([...schools.data.selectedZones], [])
  assert.equal(schools.data.shownTotal, 6)
  assert.equal(schools.data.zoneFilterEmpty, false)

  // 单选「高新区」
  schools.toggleZoneFilter({ currentTarget: { dataset: { zone: '高新区' } } })
  assert.deepEqual([...schools.data.selectedZones], ['高新区'])
  assert.equal(schools.data.shownTotal, 1)
  assert.equal(schools.data.shownGroups.find(g => g.key === 'match').rows[0].name, '西安高新第三中学')

  // 多选叠加「雁塔区」+「碑林区」
  schools.toggleZoneFilter({ currentTarget: { dataset: { zone: '雁塔区' } } })
  schools.toggleZoneFilter({ currentTarget: { dataset: { zone: '碑林区' } } })
  assert.deepEqual([...schools.data.selectedZones], ['高新区', '雁塔区', '碑林区'])
  assert.equal(schools.data.shownTotal, 3)

  // 再次点击「高新区」取消选中
  schools.toggleZoneFilter({ currentTarget: { dataset: { zone: '高新区' } } })
  assert.deepEqual([...schools.data.selectedZones], ['雁塔区', '碑林区'])
  assert.equal(schools.data.shownTotal, 2)

  // 点击「全部区域」恢复全城展示
  schools.clearZoneFilters()
  assert.deepEqual([...schools.data.selectedZones], [])
  assert.equal(schools.data.shownTotal, 6)
  assert.equal(schools.data.zoneFilterEmpty, false)

  // 仅选无匹配学校的区域「航天基地」-> 温和空态激活
  schools.toggleZoneFilter({ currentTarget: { dataset: { zone: '航天基地' } } })
  assert.equal(schools.data.shownTotal, 0)
  assert.equal(schools.data.zoneFilterEmpty, true)

  // 重置恢复
  schools.resetGroupFilters()
  assert.deepEqual([...schools.data.selectedZones], [])
  assert.equal(schools.data.shownTotal, 6)
  assert.equal(schools.data.zoneFilterEmpty, false)

  // 推断板块在非首位时也能置顶首位（如推断为「经开区」）
  schools.showRecommendations({
    title: '经开测试',
    preferredZones: ['经开区'],
    inferredZones: ['经开区'],
    groups: [{ key: 'match', label: '稳', count: 1, schools: ['西安市经开第二中学'], provisionalSchools: [], fit: {}, guardrails: {} }]
  })
  assert.equal(schools.data.zonePills[0].zone, '经开区')
})

test('P5-3 孩子档案页选填「意向区域」：不选可正常保存、多选可提交 preferred_zones', async () => {
  const putPayloads = []
  const { page: profile } = loadPage('pages/profile/index.js', {
    requestImpl: async ({ path: reqPath, method, data }) => {
      if (reqPath === '/profile' && !method) {
        return {
          student_name: '小远',
          junior_school: '西安高新一中初级中学',
          grade: '初三',
          cohort_year: 2027,
          admission_region: '西安城六区',
          class_type_standard: '平行',
          target_school: '高新区第四完全中学',
          preferred_zones: []
        }
      }
      if (reqPath === '/profile' && method === 'PUT') {
        putPayloads.push(JSON.parse(JSON.stringify(data)))
        return data
      }
      return {}
    }
  })

  await profile.onLoad({})
  assert.equal(profile.data.zoneOptions.length, 11)
  assert.deepEqual(profile.data.form.preferred_zones, [])

  // 1. 不选意向区域也可零负担直接保存
  await profile.save()
  assert.equal(putPayloads.length, 1)
  assert.deepEqual(putPayloads[0].preferred_zones, [])

  // 2. 多选「高新区」+「曲江新区」，再次点击「曲江新区」取消后再选「雁塔区」
  profile.togglePreferredZone({ currentTarget: { dataset: { zone: '高新区' } } })
  profile.togglePreferredZone({ currentTarget: { dataset: { zone: '曲江新区' } } })
  profile.togglePreferredZone({ currentTarget: { dataset: { zone: '曲江新区' } } })
  profile.togglePreferredZone({ currentTarget: { dataset: { zone: '雁塔区' } } })
  assert.deepEqual(profile.data.form.preferred_zones, ['高新区', '雁塔区'])
  assert.equal(profile.data.zoneOptions.find(o => o.zone === '高新区').selected, true)
  assert.equal(profile.data.zoneOptions.find(o => o.zone === '雁塔区').selected, true)
  assert.equal(profile.data.zoneOptions.find(o => o.zone === '曲江新区').selected, false)

  await profile.save()
  assert.equal(putPayloads.length, 2)
  assert.deepEqual(putPayloads[1].preferred_zones, ['高新区', '雁塔区'])
})

test('P5-3 WXML 静态合同与条件链合法性检查', () => {
  const homeWxml = fs.readFileSync(path.join(root, 'pages/home/index.wxml'), 'utf8')
  const schoolsWxml = fs.readFileSync(path.join(root, 'pages/schools/index.wxml'), 'utf8')
  const profileWxml = fs.readFileSync(path.join(root, 'pages/profile/index.wxml'), 'utf8')
  const loginWxml = fs.readFileSync(path.join(root, 'pages/login/index.wxml'), 'utf8')

  validateWxmlConditionalChains(homeWxml, 'pages/home/index.wxml')
  validateWxmlConditionalChains(schoolsWxml, 'pages/schools/index.wxml')
  validateWxmlConditionalChains(profileWxml, 'pages/profile/index.wxml')
  validateWxmlConditionalChains(loginWxml, 'pages/login/index.wxml')

  // 二级列表页包含横向滚动区域胶囊与温和空态文案
  assert.ok(schoolsWxml.includes('scroll-x'))
  assert.ok(schoolsWxml.includes('全部区域'))
  assert.ok(schoolsWxml.includes('所选区域暂无匹配学校，可多选邻近区域或切换「全部区域」'))

  // 档案页包含选填意向区域与说明文案
  assert.ok(profileWxml.includes('意向区域'))
  assert.ok(profileWxml.includes('不选则默认按就读初中与目标高中优先推荐附近学校'))
  assert.ok(profileWxml.includes('togglePreferredZone'))
})
