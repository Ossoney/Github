import { create } from 'zustand';
import { addMonths, subMonths, startOfMonth } from 'date-fns';
import { normalizeStartDay, getPeriodAnchorForDate } from '@/lib/period';

export const useStore = create((set) => ({
    // Date Navigation
    currentDate: startOfMonth(new Date()),
    setCurrentDate: (date) => set({ currentDate: startOfMonth(date) }),
    nextMonth: () => set((state) => ({
        currentDate: addMonths(startOfMonth(state.currentDate), 1)
    })),
    prevMonth: () => set((state) => ({
        currentDate: subMonths(startOfMonth(state.currentDate), 1)
    })),

    // Custom Financial Month Start Day (1-31, default 1)
    monthStartDay: 1,
    setMonthStartDay: async (day, persist = true) => {
        const normalized = normalizeStartDay(day);
        set({
            monthStartDay: normalized,
            currentDate: getPeriodAnchorForDate(new Date(), normalized)
        });
        if (persist) {
            try {
                const { db } = await import('@/lib/db');
                const settings = await db.settings.get('global') || { id: 'global' };
                await db.settings.put({ ...settings, monthStartDay: normalized });
            } catch (e) {
                console.error("Failed to persist monthStartDay:", e);
            }
        }
    },

    // Period Label Display Mode: 'month' ("Diciembre 2026") | 'range' ("25 Nov – 24 Dic")
    periodLabelMode: 'month',
    setPeriodLabelMode: async (mode, persist = true) => {
        const validMode = mode === 'range' ? 'range' : 'month';
        set({ periodLabelMode: validMode });
        if (persist) {
            try {
                const { db } = await import('@/lib/db');
                const settings = await db.settings.get('global') || { id: 'global' };
                await db.settings.put({ ...settings, periodLabelMode: validMode });
            } catch (e) {
                console.error("Failed to persist periodLabelMode:", e);
            }
        }
    },

    // UI State
    isTransactionModalOpen: false,
    editingTransaction: null,
    newTransactionType: 'expense', // Default new transaction type
    openTransactionModal: (tx = null, type = 'expense') => set({ isTransactionModalOpen: true, editingTransaction: tx, newTransactionType: type }),
    closeTransactionModal: () => set({ isTransactionModalOpen: false, editingTransaction: null }),

    isTagModalOpen: false,
    openTagModal: () => set({ isTagModalOpen: true }),
    closeTagModal: () => set({ isTagModalOpen: false }),

    // Filters (Global)
    selectedWalletId: null, // null = All wallets
    setSelectedWalletId: async (id) => {
        set({ selectedWalletId: id });
        try {
            const { db } = await import('@/lib/db');
            const settings = await db.settings.get('global') || { id: 'global' };
            await db.settings.put({ ...settings, lastSelectedWalletId: id });
        } catch (e) {
            console.error("Failed to persist selectedWalletId:", e);
        }
    },
}));
