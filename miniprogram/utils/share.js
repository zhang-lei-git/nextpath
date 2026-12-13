// 转发卡片内容。规则见 docs/design/DES-SHARE-017-share-cards.md（2.0.0）。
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

// 分享到朋友圈：只有 query，落在当前页面（分析报告页），带 example=1 打开示例。
function shareTimeline(_options = {}) {
  return { title: REPORT.title, imageUrl: REPORT.imageUrl, query: reportQuery('timeline') }
}

// 给页面配置统一加上转发处理函数，页面自己写的同名函数会被覆盖，保证卡片一致。
function withShare(config) {
  return {
    ...config,
    onShareAppMessage() { return shareMessage() },
    onShareTimeline() { return shareTimeline() }
  }
}

module.exports = { shareMessage, shareTimeline, cleanChannel, withShare }
