import { useEffect, useState } from 'react';
import { api, errorMessage } from '../api';
import type { AuditEntry } from '../types';
import { formatDate } from '../utils';
import { EmptyState, ErrorBanner, Loading } from './ui';

const ACTION_LABELS: Record<string, string> = {
  'project.create': 'Project created',
  'project.update': 'Project settings updated',
  'document.import': 'Document imported',
  'segment.edit': 'Translation edited',
  'segment.approve': 'Translation approved',
  'qa.dismiss': 'QA issue dismissed',
  'document.export': 'XLIFF exported',
  'report.create': 'QA report generated',
  'tm.create': 'TM unit created',
  'tm.update': 'TM unit updated',
  'tm.delete': 'TM unit deleted',
  'tm.import': 'Translation memory imported',
  'tm.add_from_segment': 'TM unit added from segment',
  'term.create': 'Term entry created',
  'term.update': 'Term entry updated',
  'term.delete': 'Term entry deleted',
  'term.import': 'Term base imported',
  'term.export': 'Term base exported',
  'style.create': 'Style / reference document added',
  'style.delete': 'Style / reference document deleted',
  'settings.retrieval': 'Retrieval settings updated',
  'settings.llm': 'AI (LLM) settings updated',
  'index.rebuild': 'Retrieval index rebuilt',
  'proposal.create': 'AI proposal generated',
  'proposal.accept': 'AI proposal accepted',
  'proposal.reject': 'AI proposal rejected',
};

function formatDetailValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  if (typeof value === 'string' || typeof value === 'number') return String(value);
  return JSON.stringify(value);
}

export function ActivityTab({
  documentId,
  refreshKey,
  onOpenSegment,
}: {
  documentId: number;
  refreshKey: number;
  onOpenSegment: (segmentId: number) => void;
}) {
  const [page, setPage] = useState(1);
  const [items, setItems] = useState<AuditEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [pages, setPages] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    api
      .listAudit(documentId, page, 50)
      .then((response) => {
        if (cancelled) return;
        setItems(response.items);
        setTotal(response.total);
        setPages(response.pages);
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
  }, [documentId, page, refreshKey]);

  return (
    <section className="card">
      <div className="section-head">
        <div>
          <h2>Activity &amp; provenance</h2>
          <p className="muted small">
            Append-only local audit trail. Entries contain IDs, counts and hashes only — never source or target
            text and never API keys.
          </p>
        </div>
        <div className="pager">
          <button type="button" className="btn btn-small" disabled={page <= 1 || loading} onClick={() => setPage(page - 1)}>
            ← Newer
          </button>
          <span className="muted">
            {page} / {pages}
          </span>
          <button type="button" className="btn btn-small" disabled={page >= pages || loading} onClick={() => setPage(page + 1)}>
            Older →
          </button>
        </div>
      </div>
      {error ? <ErrorBanner message={error} /> : null}
      {loading && items.length === 0 ? (
        <Loading label="Loading activity…" />
      ) : items.length === 0 ? (
        <EmptyState title="No activity recorded yet" />
      ) : (
        <ol className="audit-list">
          {items.map((entry) => (
            <li key={entry.id} className="audit-item">
              <div className="audit-head">
                <span className="audit-dot" aria-hidden="true" />
                <strong>{ACTION_LABELS[entry.action] ?? entry.action}</strong>
                <code>{entry.action}</code>
                <span className="spacer" />
                <span className="muted small">
                  {formatDate(entry.created_at)} · {entry.actor}
                </span>
              </div>
              <div className="audit-details">
                {Object.entries(entry.details ?? {}).map(([key, value]) => (
                  <span className="detail-chip" key={key}>
                    <span className="detail-key">{key.replace(/_/g, ' ')}</span>
                    <span className="detail-value">{formatDetailValue(value)}</span>
                  </span>
                ))}
                {entry.segment_id ? (
                  <button
                    type="button"
                    className="btn btn-small"
                    onClick={() => entry.segment_id && onOpenSegment(entry.segment_id)}
                  >
                    Open segment #{entry.segment_id}
                  </button>
                ) : null}
              </div>
            </li>
          ))}
        </ol>
      )}
      <div className="muted small audit-footnote">
        {total} recorded action{total === 1 ? '' : 's'} in this document.
      </div>
    </section>
  );
}
