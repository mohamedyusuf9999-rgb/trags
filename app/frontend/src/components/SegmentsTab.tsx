import { useEffect, useRef, useState } from 'react';
import type { SegmentDetail as SegmentDetailType, SegmentListResponse, SegmentSummary } from '../types';
import { formatDate, statusLabel, STATUS_ORDER } from '../utils';
import { SegmentDetail } from './SegmentDetail';
import { EmptyState, ErrorBanner, Loading, StatusPill, type Notify } from './ui';

export interface SegmentFilters {
  scope: string;
  status: string;
  qa: string;
  search: string;
  page: number;
}

interface SegmentsPanelProps {
  filters: SegmentFilters;
  list: SegmentListResponse | null;
  listLoading: boolean;
  listError: string | null;
  selectedId: number | null;
  detail: SegmentDetailType | null;
  detailLoading: boolean;
  detailError: string | null;
  sourceDir: 'rtl' | 'ltr';
  targetDir: 'rtl' | 'ltr';
  onFiltersChange: (patch: Partial<SegmentFilters>) => void;
  onSelect: (id: number) => void;
  onSaved: (segment: SegmentDetailType) => void;
  onApproved: (segment: SegmentDetailType) => void;
  onDismissed: (segment: SegmentDetailType) => void;
  onReloadDetail: () => void;
  notify: Notify;
}

export function SegmentsPanel({
  filters,
  list,
  listLoading,
  listError,
  selectedId,
  detail,
  detailLoading,
  detailError,
  sourceDir,
  targetDir,
  onFiltersChange,
  onSelect,
  onSaved,
  onApproved,
  onDismissed,
  onReloadDetail,
  notify,
}: SegmentsPanelProps) {
  const [searchText, setSearchText] = useState(filters.search);
  const previousSelected = useRef<number | null>(selectedId);

  useEffect(() => {
    setSearchText(filters.search);
  }, [filters.search]);

  // In the stacked (single-column) layout the detail panel sits below the list;
  // bring it into view when the user picks a segment there.
  useEffect(() => {
    const previous = previousSelected.current;
    previousSelected.current = selectedId;
    if (selectedId === null || previous === selectedId) return;
    if (!window.matchMedia('(max-width: 1319px)').matches) return;
    const handle = window.setTimeout(() => {
      const panel = document.querySelector('.segment-detail-panel');
      if (!panel) return;
      const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      panel.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' });
    }, 90);
    return () => window.clearTimeout(handle);
  }, [selectedId]);

  useEffect(() => {
    if (searchText === filters.search) return;
    const handle = window.setTimeout(() => {
      onFiltersChange({ search: searchText, page: 1 });
    }, 350);
    return () => window.clearTimeout(handle);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchText]);

  const items = list?.items ?? [];
  const total = list?.total ?? 0;
  const pages = list?.pages ?? 1;
  const page = filters.page;
  const from = total === 0 ? 0 : (page - 1) * (list?.page_size ?? 25) + 1;
  const to = Math.min(total, from + items.length - 1);

  return (
    <div className="segments-layout">
      <section className="segment-list-panel card" aria-label="Segments">
        <div className="filters">
          <div className="filters-row">
            <input
              type="search"
              className="search-input"
              placeholder="Search source, target, unit or segment ID…"
              value={searchText}
              onChange={(event) => setSearchText(event.target.value)}
              aria-label="Search segments"
            />
            {searchText ? (
              <button type="button" className="btn btn-small btn-ghost" onClick={() => setSearchText('')}>
                Clear
              </button>
            ) : null}
          </div>
          <div className="filters-row filters-selects">
            <label className="mini-field">
              <span>Scope</span>
              <select value={filters.scope} onChange={(event) => onFiltersChange({ scope: event.target.value, page: 1 })}>
                <option value="all">All segments</option>
                <option value="editable">Editable only</option>
                <option value="locked">Locked only</option>
              </select>
            </label>
            <label className="mini-field">
              <span>Status</span>
              <select value={filters.status} onChange={(event) => onFiltersChange({ status: event.target.value, page: 1 })}>
                <option value="">Any status</option>
                {STATUS_ORDER.map((status) => (
                  <option key={status} value={status}>
                    {statusLabel(status)}
                  </option>
                ))}
              </select>
            </label>
            <label className="mini-field">
              <span>QA</span>
              <select value={filters.qa} onChange={(event) => onFiltersChange({ qa: event.target.value, page: 1 })}>
                <option value="all">Any QA state</option>
                <option value="issues">Has open issues</option>
                <option value="errors">Has open errors</option>
                <option value="warnings">Has open warnings</option>
                <option value="clean">Clean (no open issues)</option>
                <option value="dismissed">Has dismissed issues</option>
              </select>
            </label>
          </div>
          <div className="filters-summary">
            <span>
              {total === 0 ? 'No segments match' : `Showing ${from}–${to} of ${total}`}
              {listLoading ? ' · updating…' : ''}
            </span>
            <div className="pager">
              <button
                type="button"
                className="btn btn-small"
                disabled={page <= 1 || listLoading}
                onClick={() => onFiltersChange({ page: page - 1 })}
              >
                ← Prev
              </button>
              <span className="muted">
                {page} / {pages}
              </span>
              <button
                type="button"
                className="btn btn-small"
                disabled={page >= pages || listLoading}
                onClick={() => onFiltersChange({ page: page + 1 })}
              >
                Next →
              </button>
            </div>
          </div>
        </div>

        {listError ? <ErrorBanner message={listError} /> : null}

        <div className="segment-cards">
          {listLoading && !list ? (
            <Loading label="Running deterministic QA and loading segments…" />
          ) : items.length === 0 ? (
            <EmptyState
              title="No segments match these filters"
              hint="Try clearing the search or switching scope / QA filters."
            />
          ) : (
            items.map((segment) => (
              <SegmentCard
                key={segment.id}
                segment={segment}
                active={segment.id === selectedId}
                onSelect={onSelect}
              />
            ))
          )}
        </div>
      </section>

      <section className="segment-detail-panel" aria-live="polite">
        {selectedId === null ? (
          <div className="card placeholder-card">
            <EmptyState
              title="Select a segment to review"
              hint="Pick a segment from the list. Editable segments open in the bidi-safe RTL editor; locked segments are shown read-only."
            />
          </div>
        ) : detailLoading && !detail ? (
          <div className="card placeholder-card">
            <Loading label="Loading segment…" />
          </div>
        ) : detailError && !detail ? (
          <div className="card placeholder-card">
            <ErrorBanner message={detailError}>
              <button type="button" className="btn btn-small" onClick={onReloadDetail}>
                Retry
              </button>
            </ErrorBanner>
          </div>
        ) : detail ? (
          <>
            {detailError ? <ErrorBanner message={detailError} /> : null}
            <SegmentDetail
              detail={detail}
              sourceDir={sourceDir}
              targetDir={targetDir}
              notify={notify}
              onSaved={onSaved}
              onApproved={onApproved}
              onDismissed={onDismissed}
              onReload={onReloadDetail}
            />
          </>
        ) : null}
      </section>
    </div>
  );
}

