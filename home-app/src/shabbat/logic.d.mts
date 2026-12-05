// types for logic.mjs (same pattern as push-session.d.mts in push-r1.5)
export type NoteKind = 'rosh_chodesh' | 'yom_tov' | 'erev_yom_tov' | 'chol_hamoed' | 'chanukah' | 'purim' | 'fast' | 'minor_holiday' | string;
export interface HEvent { kind: NoteKind; title: string; start: string; end?: string | null; note?: string | null; label?: string }
export interface Zmanim { available?: boolean; kind: 'shabbat' | 'yom_tov'; title: string; parasha?: string | null; hebrew_range?: string | null; location?: string | null;
  candle_lighting: string | null; havdalah: string | null }
export interface TaskItem { id: string; text: string; checked: boolean }
export interface Tasks { instance: string; rev: number; items: TaskItem[]; announced?: boolean }
export interface Note { today: boolean; main: string; sub: string; event: HEvent }
export interface Count { tone: 'neutral' | 'warn' | 'ok' | 'in'; icon: string; text: string }
export type Card = { off: true } | { off: false; chag: boolean; title: string; sub: string; candle: string; candleDay: string; havdalah: string | null; havdalahDay: string; outLabel: string; count: Count };
export interface TasksModel { mode: 'none' | 'empty' | 'list' | 'done' | 'after_candles'; hideAt?: number; done?: number; total?: number; remaining?: number; warn?: string | null }
export const TZ: string; export const NOTE_WINDOW_DAYS: number; export const WARN_MS: number; export const UNDO_MS: number; export const NOTE_KINDS: Set<string>;
export function il(now: number): { y: number; m: number; d: number; h: number; min: number; wd: number; ymd: string };
export function dayDiff(a: string, b: string): number;
export function ilOffsetH(now: number): number;
export function hhmm(ms: number): string;
export function parseTime(v: unknown): number | null;
export function gematria(n: number): string;
export function hebrewDateDevice(now: number): string | null;
export function weekdayHe(now: number): string;
export function dateBlock(now: number, hebrewFromServer?: string | null): { he: string; g: string; source: 'server' | 'device' };
export function pickNote(events: HEvent[] | null | undefined, now: number, windowDays?: number): Note | null;
export function durHe(ms: number): string;
export function cardModel(z: Zmanim | null | undefined, now: number, o?: { allDone?: boolean; doneCount?: number; total?: number }): Card | null;
export function fallbackHideAt(now: number): number;
export function tasksModel(t: Tasks | null | undefined, z: Zmanim | null | undefined, now: number, o?: { cachedCandle?: number | null; holdOpen?: boolean }): TasksModel;
export function toggleItem(t: Tasks, id: string, checked: boolean): Tasks;
export function shouldCelebrate(res: { announced_now?: boolean } | null | undefined, instance: string, seenInstance: string | null): boolean;
export function nextTick(now: number, ...marks: (number | null | undefined)[]): number;
