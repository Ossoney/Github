'use client'

import { useLiveQuery } from 'dexie-react-hooks'
import { db } from '@/lib/db'
import { useStore } from '@/hooks/useStore'
import { useLanguage } from '@/lib/i18n'
import { getPeriodRange } from '@/lib/period'
import { Money } from '@/components/ui/Money'
import { cn } from '@/lib/utils'
import { Calculator, ArrowDown } from 'lucide-react'

export function BudgetJumpPill({ targetId = 'budgets-section' }) {
    const { currentDate, selectedWalletId, monthStartDay } = useStore()
    const { t } = useLanguage()

    const summary = useLiveQuery(async () => {
        const { start, end } = getPeriodRange(currentDate, monthStartDay)

        const budgets = await db.budgets.toArray()
        const globalLimit = budgets.find(b => b.type === 'global')?.amount || 0
        const categoryBudgets = budgets.filter(b => b.type === 'category' && b.amount > 0)

        const rawTxs = await db.transactions
            .where('date')
            .between(start, end, true, true)
            .filter(tx => tx.type === 'expense')
            .toArray()

        const txs = selectedWalletId
            ? rawTxs.filter(tx => tx.walletId === selectedWalletId)
            : rawTxs

        const totalSpent = txs.reduce((sum, tx) => sum + tx.amount, 0)

        if (globalLimit > 0) {
            const pct = Math.round((totalSpent / globalLimit) * 100)
            return {
                hasBudget: true,
                percentage: pct,
                spent: totalSpent,
                limit: globalLimit,
                remaining: globalLimit - totalSpent
            }
        }

        if (categoryBudgets.length > 0) {
            const categories = await db.categories.where('type').equals('expense').toArray()
            const catMap = new Map(categories.map(c => [c.id, c]))
            const spentByParent = new Map()

            txs.forEach(tx => {
                const cat = catMap.get(tx.categoryId)
                if (!cat) return
                const parentId = cat.parentId || cat.id
                spentByParent.set(parentId, (spentByParent.get(parentId) || 0) + tx.amount)
            })

            const totalCatLimit = categoryBudgets.reduce((s, b) => s + b.amount, 0)
            const totalCatSpent = categoryBudgets.reduce((s, b) => s + (spentByParent.get(b.categoryId) || 0), 0)
            const pct = totalCatLimit > 0 ? Math.round((totalCatSpent / totalCatLimit) * 100) : 0

            return {
                hasBudget: true,
                percentage: pct,
                spent: totalCatSpent,
                limit: totalCatLimit,
                remaining: totalCatLimit - totalCatSpent
            }
        }

        return { hasBudget: false, percentage: null }
    }, [currentDate, selectedWalletId, monthStartDay])

    const handleJump = () => {
        const el = document.getElementById(targetId)
        if (el) {
            el.scrollIntoView({ behavior: 'smooth', block: 'start' })
        }
    }

    const pct = summary?.percentage
    const badgeColor = pct === null || pct === undefined
        ? 'bg-slate-800 text-slate-400 border-slate-700'
        : pct >= 100
            ? 'bg-rose-500/20 text-rose-400 border-rose-500/30'
            : pct > 80
                ? 'bg-amber-500/20 text-amber-400 border-amber-500/30'
                : 'bg-emerald-500/20 text-emerald-400 border-emerald-500/30'

    const dotColor = pct === null || pct === undefined
        ? 'bg-slate-500'
        : pct >= 100
            ? 'bg-rose-500'
            : pct > 80
                ? 'bg-amber-500'
                : 'bg-emerald-500'

    return (
        <button
            type="button"
            onClick={handleJump}
            className="w-full sm:w-auto inline-flex items-center justify-between sm:justify-start gap-3 px-4 py-2.5 rounded-2xl bg-slate-900/60 hover:bg-slate-800/80 border border-slate-800 hover:border-sky-500/40 transition-all cursor-pointer group backdrop-blur-sm"
        >
            <div className="flex items-center gap-2.5">
                <span className={cn("w-2 h-2 rounded-full shrink-0", dotColor)} />
                <Calculator className="w-4 h-4 text-sky-400 shrink-0" />
                <span className="text-sm font-semibold text-slate-200 group-hover:text-white transition-colors">
                    {t('dashboard_monthly_budget')}
                </span>
            </div>

            <div className="flex items-center gap-2">
                {summary?.hasBudget && (
                    <>
                        <span className={cn("text-xs font-bold px-2 py-0.5 rounded-full border", badgeColor)}>
                            {pct}%
                        </span>
                        <span className="hidden xs:inline text-xs text-slate-400">
                            {summary.remaining < 0 ? (
                                <span className="text-rose-400 font-medium inline-flex items-center gap-1">
                                    {t('budget_exceeded')} <Money amount={Math.abs(summary.remaining)} />
                                </span>
                            ) : (
                                <span className="text-emerald-400/90 inline-flex items-center gap-1">
                                    {t('budget_remaining')} <Money amount={summary.remaining} />
                                </span>
                            )}
                        </span>
                    </>
                )}
                <ArrowDown className="w-4 h-4 text-slate-400 group-hover:text-sky-400 group-hover:translate-y-0.5 transition-all shrink-0" />
            </div>
        </button>
    )
}
