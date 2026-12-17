import { addMonths, subMonths, differenceInCalendarDays, format } from 'date-fns'

/**
 * Normalizes the month start day to a valid integer between 1 and 31.
 */
export function normalizeStartDay(day) {
    const parsed = parseInt(day, 10)
    if (isNaN(parsed) || parsed < 1) return 1
    if (parsed > 31) return 31
    return parsed
}

/**
 * Returns the clamped day of month for a given year and 0-indexed month.
 * E.g. clampDay(2026, 1, 30) -> 28 (Feb 2026 has 28 days).
 */
function clampDay(year, month, day) {
    const lastDay = new Date(year, month + 1, 0).getDate()
    return Math.min(day, lastDay)
}

/**
 * Computes the exact [start, end] range for a financial period anchored to a calendar month.
 *
 * Naming convention ("majority of days"):
 * - startDay === 1: Standard calendar month (1st -> last day of month).
 * - startDay 2..15: Period starts in `anchorMonth` (e.g. 10 Nov -> 9 Dec is "November").
 * - startDay 16..31: Period starts in `anchorMonth - 1` and ends in `anchorMonth`
 *   (e.g. 25 Nov -> 24 Dec is "December", since most days fall in December).
 *
 * Every consecutive month period connects seamlessly with zero gaps and zero overlaps.
 */
export function getPeriodRange(anchorDate, startDay = 1) {
    const d = normalizeStartDay(startDay)
    const base = anchorDate instanceof Date ? anchorDate : new Date(anchorDate)
    const year = base.getFullYear()
    const month = base.getMonth()

    let start
    let end

    if (d === 1) {
        start = new Date(year, month, 1, 0, 0, 0, 0)
        end = new Date(year, month + 1, 0, 23, 59, 59, 999)
    } else if (d <= 15) {
        const startClamped = clampDay(year, month, d)
        start = new Date(year, month, startClamped, 0, 0, 0, 0)

        const nextAnchor = new Date(year, month + 1, 1)
        const nextY = nextAnchor.getFullYear()
        const nextM = nextAnchor.getMonth()
        const nextClamped = clampDay(nextY, nextM, d)
        const nextPeriodStart = new Date(nextY, nextM, nextClamped, 0, 0, 0, 0)
        end = new Date(nextPeriodStart.getTime() - 1)
    } else {
        const prevAnchor = new Date(year, month - 1, 1)
        const prevY = prevAnchor.getFullYear()
        const prevM = prevAnchor.getMonth()
        const prevClamped = clampDay(prevY, prevM, d)
        start = new Date(prevY, prevM, prevClamped, 0, 0, 0, 0)

        const currClamped = clampDay(year, month, d)
        const nextPeriodStart = new Date(year, month, currClamped, 0, 0, 0, 0)
        end = new Date(nextPeriodStart.getTime() - 1)
    }

    const daysCount = differenceInCalendarDays(end, start) + 1

    return {
        start,
        end,
        daysCount,
        isCustom: d !== 1
    }
}

/**
 * Given any real date (e.g. today), returns the anchor Date (1st of that anchor month)
 * whose financial period contains `targetDate`.
 */
export function getPeriodAnchorForDate(targetDate, startDay = 1) {
    const d = targetDate instanceof Date ? targetDate : new Date(targetDate)
    const base = new Date(d.getFullYear(), d.getMonth(), 1)
    const range = getPeriodRange(base, startDay)

    if (d < range.start) {
        return subMonths(base, 1)
    }
    if (d > range.end) {
        return addMonths(base, 1)
    }
    return base
}

/**
 * Formats a compact range subtitle for custom periods (e.g. "25 nov – 24 dic").
 * Returns null if startDay === 1 (standard calendar month).
 */
export function formatPeriodRange(anchorDate, startDay = 1, locale) {
    const d = normalizeStartDay(startDay)
    if (d === 1) return null
    const { start, end } = getPeriodRange(anchorDate, d)
    const opts = locale ? { locale } : undefined
    return `${format(start, 'd MMM', opts)} – ${format(end, 'd MMM', opts)}`
}
