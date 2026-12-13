const { API_BASE_URL } = require('./utils/config')
const { cleanChannel } = require('./utils/share')
const PRIVACY_VERSION = '2026-10-20'

App({
  onLaunch(options) {
    this.rememberChannel(options)
    this.globalData.accessToken = wx.getStorageSync('nextpath_access_token') || ''
    this.globalData.privacyAccepted = wx.getStorageSync('nextpath_privacy_version') === PRIVACY_VERSION
  },
  onShow(options) { this.rememberChannel(options) },
  // 渠道码只留在内存里，以最近一次分享入口为准；不写本地存储，也不上传。
  // 从分享链接进入（带 ch 或 from）时重新赋值，链接没有渠道码就清空；
  // 普通切回前台（没有这两个参数）保持不变。
  rememberChannel(options) {
    const query = (options && options.query) || {}
    if (!('ch' in query) && !('from' in query)) return
    this.globalData.channel = cleanChannel(query.ch)
  },
  isSignedIn() {
    return Boolean(this.globalData.accessToken && this.globalData.privacyAccepted)
  },
  whenIdentityReady() {
    if (this.isSignedIn()) return Promise.resolve()
    const error = new Error('请先登录后使用个人成绩服务')
    error.status = 401
    return Promise.reject(error)
  },
  openLogin(intent = 'home') {
    const target = ['entry', 'profile'].includes(intent) ? intent : 'home'
    wx.navigateTo({ url: '/pages/login/index?intent=' + target })
  },
  clearIdentity() {
    const token = this.globalData.accessToken
    this.globalData.accessToken = ''
    this.globalData.privacyAccepted = false
    wx.removeStorageSync('nextpath_access_token')
    wx.removeStorageSync('nextpath_privacy_version')
    const prefix = token ? 'nextpath-score-draft-' + token.slice(-12) + '-' : ''
    if (prefix && wx.getStorageInfoSync) {
      for (const key of wx.getStorageInfoSync().keys || []) {
        if (key.startsWith(prefix)) wx.removeStorageSync(key)
      }
    }
    require('./utils/recommendations').clearRecommendations()
  },
  leavePersonalService() {
    this.clearIdentity()
    wx.reLaunch({ url: '/pages/home/index' })
  },
  async login() {
    if (this.loginPromise) return this.loginPromise
    this.loginPromise = this.performLogin()
    try { return await this.loginPromise } finally { this.loginPromise = null }
  },
  async performLogin() {
    if (typeof wx.requirePrivacyAuthorize === 'function') {
      await new Promise((resolve, reject) => wx.requirePrivacyAuthorize({
        success: resolve,
        fail: () => reject(new Error('请先同意微信隐私保护指引'))
      }))
    }
    const code = await new Promise((resolve, reject) => wx.login({
      timeout: 10000,
      success: (result) => result.code ? resolve(result.code) : reject(new Error('暂时无法获取微信登录凭证，请重试')),
      fail: () => reject(new Error('微信登录未完成，请重试'))
    }))
    const token = await new Promise((resolve, reject) => wx.request({
      url: `${API_BASE_URL}/auth/wechat`,
      method: 'POST', timeout: 15000,
      data: { code, guardian_consent: true, privacy_version: PRIVACY_VERSION },
      success: ({ statusCode, data }) => {
        if (statusCode >= 200 && statusCode < 300 && data && data.access_token) resolve(data.access_token)
        else reject(new Error(data && typeof data.detail === 'string' ? data.detail : '登录失败，请稍后重试'))
      },
      fail: () => reject(new Error('暂时无法连接，请检查网络后重试'))
    }))
    this.globalData.accessToken = token
    this.globalData.privacyAccepted = true
    wx.setStorageSync('nextpath_access_token', token)
    wx.setStorageSync('nextpath_privacy_version', PRIVACY_VERSION)
  },
  globalData: { accessToken: '', privacyAccepted: false, channel: '' }
})
