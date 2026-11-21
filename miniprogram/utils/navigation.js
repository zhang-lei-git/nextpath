// Query values may arrive encoded from navigateTo, or already decoded.
function decodeOption(value, fallback = '') {
  if (!value) return fallback
  try { return decodeURIComponent(String(value)) } catch (_) { return String(value) }
}
function admissionRegion(value) {
  const region = decodeOption(value, '西安')
  return region === '西安城六区' ? '西安' : region
}
module.exports = { decodeOption, admissionRegion }
