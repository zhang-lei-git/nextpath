// 朋友圈单页模式（场景值 1154）的公开预览内容。规则见 DES-SHARE-017（2.1.0）。
// 只用示例数据文件和首页示例卡的同一组格式函数，不读登录态、不发请求、不跳转。
const example = require('./guest-example')
const { buildHomeSample } = require('./home-sample')
const { recommendationGroups } = require('./recommendations')

function buildTimelinePreview() {
  const sample = buildHomeSample(example, recommendationGroups)
  return {
    title: '一份模考分析示例',
    banner: '示例报告 · 虚构成绩，仅展示分析方式。参考2026年公开历史资料，学校建议属于示例。',
    sample,
    hint: '点击屏幕下方“前往小程序”，查看完整示例报告，也可以录入自己孩子的成绩。'
  }
}

module.exports = { buildTimelinePreview }
