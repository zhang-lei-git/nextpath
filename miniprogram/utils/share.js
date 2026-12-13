// 转发卡片内容。规则见 docs/design/DES-SHARE-017-share-cards.md。
// 只有分析报告页可以转发。示例报告和个人报告转发出去的都是示例报告卡片：
// 固定封面、固定标题，路径只含公开参数，不含孩子的任何信息。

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

module.exports = { shareMessage, shareTimeline, cleanChannel }
