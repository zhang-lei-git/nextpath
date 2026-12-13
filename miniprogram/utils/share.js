// 转发卡片内容。规则见 docs/design/DES-SHARE-017-share-cards.md（2.1.0）。
// 所有页面、无论是否登录都可以转发给朋友和分享到朋友圈；不论从哪一页转发，
// 卡片都是同一张示例报告卡片：固定封面、固定标题，落地页是示例报告，
// 只带渠道码和 from，不含孩子信息、考试编号或页面参数。

const CHANNEL_PATTERN = /^[a-z0-9_-]{1,24}$/
const REPORT = {
  title: '一份模考分析示例：分数涨了，选校范围会变吗',
  imageUrl: '/assets/share/example.png',
  path: '/pages/analysis/index'
}

function cleanChannel(value) {
  const text = String(value || '').toLowerCase()
  return CHANNEL_PATTERN.test(text) ? text : ''
}

// 只读应用内存中的渠道码（最近一次分享入口），不读页面参数，
// 这样同一时刻所有页面转发出去的渠道码一致。
function activeChannel() {
  try {
    const app = typeof getApp === 'function' ? getApp() : null
    return cleanChannel(app && app.globalData && app.globalData.channel)
  } catch (_) { return '' }
}

function reportQuery(from) {
  const params = { example: '1', ch: activeChannel(), from }
  return Object.keys(params)
    .filter(key => params[key])
    .map(key => `${key}=${encodeURIComponent(params[key])}`)
    .join('&')
}

// 转发给好友：需要 path。
// 页面参数（考试编号、页面上的 ch 等）一律不带出，参数保留只为兼容调用方。
function shareMessage(_options = {}) {
  return { title: REPORT.title, imageUrl: REPORT.imageUrl, path: `${REPORT.path}?${reportQuery('share')}` }
}

// 分享到朋友圈：只有 query，落在分享来源页。接收方在单页模式看到公开示例预览，
// 进入完整小程序后转到完整示例报告（见下面的 withShare）。
function shareTimeline(_options = {}) {
  return { title: REPORT.title, imageUrl: REPORT.imageUrl, query: reportQuery('timeline') }
}

// 朋友圈单页模式的场景值。单页模式下不能登录、不能跳转，也不能调用 showShareMenu，
// 所以页面不走原来的生命周期，改为展示公开示例预览（components/timeline-preview）。
const TIMELINE_SCENE = 1154
const LIFECYCLE = ['onShow', 'onReady', 'onHide', 'onUnload', 'onPullDownRefresh', 'onReachBottom', 'onPageScroll', 'onResize']

function inTimelineSinglePage() {
  try {
    const read = wx.getEnterOptionsSync || wx.getLaunchOptionsSync
    const options = read ? read.call(wx) : null
    return Number(options && options.scene) === TIMELINE_SCENE
  } catch (_) { return false }
}

// 页面载入时决定走哪条路：
// preview：朋友圈单页模式，只展示示例预览；
// landing：从单页模式“前往小程序”进入完整小程序，落在非报告页时转到完整示例报告；
// normal：其余情况，原页面逻辑不变。
function shareMode(options = {}, exampleReport = false) {
  if (inTimelineSinglePage()) return 'preview'
  if (!exampleReport && options.from === 'timeline' && options.example === '1') return 'landing'
  return 'normal'
}

function showMenu() {
  try { wx.showShareMenu({ menus: ['shareAppMessage', 'shareTimeline'] }) } catch (_) {}
}

// 给页面配置统一加上转发处理函数，页面自己写的同名函数会被覆盖，保证卡片一致。
// 同时接管 onLoad：普通模式下先打开分享菜单再执行原 onLoad；
// 预览、落地模式下原页面的生命周期一律不执行（不鉴权、不请求、不跳回首页）。
// exampleReport：示例报告页本身，带 example=1 时原逻辑就是公开示例，不需要转跳。
function withShare(config, { exampleReport = false } = {}) {
  const page = {
    ...config,
    onShareAppMessage() { return shareMessage() },
    onShareTimeline() { return shareTimeline() },
    onLoad(options = {}) {
      this.shareMode = shareMode(options, exampleReport)
      if (this.shareMode === 'preview') { this.setData({ timelinePreview: true }); return }
      if (this.shareMode === 'landing') {
        // 转走之前先显示预览，避免闪出原页面（如登录页、空白录入表单）。
        this.setData({ timelinePreview: true })
        wx.reLaunch({ url: `${REPORT.path}?${reportQuery('timeline')}` })
        return
      }
      showMenu()
      if (typeof config.onLoad === 'function') return config.onLoad.call(this, options)
    }
  }
  for (const name of LIFECYCLE) {
    if (typeof config[name] !== 'function') continue
    page[name] = function (...args) {
      if (this.shareMode === 'preview' || this.shareMode === 'landing') return
      return config[name].apply(this, args)
    }
  }
  return page
}

module.exports = { shareMessage, shareTimeline, cleanChannel, withShare, shareMode, TIMELINE_SCENE }
