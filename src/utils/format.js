// Small formatting helpers shared by the admin and employee screens.

// '2026-09-24' -> 'Sep 24, 2026'; empty -> a dash.
export function formatDate(isoString) {
  if (!isoString) return '—'
  const [year, month, day] = isoString.split('-').map(Number)
  const date = new Date(year, month - 1, day)
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}

// A local date as 'YYYY-MM-DD' (what <input type="date"> expects).
export const isoDate = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`

// Today in the browser's local time as 'YYYY-MM-DD'.
export function todayIso() {
  return isoDate(new Date())
}

// '2026-09-24' plus `days` days, as 'YYYY-MM-DD'.
export function addDays(iso, days) {
  const [y, m, d] = iso.split('-').map(Number)
  return isoDate(new Date(y, m - 1, d + days))
}

// Whole years from a 'YYYY-MM-DD' birth date to today (0 for pets under a year); '' when there is no date.
export function ageFromDob(dob, today = new Date()) {
  if (!dob) return ''
  const [y, m, d] = dob.split('-').map(Number)
  const years = today.getFullYear() - y - (today.getMonth() + 1 < m || (today.getMonth() + 1 === m && today.getDate() < d) ? 1 : 0)
  return Math.max(0, years)
}

export function formatPrice(amount) {
  return `₱${Number(amount || 0).toFixed(2)}`
}

// A dash for anything that is empty.
export function dash(value) {
  return value === null || value === undefined || value === '' ? '—' : value
}

// CSS class of the status pill in the patients tables.
export function getStatusClass(status) {
  switch (status) {
    case 'Active':
      return 'status-ok'
    case 'Follow-up needed':
      return 'status-follow-up'
    default:
      return 'status-inactive'
  }
}

// True for an embedded image ('data:image/...'); waivers may also be other file types.
export function isImageDataUrl(url) {
  return typeof url === 'string' && url.startsWith('data:image/')
}

// Days until a 'YYYY-MM-DD' expiry date (negative once it has passed); null when there is no date.
export function daysToExpiry(iso) {
  if (!iso) return null
  return Math.round((new Date(`${iso}T00:00`) - new Date(`${todayIso()}T00:00`)) / 86400000)
}

// Expired stock cannot be sold; stock expiring within this many days is flagged so it is used first.
export const EXPIRY_WARN_DAYS = 30
export const isExpired = (item) => (daysToExpiry(item.expiration) ?? 1) < 0
