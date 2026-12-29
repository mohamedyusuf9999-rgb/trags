import type { QaIssue, QaSummary, Token } from './types';

export const STATUS_ORDER = ['untranslated', 'pre_translated', 'reviewed', 'approved'];

export const STATUS_LABELS: Record<string, string> = {
  untranslated: 'Untranslated',
  pre_translated: 'Pre-translated',
  reviewed: 'Reviewed',
  approved: 'Approved',
};

export function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function statusClass(status: string): string {
  return `status-${status.replace(/_/g, '-')}`;
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes)) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function localeDirection(locale: string | null | undefined): 'rtl' | 'ltr' {
  const base = (locale ?? '').trim().toLowerCase();
  return /^(ar|he|fa|ur|yi|ps|sd|ug|dv)\b/.test(base) ? 'rtl' : 'ltr';
}

export function isArabicLocale(locale: string | null | undefined): boolean {
  return (locale ?? '').trim().toLowerCase().startsWith('ar');
}

export function openErrors(issues: QaIssue[]): QaIssue[] {
  return issues.filter((issue) => !issue.dismissed && issue.severity === 'error');
}

export function openIssueCount(issues: QaIssue[]): number {
  return issues.filter((issue) => !issue.dismissed).length;
}

export function isTargetEmpty(tokens: Token[]): boolean {
  for (const token of tokens) {
    if (token.kind === 'tag') return false;
    if (token.text.trim().length > 0) return false;
  }
  return true;
}

export function qaTotals(summary: QaSummary): { errors: number; warnings: number; dismissed: number } {
  return {
    errors: summary.open_errors,
    warnings: summary.open_warnings,
    dismissed: summary.dismissed_issues,
  };
}

export function tagDisplay(token: { name: string; role: string }): string {
  if (token.name === '#comment') return '<!-- -->';
  if (token.name === '#pi') return '<? ?>';
  if (token.role === 'close') return `</${token.name}>`;
  if (token.role === 'single') return `<${token.name}/>`;
  if (token.role === 'raw') return `<${token.name}>`;
  return `<${token.name}>`;
}

export function shortHash(value: string | null | undefined, length = 12): string {
  if (!value) return '—';
  return value.length > length ? `${value.slice(0, length)}…` : value;
}

export function prettyJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function describeDetails(details: Record<string, unknown>): string {
  return Object.entries(details)
    .map(([key, value]) => `${key.replace(/_/g, ' ')}: ${typeof value === 'string' ? value : JSON.stringify(value)}`)
    .join(' · ');
}
