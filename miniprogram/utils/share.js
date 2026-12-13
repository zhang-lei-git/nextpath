// 转发卡片内容。规则见 docs/design/DES-SHARE-017-share-cards.md。
// 卡片一律使用固定封面，标题与路径只含公开参数，不含孩子的任何信息。
const { decodeOption, admissionRegion } = require('./navigation')

const CHANNEL_PATTERN = /^[a-z0-9_-]{1,24}$/
const COVERS = {
  home: '/assets/share/home.png',
  example: '/assets/share/example.png',
  schools: '/assets/share/schools.png',
  school: '/assets/share/school.png'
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

function toQuery(params) {
  return Object.keys(params)
    .filter(key => params[key] !== '' && params[key] != null)
    .map(key => `${key}=${encodeURIComponent(params[key])}`)
    .join('&')
}

function build(kind, options = {}) {
  const year = Number(options.year) || 2027
  const region = admissionRegion(options.region)
  if (kind === 'example') {
    return { cover: 'example', title: '一份模考分析示例：分数涨了，选校范围会变吗', path: '/pages/analysis/index', params: { example: '1' } }
  }
  if (kind === 'schools') {
    return { cover: 'schools', title: `${region}高中查询：区域、办学性质、往年招生信息`, path: '/pages/schools/index', params: { year, region, browse: '1' } }
  }
  if (kind === 'school') {
    const name = decodeOption(options.name)
    if (!name) return build('schools', options)
    return { cover: 'school', title: `${name}｜高中资料查询`, path: '/pages/school-detail/index',
      params: { name, region, year, code: decodeOption(options.code), campus: decodeOption(options.campus) } }
  }
  return { cover: 'home', title: '西安中考家长助手：看清孩子的位置和选校范围', path: '/pages/home/index', params: {} }
}

function content(kind, options, from) {
  const item = build(kind, options)
  const query = toQuery({ ...item.params, ch: activeChannel(options), from })
  return { title: item.title, imageUrl: COVERS[item.cover], path: item.path, query }
}

// 转发给好友或群：需要 path。
function shareMessage(kind, options) {
  const item = content(kind, options, 'share')
  return { title: item.title, imageUrl: item.imageUrl, path: item.query ? `${item.path}?${item.query}` : item.path }
}

// 分享到朋友圈：只有 query，落在当前页面。
function shareTimeline(kind, options) {
  const item = content(kind, options, 'timeline')
  return { title: item.title, imageUrl: item.imageUrl, query: item.query }
}

module.exports = { shareMessage, shareTimeline, cleanChannel }
