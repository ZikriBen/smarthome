export interface Row { key: string; id: string | null; text: string }
export interface Removed { row: Row; index: number }
export const MAX_TEXT: number; export const MAX_ITEMS: number;
export function cleanText(v: unknown): string;
export function textLen(v: string): number;
export function draftFrom(template: unknown): Row[];
export function sameAs(draft: Row[], template: unknown): boolean;
export function textError(text: string, draft: Row[], selfKey?: string | null): string | null;
export function canAdd(draft: Row[]): boolean;
export function add(draft: Row[], text: string): Row[];
export function rename(draft: Row[], key: string, text: string): Row[];
export function remove(draft: Row[], key: string): { draft: Row[]; removed: Removed | null };
export function restore(draft: Row[], removed: Removed | null): Row[];
export function move(draft: Row[], from: number, to: number): Row[];
export function saveBody(baseRev: number, draft: Row[]): { base_rev: number; items: ({ id: string; text: string } | { text: string })[] };
export function draftErrors(draft: Row[]): string[];
export function rebase(draft: Row[], serverTemplate: unknown, serverRev: number, oldBase?: { id: string }[]): { draft: Row[]; baseRev: number; added: string[] };
export function placeHe(i: number, n: number): string;
export interface TemplateState { rev: number; items: { id: string; text: string }[] }
export function templateOf(list: unknown): TemplateState | null;
