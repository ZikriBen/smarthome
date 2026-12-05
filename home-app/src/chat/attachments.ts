/** Attachment rules shared by the composer, both mocks and the docs (contract v1.2). */
export const LIMITS = {
  maxFiles: 6,
  imageBytes: 20 * 1024 * 1024,   // proxy downsizes to ≤2048 px JPEG before Hermes (api_server body cap is 10 MB incl. base64)
  pdfBytes: 20 * 1024 * 1024,     // same as Telegram's 20 MB document limit (telegram-adapter _max_doc_bytes)
  totalBytes: 40 * 1024 * 1024,
};
export const IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/webp', 'image/gif'];
export const PDF_TYPE = 'application/pdf';
export const ACCEPT = [...IMAGE_TYPES, PDF_TYPE].join(',');

/** LTR-isolated size for use inside Hebrew strings (LRI … PDI), so "20 MB" never reorders to "MB 20". */
export const iso = (t: string) => `\u2066${t}\u2069`;
export const fmtSizeIso = (b: number) => iso(fmtSize(b));
export const fmtSize = (b: number) => b < 1024 ? `${b} B` : b < 1024 * 1024 ? `${Math.round(b / 1024)} KB` : `${(b / 1024 / 1024).toFixed(b < 10 * 1024 * 1024 ? 1 : 0)} MB`;
export const kindOf = (mime: string, name = ''): 'image' | 'pdf' | null =>
  IMAGE_TYPES.includes(mime) ? 'image' : mime === PDF_TYPE || (!mime && /\.pdf$/i.test(name)) ? 'pdf' : null;

/** Hebrew validation error for one file, or null. `already` = files already in the tray. */
export function validate(f: { name: string; type: string; size: number }, already: { size: number }[]): string | null {
  const k = kindOf(f.type, f.name);
  if (!k) return /\.(heic|heif)$/i.test(f.name) ? 'תמונות HEIC עדיין לא נתמכות. שמור כ-JPG ונסה שוב' : 'סוג קובץ לא נתמך. אפשר תמונות (JPG, PNG, WebP, GIF) או PDF';
  if (already.length >= LIMITS.maxFiles) return `עד ${LIMITS.maxFiles} קבצים בהודעה אחת`;
  const max = k === 'image' ? LIMITS.imageBytes : LIMITS.pdfBytes;
  if (f.size > max) return `הקובץ גדול מדי (${fmtSizeIso(f.size)}). עד ${fmtSizeIso(max)} ${k === 'image' ? 'לתמונה' : 'ל־PDF'}`;
  if (f.size === 0) return 'הקובץ ריק';
  if (already.reduce((a, x) => a + x.size, 0) + f.size > LIMITS.totalBytes) return `סך הקבצים בהודעה עד ${fmtSizeIso(LIMITS.totalBytes)}`;
  return null;
}

/**
 * Cheap PDF page count without pdf.js: the largest `/Count N` of a `/Type /Pages` node.
 * Works for classic xref PDFs; returns undefined when the page tree sits in a compressed object stream.
 */
export function pdfPages(bytes: Uint8Array): number | undefined {
  if (bytes.length < 5 || String.fromCharCode(...bytes.slice(0, 5)) !== '%PDF-') return undefined;
  const txt = new TextDecoder('latin1').decode(bytes.length > 4e6 ? bytes.slice(0, 4e6) : bytes);
  let best: number | undefined;
  for (const m of txt.matchAll(/\/Type\s*\/Pages\b[^>]*?\/Count\s+(\d+)|\/Count\s+(\d+)[^>]*?\/Type\s*\/Pages\b/g)) {
    const n = Number(m[1] ?? m[2]); if (n > 0 && n < 100000 && (best === undefined || n > best)) best = n;
  }
  return best;
}
export const isEncryptedPdf = (bytes: Uint8Array) => /\/Encrypt\b/.test(new TextDecoder('latin1').decode(bytes.slice(0, Math.min(bytes.length, 2e6))));
