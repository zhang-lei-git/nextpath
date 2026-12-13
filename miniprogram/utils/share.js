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

function activeChannel(options) {
  const own = cleanChannel(options && options.ch)
  if (own) return own
  try {
    const app = typeof getApp === 'function' ? getApp() : null
    return cleanChannel(app && app.globalData && app.globalData.channel)
  } catch (_) { return '' }
}

function reportQuery(options, from) {
  const params = { example: '1', ch: activeChannel(options), from }
  return Object.keys(params)
    .filter(key => params[key])
    .map(key => `${key}=${encodeURIComponent(params[key])}`)
    .join('&')
}

// 转发给好友：需要 path。
function shareMessage(options = {}) {
  return { title: REPORT.title, imageUrl: REPORT.imageUrl, path: `${REPORT.path}?${reportQuery(options, 'share')}` }
}

// 分享到朋友圈：只有 query，落在当前页面（分析报告页），带 example=1 打开示例。
function shareTimeline(options = {}) {
  return { title: REPORT.title, imageUrl: REPORT.imageUrl, query: reportQuery(options, 'timeline') }
}

module.exports = { shareMessage, shareTimeline, cleanChannel }
