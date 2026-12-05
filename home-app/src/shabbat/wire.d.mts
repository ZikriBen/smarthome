import type { HEvent, Tasks, Zmanim } from './logic.mjs';
export const KIND: Record<string, string>;
export function normHebDate(v: unknown): string | null;
export function fromDay(b: unknown): { hebrew_date: string | null; events: HEvent[]; zmanim: Zmanim | null };
export function fromTaskList(l: unknown): { tasks: Tasks | null; candle: number | null };
export function chanukahNote(day: unknown, of: unknown): string | null;
export function chanukahTonight(day: unknown, of: unknown): string | null;
