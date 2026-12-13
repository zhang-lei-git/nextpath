// 朋友圈单页模式的公开示例预览，所有页面共用。只展示，不带按钮、不跳转、不发请求。
const { buildTimelinePreview } = require('../../utils/timeline-preview')

Component({
  data: { preview: buildTimelinePreview() }
})
