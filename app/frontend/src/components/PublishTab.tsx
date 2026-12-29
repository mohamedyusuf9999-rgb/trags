import { useEffect, useState } from 'react';
import { api, errorMessage } from '../api';
import type { ExportRecord, ReportRecord } from '../types';
import { formatBytes, formatDate, shortHash } from '../utils';
import { EmptyState, ErrorBanner, Loading, type Notify } from './ui';

interface PublishTabProps {
  documentId: number;
  documentFilename: string;
  notify: Notify;
}

const REPORT_KINDS: Array<{ kind: string; label: string; hint: string }> = [
  { kind: 'html', label: 'HTML report', hint: 'Printable summary + full issue list for browser or PDF print.' },
  { kind: 'xlsx', label: 'Excel (XLSX)', hint: 'Summary sheet and issues sheet with source, target and details.' },
  { kind: 'csv', label: 'CSV (UTF-8)', hint: 'One row per QA issue, RFC 4180 quoting with BOM for Excel.' },
];

export function PublishTab({ documentId, documentFilename, notify }: PublishTabProps) {
  const [exports, setExports] = useState<ExportRecord[]>([]);
  const [reports, setReports] = useState<ReportRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [lastExportId, setLastExportId] = useState<number | null>(null);
  const [lastReportId, setLastReportId] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    Promise.all([api.listExports(documentId), api.listReports(documentId)])
      .then(([exportResponse, reportResponse]) => {
        if (cancelled) return;
        setExports(exportResponse.items);
        setReports(reportResponse.items);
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
  }, [documentId]);

  async function handleExport() {
    setBusy('export');
    setError(null);
    try {
      const { export: record } = await api.createExport(documentId);
      setExports((current) => [record, ...current.filter((item) => item.id !== record.id)]);
      setLastExportId(record.id);
      const identical = record.validation.byte_identical === true;
      notify(
        identical
          ? 'Lossless export created — byte-identical to the uploaded XLIFF.'
          : `Lossless export created — ${record.edited_segment_count} edited segment(s) patched and verified.`,
        'success',
      );
    } catch (err) {
      setError(errorMessage(err));
      notify(errorMessage(err), 'error');
    } finally {
      setBusy(null);
    }
  }

  async function handleReport(kind: string) {
    setBusy(kind);
    setError(null);
    try {
      const { report } = await api.createReport(documentId, kind);
      setReports((current) => [report, ...current.filter((item) => item.id !== report.id)]);
      setLastReportId(report.id);
      notify(`${kind.toUpperCase()} QA report generated (${report.issue_count} issue(s)).`, 'success');
    } catch (err) {
      setError(errorMessage(err));
      notify(errorMessage(err), 'error');
    } finally {
      setBusy(null);
    }
  }

  if (loading) {
    return (
      <div className="card">
        <Loading label="Loading exports and reports…" />
      </div>
    );
  }

  return (
    <div className="publish-tab">
      {error ? <ErrorBanner message={error} /> : null}

      <section className="card">
        <div className="section-head">
          <h2>Lossless XLIFF export</h2>
          <span className="pill pill-offline">English → Arabic · same format as import</span>
        </div>
        <p className="muted">
          Exports rebuild <strong>{documentFilename}</strong> from the original uploaded file. Only the inner
          text of edited target elements is patched; byte order, BOM, line endings, XML declaration, comments,
          vendor metadata, vendor statuses, inline tags and locked segments stay untouched. With no edits the
          output is byte-identical. Every export is re-parsed and round-trip checked before it is listed here.
        </p>
        <div className="publish-action-row">
          <button type="button" className="btn btn-primary" onClick={() => void handleExport()} disabled={busy !== null}>
            {busy === 'export' ? 'Building and verifying export…' : 'Export XLIFF now'}
          </button>
          <span className="muted small">Saved under data/exports on this machine only.</span>
        </div>

        {exports.length === 0 ? (
          <EmptyState title="No exports yet" hint="Click “Export XLIFF now” to create the first lossless export." />
        ) : (
          <ul className="record-list">
            {exports.map((record) => (
              <li key={record.id} className={`record-item ${record.id === lastExportId ? 'record-new' : ''}`}>
                <div className="record-main">
                  <div className="record-title">
                    <strong>{record.filename}</strong>
                    {record.id === lastExportId ? <span className="pill pill-current">new</span> : null}
                  </div>
                  <div className="meta-line">
                    <span>{formatDate(record.created_at)}</span>
                    <span>·</span>
                    <span>{formatBytes(record.byte_size)}</span>
                    <span>·</span>
                    <span title={record.sha256}>SHA-256 {shortHash(record.sha256)}</span>
                  </div>
                  <ExportValidation record={record} />
                </div>
                <a className="btn btn-primary" href={record.download_url} download>
                  Download XLIFF
                </a>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="card">
        <div className="section-head">
          <h2>Deterministic QA reports</h2>
          <span className="muted">Reports are snapshots of QA at generation time</span>
        </div>
        <div className="report-kinds">
          {REPORT_KINDS.map((item) => (
            <div className="report-kind" key={item.kind}>
              <div>
                <strong>{item.label}</strong>
                <p className="muted small">{item.hint}</p>
              </div>
              <button
                type="button"
                className="btn"
                onClick={() => void handleReport(item.kind)}
                disabled={busy !== null}
              >
                {busy === item.kind ? 'Generating…' : `Generate ${item.kind.toUpperCase()}`}
              </button>
            </div>
          ))}
        </div>

        {reports.length === 0 ? (
          <EmptyState title="No reports yet" hint="Generate an HTML, XLSX or CSV report above." />
        ) : (
          <ul className="record-list">
            {reports.map((record) => (
              <li key={record.id} className={`record-item ${record.id === lastReportId ? 'record-new' : ''}`}>
                <div className="record-main">
                  <div className="record-title">
                    <span className={`pill pill-kind pill-kind-${record.kind}`}>{record.kind.toUpperCase()}</span>
                    <strong>{record.filename}</strong>
                    {record.id === lastReportId ? <span className="pill pill-current">new</span> : null}
                  </div>
                  <div className="meta-line">
                    <span>{formatDate(record.created_at)}</span>
                    <span>·</span>
                    <span>{record.issue_count} issue{record.issue_count === 1 ? '' : 's'} captured</span>
                    <span>·</span>
                    <span>generated by {record.created_by}</span>
                  </div>
                </div>
                <a className="btn" href={record.download_url} download>
                  Download {record.kind.toUpperCase()}
                </a>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function ExportValidation({ record }: { record: ExportRecord }) {
  const v = record.validation ?? {};
  const chips: Array<{ label: string; ok: boolean }> = [];
  if (v.byte_identical === true) {
    chips.push({ label: 'Byte-identical to the upload', ok: true });
  } else {
    chips.push({ label: `${record.edited_segment_count} edited segment(s) patched`, ok: true });
  }
  chips.push({ label: 'Well-formed XML re-parse', ok: v.well_formed !== false });
  chips.push({ label: 'Sources unchanged', ok: v.sources_unchanged !== false });
  chips.push({ label: 'Locked segments unchanged', ok: v.locked_segments_unchanged !== false });
  chips.push({ label: 'Targets round-trip verified', ok: v.targets_verified !== false });
  const qaErrors = typeof v.qa_open_errors === 'number' ? v.qa_open_errors : null;
  const qaWarnings = typeof v.qa_open_warnings === 'number' ? v.qa_open_warnings : null;
  const qaDismissed = typeof v.qa_dismissed === 'number' ? v.qa_dismissed : null;
  return (
    <div className="validation">
      <div className="validation-chips">
        {chips.map((chip) => (
          <span key={chip.label} className={`vchip ${chip.ok ? 'vchip-ok' : 'vchip-bad'}`}>
            {chip.ok ? '✓' : '✗'} {chip.label}
          </span>
        ))}
      </div>
      {qaErrors !== null ? (
        <div className="muted small">
          QA state when exported: {qaErrors} open error{qaErrors === 1 ? '' : 's'} · {qaWarnings ?? 0} open warning
          {(qaWarnings ?? 0) === 1 ? '' : 's'} · {qaDismissed ?? 0} dismissed. Exports are allowed with open QA
          findings; approval is separate and always explicit.
        </div>
      ) : null}
    </div>
  );
}
