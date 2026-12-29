import { useEffect, useState } from 'react';
import { api, errorMessage } from '../api';
import type { Meta, QaListResponse, QaSummary } from '../types';
import { describeDetails, formatDate, prettyJson } from '../utils';
import { EmptyState, ErrorBanner, Loading, SeverityPill } from './ui';

interface QaOverviewTabProps {
  documentId: number;
  meta: Meta | null;
  refreshKey: number;
  onOpenSegment: (segmentId: number) => void;
}

export function QaOverviewTab({ documentId, meta, refreshKey, onOpenSegment }: QaOverviewTabProps) {
  const [stateFilter, setStateFilter] = useState<'open' | 'all' | 'dismissed'>('open');
  const [severity, setSeverity] = useState('');
  const [ruleId, setRuleId] = useState('');
  const [page, setPage] = useState(1);
  const [data, setData] = useState<QaListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    api
      .listDocumentQa(documentId, {
        open_only: stateFilter === 'open',
        dismissed: stateFilter === 'dismissed' ? true : undefined,
        severity: severity || undefined,
        rule_id: ruleId || undefined,
        page,
        page_size: 50,
      })
      .then((response) => {
        if (cancelled) return;
        setData(response);
        setError(null);
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [documentId, stateFilter, severity, ruleId, page, refreshKey]);

  const summary: QaSummary | undefined = data?.summary;
  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const pages = data?.pages ?? 1;

  return (
    <div className="qa-overview">
      {summary ? (
        <>
          <div className="summary-cards">
            <SummaryCard label="Checked editable segments" value={summary.checked_segments} />
            <SummaryCard label="Open errors" value={summary.open_errors} tone="error" />
            <SummaryCard label="Open warnings" value={summary.open_warnings} tone="warning" />
            <SummaryCard label="Open issues (all)" value={summary.open_issues} />
            <SummaryCard label="Dismissed issues" value={summary.dismissed_issues} tone="ok" />
            <SummaryCard label="Locked segments skipped" value={summary.skipped_locked_segments} />
          </div>
          {Object.keys(summary.by_rule).length > 0 ? (
            <section className="card">
              <h3>Open issues by rule</h3>
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Rule</th>
                      <th>Category</th>
                      <th>Default severity</th>
                      <th>Open</th>
                      <th>Dismissed</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(summary.by_rule).map(([id, info]) => (
                      <tr key={id}>
                        <td>
                          <strong>{info.title}</strong>
                          <div>
                            <code>{id}</code>
                          </div>
                        </td>
                        <td>{info.category}</td>
                        <td>
                          <SeverityPill severity={info.severity} />
                        </td>
                        <td>{info.open}</td>
                        <td>{info.dismissed}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          ) : null}
        </>
      ) : null}

      <section className="card">
        <div className="section-head">
          <h2>All QA issues in this document</h2>
          <span className="muted">
            {summary ? 'Computed on demand from current segment text · ' : ''}
            {total} matching issue{total === 1 ? '' : 's'}
          </span>
        </div>
        <div className="filters-row qa-filters">
          <label className="mini-field">
            <span>State</span>
            <select
              value={stateFilter}
              onChange={(event) => {
                setStateFilter(event.target.value as 'open' | 'all' | 'dismissed');
                setPage(1);
              }}
            >
              <option value="open">Open issues</option>
              <option value="all">All issues (open + dismissed)</option>
              <option value="dismissed">Dismissed only</option>
            </select>
          </label>
          <label className="mini-field">
            <span>Severity</span>
            <select
              value={severity}
              onChange={(event) => {
                setSeverity(event.target.value);
                setPage(1);
              }}
            >
              <option value="">Any severity</option>
              <option value="error">Error</option>
              <option value="warning">Warning</option>
            </select>
          </label>
          <label className="mini-field">
            <span>Rule</span>
            <select
              value={ruleId}
              onChange={(event) => {
                setRuleId(event.target.value);
                setPage(1);
              }}
            >
              <option value="">All rules</option>
              {(meta?.qa_rules ?? []).map((rule) => (
                <option key={rule.id} value={rule.id}>
                  {rule.title} ({rule.id})
                </option>
              ))}
            </select>
          </label>
          <div className="pager pager-right">
            <button type="button" className="btn btn-small" disabled={page <= 1 || loading} onClick={() => setPage(page - 1)}>
              ← Prev
            </button>
            <span className="muted">
              {page} / {pages}
            </span>
            <button type="button" className="btn btn-small" disabled={page >= pages || loading} onClick={() => setPage(page + 1)}>
              Next →
            </button>
          </div>
        </div>

        {error ? <ErrorBanner message={error} /> : null}
        {loading && !data ? (
          <Loading label="Computing deterministic QA…" />
        ) : items.length === 0 ? (
          <EmptyState
            title="No issues match"
            hint={
              stateFilter === 'open' && summary && summary.open_issues === 0
                ? 'All editable segments are clean or every issue has been dismissed.'
                : 'Adjust the state, severity or rule filter.'
            }
          />
        ) : (
          <ul className="issue-list qa-overview-list">
            {items.map((issue) => (
              <li
                key={`${issue.segment_db_id}:${issue.rule_id}:${issue.fingerprint}`}
                className={`issue-item sev-border-${issue.severity} ${issue.dismissed ? 'issue-item-dismissed' : ''}`}
              >
                <div className="issue-head">
                  <SeverityPill severity={issue.severity} />
                  <strong>{issue.rule_title}</strong>
                  <code>{issue.rule_id}</code>
                  <span className="muted">{issue.category}</span>
                  {issue.dismissed ? <span className="pill pill-dismissed">Dismissed</span> : null}
                  <span className="spacer" />
                  <button type="button" className="btn btn-small" onClick={() => onOpenSegment(issue.segment_db_id)}>
                    Open segment #{issue.ordinal} →
                  </button>
                </div>
                <p className="issue-message">{issue.message}</p>
                <div className="muted small">
                  Unit <code>{issue.unit_id}</code> · segment <code>{issue.segment_id}</code>
                  {Object.keys(issue.details ?? {}).length > 0 ? ` · ${describeDetails(issue.details)}` : ''}
                </div>
                {Object.keys(issue.details ?? {}).length > 0 ? (
                  <details className="issue-details">
                    <summary>Structured details</summary>
                    <pre>{prettyJson(issue.details)}</pre>
                  </details>
                ) : null}
                {issue.dismissed ? (
                  <div className="dismiss-note">
                    Reason: “{issue.dismiss_reason}” · {formatDate(issue.dismissed_at)} · fingerprint{' '}
                    <code>{issue.fingerprint.slice(0, 8)}</code>
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function SummaryCard({ label, value, tone }: { label: string; value: number; tone?: 'error' | 'warning' | 'ok' }) {
  return (
    <div className={`summary-card ${tone ? `summary-${tone}` : ''}`}>
      <div className="summary-value">{value}</div>
      <div className="summary-label">{label}</div>
    </div>
  );
}
