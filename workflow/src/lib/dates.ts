// WF-47: server times are stored in the system time zone without an offset. Show them in that
// time zone and name it, so "09:00" never silently means the browser's own zone.
export function systemTimeZone(): string {
  return window.frappe?.boot?.system_timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
}

const NAIVE = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?/

export function formatServerDate(value?: string | null): string {
  if (!value) return '—'
  const text = String(value)
  const zone = systemTimeZone()
  const hasOffset = /(?:Z|[+-]\d{2}:?\d{2})$/.test(text)
  const match = NAIVE.exec(text)
  let date: Date
  let displayZone = zone
  if (match && !hasOffset) {
    // Already system-local: keep the wall-clock value, do not shift it.
    const [, y, mo, d, h, mi, s] = match
    date = new Date(Date.UTC(Number(y), Number(mo) - 1, Number(d), Number(h), Number(mi), Number(s || 0)))
    displayZone = 'UTC'
  } else {
    date = new Date(text)
  }
  if (Number.isNaN(date.getTime())) return text
  try {
    return `${new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short', timeZone: displayZone }).format(date)} (${zone})`
  } catch {
    return `${new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(date)} (${zone})`
  }
}
