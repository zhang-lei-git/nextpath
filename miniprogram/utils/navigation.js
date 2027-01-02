// Query values may arrive encoded from navigateTo, or already decoded.
const XIAN_COMMUTER_ZONES = [
  '高新区',
  '雁塔区',
  '曲江新区',
  '碑林区',
  '莲湖区',
  '新城区',
  '未央区',
  '经开区',
  '航天基地',
  '灞桥区',
  '浐灞国际港'
]
const XIAN_COMMUTER_ZONE_SET = new Set(XIAN_COMMUTER_ZONES)

function decodeOption(value, fallback = '') {
  if (!value) return fallback
  try { return decodeURIComponent(String(value)) } catch (_) { return String(value) }
}
function admissionRegion(value) {
  const region = decodeOption(value, '西安')
  return region === '西安城六区' ? '西安' : region
}
function sanitizeCommuterZones(zones) {
  if (!Array.isArray(zones)) return []
  const result = []
  const seen = new Set()
  for (const raw of zones) {
    if (typeof raw !== 'string') continue
    const val = raw.trim()
    if (val && XIAN_COMMUTER_ZONE_SET.has(val) && !seen.has(val)) {
      seen.add(val)
      result.push(val)
    }
  }
  return result
}
function buildOrderedZones(preferredZones = [], inferredZones = []) {
  const pinned = []
  for (const z of [...sanitizeCommuterZones(preferredZones), ...sanitizeCommuterZones(inferredZones)]) {
    if (!pinned.includes(z)) pinned.push(z)
  }
  const rest = XIAN_COMMUTER_ZONES.filter(z => !pinned.includes(z))
  return [...pinned, ...rest]
}
function resolveSchoolCommuterZone(schoolName, guardrail = null, directoryRecords = []) {
  const fromGuardrail = guardrail?.commuter_zone || guardrail?.district || ''
  if (fromGuardrail && XIAN_COMMUTER_ZONE_SET.has(fromGuardrail)) return fromGuardrail
  for (const rec of (directoryRecords || [])) {
    const z = rec?.commuter_zone || rec?.district || ''
    if (z && XIAN_COMMUTER_ZONE_SET.has(z)) return z
  }
  if (typeof schoolName === 'string' && schoolName) {
    if (/西咸|沣东|沣西|秦汉|泾河|空港|金湾|创新港/.test(schoolName)) return '西咸新区'
    if (/长安校区|长安区|长安一中/.test(schoolName)) return '长安区'
    if (/浐灞|国际港|陆港|港务|铁一中滨河|铁一滨河|滨河高级中学/.test(schoolName)) return '浐灞国际港'
    if (/航天|宇航中学/.test(schoolName)) return '航天基地'
    if (/曲江|湖滨/.test(schoolName)) return '曲江新区'
    if (/经开/.test(schoolName)) return '经开区'
    if (/高新|唐南|逸翠园/.test(schoolName)) return '高新区'
  }
  return fromGuardrail || (directoryRecords?.[0]?.district || '')
}
module.exports = {
  decodeOption,
  admissionRegion,
  XIAN_COMMUTER_ZONES,
  sanitizeCommuterZones,
  buildOrderedZones,
  resolveSchoolCommuterZone
}