function SegmentCard({
  segment,
  active,
  onSelect,
}: {
  segment: SegmentSummary;
  active: boolean;
  onSelect: (id: number) => void;
}) {
  const counts = segment.issue_counts;
  const warnings = counts.open_warnings;
  return (
    <button
      type="button"
      className={`segment-card ${active ? 'segment-card-active' : ''}`}
      onClick={() => onSelect(segment.id)}
      aria-pressed={active}
    >
      <div className="segment-card-head">
        <span className="segment-ordinal">#{segment.ordinal}</span>
        <span className="segment-key" title={`${segment.unit_id} / ${segment.segment_id}`}>
          {segment.unit_id} / {segment.segment_id}
        </span>
        <span className="segment-card-pills">
          <StatusPill status={segment.status} />
          {!segment.editable ? <span className="pill pill-lock">Locked</span> : null}
        </span>
      </div>
      <div className="segment-card-text source" dir="auto">
        {segment.source_text || <span className="empty-text">— empty source —</span>}
      </div>
      <div className="segment-card-text target" dir="auto">
        {segment.target_text || <span className="empty-text">— empty target —</span>}
      </div>
      <div className="segment-card-foot">
        <span className="muted">v{segment.current_version_no} · {formatDate(segment.updated_at)}</span>
        <span className="issue-badges">
          {counts.open_errors > 0 ? <span className="pill sev-error">{counts.open_errors} error{counts.open_errors === 1 ? '' : 's'}</span> : null}
          {warnings > 0 ? <span className="pill sev-warning">{warnings} warning{warnings === 1 ? '' : 's'}</span> : null}
          {counts.open === 0 && segment.editable ? <span className="pill sev-clean">clean</span> : null}
          {counts.dismissed > 0 ? <span className="pill pill-dismissed">{counts.dismissed} dismissed</span> : null}
        </span>
      </div>
    </button>
  );
}
