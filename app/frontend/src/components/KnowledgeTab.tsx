import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, errorMessage } from '../api';
import type {
  Project,
  StyleDocument,
  TermCheckResponse,
  TermEntry,
  TermListResponse,
  TmUnit,
  TmUnitListResponse,
} from '../types';
import { formatDate } from '../utils';
import { EmptyState, ErrorBanner, Loading, type Notify } from './ui';

type KnowledgeView = 'tm' | 'terms' | 'style';

interface KnowledgeTabProps {
  project: Project;
  notify: Notify;
}

function ScopeChips({ projectId, client, domain }: { projectId: number | null; client: string; domain: string }) {
  return (
    <span className="scope-chips">
      <span className="pill pill-format">{projectId === null ? 'shared' : `project #${projectId}`}</span>
      <span className="pill pill-format">{client ? `client: ${client}` : 'any client'}</span>
      <span className="pill pill-format">{domain ? `domain: ${domain}` : 'any domain'}</span>
    </span>
  );
}

function Pager({
  page,
  pages,
  loading,
  onChange,
}: {
  page: number;
  pages: number;
  loading: boolean;
  onChange: (page: number) => void;
}) {
  return (
    <div className="pager knowledge-pager">
      <button type="button" className="btn btn-small" disabled={page <= 1 || loading} onClick={() => onChange(page - 1)}>
        ← Prev
      </button>
      <span className="muted">
        Page {page} / {pages}
      </span>
      <button
        type="button"
        className="btn btn-small"
        disabled={page >= pages || loading}
        onClick={() => onChange(page + 1)}
      >
        Next →
      </button>
    </div>
  );
}

