import { useEffect, useRef, useState, type FormEvent } from 'react';
import { ApiError, api, errorMessage } from '../api';
import { canonicalTokens } from '../editor/model';
import type { QaIssue, SegmentDetail as SegmentDetailType, Token } from '../types';
import {
  describeDetails,
  formatDate,
  isTargetEmpty,
  openErrors,
  openIssueCount,
  prettyJson,
} from '../utils';
import { ProposalPanel } from './ProposalPanel';
import { RetrievalPanel } from './RetrievalPanel';
import { TargetEditor } from './TargetEditor';
import { ErrorBanner, SeverityPill, StatusPill, TokenText, type Notify } from './ui';

interface SegmentDetailProps {
  detail: SegmentDetailType;
  sourceDir: 'rtl' | 'ltr';
  targetDir: 'rtl' | 'ltr';
  notify: Notify;
  onSaved: (segment: SegmentDetailType) => void;
  onApproved: (segment: SegmentDetailType) => void;
  onDismissed: (segment: SegmentDetailType) => void;
  onReload: () => void;
}

interface BlockingIssue {
  rule_id: string;
  rule_title: string;
  message: string;
}

export function SegmentDetail({
  detail,
  sourceDir,
  targetDir,
  notify,
  onSaved,
  onApproved,
  onDismissed,
  onReload,
}: SegmentDetailProps) {
  const [draft, setDraft] = useState<Token[] | null>(null);
  const [resetNonce, setResetNonce] = useState(0);
  const [saving, setSaving] = useState(false);
  const [approving, setApproving] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [actionError, setActionError] = useState<{ message: string; code?: string } | null>(null);
  const [blocking, setBlocking] = useState<BlockingIssue[]>([]);
  const lastTagNote = useRef(0);
  const lastTagReason = useRef<string>('');

  useEffect(() => {
    setDraft(null);
    setResetNonce((value) => value + 1);
    setConflict(false);
    setActionError(null);
    setBlocking([]);
  }, [detail.id, detail.current_version_no]);

  const dirty = draft !== null && canonicalTokens(draft) !== canonicalTokens(detail.target_tokens);
  const canEdit = detail.editable && !detail.locked;
  const errors = openErrors(detail.issues);
  const openCount = openIssueCount(detail.issues);
  const dismissedCount = detail.issues.length - openCount;
  const emptyTarget = isTargetEmpty(detail.target_tokens);
  const isApproved = detail.approved_version_no === detail.current_version_no && detail.status === 'approved';

  function handleChange(tokens: Token[]) {
    setDraft(tokens);
    if (conflict) return;
    setActionError(null);
  }

  function handleTagRejected(reason: 'protected' | 'nesting') {
    const now = Date.now();
    if (reason !== lastTagReason.current || now - lastTagNote.current > 1200) {
      lastTagNote.current = now;
      lastTagReason.current = reason;
      notify(
        reason === 'nesting'
          ? 'That move would break tag nesting: keep each opening tag before its matching closing tag.'
          : 'Inline tags are protected: they can be moved, but not added, removed, duplicated or changed.',
        'info',
      );
    }
  }

  function resetEditorState() {
    setDraft(null);
    setResetNonce((value) => value + 1);
    setConflict(false);
    setActionError(null);
    setBlocking([]);
  }

  function handleReset() {
    resetEditorState();
  }

  function handleProposalAccepted(segment: SegmentDetailType) {
    // Accepting a proposal always replaces what is shown in the editor,
    // including unsaved local edits.  This also covers the no-op case where
    // the proposal matches the saved target, so the server keeps the current
    // version (changed=false) and the version-based reset would not fire.
    resetEditorState();
    onSaved(segment);
  }

  async function handleSave() {
    if (!dirty || draft === null || saving) return;
    setSaving(true);
    setActionError(null);
    setBlocking([]);
    setConflict(false);
    try {
      const result = await api.saveSegment(detail.id, detail.current_version_no, draft);
      if (result.changed) {
        onSaved(result.segment);
        notify(`Segment #${detail.ordinal} saved as version ${result.segment.current_version_no}.`, 'success');
      } else {
        setDraft(null);
        onSaved(result.segment);
        notify('No text changes to save.', 'info');
      }
    } catch (err) {
      if (err instanceof ApiError && err.code === 'version_conflict') {
        setConflict(true);
      }
      setActionError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setSaving(false);
    }
  }

  async function handleApprove() {
    if (approving || dirty || saving) return;
    setApproving(true);
    setActionError(null);
    setBlocking([]);
    setConflict(false);
    try {
      const result = await api.approveSegment(detail.id, detail.current_version_no);
      onApproved(result.segment);
      notify(
        `Segment #${detail.ordinal} approved (version ${result.segment.approved_version_no ?? result.segment.current_version_no}).`,
        'success',
      );
    } catch (err) {
      if (err instanceof ApiError) {
        const issues = Array.isArray(err.payload.issues) ? (err.payload.issues as BlockingIssue[]) : [];
        if (err.code === 'qa_errors') setBlocking(issues);
        if (err.code === 'version_conflict') setConflict(true);
      }
      setActionError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setApproving(false);
    }
  }

  let approveHint = '';
  if (!canEdit) approveHint = 'Locked segments cannot be approved.';
  else if (dirty) approveHint = 'Save your changes before approving.';
  else if (isApproved) approveHint = 'This version is already approved.';
  else if (emptyTarget) approveHint = 'Add a translation before approving.';
  else if (errors.length > 0) approveHint = 'Resolve or dismiss error-severity QA issues before approving.';
  const approveDisabled = approving || saving || dirty || !canEdit || isApproved || emptyTarget || errors.length > 0;

  const editorKey = `${detail.id}:${detail.current_version_no}:${resetNonce}`;

  return (
    <article className="segment-detail card" aria-label={`Segment ${detail.ordinal}`}>
      <header className="segment-head">
        <div>
          <div className="segment-title">
            Segment #{detail.ordinal}
            <span className="muted"> · {detail.unit_id} / {detail.segment_id}</span>
          </div>
          <div className="meta-line">
            <StatusPill status={detail.status} />
            {!detail.editable || detail.locked ? (
              <span className="pill pill-lock" title="Read-only and preserved in exports">
                Locked · translate=&quot;no&quot;
              </span>
            ) : (
              <span className="pill pill-editable">Editable</span>
            )}
            <span>Version {detail.current_version_no}</span>
            {detail.vendor_status ? (
              <span title="Imported vendor status metadata (never auto-approves)">
                Vendor status: <strong>{detail.vendor_status}</strong>
              </span>
            ) : null}
          </div>
        </div>
        <div className="segment-head-right">
          {isApproved ? (
            <span className="approved-chip">
              Approved v{detail.approved_version_no} · {formatDate(detail.approved_at)} · {detail.approved_by}
            </span>
          ) : null}
        </div>
      </header>

      {conflict ? (
        <ErrorBanner message="This segment changed since it was loaded. Reload it before saving or approving." code="version_conflict">
          <button type="button" className="btn btn-small" onClick={onReload}>
            Reload segment
          </button>
        </ErrorBanner>
      ) : null}

      {actionError && !conflict ? (
        <ErrorBanner message={actionError.message} code={actionError.code}>
          {blocking.length > 0 ? (
            <ul className="blocking-list">
              {blocking.map((issue) => (
                <li key={issue.rule_id}>
                  <code>{issue.rule_id}</code> — {issue.message}
                </li>
              ))}
            </ul>
          ) : null}
        </ErrorBanner>
      ) : null}

      <section className="text-panel">
        <div className="panel-label">
          <span>Source</span>
          <span className="muted">
            {detail.source_locale ?? '—'} · {sourceDir.toUpperCase()}
          </span>
        </div>
        <div className="source-box" dir={sourceDir}>
          <TokenText tokens={detail.source_tokens} dir={sourceDir} />
        </div>
      </section>

      <section className="text-panel">
        <div className="panel-label">
          <span>Target translation</span>
          <span className="panel-label-right">
            <span className="muted">
              {detail.target_locale ?? '—'} · {targetDir.toUpperCase()} · bidi isolated
            </span>
            {canEdit ? (
              dirty ? (
                <span className="pill pill-unsaved">Unsaved changes</span>
              ) : (
                <span className="pill pill-saved">Saved · v{detail.current_version_no}</span>
              )
            ) : null}
          </span>
        </div>

        {canEdit ? (
          <>
            <div className={`editor-frame ${dirty ? 'editor-frame-dirty' : ''}`}>
              <TargetEditor
                editorKey={editorKey}
                tokens={draft ?? detail.target_tokens}
                editable={canEdit}
                dir={targetDir}
                label={`Target translation for segment ${detail.ordinal}`}
                onChange={handleChange}
                onTagRejected={handleTagRejected}
              />
            </div>
            <div className="editor-hint">
              <span className="lock-dot" aria-hidden="true" />
              Inline tags and placeholders are opaque chips: drag a chip to reposition it, or click it to
              select it and use the Move buttons or Alt+Arrows. Tag markup cannot be added, removed,
              duplicated or edited, and moved tags must stay properly nested. Paste is plain text only; no
              direction-control characters are ever inserted.
            </div>
            <div className="editor-actions">
              <button type="button" className="btn btn-primary" onClick={() => void handleSave()} disabled={!dirty || saving || approving || conflict}>
                {saving ? 'Saving…' : 'Save changes'}
              </button>
              <button type="button" className="btn" onClick={handleReset} disabled={!dirty || saving || approving}>
                Discard changes
              </button>
              <span className="spacer" />
              <button
                type="button"
                className="btn btn-approve"
                onClick={() => void handleApprove()}
                disabled={approveDisabled}
                title={approveHint || 'Approve this saved version'}
              >
                {approving ? 'Approving…' : isApproved ? 'Approved ✓' : 'Approve version'}
              </button>
            </div>
            {!isApproved && dirty ? <div className="editor-hint approve-hint">{approveHint}</div> : null}
            {!isApproved && !dirty && emptyTarget ? (
              <div className="editor-hint approve-hint">Add a translation before approving.</div>
            ) : null}
            {!isApproved && errors.length > 0 && !dirty ? (
              <div className="editor-hint editor-hint-warn">
                Approval is blocked by {errors.length} open error{errors.length === 1 ? '' : 's'}: resolve the
                text or dismiss the issue with a reason below.
              </div>
            ) : null}
          </>
        ) : (
          <>
            <div className="readonly-target" dir={targetDir}>
              <TokenText tokens={detail.target_tokens} dir={targetDir} />
            </div>
            <div className="editor-hint">
              This segment is locked / marked <code>translate=&quot;no&quot;</code>. It is read-only, skipped by
              deterministic QA and preserved verbatim in exports. Retrieval context is still shown below for reference.
            </div>
          </>
        )}
      </section>

      <section className="qa-section">
        <div className="section-head">
          <h3>Deterministic QA on this segment</h3>
          <span className="muted">
            {openCount} open · {dismissedCount} dismissed
          </span>
        </div>
        {detail.issues.length === 0 ? (
          <p className="muted qa-clean">
            {canEdit ? 'No QA issues on this segment.' : 'Locked segments are excluded from QA.'}
          </p>
        ) : (
          <ul className="issue-list">
            {detail.issues.map((issue) => (
              <IssueItem
                key={`${issue.rule_id}:${issue.fingerprint}`}
                issue={issue}
                canDismiss={canEdit}
                onDismissed={onDismissed}
                notify={notify}
              />
            ))}
          </ul>
        )}
      </section>

      <section className="assist-grid" aria-label="Retrieval context and AI proposals">
        <RetrievalPanel
          segmentId={detail.id}
          segmentVersion={detail.current_version_no}
          sourceDir={sourceDir}
          targetDir={targetDir}
          notify={notify}
        />
        <ProposalPanel
          detail={detail}
          editorTokens={draft}
          hasUnsavedChanges={dirty}
          sourceDir={sourceDir}
          targetDir={targetDir}
          notify={notify}
          onAccepted={handleProposalAccepted}
        />
      </section>

      <details className="versions">
        <summary>Version history ({detail.versions.length})</summary>
        <ol className="version-list">
          {[...detail.versions]
            .sort((a, b) => b.version_no - a.version_no)
            .map((version) => (
              <li key={version.version_no} className="version-item">
                <div className="version-head">
                  <strong>v{version.version_no}</strong>
                  <span className={`pill ${version.action === 'import' ? 'pill-import' : 'pill-edit'}`}>{version.action}</span>
                  {version.version_no === detail.current_version_no ? <span className="pill pill-current">current</span> : null}
                  <span className="muted">
                    {version.author} · {formatDate(version.created_at)}
                  </span>
                </div>
                <div className="version-text" dir={targetDir}>
                  <TokenText tokens={version.target_tokens} dir={targetDir} />
                </div>
              </li>
            ))}
        </ol>
      </details>
    </article>
  );
}

