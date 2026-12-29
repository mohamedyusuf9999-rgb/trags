import type { ReactNode } from 'react';
import type { Token } from '../types';
import { statusClass, statusLabel, tagDisplay } from '../utils';

export type Notify = (message: string, kind?: 'info' | 'success' | 'error') => void;

export type IconName =
  | 'home'
  | 'sliders'
  | 'arrow-left'
  | 'arrow-right'
  | 'chevron-left'
  | 'chevron-right'
  | 'refresh'
  | 'close'
  | 'check'
  | 'upload'
  | 'inbox'
  | 'alert'
  | 'info'
  | 'chat';

const ICON_PATHS: Record<IconName, ReactNode> = {
  home: (
    <>
      <path d="M3 10.5 12 3l9 7.5" />
      <path d="M5 9.5V20a1 1 0 0 0 1 1h4.5v-6h3v6H18a1 1 0 0 0 1-1V9.5" />
    </>
  ),
  sliders: (
    <>
      <path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3" />
      <path d="M1.5 14h5M9.5 8h5M17.5 16h5" />
    </>
  ),
  'arrow-left': (
    <>
      <path d="M19 12H5" />
      <path d="m12 19-7-7 7-7" />
    </>
  ),
  'arrow-right': (
    <>
      <path d="M5 12h14" />
      <path d="m12 5 7 7-7 7" />
    </>
  ),
  'chevron-left': <path d="m15 18-6-6 6-6" />,
  'chevron-right': <path d="m9 18 6-6-6-6" />,
  refresh: (
    <>
      <path d="M21 12a9 9 0 1 1-2.64-6.36" />
      <path d="M21 3v6h-6" />
    </>
  ),
  close: <path d="M18 6 6 18M6 6l12 12" />,
  check: <path d="M20 6 9 17l-5-5" />,
  upload: (
    <>
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
      <path d="m17 8-5-5-5 5" />
      <path d="M12 3v12" />
    </>
  ),
  inbox: (
    <>
      <path d="M22 12h-6l-2 3h-4l-2-3H2" />
      <path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z" />
    </>
  ),
  alert: (
    <>
      <path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
      <path d="M12 9v4M12 17h.01" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="10" />
      <path d="M12 16v-4M12 8h.01" />
    </>
  ),
  chat: (
    <>
      <path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8z" />
    </>
  ),
};

/** Inline stroke icon (no icon font, no external assets). Decorative by default. */
export function Icon({ name, size = 16, className }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg
      className={className ? `icon ${className}` : 'icon'}
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {ICON_PATHS[name]}
    </svg>
  );
}

export function StatusPill({ status }: { status: string }) {
  return <span className={`pill ${statusClass(status)}`}>{statusLabel(status)}</span>;
}

export function SeverityPill({ severity }: { severity: string }) {
  return (
    <span className={`pill sev-${severity}`}>
      <span className="sev-dot" aria-hidden="true" />
      {severity}
    </span>
  );
}

export function LockBadge() {
  return (
    <span className="pill pill-lock" title="Locked segment (translate=&quot;no&quot;): read-only, skipped by QA and preserved verbatim in exports">
      Locked
    </span>
  );
}

export function TokenText({
  tokens,
  dir = 'auto',
  className = '',
}: {
  tokens: Token[] | undefined;
  dir?: 'rtl' | 'ltr' | 'auto';
  className?: string;
}) {
  const list = tokens ?? [];
  if (list.length === 0) {
    return <span className="empty-text">— empty —</span>;
  }
  return (
    <span className={`token-text ${className}`} dir={dir}>
      {list.map((token, index) =>
        token.kind === 'text' ? (
          <span key={index}>{token.text}</span>
        ) : (
          <span
            key={index}
            className={`inline-tag inline-tag-${token.role}${token.code ? ' inline-tag-code' : ''}`}
            dir="ltr"
            title={token.raw}
          >
            {tagDisplay(token)}
          </span>
        ),
      )}
    </span>
  );
}

export function ErrorBanner({
  message,
  code,
  children,
}: {
  message: string;
  code?: string;
  children?: ReactNode;
}) {
  return (
    <div className="banner banner-error" role="alert">
      <span className="banner-icon" aria-hidden="true">
        <Icon name="alert" size={18} />
      </span>
      <div className="banner-body">
        <div>
          <strong>{message}</strong>
          {code ? <span className="banner-code"> [{code}]</span> : null}
        </div>
        {children}
      </div>
    </div>
  );
}

export function InfoBanner({ children }: { children: ReactNode }) {
  return (
    <div className="banner banner-info">
      <span className="banner-icon" aria-hidden="true">
        <Icon name="info" size={18} />
      </span>
      <div className="banner-body">{children}</div>
    </div>
  );
}

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="loading" role="status">
      <span className="spinner" aria-hidden="true" />
      {label}
    </div>
  );
}

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="empty-state">
      <span className="empty-state-icon" aria-hidden="true">
        <Icon name="inbox" size={20} />
      </span>
      <strong>{title}</strong>
      {hint ? <p className="muted">{hint}</p> : null}
    </div>
  );
}