export function KnowledgeTab({ project, notify }: KnowledgeTabProps) {
  const [view, setView] = useState<KnowledgeView>('tm');
  return (
    <div className="knowledge-tab">
      <section className="card knowledge-intro">
        <div className="section-head">
          <h2>Project knowledge</h2>
          <span className="muted">
            Scope: project #{project.id} · client “{project.client || 'any'}” · domain “{project.domain || 'any'}” ·{' '}
            {project.source_locale} → {project.target_locale}
          </span>
        </div>
        <p className="muted small">
          Translation memory, term base and style/reference documents feed retrieval and the deterministic QA rules.
          Entries with an empty client or domain apply to every client/domain; shared entries apply to every project.
          Any change invalidates cached retrieval for affected segments and updates the local embedding index.
        </p>
        <div className="subtabs" role="tablist" aria-label="Knowledge type">
          <button
            type="button"
            role="tab"
            aria-selected={view === 'tm'}
            className={`subtab ${view === 'tm' ? 'subtab-active' : ''}`}
            onClick={() => setView('tm')}
          >
            Translation memory
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={view === 'terms'}
            className={`subtab ${view === 'terms' ? 'subtab-active' : ''}`}
            onClick={() => setView('terms')}
          >
            Term base
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={view === 'style'}
            className={`subtab ${view === 'style' ? 'subtab-active' : ''}`}
            onClick={() => setView('style')}
          >
            Style &amp; reference
          </button>
        </div>
      </section>
      {view === 'tm' ? <TmPanel project={project} notify={notify} /> : null}
      {view === 'terms' ? <TermPanel project={project} notify={notify} /> : null}
      {view === 'style' ? <StylePanel project={project} notify={notify} /> : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Translation memory

interface TmForm {
  source_text: string;
  target_text: string;
  source_locale: string;
  target_locale: string;
  client: string;
  domain: string;
  shared: boolean;
  approved: boolean;
  note: string;
}

function blankTmForm(project: Project): TmForm {
  return {
    source_text: '',
    target_text: '',
    source_locale: project.source_locale,
    target_locale: project.target_locale,
    client: project.client || '',
    domain: project.domain || '',
    shared: false,
    approved: false,
    note: '',
  };
}

function TmPanel({ project, notify }: { project: Project; notify: Notify }) {
  const [searchText, setSearchText] = useState('');
  const [search, setSearch] = useState('');
  const [approvedFilter, setApprovedFilter] = useState('any');
  const [page, setPage] = useState(1);
  const [data, setData] = useState<TmUnitListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<TmUnit | null>(null);
  const [form, setForm] = useState<TmForm>(() => blankTmForm(project));
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<{ message: string; code?: string } | null>(null);

  const [importShared, setImportShared] = useState(false);
  const [importFormat, setImportFormat] = useState('auto');
  const [importApproved, setImportApproved] = useState(false);
  const [importBusy, setImportBusy] = useState(false);
  const [importError, setImportError] = useState<{ message: string; code?: string } | null>(null);
  const [importNote, setImportNote] = useState<string | null>(null);
  const importFileRef = useRef<HTMLInputElement | null>(null);
  const [importNonce, setImportNonce] = useState(0);

  useEffect(() => {
    if (searchText === search) return;
    const handle = window.setTimeout(() => {
      setSearch(searchText.trim());
      setPage(1);
    }, 350);
    return () => window.clearTimeout(handle);
  }, [searchText, search]);

  useEffect(() => {
    setPage(1);
  }, [project.id, approvedFilter]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const response = await api.listTm({
        project_id: project.id,
        client: project.client || undefined,
        domain: project.domain || undefined,
        source_locale: project.source_locale,
        target_locale: project.target_locale,
        approved: approvedFilter === 'any' ? undefined : approvedFilter === 'approved',
        search: search || undefined,
        page,
        page_size: 10,
      });
      setData(response);
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [
    project.id,
    project.client,
    project.domain,
    project.source_locale,
    project.target_locale,
    approvedFilter,
    search,
    page,
  ]);

  useEffect(() => {
    void load();
  }, [load, reloadKey]);

  const refresh = () => setReloadKey((value) => value + 1);

  function openCreate() {
    setEditing(null);
    setForm(blankTmForm(project));
    setFormError(null);
    setFormOpen(true);
  }

  function openEdit(unit: TmUnit) {
    setEditing(unit);
    setForm({
      source_text: unit.source_text,
      target_text: unit.target_text,
      source_locale: unit.source_locale,
      target_locale: unit.target_locale,
      client: unit.client,
      domain: unit.domain,
      shared: unit.project_id === null,
      approved: unit.approved,
      note: unit.note,
    });
    setFormError(null);
    setFormOpen(true);
  }

  function patchForm(patch: Partial<TmForm>) {
    setForm((current) => ({ ...current, ...patch }));
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (saving) return;
    setFormError(null);
    setSaving(true);
    const body = {
      source_text: form.source_text,
      target_text: form.target_text,
      source_locale: form.source_locale.trim(),
      target_locale: form.target_locale.trim(),
      client: form.client.trim(),
      domain: form.domain.trim(),
      project_id: form.shared ? null : project.id,
      approved: form.approved,
      note: form.note,
    };
    try {
      if (editing) {
        const { unit } = await api.updateTm(editing.id, body);
        notify(`TM unit #${unit.id} updated. Cached retrieval will be recomputed.`, 'success');
      } else {
        const { unit } = await api.createTm(body);
        notify(
          `TM unit #${unit.id} added (${unit.approved ? 'approved' : 'unapproved'}) and indexed for retrieval.`,
          'success',
        );
      }
      setFormOpen(false);
      setEditing(null);
      refresh();
    } catch (err) {
      setFormError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setSaving(false);
    }
  }

  async function toggleApproved(unit: TmUnit) {
    try {
      await api.updateTm(unit.id, { approved: !unit.approved });
      notify(`TM unit #${unit.id} ${unit.approved ? 'unapproved' : 'approved'}.`, 'success');
      refresh();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function removeUnit(unit: TmUnit) {
    if (!window.confirm(`Delete TM unit #${unit.id}? This cannot be undone.`)) return;
    try {
      await api.deleteTm(unit.id);
      notify(`TM unit #${unit.id} deleted.`, 'info');
      if (editing?.id === unit.id) {
        setFormOpen(false);
        setEditing(null);
      }
      refresh();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function handleImport(event: FormEvent) {
    event.preventDefault();
    const file = importFileRef.current?.files?.[0];
    if (!file) {
      setImportError({ message: 'Choose a TM file to import.' });
      return;
    }
    setImportBusy(true);
    setImportError(null);
    setImportNote(null);
    const formData = new FormData();
    formData.append('file', file, file.name);
    if (importFormat !== 'auto') formData.append('format', importFormat);
    formData.append('source_locale', project.source_locale);
    formData.append('target_locale', project.target_locale);
    if (project.client) formData.append('client', project.client);
    if (project.domain) formData.append('domain', project.domain);
    if (!importShared) formData.append('project_id', String(project.id));
    formData.append('approved', importApproved ? 'true' : 'false');
    try {
      const result = await api.importTm(formData);
      const note = `Imported ${result.added} unit${result.added === 1 ? '' : 's'} (${result.format.toUpperCase()}); ${result.skipped} skipped as duplicate or invalid out of ${result.total} row${result.total === 1 ? '' : 's'}.`;
      setImportNote(note);
      notify(`TM import complete: ${result.added} added, ${result.skipped} skipped.`, 'success');
      setImportNonce((value) => value + 1);
      refresh();
    } catch (err) {
      setImportError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setImportBusy(false);
    }
  }

  const exportParams = {
    project_id: project.id,
    client: project.client || undefined,
    domain: project.domain || undefined,
    source_locale: project.source_locale,
    target_locale: project.target_locale,
  };
  const items = data?.items ?? [];
  const stats = data?.stats;

  return (
    <>
      <section className="card">
        <div className="section-head">
          <div>
            <h2>Translation memory</h2>
            <p className="muted small">
              Whole TM units are embedded and retrieved by fuzzy match, fulltext and vector similarity. Unapproved units
              are indexed but only approved units give a ranking boost and show an “approved” badge in prompts.
            </p>
          </div>
          <div className="section-actions">
            <button type="button" className="btn btn-primary btn-small" onClick={openCreate}>
              Add TM unit
            </button>
          </div>
        </div>

        <div className="filters knowledge-filters">
          <div className="filters-row">
            <input
              type="search"
              className="search-input"
              placeholder="Search TM source, target or note…"
              value={searchText}
              onChange={(event) => setSearchText(event.target.value)}
              aria-label="Search translation memory"
            />
            <label className="mini-field">
              <span>Approval</span>
              <select value={approvedFilter} onChange={(event) => setApprovedFilter(event.target.value)}>
                <option value="any">Any</option>
                <option value="approved">Approved only</option>
                <option value="unapproved">Unapproved only</option>
              </select>
            </label>
            <span className="spacer" />
            <a className="btn btn-small" href={api.tmExportUrl('tmx', exportParams)} download>
              Export TMX
            </a>
            <a className="btn btn-small" href={api.tmExportUrl('json', exportParams)} download>
              Export JSON
            </a>
            <a className="btn btn-small" href={api.tmExportUrl('csv', exportParams)} download>
              Export CSV
            </a>
          </div>
          <div className="filters-summary">
            <span>
              {data ? `${data.total} matching unit${data.total === 1 ? '' : 's'} · ${stats?.total_units ?? 0} total in TM (${stats?.approved_units ?? 0} approved)` : 'Loading…'}
            </span>
          </div>
        </div>

        {error ? <ErrorBanner message={error} /> : null}

        {loading && !data ? (
          <Loading label="Loading translation memory…" />
        ) : items.length === 0 ? (
          <EmptyState
            title="No TM units in scope"
            hint="Add a unit or import JSON, CSV or TMX above."
          />
        ) : (
          <div className={`table-wrap ${loading ? 'table-dim' : ''}`}>
            <table className="data-table knowledge-table">
              <thead>
                <tr>
                  <th>Source</th>
                  <th>Target</th>
                  <th>Scope &amp; status</th>
                  <th>Updated</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {items.map((unit) => (
                  <tr key={unit.id}>
                    <td>
                      <div className="cell-text" dir="auto">
                        {unit.source_text}
                      </div>
                      <div className="muted small">
                        #{unit.id} · {unit.source_locale} → {unit.target_locale} · {unit.origin}
                      </div>
                    </td>
                    <td>
                      <div className="cell-text" dir="auto">
                        {unit.target_text}
                      </div>
                      {unit.note ? <div className="muted small">{unit.note}</div> : null}
                    </td>
                    <td>
                      <ScopeChips projectId={unit.project_id} client={unit.client} domain={unit.domain} />
                      <div className="flag-row">
                        {unit.approved ? (
                          <span className="pill pill-saved">approved</span>
                        ) : (
                          <span className="pill pill-unsaved">unapproved</span>
                        )}
                      </div>
                    </td>
                    <td className="muted small nowrap">{formatDate(unit.updated_at)}</td>
                    <td>
                      <div className="row-actions">
                        <button type="button" className="btn btn-small" onClick={() => openEdit(unit)}>
                          Edit
                        </button>
                        <button type="button" className="btn btn-small" onClick={() => void toggleApproved(unit)}>
                          {unit.approved ? 'Unapprove' : 'Approve'}
                        </button>
                        <button type="button" className="btn btn-small btn-danger" onClick={() => void removeUnit(unit)}>
                          Delete
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.pages > 1 ? (
          <Pager page={data.page} pages={data.pages} loading={loading} onChange={setPage} />
        ) : null}
      </section>

      {formOpen ? (
        <form className="card settings-form knowledge-form" onSubmit={handleSubmit}>
          <div className="section-head">
            <h2>{editing ? `Edit TM unit #${editing.id}` : 'Add TM unit'}</h2>
            <button type="button" className="btn btn-small btn-ghost" onClick={() => setFormOpen(false)}>
              Close
            </button>
          </div>
          <div className="form-grid">
            <label className="field field-wide">
              <span>Source text</span>
              <textarea
                rows={2}
                value={form.source_text}
                onChange={(event) => patchForm({ source_text: event.target.value })}
                maxLength={100000}
                required
              />
            </label>
            <label className="field field-wide">
              <span>Target text</span>
              <textarea
                rows={2}
                dir="auto"
                value={form.target_text}
                onChange={(event) => patchForm({ target_text: event.target.value })}
                maxLength={100000}
                required
              />
            </label>
            <label className="field">
              <span>Source locale</span>
              <input
                type="text"
                value={form.source_locale}
                onChange={(event) => patchForm({ source_locale: event.target.value })}
                maxLength={35}
              />
            </label>
            <label className="field">
              <span>Target locale</span>
              <input
                type="text"
                value={form.target_locale}
                onChange={(event) => patchForm({ target_locale: event.target.value })}
                maxLength={35}
              />
            </label>
            <label className="field">
              <span>Client (empty = any client)</span>
              <input
                type="text"
                value={form.client}
                onChange={(event) => patchForm({ client: event.target.value })}
                maxLength={120}
              />
            </label>
            <label className="field">
              <span>Domain (empty = any domain)</span>
              <input
                type="text"
                value={form.domain}
                onChange={(event) => patchForm({ domain: event.target.value })}
                maxLength={120}
              />
            </label>
            <label className="field field-check">
              <span>Scope</span>
              <span className="check-line">
                <input
                  type="checkbox"
                  checked={form.shared}
                  onChange={(event) => patchForm({ shared: event.target.checked })}
                />
                <span className="muted">Shared across projects (otherwise limited to project #{project.id})</span>
              </span>
            </label>
            <label className="field field-check">
              <span>Status</span>
              <span className="check-line">
                <input
                  type="checkbox"
                  checked={form.approved}
                  onChange={(event) => patchForm({ approved: event.target.checked })}
                />
                <span className="muted">Approved translation memory unit</span>
              </span>
            </label>
            <label className="field field-wide">
              <span>Note (optional)</span>
              <input
                type="text"
                value={form.note}
                onChange={(event) => patchForm({ note: event.target.value })}
                maxLength={2000}
              />
            </label>
          </div>
          {formError ? <ErrorBanner message={formError.message} code={formError.code} /> : null}
          <div className="form-actions">
            <button type="submit" className="btn btn-primary" disabled={saving}>
              {saving ? 'Saving…' : editing ? 'Save TM unit' : 'Add TM unit'}
            </button>
            <button type="button" className="btn" onClick={() => setFormOpen(false)} disabled={saving}>
              Cancel
            </button>
          </div>
        </form>
      ) : null}

      <section className="card">
        <div className="section-head">
          <h2>Import translation memory</h2>
          <span className="muted">JSON · CSV · TMX · UTF-8</span>
        </div>
        <form className="import-form" onSubmit={handleImport}>
          <label className="field">
            <span>TM file</span>
            <input
              key={importNonce}
              ref={importFileRef}
              type="file"
              accept=".json,.csv,.tmx,.xml"
              required
            />
          </label>
          <label className="field">
            <span>Format</span>
            <select value={importFormat} onChange={(event) => setImportFormat(event.target.value)}>
              <option value="auto">Auto-detect</option>
              <option value="json">JSON (trags-tm-v1 or unit list)</option>
              <option value="csv">CSV</option>
              <option value="tmx">TMX</option>
            </select>
          </label>
          <label className="field field-check">
            <span>Scope</span>
            <span className="check-line">
              <input
                type="checkbox"
                checked={importShared}
                onChange={(event) => setImportShared(event.target.checked)}
              />
              <span className="muted">
                Import as shared (otherwise project #{project.id}). Defaults: {project.source_locale} →{' '}
                {project.target_locale}, client “{project.client || 'any'}”, domain “{project.domain || 'any'}”.
              </span>
            </span>
          </label>
          <label className="field field-check">
            <span>Approval</span>
            <span className="check-line">
              <input
                type="checkbox"
                checked={importApproved}
                onChange={(event) => setImportApproved(event.target.checked)}
              />
              <span className="muted">Mark imported units as approved (row-level values still win)</span>
            </span>
          </label>
          <button type="submit" className="btn btn-primary" disabled={importBusy}>
            {importBusy ? 'Importing…' : 'Import TM file'}
          </button>
        </form>
        {importError ? <ErrorBanner message={importError.message} code={importError.code} /> : null}
        {importNote ? <div className="saved-note">{importNote}</div> : null}
      </section>
    </>
  );
}

// ---------------------------------------------------------------------------
// Term base

interface TermForm {
  source_term: string;
  target_term: string;
  source_locale: string;
  target_locale: string;
  client: string;
  domain: string;
  shared: boolean;
  approved: boolean;
  forbidden: boolean;
  case_sensitive: boolean;
  note: string;
}

function blankTermForm(project: Project): TermForm {
  return {
    source_term: '',
    target_term: '',
    source_locale: project.source_locale,
    target_locale: project.target_locale,
    client: project.client || '',
    domain: project.domain || '',
    shared: false,
    approved: true,
    forbidden: false,
    case_sensitive: false,
    note: '',
  };
}

function TermPanel({ project, notify }: { project: Project; notify: Notify }) {
  const [searchText, setSearchText] = useState('');
  const [search, setSearch] = useState('');
  const [approvedFilter, setApprovedFilter] = useState('any');
  const [kindFilter, setKindFilter] = useState('all');
  const [page, setPage] = useState(1);
  const [data, setData] = useState<TermListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<TermEntry | null>(null);
  const [form, setForm] = useState<TermForm>(() => blankTermForm(project));
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<{ message: string; code?: string } | null>(null);

  const [importShared, setImportShared] = useState(false);
  const [importFormat, setImportFormat] = useState('auto');
  const importFileRef = useRef<HTMLInputElement | null>(null);
  const [importNonce, setImportNonce] = useState(0);
  const [importBusy, setImportBusy] = useState(false);
  const [importError, setImportError] = useState<{ message: string; code?: string } | null>(null);
  const [importNote, setImportNote] = useState<string | null>(null);

  const [checkSource, setCheckSource] = useState('');
  const [checkTarget, setCheckTarget] = useState('');
  const [checkBusy, setCheckBusy] = useState(false);
  const [checkError, setCheckError] = useState<{ message: string; code?: string } | null>(null);
  const [checkResult, setCheckResult] = useState<TermCheckResponse | null>(null);

  useEffect(() => {
    if (searchText === search) return;
    const handle = window.setTimeout(() => {
      setSearch(searchText.trim());
      setPage(1);
    }, 350);
    return () => window.clearTimeout(handle);
  }, [searchText, search]);

  useEffect(() => {
    setPage(1);
  }, [project.id, approvedFilter, kindFilter]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const response = await api.listTerms({
        project_id: project.id,
        client: project.client || undefined,
        domain: project.domain || undefined,
        source_locale: project.source_locale,
        target_locale: project.target_locale,
        approved: approvedFilter === 'any' ? undefined : approvedFilter === 'approved',
        forbidden: kindFilter === 'all' ? undefined : kindFilter === 'forbidden',
        search: search || undefined,
        page,
        page_size: 10,
      });
      setData(response);
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [
    project.id,
    project.client,
    project.domain,
    project.source_locale,
    project.target_locale,
    approvedFilter,
    kindFilter,
    search,
    page,
  ]);

  useEffect(() => {
    void load();
  }, [load, reloadKey]);

  const refresh = () => setReloadKey((value) => value + 1);

  function openCreate() {
    setEditing(null);
    setForm(blankTermForm(project));
    setFormError(null);
    setFormOpen(true);
  }

  function openEdit(entry: TermEntry) {
    setEditing(entry);
    setForm({
      source_term: entry.source_term,
      target_term: entry.target_term,
      source_locale: entry.source_locale,
      target_locale: entry.target_locale,
      client: entry.client,
      domain: entry.domain,
      shared: entry.project_id === null,
      approved: entry.approved,
      forbidden: entry.forbidden,
      case_sensitive: entry.case_sensitive,
      note: entry.note,
    });
    setFormError(null);
    setFormOpen(true);
  }

  function patchForm(patch: Partial<TermForm>) {
    setForm((current) => ({ ...current, ...patch }));
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (saving) return;
    setFormError(null);
    setSaving(true);
    const body = {
      source_term: form.source_term,
      target_term: form.target_term,
      source_locale: form.source_locale.trim(),
      target_locale: form.target_locale.trim(),
      client: form.client.trim(),
      domain: form.domain.trim(),
      project_id: form.shared ? null : project.id,
      approved: form.approved,
      forbidden: form.forbidden,
      case_sensitive: form.case_sensitive,
      note: form.note,
    };
    try {
      if (editing) {
        const { entry } = await api.updateTerm(editing.id, body);
        notify(`Term entry #${entry.id} updated. Cached retrieval will be recomputed.`, 'success');
      } else {
        const { entry } = await api.createTerm(body);
        notify(
          `Term entry #${entry.id} added (${entry.forbidden ? 'forbidden' : 'preferred'}${entry.approved ? ', approved' : ', unapproved'}).`,
          'success',
        );
      }
      setFormOpen(false);
      setEditing(null);
      refresh();
    } catch (err) {
      setFormError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setSaving(false);
    }
  }

  async function toggleApproved(entry: TermEntry) {
    try {
      await api.updateTerm(entry.id, { approved: !entry.approved });
      notify(`Term entry #${entry.id} ${entry.approved ? 'unapproved' : 'approved'}.`, 'success');
      refresh();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function removeEntry(entry: TermEntry) {
    if (!window.confirm(`Delete term entry #${entry.id} (“${entry.target_term}”)? This cannot be undone.`)) return;
    try {
      await api.deleteTerm(entry.id);
      notify(`Term entry #${entry.id} deleted.`, 'info');
      if (editing?.id === entry.id) {
        setFormOpen(false);
        setEditing(null);
      }
      refresh();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function handleImport(event: FormEvent) {
    event.preventDefault();
    const file = importFileRef.current?.files?.[0];
    if (!file) {
      setImportError({ message: 'Choose a term file to import.' });
      return;
    }
    setImportBusy(true);
    setImportError(null);
    setImportNote(null);
    const formData = new FormData();
    formData.append('file', file, file.name);
    if (importFormat !== 'auto') formData.append('format', importFormat);
    formData.append('source_locale', project.source_locale);
    formData.append('target_locale', project.target_locale);
    if (project.client) formData.append('client', project.client);
    if (project.domain) formData.append('domain', project.domain);
    if (!importShared) formData.append('project_id', String(project.id));
    formData.append('approved', 'true');
    try {
      const result = await api.importTerms(formData);
      const note = `Imported ${result.added} entr${result.added === 1 ? 'y' : 'ies'} (${result.format.toUpperCase()}); ${result.skipped} skipped as duplicate or invalid out of ${result.total} row${result.total === 1 ? '' : 's'}.`;
      setImportNote(note);
      notify(`Term import complete: ${result.added} added, ${result.skipped} skipped.`, 'success');
      setImportNonce((value) => value + 1);
      refresh();
    } catch (err) {
      setImportError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setImportBusy(false);
    }
  }

  async function handleCheck(event: FormEvent) {
    event.preventDefault();
    if (checkBusy) return;
    setCheckBusy(true);
    setCheckError(null);
    try {
      const result = await api.checkTerms({
        source_text: checkSource,
        target_text: checkTarget,
        source_locale: project.source_locale,
        target_locale: project.target_locale,
        project_id: project.id,
        client: project.client || '',
        domain: project.domain || '',
      });
      setCheckResult(result);
    } catch (err) {
      setCheckError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setCheckBusy(false);
    }
  }

  const exportParams = {
    project_id: project.id,
    client: project.client || undefined,
    domain: project.domain || undefined,
    source_locale: project.source_locale,
    target_locale: project.target_locale,
  };
  const items = data?.items ?? [];
  const stats = data?.stats;

  return (
    <>
      <section className="card">
        <div className="section-head">
          <div>
            <h2>Term base</h2>
            <p className="muted small">
              Approved entries are enforced by the deterministic QA rules: a source term requires its approved target
              term (with natural inflection), and forbidden target terms are flagged wherever they appear. Only
              approved entries in scope apply.
            </p>
          </div>
          <div className="section-actions">
            <button type="button" className="btn btn-primary btn-small" onClick={openCreate}>
              Add term
            </button>
          </div>
        </div>

        <div className="filters knowledge-filters">
          <div className="filters-row">
            <input
              type="search"
              className="search-input"
              placeholder="Search terms, translations or notes…"
              value={searchText}
              onChange={(event) => setSearchText(event.target.value)}
              aria-label="Search term base"
            />
            <label className="mini-field">
              <span>Approval</span>
              <select value={approvedFilter} onChange={(event) => setApprovedFilter(event.target.value)}>
                <option value="any">Any</option>
                <option value="approved">Approved only</option>
                <option value="unapproved">Unapproved only</option>
              </select>
            </label>
            <label className="mini-field">
              <span>Kind</span>
              <select value={kindFilter} onChange={(event) => setKindFilter(event.target.value)}>
                <option value="all">All entries</option>
                <option value="preferred">Preferred terms only</option>
                <option value="forbidden">Forbidden terms only</option>
              </select>
            </label>
            <span className="spacer" />
            <a className="btn btn-small" href={api.termsExportUrl('csv', exportParams)} download>
              Export CSV
            </a>
            <a className="btn btn-small" href={api.termsExportUrl('json', exportParams)} download>
              Export JSON
            </a>
          </div>
          <div className="filters-summary">
            <span>
              {data
                ? `${data.total} matching entr${data.total === 1 ? 'y' : 'ies'} · ${stats?.total_entries ?? 0} total (${stats?.approved_entries ?? 0} approved, ${stats?.forbidden_entries ?? 0} forbidden)`
                : 'Loading…'}
            </span>
          </div>
        </div>

        {error ? <ErrorBanner message={error} /> : null}

        {loading && !data ? (
          <Loading label="Loading term base…" />
        ) : items.length === 0 ? (
          <EmptyState title="No term entries in scope" hint="Add a term or import CSV/JSON above." />
        ) : (
          <div className={`table-wrap ${loading ? 'table-dim' : ''}`}>
            <table className="data-table knowledge-table">
              <thead>
                <tr>
                  <th>Source term</th>
                  <th>Target term</th>
                  <th>Scope &amp; flags</th>
                  <th>Updated</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {items.map((entry) => (
                  <tr key={entry.id}>
                    <td>
                      <div className="cell-text" dir="auto">
                        {entry.source_term || <span className="muted">—</span>}
                      </div>
                      <div className="muted small">
                        #{entry.id} · {entry.source_locale} → {entry.target_locale}
                      </div>
                    </td>
                    <td>
                      <div className="cell-text" dir="auto">
                        {entry.target_term}
                      </div>
                      {entry.note ? <div className="muted small">{entry.note}</div> : null}
                    </td>
                    <td>
                      <ScopeChips projectId={entry.project_id} client={entry.client} domain={entry.domain} />
                      <div className="flag-row">
                        {entry.forbidden ? (
                          <span className="pill sev-error">forbidden</span>
                        ) : (
                          <span className="pill pill-editable">preferred</span>
                        )}
                        {entry.approved ? (
                          <span className="pill pill-saved">approved</span>
                        ) : (
                          <span className="pill pill-unsaved">unapproved</span>
                        )}
                        {entry.case_sensitive ? <span className="pill pill-format">case-sensitive</span> : null}
                      </div>
                    </td>
                    <td className="muted small nowrap">{formatDate(entry.updated_at)}</td>
                    <td>
                      <div className="row-actions">
                        <button type="button" className="btn btn-small" onClick={() => openEdit(entry)}>
                          Edit
                        </button>
                        <button type="button" className="btn btn-small" onClick={() => void toggleApproved(entry)}>
                          {entry.approved ? 'Unapprove' : 'Approve'}
                        </button>
                        <button type="button" className="btn btn-small btn-danger" onClick={() => void removeEntry(entry)}>
                          Delete
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.pages > 1 ? (
          <Pager page={data.page} pages={data.pages} loading={loading} onChange={setPage} />
        ) : null}
      </section>

      {formOpen ? (
        <form className="card settings-form knowledge-form" onSubmit={handleSubmit}>
          <div className="section-head">
            <h2>{editing ? `Edit term entry #${editing.id}` : 'Add term entry'}</h2>
            <button type="button" className="btn btn-small btn-ghost" onClick={() => setFormOpen(false)}>
              Close
            </button>
          </div>
          <div className="form-grid">
            <label className="field">
              <span>Source term (required unless forbidden-only)</span>
              <input
                type="text"
                value={form.source_term}
                onChange={(event) => patchForm({ source_term: event.target.value })}
                maxLength={500}
              />
            </label>
            <label className="field">
              <span>Target term (required)</span>
              <input
                type="text"
                dir="auto"
                value={form.target_term}
                onChange={(event) => patchForm({ target_term: event.target.value })}
                maxLength={500}
                required
              />
            </label>
            <label className="field">
              <span>Source locale</span>
              <input
                type="text"
                value={form.source_locale}
                onChange={(event) => patchForm({ source_locale: event.target.value })}
                maxLength={35}
              />
            </label>
            <label className="field">
              <span>Target locale</span>
              <input
                type="text"
                value={form.target_locale}
                onChange={(event) => patchForm({ target_locale: event.target.value })}
                maxLength={35}
              />
            </label>
            <label className="field">
              <span>Client (empty = any client)</span>
              <input
                type="text"
                value={form.client}
                onChange={(event) => patchForm({ client: event.target.value })}
                maxLength={120}
              />
            </label>
            <label className="field">
              <span>Domain (empty = any domain)</span>
              <input
                type="text"
                value={form.domain}
                onChange={(event) => patchForm({ domain: event.target.value })}
                maxLength={120}
              />
            </label>
            <label className="field field-check">
              <span>Scope</span>
              <span className="check-line">
                <input
                  type="checkbox"
                  checked={form.shared}
                  onChange={(event) => patchForm({ shared: event.target.checked })}
                />
                <span className="muted">Shared across projects (otherwise limited to project #{project.id})</span>
              </span>
            </label>
            <label className="field field-check">
              <span>Usage</span>
              <span className="check-line">
                <input
                  type="checkbox"
                  checked={form.forbidden}
                  onChange={(event) => patchForm({ forbidden: event.target.checked })}
                />
                <span className="muted">Forbidden target term — never allowed in translations</span>
              </span>
            </label>
            <label className="field field-check">
              <span>Status</span>
              <span className="check-line">
                <input
                  type="checkbox"
                  checked={form.approved}
                  onChange={(event) => patchForm({ approved: event.target.checked })}
                />
                <span className="muted">Approved (only approved entries are enforced and retrieved)</span>
              </span>
            </label>
            <label className="field field-check">
              <span>Case</span>
              <span className="check-line">
                <input
                  type="checkbox"
                  checked={form.case_sensitive}
                  onChange={(event) => patchForm({ case_sensitive: event.target.checked })}
                />
                <span className="muted">Case-sensitive matching (source term and target term)</span>
              </span>
            </label>
            <label className="field field-wide">
              <span>Note (optional)</span>
              <input
                type="text"
                value={form.note}
                onChange={(event) => patchForm({ note: event.target.value })}
                maxLength={2000}
              />
            </label>
          </div>
          {formError ? <ErrorBanner message={formError.message} code={formError.code} /> : null}
          <div className="form-actions">
            <button type="submit" className="btn btn-primary" disabled={saving}>
              {saving ? 'Saving…' : editing ? 'Save term' : 'Add term'}
            </button>
            <button type="button" className="btn" onClick={() => setFormOpen(false)} disabled={saving}>
              Cancel
            </button>
          </div>
        </form>
      ) : null}

      <section className="card">
        <div className="section-head">
          <h2>Check terminology</h2>
          <span className="muted">Ad-hoc deterministic check against approved entries in this project’s scope</span>
        </div>
        <form className="term-check-form" onSubmit={handleCheck}>
          <label className="field">
            <span>Source text</span>
            <textarea
              rows={2}
              value={checkSource}
              onChange={(event) => setCheckSource(event.target.value)}
              placeholder="e.g. Save the document."
              maxLength={200000}
            />
          </label>
          <label className="field">
            <span>Target text</span>
            <textarea
              rows={2}
              dir="auto"
              value={checkTarget}
              onChange={(event) => setCheckTarget(event.target.value)}
              placeholder="e.g. احفظ المستند."
              maxLength={200000}
            />
          </label>
          <button type="submit" className="btn btn-primary" disabled={checkBusy || !checkSource.trim()}>
            {checkBusy ? 'Checking…' : 'Check terms'}
          </button>
        </form>
        {checkError ? <ErrorBanner message={checkError.message} code={checkError.code} /> : null}
        {checkResult ? (
          <div className="check-result">
            <div className="retrieval-stats">
              <span className="stat-chip">required {checkResult.summary.required}</span>
              <span className={`stat-chip ${checkResult.summary.missing > 0 ? 'stat-chip-bad' : ''}`}>
                missing {checkResult.summary.missing}
              </span>
              <span className="stat-chip">forbidden {checkResult.summary.forbidden}</span>
              <span className={`stat-chip ${checkResult.summary.used_forbidden > 0 ? 'stat-chip-bad' : ''}`}>
                forbidden used {checkResult.summary.used_forbidden}
              </span>
              <span className="stat-chip">applicable terms {checkResult.summary.applicable_terms}</span>
            </div>
            {checkResult.required.length === 0 && checkResult.forbidden.length === 0 ? (
              <p className="muted small">
                No approved term entries in scope match this source or target text.
              </p>
            ) : null}
            {checkResult.required.length > 0 ? (
              <ul className="retrieval-list">
                {checkResult.required.map((term) => (
                  <li key={`check-req-${term.entry_id}`} className="retrieval-item">
                    <div className="retrieval-item-head">
                      <span className="pill pill-editable">required</span>
                      <span className="term-pair">
                        <span dir="auto">{term.source_term}</span>
                        <span className="term-arrow">⇒</span>
                        <strong dir="auto">{term.target_term}</strong>
                      </span>
                      {term.missing ? (
                        <span className="pill sev-error">missing in target</span>
                      ) : (
                        <span className="pill pill-saved">present in target</span>
                      )}
                    </div>
                    {term.note ? <div className="muted small">{term.note}</div> : null}
                  </li>
                ))}
              </ul>
            ) : null}
            {checkResult.forbidden.length > 0 ? (
              <ul className="retrieval-list">
                {checkResult.forbidden.map((term) => (
                  <li key={`check-forb-${term.entry_id}`} className="retrieval-item">
                    <div className="retrieval-item-head">
                      <span className="pill sev-error">forbidden</span>
                      <span className="term-pair">
                        <span dir="auto">{term.source_term || '—'}</span>
                        <span className="term-arrow">⇒</span>
                        <strong dir="auto">{term.target_term}</strong>
                      </span>
                      {term.present_in_target ? (
                        <span className="pill sev-error">used in target</span>
                      ) : (
                        <span className="pill pill-saved">not used</span>
                      )}
                    </div>
                    {term.note ? <div className="muted small">{term.note}</div> : null}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </section>

      <section className="card">
        <div className="section-head">
          <h2>Import term base</h2>
          <span className="muted">CSV · JSON · UTF-8</span>
        </div>
        <form className="import-form" onSubmit={handleImport}>
          <label className="field">
            <span>Term file</span>
            <input key={importNonce} ref={importFileRef} type="file" accept=".json,.csv" required />
          </label>
          <label className="field">
            <span>Format</span>
            <select value={importFormat} onChange={(event) => setImportFormat(event.target.value)}>
              <option value="auto">Auto-detect</option>
              <option value="csv">CSV</option>
              <option value="json">JSON</option>
            </select>
          </label>
          <label className="field field-check">
            <span>Scope</span>
            <span className="check-line">
              <input
                type="checkbox"
                checked={importShared}
                onChange={(event) => setImportShared(event.target.checked)}
              />
              <span className="muted">
                Import as shared (otherwise project #{project.id}). Imported entries are approved unless a row says
                otherwise.
              </span>
            </span>
          </label>
          <button type="submit" className="btn btn-primary" disabled={importBusy}>
            {importBusy ? 'Importing…' : 'Import term file'}
          </button>
        </form>
        {importError ? <ErrorBanner message={importError.message} code={importError.code} /> : null}
        {importNote ? <div className="saved-note">{importNote}</div> : null}
      </section>
    </>
  );
}

// ---------------------------------------------------------------------------
// Style & reference documents

function StylePanel({ project, notify }: { project: Project; notify: Notify }) {
  const [docs, setDocs] = useState<StyleDocument[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [expanded, setExpanded] = useState<StyleDocument | null>(null);
  const [expandingId, setExpandingId] = useState<number | null>(null);

  const [kind, setKind] = useState('style');
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [shared, setShared] = useState(false);
  const [client, setClient] = useState(project.client || '');
  const [domain, setDomain] = useState(project.domain || '');
  const fileRef = useRef<HTMLInputElement | null>(null);
  const [fileSelected, setFileSelected] = useState(false);
  const [formNonce, setFormNonce] = useState(0);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<{ message: string; code?: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const response = await api.listStyleDocuments({
        project_id: project.id,
        client: project.client || undefined,
        domain: project.domain || undefined,
      });
      setDocs(response.items);
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [project.id, project.client, project.domain]);

  useEffect(() => {
    void load();
  }, [load, reloadKey]);

  useEffect(() => {
    setClient(project.client || '');
    setDomain(project.domain || '');
    setExpanded(null);
  }, [project.id, project.client, project.domain]);

  useEffect(() => {
    setFileSelected(false);
  }, [formNonce]);

  const refresh = () => setReloadKey((value) => value + 1);

  async function handleCreate(event: FormEvent) {
    event.preventDefault();
    if (saving) return;
    setFormError(null);
    setSaving(true);
    const file = fileRef.current?.files?.[0] ?? null;
    const formData = new FormData();
    formData.append('kind', kind);
    if (title.trim()) formData.append('title', title.trim());
    if (!shared) formData.append('project_id', String(project.id));
    formData.append('client', client.trim());
    formData.append('domain', domain.trim());
    formData.append('source_locale', project.source_locale);
    formData.append('target_locale', project.target_locale);
    if (file) {
      formData.append('file', file, file.name);
    } else {
      formData.append('content', content);
    }
    try {
      const { document } = await api.createStyleDocument(formData);
      notify(
        `${document.kind === 'style' ? 'Style guide' : 'Reference document'} “${document.title}” added — ${document.section_count} section${document.section_count === 1 ? '' : 's'}, ${document.char_count} chars, indexed for retrieval.`,
        'success',
      );
      setTitle('');
      setContent('');
      setFormNonce((value) => value + 1);
      refresh();
    } catch (err) {
      setFormError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setSaving(false);
    }
  }

  async function toggleExpand(doc: StyleDocument) {
    if (expanded?.id === doc.id) {
      setExpanded(null);
      return;
    }
    setExpandingId(doc.id);
    try {
      const response = await api.getStyleDocument(doc.id);
      setExpanded(response.document);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setExpandingId(null);
    }
  }

  async function removeDoc(doc: StyleDocument) {
    if (!window.confirm(`Delete “${doc.title}” (#${doc.id})? This cannot be undone.`)) return;
    try {
      await api.deleteStyleDocument(doc.id);
      if (expanded?.id === doc.id) setExpanded(null);
      notify(`“${doc.title}” deleted.`, 'info');
      refresh();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <>
      <section className="card">
        <div className="section-head">
          <div>
            <h2>Style guides &amp; reference documents</h2>
            <p className="muted small">
              Plain-text UTF-8 documents are split into sections. A style guide with one short section (within the
              standing-style limit) is always included in prompts; longer guides and reference documents are included
              only when relevant to the segment.
            </p>
          </div>
        </div>

        {error ? <ErrorBanner message={error} /> : null}

        {loading && docs === null ? (
          <Loading label="Loading style and reference documents…" />
        ) : !docs || docs.length === 0 ? (
          <EmptyState
            title="No style or reference documents yet"
            hint="Add a short style guide below so every prompt gets consistent tone and terminology guidance."
          />
        ) : (
          <ul className="record-list">
            {docs.map((doc) => (
              <li key={doc.id} className="record-item style-record">
                <div className="record-main">
                  <div className="record-title">
                    <span className={`pill ${doc.kind === 'style' ? 'pill-current' : 'pill-format'}`}>
                      {doc.kind}
                    </span>
                    <strong>{doc.title}</strong>
                    {doc.kind === 'style' && doc.section_count === 1 && doc.char_count <= 1200 ? (
                      <span className="pill pill-saved" title="Short single-section style guide: always included first in prompts">
                        standing candidate
                      </span>
                    ) : null}
                  </div>
                  <div className="meta-line">
                    <span>#{doc.id}</span>
                    <span>·</span>
                    <span>{doc.section_count} section{doc.section_count === 1 ? '' : 's'}</span>
                    <span>·</span>
                    <span>{doc.char_count} chars</span>
                    {doc.filename ? (
                      <>
                        <span>·</span>
                        <span>{doc.filename}</span>
                      </>
                    ) : null}
                    <span>·</span>
                    <span>Updated {formatDate(doc.updated_at)}</span>
                  </div>
                  <div className="flag-row">
                    <ScopeChips projectId={doc.project_id} client={doc.client} domain={doc.domain} />
                  </div>
                  {expanded?.id === doc.id ? (
                    <div className="style-sections">
                      {(expanded.sections ?? []).map((section) => (
                        <div key={section.id} className="style-section">
                          <div className="retrieval-item-head">
                            <strong>
                              {section.ordinal + 1}. {section.heading || 'Section'}
                            </strong>
                            <span className="muted small">{section.char_count} chars</span>
                          </div>
                          <pre className="style-section-content" dir="auto">
                            {section.content}
                          </pre>
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
                <div className="record-actions">
                  <button
                    type="button"
                    className="btn btn-small"
                    onClick={() => void toggleExpand(doc)}
                    disabled={expandingId === doc.id}
                  >
                    {expandingId === doc.id ? 'Loading…' : expanded?.id === doc.id ? 'Hide sections' : 'View sections'}
                  </button>
                  <button type="button" className="btn btn-small btn-danger" onClick={() => void removeDoc(doc)}>
                    Delete
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      <form className="card settings-form" onSubmit={handleCreate}>
        <div className="section-head">
          <h2>Add style or reference document</h2>
          <span className="muted">Paste text or upload a UTF-8 .txt / .md file (max 2 MB)</span>
        </div>
        <div className="form-grid">
          <label className="field">
            <span>Kind</span>
            <select value={kind} onChange={(event) => setKind(event.target.value)}>
              <option value="style">Style guide (authoritative tone/usage rules)</option>
              <option value="reference">Reference (domain excerpts, used only when relevant)</option>
            </select>
          </label>
          <label className="field">
            <span>Title (optional)</span>
            <input
              type="text"
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="e.g. Acme UI style guide"
              maxLength={200}
            />
          </label>
          <label className="field">
            <span>Client (empty = any client)</span>
            <input type="text" value={client} onChange={(event) => setClient(event.target.value)} maxLength={120} />
          </label>
          <label className="field">
            <span>Domain (empty = any domain)</span>
            <input type="text" value={domain} onChange={(event) => setDomain(event.target.value)} maxLength={120} />
          </label>
          <label className="field field-check">
            <span>Scope</span>
            <span className="check-line">
              <input type="checkbox" checked={shared} onChange={(event) => setShared(event.target.checked)} />
              <span className="muted">Shared across projects (otherwise limited to project #{project.id})</span>
            </span>
          </label>
          <label className="field">
            <span>Upload text file (optional — replaces pasted content)</span>
            <input
              key={formNonce}
              ref={fileRef}
              type="file"
              accept=".txt,.md,.markdown,text/plain"
              onChange={(event) => setFileSelected(Boolean(event.target.files?.[0]))}
            />
          </label>
          <label className="field field-wide">
            <span>Document content</span>
            <textarea
              rows={6}
              value={content}
              onChange={(event) => setContent(event.target.value)}
              placeholder={'Use Markdown-style headings to split sections, or just paste a short style guide.\n\n# Tone\nUse a warm, polished tone and keep approved terms exactly.'}
            />
          </label>
        </div>
        {formError ? <ErrorBanner message={formError.message} code={formError.code} /> : null}
        <div className="form-actions">
          <button type="submit" className="btn btn-primary" disabled={saving || (!content.trim() && !fileSelected)}>
            {saving ? 'Adding and indexing…' : 'Add document'}
          </button>
          <span className="muted small">Either pasted content or a text file is required; a title is optional.</span>
        </div>
      </form>
    </>
  );
}
