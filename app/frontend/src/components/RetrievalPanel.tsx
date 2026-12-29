import { useCallback, useEffect, useState } from 'react';
import { api, errorMessage } from '../api';
import type { SegmentRetrieval } from '../types';
import { formatDate } from '../utils';
import { ErrorBanner, InfoBanner, Loading, type Notify } from './ui';

interface RetrievalPanelProps {
  segmentId: number;
  segmentVersion: number;
  sourceDir: 'rtl' | 'ltr';
  targetDir: 'rtl' | 'ltr';
  notify: Notify;
}

export function RetrievalPanel({ segmentId, segmentVersion, sourceDir, targetDir, notify }: RetrievalPanelProps) {
  const [data, setData] = useState<SegmentRetrieval | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<{ message: string; code?: string } | null>(null);

  const load = useCallback(
    async (force: boolean) => {
      if (force) setRefreshing(true);
      else setLoading(true);
      try {
        const result = force
          ? await api.refreshSegmentRetrieval(segmentId)
          : await api.getSegmentRetrieval(segmentId);
        setData(result);
        setError(null);
        if (force) notify(`Retrieval refreshed from the latest TM, terms, style rules and index.`, 'success');
      } catch (err) {
        setError({ message: errorMessage(err), code: (err as { code?: string }).code });
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [segmentId, notify],
  );

  useEffect(() => {
    setData(null);
    void load(false);
    // Re-run when the segment version changes (edit or accepted proposal).
  }, [load, segmentVersion]);

  const payload = data?.retrieval ?? null;
  const stats = payload?.stats ?? {};
  const required = payload?.terms.required ?? [];
  const forbidden = payload?.terms.forbidden ?? [];
  const otherTerms = payload?.terms.other ?? [];
  const totalTermCount = required.length + forbidden.length + otherTerms.length;

  return (
    <section className="assist-panel retrieval-panel" aria-label="Retrieval context">
      <div className="assist-head">
        <div>
          <h3>Retrieval context</h3>
          <div className="meta-line">
            {data ? (
              <>
                <span className={`pill ${data.cached ? 'pill-saved' : 'pill-current'}`}>
                  {data.cached ? 'persisted' : 'computed'}
                </span>
                <span>record #{data.id}</span>
                <span>·</span>
                <span title={data.embedding_model}>{payload?.provider} · {data.embedding_model}</span>
              </>
            ) : (
              <span>Loading persisted retrieval…</span>
            )}
          </div>
        </div>
        <button
          type="button"
          className="btn btn-small"
          onClick={() => void load(true)}
          disabled={loading || refreshing}
          title="Recompute retrieval now and persist a new record"
        >
          {refreshing ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      {error ? <ErrorBanner message={error.message} code={error.code} /> : null}

      {loading && !data ? (
        <Loading label="Computing retrieval for this segment…" />
      ) : payload && data ? (
        <>
          <p className="muted small retrieval-meta">
            Built {formatDate(data.created_at)} for segment version {data.segment_version} · revision tm
            {data.tm_revision}/style{data.style_revision} · threshold {payload.relevance_threshold} · max{' '}
            {payload.max_examples} example{payload.max_examples === 1 ? '' : 's'}. Retrieval is read-only context:
            accepted proposals still go through tag validation and deterministic QA.
          </p>

          <div className="retrieval-stats">
            <span className="stat-chip">TM examples {stats.examples ?? 0}</span>
            <span className="stat-chip">Style rules {stats.style_rules ?? 0}</span>
            <span className="stat-chip">References {stats.reference_sections ?? 0}</span>
            <span className="stat-chip">Required terms {stats.terms_required ?? 0}</span>
            <span className="stat-chip">Forbidden terms {stats.terms_forbidden ?? 0}</span>
            <span className="stat-chip">Neighbors {stats.neighbors ?? 0}</span>
            {payload.settings_digest ? (
              <span className="stat-chip" title={payload.settings_digest}>
                settings {payload.settings_digest.slice(0, 8)}
              </span>
            ) : null}
          </div>

          {totalTermCount > 0 ? (
            <div className="retrieval-block">
              <h4>Terms</h4>
              {required.length > 0 ? (
                <ul className="retrieval-list">
                  {required.map((term) => (
                    <li key={`req-${term.entry_id}`} className="retrieval-item">
                      <div className="retrieval-item-head">
                        <span className="pill pill-editable">required</span>
                        <span className="term-pair">
                          <span dir="auto">{term.source_term || '—'}</span>
                          <span className="term-arrow">⇒</span>
                          <strong dir="auto">{term.target_term || '—'}</strong>
                        </span>
                        {term.in_target ? (
                          <span className="pill pill-saved">in target</span>
                        ) : (
                          <span className="pill pill-unsaved">not in target</span>
                        )}
                      </div>
                      {term.note ? <div className="muted small">{term.note}</div> : null}
                    </li>
                  ))}
                </ul>
              ) : null}
              {forbidden.length > 0 ? (
                <ul className="retrieval-list">
                  {forbidden.map((term) => (
                    <li key={`forb-${term.entry_id}`} className="retrieval-item">
                      <div className="retrieval-item-head">
                        <span className="pill sev-error">forbidden</span>
                        <span className="term-pair">
                          <span dir="auto">{term.source_term || '—'}</span>
                          <span className="term-arrow">⇒</span>
                          <strong dir="auto">{term.target_term}</strong>
                        </span>
                        {term.present_in_target ? (
                          <span className="pill sev-error">present in target</span>
                        ) : null}
                      </div>
                      {term.note ? <div className="muted small">{term.note}</div> : null}
                    </li>
                  ))}
                </ul>
              ) : null}
              {required.length === 0 && forbidden.length === 0 && otherTerms.length > 0 ? (
                <div className="muted small">
                  {otherTerms.length} other approved term{otherTerms.length === 1 ? '' : 's'} in scope (not triggered by
                  this source):{' '}
                  {otherTerms
                    .slice(0, 6)
                    .map((term) => `${term.source_term} ⇒ ${term.target_term}`)
                    .join(' · ')}
                </div>
              ) : null}
            </div>
          ) : null}

          {payload.style_rules.length > 0 ? (
            <div className="retrieval-block">
              <h4>Style rules</h4>
              {payload.style_rules.map((rule) => (
                <div className="retrieval-card" key={`style-${rule.section_id}`}>
                  <div className="retrieval-item-head">
                    {rule.standing ? <span className="pill pill-current">standing</span> : null}
                    <strong>{rule.document_title}</strong>
                    {rule.heading && rule.heading !== rule.document_title ? (
                      <span className="muted">— {rule.heading}</span>
                    ) : null}
                    <span className="muted small">score {rule.score.toFixed(3)}</span>
                  </div>
                  <blockquote className="retrieval-excerpt" dir="auto">
                    {rule.content}
                  </blockquote>
                </div>
              ))}
            </div>
          ) : null}

          {payload.reference_sections.length > 0 ? (
            <div className="retrieval-block">
              <h4>Reference excerpts</h4>
              {payload.reference_sections.map((ref) => (
                <div className="retrieval-card" key={`ref-${ref.section_id}`}>
                  <div className="retrieval-item-head">
                    <strong>{ref.document_title}</strong>
                    {ref.heading ? <span className="muted">— {ref.heading}</span> : null}
                    <span className="muted small">score {ref.score.toFixed(3)}</span>
                  </div>
                  <blockquote className="retrieval-excerpt" dir="auto">
                    {ref.content}
                  </blockquote>
                </div>
              ))}
            </div>
          ) : null}

          {payload.examples.length > 0 ? (
            <div className="retrieval-block">
              <h4>TM examples</h4>
              <ol className="retrieval-list">
                {payload.examples.map((example) => (
                  <li key={`tm-${example.unit_id}`} className="retrieval-item">
                    <div className="retrieval-item-head">
                      <span className={`pill ${example.exact ? 'pill-current' : 'pill-saved'}`}>
                        {example.exact ? 'exact' : 'similar'}
                      </span>
                      {example.approved ? <span className="pill pill-saved">approved</span> : null}
                      <span className="muted small">
                        relevance {example.score.toFixed(3)} · rank {example.rank_score.toFixed(3)}
                      </span>
                      <span className="muted small">{(example.matched_by ?? []).join(' + ')}</span>
                    </div>
                    <div className="retrieval-pair">
                      <div dir={sourceDir}>
                        <span className="detail-key">source</span> {example.source_text}
                      </div>
                      <div dir={targetDir}>
                        <span className="detail-key">target</span> {example.target_text}
                      </div>
                    </div>
                  </li>
                ))}
              </ol>
            </div>
          ) : null}

          {payload.neighbors.length > 0 ? (
            <div className="retrieval-block">
              <h4>Neighbor segments</h4>
              <ul className="retrieval-list">
                {payload.neighbors.map((neighbor) => (
                  <li key={`nb-${neighbor.segment_id}`} className="retrieval-item">
                    <div className="retrieval-item-head">
                      <span className="pill pill-format">
                        {neighbor.relation === 'prev' ? 'previous' : 'next'} · #{neighbor.ordinal}
                      </span>
                      {neighbor.truncated ? <span className="muted small">trimmed for context</span> : null}
                    </div>
                    <div className="retrieval-pair">
                      <div dir={sourceDir}>{neighbor.source_text}</div>
                      {neighbor.target_text ? <div dir={targetDir}>{neighbor.target_text}</div> : null}
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {payload.examples.length === 0 &&
          payload.style_rules.length === 0 &&
          payload.reference_sections.length === 0 &&
          totalTermCount === 0 &&
          payload.neighbors.length === 0 ? (
            <InfoBanner>
              Nothing qualified yet. Add TM units, approved terms or style/reference documents in the project&apos;s{' '}
              <strong>Knowledge</strong> tab and refresh.
            </InfoBanner>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
