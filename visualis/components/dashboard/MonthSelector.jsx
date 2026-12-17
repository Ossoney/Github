'use client'

import { useStore } from '@/hooks/useStore'
import { Button } from '@/components/ui/UI'
import { ChevronLeft, ChevronRight, Calendar } from 'lucide-react'
import { format } from 'date-fns'
import { useLanguage } from '@/lib/i18n'
import { formatPeriodRange } from '@/lib/period'
import Link from 'next/link'

export function MonthSelector() {
    const { currentDate, nextMonth, prevMonth, monthStartDay, periodLabelMode } = useStore()
    const { locale } = useLanguage()

    const monthTitle = format(currentDate, 'MMMM yyyy', { locale })
    const customRangeLabel = formatPeriodRange(currentDate, monthStartDay, locale)

    const isRangePrimary = Boolean(customRangeLabel) && periodLabelMode === 'range'
    const primaryLabel = isRangePrimary ? customRangeLabel : monthTitle
    const secondaryLabel = customRangeLabel ? (isRangePrimary ? monthTitle : customRangeLabel) : null

    return (
        <div className="flex items-center justify-between bg-slate-900/50 p-2 rounded-2xl border border-slate-800 backdrop-blur-md">
            <Button variant="ghost" size="icon" onClick={prevMonth} className="text-slate-400 hover:text-sky-400">
                <ChevronLeft className="w-6 h-6" />
            </Button>

            <Link href="/calendar" className="flex flex-col items-center group cursor-pointer transition-colors">
                <div className="flex items-center gap-2">
                    <Calendar className="w-5 h-5 text-slate-500 group-hover:text-sky-400 transition-colors shrink-0" />
                    <span className="text-xl sm:text-2xl font-bold text-slate-200 group-hover:text-sky-400 transition-colors capitalize tracking-wide text-center">
                        {primaryLabel}
                    </span>
                </div>
                {secondaryLabel && (
                    <span className="text-[11px] font-medium text-sky-400/80 tracking-wide capitalize">
                        {secondaryLabel}
                    </span>
                )}
            </Link>

            <Button variant="ghost" size="icon" onClick={nextMonth} className="text-slate-400 hover:text-sky-400">
                <ChevronRight className="w-6 h-6" />
            </Button>
        </div>
    )
}
