import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errorMessage } from '../api';
import type { DocumentSummary, Meta, SegmentDetail as SegmentDetailType, SegmentListResponse } from '../types';
import { formatBytes, formatDate, localeDirection, shortHash, STATUS_ORDER } from '../utils';
import { ActivityTab } from './ActivityTab';
import { PublishTab } from './PublishTab';
import { QaOverviewTab } from './QaOverviewTab';
import { SegmentsPanel, type SegmentFilters } from './SegmentsTab';
import { ErrorBanner, Loading, StatusPill, type Notify } from './ui';

type TabId = 'segments' | 'qa' | 'publish' | 'activity';

interface DocumentWorkspaceProps {
  documentId: number;
  meta: Meta | null;
  notify: Notify;
  onBackToProject: (projectId: number) => void;
}

function readDocQuery(): { tab: TabId; segment: number | null } {
  const raw = window.location.hash.replace(/^#\/?/, '');
  const queryIndex = raw.indexOf('?');
  const params = new URLSearchParams(queryIndex >= 0 ? raw.slice(queryIndex + 1) : '');
  const tab = params.get('tab');
  const segment = Number(params.get('segment'));
  const validTab: TabId = tab === 'qa' || tab === 'publish' || tab === 'activity' ? tab : 'segments';
  return { tab: validTab, segment: Number.isFinite(segment) && segment > 0 ? segment : null };
}

export function DocumentWorkspace({ documentId, meta, notify, onBackToProject }: DocumentWorkspaceProps) {
  const [initial] = useState(readDocQuery);
  const [doc, setDoc] = useState<DocumentSummary | null>(null);
  const [docLoading, setDocLoading] = useState(true);
  const [docError, setDocError] = useState<string | null>(null);
  const [tab, setTab] = useState<TabId>(initial.tab);
  const [selectedId, setSelectedId] = useState<number | null>(initial.segment);
  const [filters, setFilters] = useState<SegmentFilters>({ scope: 'all', status: '', qa: 'all', search: '', page: 1 });
  const [list, setList] = useState<SegmentListResponse | null>(null);
  const [listLoading, setListLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [detail, setDetail] = useState<SegmentDetailType | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  const listRequest = useRef(0);
  const detailRequest = useRef(0);
  const docRequest = useRef(0);
  const detailRef = useRef<SegmentDetailType | null>(null);
  detailRef.current = detail;

  const loadDoc = useCallback(async (silent = false) => {
    const seq = ++docRequest.current;
    if (!silent) setDocLoading(true);
    try {
      const response = await api.getDocument(documentId);
      if (seq !== docRequest.current) return;
      setDoc(response.document);
      setDocError(null);
    } catch (err) {
      if (seq !== docRequest.current) return;
      setDocError(errorMessage(err));
    } finally {
      if (seq === docRequest.current) setDocLoading(false);
    }
  }, [documentId]);

  useEffect(() => {
    setDoc(null);
    setDocError(null);
    void loadDoc();
  }, [loadDoc]);

  useEffect(() => {
    const seq = ++listRequest.current;
    setListLoading(true);
    api
      .listSegments(documentId, {
        scope: filters.scope,
        status: filters.status || undefined,
        qa: filters.qa,
        search: filters.search || undefined,
        page: filters.page,
        page_size: 25,
      })
      .then((response) => {
        if (seq !== listRequest.current) return;
        setList(response);
        setListError(null);
      })
      .catch((err) => {
        if (seq !== listRequest.current) return;
        setListError(errorMessage(err));
      })
      .finally(() => {
        if (seq === listRequest.current) setListLoading(false);
      });
  }, [documentId, filters, refreshKey]);

  const loadDetail = useCallback(async (segmentId: number, silent: boolean) => {
    const seq = ++detailRequest.current;
    if (!silent) {
      setDetailLoading(true);
      setDetail(null);
      setDetailError(null);
    }
    try {
      const response = await api.getSegment(segmentId);
      if (seq !== detailRequest.current) return;
      if (response.segment.id !== segmentId) return;
      setDetail(response.segment);
      setDetailError(null);
    } catch (err) {
      if (seq !== detailRequest.current) return;
      setDetailError(errorMessage(err));
      if (!silent) setDetail(null);
    } finally {
      if (seq === detailRequest.current) setDetailLoading(false);
    }
  }, []);

  useEffect(() => {
    if (selectedId === null) {
      detailRequest.current += 1;
      setDetail(null);
      setDetailError(null);
      setDetailLoading(false);
      return;
    }
    void loadDetail(selectedId, false);
  }, [selectedId, loadDetail]);

  // Mirror the active tab and segment in the hash so a refresh reopens them.
  useEffect(() => {
    const params = new URLSearchParams();
    if (tab !== 'segments') params.set('tab', tab);
    if (selectedId !== null) params.set('segment', String(selectedId));
    const query = params.toString();
    const target = `#/documents/${documentId}${query ? `?${query}` : ''}`;
    if (window.location.hash !== target) {
      window.history.replaceState(null, '', target);
    }
  }, [tab, selectedId, documentId]);

  const updateFilters = useCallback((patch: Partial<SegmentFilters>) => {
    setFilters((current) => ({ ...current, ...patch }));
  }, []);

  const selectSegment = useCallback((segmentId: number) => {
    setSelectedId(segmentId);
    setTab('segments');
  }, []);

  const afterMutation = useCallback(
    (updated: SegmentDetailType) => {
      detailRequest.current += 1;
      setDetail(updated);
      setDetailError(null);
      setDetailLoading(false);
      setRefreshKey((value) => value + 1);
      void loadDoc(true);
    },
    [loadDoc],
  );

  const reloadDetail = useCallback(() => {
    if (selectedId === null) return;
    void loadDetail(selectedId, detailRef.current !== null);
  }, [selectedId, loadDetail]);

  if (docLoading && !doc) {
    return (
      <div className="page">
        <Loading label="Loading document…" />
      </div>
    );
  }
  if (!doc) {
    return (
      <div className="page">
        <ErrorBanner message={docError ?? 'Document not found.'}>
          <button type="button" className="btn btn-small" onClick={() => onBackToProject(0)}>
            Back
          </button>
        </ErrorBanner>
      </div>
    );
  }

  const sourceDir = localeDirection(doc.source_locale);
  const targetDir = localeDirection(doc.target_locale);
  const summary = doc.qa_summary;
  const openErrors = summary?.open_errors ?? 0;
  const openWarnings = summary?.open_warnings ?? 0;
  const openIssues = summary?.open_issues ?? 0;
  const lockedSegments = doc.segment_count - doc.editable_segment_count;

  return (
    <div className="page workspace">
      <nav className="breadcrumb" aria-label="Breadcrumb">
        <button type="button" className="link-btn" onClick={() => onBackToProject(doc.project_id)}>
          Project
        </button>
        <span aria-hidden="true">/</span>
        <span aria-current="page">{doc.filename}</span>
      </nav>

      <header className="doc-head card">
        <div className="doc-head-top">
          <div>
            <div className="doc-head-title">
              <h1>{doc.filename}</h1>
              <span className="pill pill-format">{doc.format_label}</span>
              {doc.vendor !== 'standard' ? <span className="pill pill-vendor">{doc.vendor}</span> : null}
              <span className="pill pill-offline">Offline lock</span>
            </div>
            <div className="meta-line">
              <span>
                {doc.source_locale ?? '?'} → {doc.target_locale ?? '?'}
              </span>
              <span>·</span>
              <span>{doc.unit_count} units ({doc.locked_unit_count} locked)</span>
              <span>·</span>
              <span>{formatBytes(doc.byte_size)}</span>
              <span>·</span>
              <span title={doc.sha256}>SHA-256 {shortHash(doc.sha256)}</span>
              <span>·</span>
              <span>Imported {formatDate(doc.imported_at)}</span>
            </div>
          </div>
          <div className="doc-head-actions">
            <button type="button" className="btn" onClick={() => setTab('publish')}>
              Export / reports
            </button>
          </div>
        </div>
        <div className="doc-stats-row">
          {STATUS_ORDER.map((status) => (
            <div className={`stat-box stat-box-${status}`} key={status}>
              <div className="stat-num">{doc.editable_status_counts[status] ?? 0}</div>
              <div className="stat-lbl">
                <StatusPill status={status} />
              </div>
            </div>
          ))}
          <div className="stat-box">
            <div className="stat-num">{doc.editable_segment_count}</div>
            <div className="stat-lbl">Editable segments</div>
          </div>
          <div className="stat-box">
            <div className="stat-num">{lockedSegments}</div>
            <div className="stat-lbl">Locked segments</div>
          </div>
          <div className={`stat-box ${openErrors > 0 ? 'stat-alert' : ''}`}>
            <div className="stat-num">{openErrors}</div>
            <div className="stat-lbl">Open QA errors</div>
          </div>
          <div className="stat-box">
            <div className="stat-num">{openWarnings}</div>
            <div className="stat-lbl">Open QA warnings</div>
          </div>
        </div>
        <p className="muted small doc-head-note">
          Status counts cover editable segments. Locked or <code>translate=&quot;no&quot;</code> segments are
          preserved verbatim, excluded from QA and never auto-approved. Vendor “final” or “confirmed” statuses
          are metadata only.
        </p>
      </header>

      <div className="tabs" role="tablist" aria-label="Document sections">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'segments'}
          className={`tab ${tab === 'segments' ? 'tab-active' : ''}`}
          onClick={() => setTab('segments')}
        >
          Segments <span className="tab-count">{doc.segment_count}</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'qa'}
          className={`tab ${tab === 'qa' ? 'tab-active' : ''}`}
          onClick={() => setTab('qa')}
        >
          QA overview{' '}
          <span className={`tab-count ${openErrors > 0 ? 'tab-count-alert' : ''}`}>
            {openIssues} open
          </span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'publish'}
          className={`tab ${tab === 'publish' ? 'tab-active' : ''}`}
          onClick={() => setTab('publish')}
        >
          Reports &amp; export
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'activity'}
          className={`tab ${tab === 'activity' ? 'tab-active' : ''}`}
          onClick={() => setTab('activity')}
        >
          Activity
        </button>
      </div>

      {tab === 'segments' ? (
        <SegmentsPanel
          filters={filters}
          list={list}
          listLoading={listLoading}
          listError={listError}
          selectedId={selectedId}
          detail={detail}
          detailLoading={detailLoading}
          detailError={detailError}
          sourceDir={sourceDir}
          targetDir={targetDir}
          onFiltersChange={updateFilters}
          onSelect={selectSegment}
          onSaved={afterMutation}
          onApproved={afterMutation}
          onDismissed={afterMutation}
          onReloadDetail={reloadDetail}
          notify={notify}
        />
      ) : null}

      {tab === 'qa' ? (
        <QaOverviewTab
          documentId={documentId}
          meta={meta}
          refreshKey={refreshKey}
          onOpenSegment={selectSegment}
        />
      ) : null}

      {tab === 'publish' ? (
        <PublishTab documentId={documentId} documentFilename={doc.filename} notify={notify} />
      ) : null}

      {tab === 'activity' ? (
        <ActivityTab documentId={documentId} refreshKey={refreshKey} onOpenSegment={selectSegment} />
      ) : null}
    </div>
  );
}