function IssueItem({
  issue,
  canDismiss,
  onDismissed,
  notify,
}: {
  issue: QaIssue;
  canDismiss: boolean;
  onDismissed: (segment: SegmentDetailType) => void;
  notify: Notify;
}) {
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hasDetails = Object.keys(issue.details ?? {}).length > 0;
  const summaryLine = describeDetails(issue.details ?? {});

  async function handleDismiss(event: FormEvent) {
    event.preventDefault();
    const trimmed = reason.trim();
    if (trimmed.length < 3) {
      setError('A dismissal reason of at least 3 characters is required.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await api.dismissIssue(issue.segment_db_id, issue.rule_id, issue.fingerprint, trimmed);
      setReason('');
      onDismissed(result.segment);
      notify(`Dismissed “${issue.rule_title}” with a recorded reason.`, 'success');
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className={`issue-item sev-border-${issue.severity} ${issue.dismissed ? 'issue-item-dismissed' : ''}`}>
      <div className="issue-head">
        <SeverityPill severity={issue.severity} />
        <strong>{issue.rule_title}</strong>
        <code>{issue.rule_id}</code>
        <span className="muted">{issue.category}</span>
        {issue.dismissed ? <span className="pill pill-dismissed">Dismissed</span> : null}
      </div>
      <p className="issue-message">{issue.message}</p>
      {hasDetails ? (
        <details className="issue-details">
          <summary>Structured details · {summaryLine}</summary>
          <pre>{prettyJson(issue.details)}</pre>
        </details>
      ) : null}
      {issue.dismissed ? (
        <div className="dismiss-note">
          Reason: “{issue.dismiss_reason}” · {formatDate(issue.dismissed_at)} · fingerprint{' '}
          <code>{issue.fingerprint.slice(0, 8)}</code>
        </div>
      ) : canDismiss ? (
        <form className="dismiss-form" onSubmit={handleDismiss}>
          <input
            type="text"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="Reason for dismissing (required, stored with this issue fingerprint)"
            aria-label={`Dismissal reason for ${issue.rule_title}`}
            maxLength={500}
          />
          <button type="submit" className="btn btn-small" disabled={busy || reason.trim().length < 3}>
            {busy ? 'Dismissing…' : 'Dismiss issue'}
          </button>
        </form>
      ) : null}
      {error ? <div className="field-error">{error}</div> : null}
    </li>
  );
}
