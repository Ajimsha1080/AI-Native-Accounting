/**
 * Strict integer-fils formatting and parsing utilities.
 * Zero floating-point arithmetic is used anywhere in this module.
 */

export function toBigInt(value: bigint | number | string | null | undefined): bigint {
  if (value === null || value === undefined || value === '') return 0n;
  if (typeof value === 'bigint') return value;
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return 0n;
    return BigInt(Math.trunc(value));
  }
  const cleaned = String(value).trim();
  if (!cleaned) return 0n;
  try {
    return BigInt(cleaned);
  } catch {
    return 0n;
  }
}

function groupWithCommas(digits: string): string {
  return digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

/**
 * Formats integer fils as 1,234.56, with negatives in parentheses: (1,234.56).
 */
export function formatAmount(filsInput: bigint | number | string | null | undefined): string {
  const fils = toBigInt(filsInput);
  const isNeg = fils < 0n;
  const abs = isNeg ? -fils : fils;
  const whole = abs / 100n;
  const frac = (abs % 100n).toString().padStart(2, '0');
  const formatted = `${groupWithCommas(whole.toString())}.${frac}`;
  return isNeg ? `(${formatted})` : formatted;
}

/**
 * Formats integer fils into compact notation: 12.4M or 525K.
 */
export function formatCompact(filsInput: bigint | number | string | null | undefined): string {
  const fils = toBigInt(filsInput);
  const isNeg = fils < 0n;
  const abs = isNeg ? -fils : fils;
  const major = abs / 100n;

  let text: string;
  if (major >= 1_000_000n) {
    const tenths = (major * 10n) / 1_000_000n;
    const whole = tenths / 10n;
    const dec = tenths % 10n;
    text = dec === 0n ? `${whole}M` : `${whole}.${dec}M`;
  } else if (major >= 1_000n) {
    const k = major / 1_000n;
    const rem = (major % 1_000n) / 100n;
    text = k < 10n && rem > 0n ? `${k}.${rem}K` : `${k}K`;
  } else {
    text = formatAmount(abs);
  }
  return isNeg ? `(${text})` : text;
}

/**
 * Formats ISO date string as "15 Jan 2026" using Latin digits in both EN and AR.
 */
export function formatDate(iso: string | Date | null | undefined, locale: string = 'en'): string {
  if (!iso) return '—';
  const d = iso instanceof Date ? iso : new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const targetLocale = locale === 'ar' ? 'ar-AE-u-nu-latn' : 'en-GB';
  return new Intl.DateTimeFormat(targetLocale, {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  }).format(d);
}

/**
 * Normalizes a ratio (0..1) or percentage (0..100) and clamps to 0..100.
 * Fixes bugs like 0.99 * 100 * 100 -> 9900%.
 */
export function toPercent(value: number | string | null | undefined): number {
  const n = typeof value === 'number' ? value : Number(value ?? 0);
  if (!Number.isFinite(n) || n <= 0) return 0;
  const pct = n > 0 && n <= 1 ? n * 100 : n;
  if (pct > 100) return 100;
  return Math.round(pct);
}

/**
 * Returns whole calendar days until the given ISO date (negative if overdue).
 */
export function daysUntil(iso: string | Date | null | undefined): number | null {
  if (!iso) return null;
  const target = iso instanceof Date ? iso : new Date(iso);
  if (Number.isNaN(target.getTime())) return null;
  const now = new Date();
  const startToday = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
  const startTarget = Date.UTC(target.getUTCFullYear(), target.getUTCMonth(), target.getUTCDate());
  return Math.round((startTarget - startToday) / 86_400_000);
}

/**
 * Parses a decimal AED string like "1,250.5" into integer fils (125050n) using string parsing only.
 */
export function parseAmountToFils(input: string): bigint {
  const trimmed = input.trim().replace(/,/g, '').replace(/\s+/g, '');
  if (!trimmed) return 0n;
  const neg = trimmed.startsWith('-') || (trimmed.startsWith('(') && trimmed.endsWith(')'));
  const unsigned = trimmed.replace(/^[-+(]/, '').replace(/\)$/, '');
  if (!/^\d+(\.\d*)?$/.test(unsigned)) {
    throw new Error('Invalid monetary amount');
  }
  const [wholePart, fracPart = ''] = unsigned.split('.');
  const paddedFrac = (fracPart + '00').slice(0, 2);
  const fils = BigInt(wholePart || '0') * 100n + BigInt(paddedFrac);
  return neg ? -fils : fils;
}
