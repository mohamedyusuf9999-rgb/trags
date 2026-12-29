import { useCallback, useEffect, useRef, useState, type ChangeEvent, type DragEvent, type FormEvent } from 'react';
import { api, errorMessage } from '../api';
import type { ArabicProfile, DocumentSummary, Meta, Project, QaThresholds } from '../types';
import { formatBytes, formatDate, shortHash, statusLabel, STATUS_ORDER } from '../utils';
import { KnowledgeTab } from './KnowledgeTab';
import { EmptyState, ErrorBanner, Icon, Loading, type Notify } from './ui';

interface ProjectViewProps {
  projectId: number;
  meta: Meta | null;
  onBack: () => void;
  onOpenDocument: (id: number) => void;
  onOpenSettings: () => void;
  onProjectChanged: (project: Project) => void;
  notify: Notify;
}

function statusSummary(doc: DocumentSummary): string {
  return STATUS_ORDER.map((status) => `${statusLabel(status)} ${doc.editable_status_counts[status] ?? 0}`).join(' · ');
}

export function ProjectView({
  projectId,
  meta,
  onBack,
  onOpenDocument,
  onOpenSettings,
  onProjectChanged,
  notify,
}: ProjectViewProps) {
  const [project, setProject] = useState<Project | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<'documents' | 'knowledge' | 'settings'>('documents');
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<{ message: string; code?: string } | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const load = useCallback(async () => {
    try {
      const { project: loaded } = await api.getProject(projectId);
      setProject(loaded);
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    setLoading(true);
    setProject(null);
    setError(null);
    setTab('documents');
    void load();
  }, [load]);

  async function importFile(file: File | null | undefined) {
    if (!file) return;
    setUploadError(null);
    if (file.name.toLowerCase().endsWith('.xlz')) {
      setUploadError({
        message:
          'Compressed .xlz packages are not supported. Extract the XLIFF file inside the archive and upload it instead.',
        code: 'unsupported_xliff',
      });
      return;
    }
    setUploading(true);
    try {
      const result = await api.importDocument(projectId, file);
      notify(
        result.created
          ? `Imported “${result.document.filename}” — ${result.document.segment_count} segments (${result.document.editable_segment_count} editable).`
          : `“${result.document.filename}” was already imported; opening the existing document.`,
        result.created ? 'success' : 'info',
      );
      onOpenDocument(result.document.id);
    } catch (err) {
      setUploadError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  }

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    void importFile(event.target.files?.[0]);
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragOver(false);
    if (uploading) return;
    const file = event.dataTransfer.files?.[0];
    void importFile(file);
  }

  if (loading) {
    return (
      <div className="page">
        <Loading label="Loading project…" />
      </div>
    );
  }
  if (error || !project) {
    return (
      <div className="page">
        <button type="button" className="btn btn-ghost" onClick={onBack}>
          ← All projects
        </button>
        <ErrorBanner message={error ?? 'Project not found.'} />
      </div>
    );
  }

  const documents = project.documents ?? [];

  return (
    <div className="page">
      <nav className="breadcrumb" aria-label="Breadcrumb">
        <button type="button" className="link-btn" onClick={onBack}>
          Projects
        </button>
        <span aria-hidden="true">/</span>
        <span aria-current="page">{project.name}</span>
      </nav>

      <header className="page-head card">
        <div>
          <h1>{project.name}</h1>
          <div className="meta-line">
            <span>
              {project.source_locale} → {project.target_locale}
            </span>
            <span>·</span>
            <span>Client: {project.client || 'any'}</span>
            <span>·</span>
            <span>Domain: {project.domain || 'any'}</span>
            <span>·</span>
            <span>{documents.length} document{documents.length === 1 ? '' : 's'}</span>
            <span>·</span>
            <span>Updated {formatDate(project.updated_at)}</span>
          </div>
        </div>
        <div className="page-head-badges">
          <span
            className="pill pill-offline"
            title="No remote calls: the only network socket is the local loopback AI server you configure. Models are never downloaded."
          >
            Offline lock · on
          </span>
          <span className="pill pill-phase">Phase 3</span>
          <button type="button" className="btn btn-small" onClick={onOpenSettings}>
            AI &amp; retrieval settings
          </button>
        </div>
      </header>

      <div className="tabs" role="tablist" aria-label="Project sections">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'documents'}
          className={`tab ${tab === 'documents' ? 'tab-active' : ''}`}
          onClick={() => setTab('documents')}
        >
          Documents <span className="tab-count">{documents.length}</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'knowledge'}
          className={`tab ${tab === 'knowledge' ? 'tab-active' : ''}`}
          onClick={() => setTab('knowledge')}
        >
          Knowledge (TM · terms · style)
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'settings'}
          className={`tab ${tab === 'settings' ? 'tab-active' : ''}`}
          onClick={() => setTab('settings')}
        >
          Project settings
        </button>
      </div>

      {tab === 'knowledge' ? <KnowledgeTab project={project} notify={notify} /> : null}

      {tab === 'documents' ? (
        <>
          <section className="card">
            <div className="section-head">
              <h2>Import XLIFF</h2>
              <span className="muted">
                Up to {meta ? formatBytes(meta.max_upload_bytes) : '64 MB'} · UTF-8 (with or without BOM)
              </span>
            </div>
            <div
              className={`dropzone ${dragOver ? 'dropzone-active' : ''} ${uploading ? 'dropzone-busy' : ''}`}
              onDragOver={(event) => {
                event.preventDefault();
                setDragOver(true);
              }}
              onDragLeave={() => setDragOver(false)}
              onDrop={handleDrop}
            >
              <div className="dropzone-icon" aria-hidden="true">
                <Icon name="upload" size={22} />
              </div>
              <div className="dropzone-text">
                <strong>{uploading ? 'Importing and validating…' : 'Drop an XLIFF file here, or choose a file'}</strong>
                <p className="muted">
                  XLIFF 1.2 (standard, SDL, memoQ, Memsource variants) and XLIFF 2.0 / 2.1. XLIFF 1.1 and .xlz
                  archives are rejected with a clear message.
                </p>
              </div>
              <label htmlFor="xliff-file" className="sr-only">
                XLIFF file
              </label>
              <input
                ref={fileInputRef}
                id="xliff-file"
                type="file"
                className="sr-only"
                accept=".xliff,.xlf,.sdlxliff,.mqxliff,.mxliff,.xml"
                onChange={handleFileChange}
                disabled={uploading}
              />
              <button
                type="button"
                className="btn btn-primary"
                disabled={uploading}
                onClick={() => fileInputRef.current?.click()}
              >
                {uploading ? 'Importing…' : 'Choose XLIFF file'}
              </button>
            </div>
            {uploadError ? <ErrorBanner message={uploadError.message} code={uploadError.code} /> : null}
            <p className="hint">
              Imported non-empty translations start as <em>Pre-translated</em>. Vendor “final/confirmed” statuses
              are kept as metadata and never auto-approve anything. Files are parsed, validated and stored under
              this project folder only.
            </p>
          </section>

          <section className="card">
            <div className="section-head">
              <h2>Documents</h2>
            </div>
            {documents.length === 0 ? (
              <EmptyState title="No documents imported yet" hint="Upload an XLIFF file above to begin." />
            ) : (
              <div className="doc-list">
                {documents.map((doc) => (
                  <div className="doc-row" key={doc.id}>
                    <div className="doc-main">
                      <div className="doc-title">
                        <strong>{doc.filename}</strong>
                        <span className="pill pill-format">{doc.format_label}</span>
                        {doc.vendor !== 'standard' ? <span className="pill pill-vendor">{doc.vendor}</span> : null}
                      </div>
                      <div className="meta-line">
                        <span>
                          {doc.source_locale ?? '?'} → {doc.target_locale ?? '?'}
                        </span>
                        <span>·</span>
                        <span>
                          {doc.segment_count} segments · {doc.editable_segment_count} editable ·{' '}
                          {doc.segment_count - doc.editable_segment_count} locked
                        </span>
                        <span>·</span>
                        <span>{formatBytes(doc.byte_size)}</span>
                      </div>
                      <div className="doc-stats">
                        <span className="stat-chip">Editable workflow: {statusSummary(doc)}</span>
                        <span className="stat-chip" title={doc.sha256}>
                          SHA-256 {shortHash(doc.sha256)}
                        </span>
                      </div>
                      <div className="muted small">Imported {formatDate(doc.imported_at)}</div>
                    </div>
                    <button type="button" className="btn btn-primary" onClick={() => onOpenDocument(doc.id)}>
                      Open workspace →
                    </button>
                  </div>
                ))}
              </div>
            )}
          </section>
        </>
      ) : tab === 'settings' ? (
        <ProjectSettingsForm
          key={project.id}
          project={project}
          onSaved={(updated) => {
            setProject((prev) => (prev ? { ...updated, documents: prev.documents } : updated));
            onProjectChanged(updated);
          }}
          notify={notify}
        />
      ) : null}
    </div>
  );
}

function ProjectSettingsForm({
  project,
  onSaved,
  notify,
}: {
  project: Project;
  onSaved: (project: Project) => void;
  notify: Notify;
}) {
  const profile = project.arabic_profile;
  const thresholds = project.qa_thresholds;
  const [name, setName] = useState(project.name);
  const [sourceLocale, setSourceLocale] = useState(project.source_locale);
  const [targetLocale, setTargetLocale] = useState(project.target_locale);
  const [client, setClient] = useState(project.client ?? '');
  const [domain, setDomain] = useState(project.domain ?? '');
  const [variety, setVariety] = useState(profile.variety);
  const [tone, setTone] = useState(profile.tone);
  const [numerals, setNumerals] = useState(profile.numerals);
  const [punctuation, setPunctuation] = useState(profile.punctuation);
  const [genderPolicy, setGenderPolicy] = useState(profile.gender_policy);
  const [defaultGender, setDefaultGender] = useState(profile.default_gender);
  const [ratioMin, setRatioMin] = useState(String(thresholds.length_ratio_min));
  const [ratioMax, setRatioMax] = useState(String(thresholds.length_ratio_max));
  const [minChars, setMinChars] = useState(String(thresholds.min_length_chars));
  const [inconsistencyMinChars, setInconsistencyMinChars] = useState(String(thresholds.inconsistency_min_chars));
  const [allowBidi, setAllowBidi] = useState(thresholds.allow_bidi_controls);
  const [requireArabicPlural, setRequireArabicPlural] = useState(thresholds.require_arabic_plural_categories);
  const [icuEnabled, setIcuEnabled] = useState(thresholds.icu_enabled);
  const [busy, setBusy] = useState(false);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [error, setError] = useState<{ message: string; code?: string } | null>(null);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setSavedAt(null);
    const numeric: Array<[string, string]> = [
      ['length_ratio_min', ratioMin],
      ['length_ratio_max', ratioMax],
      ['min_length_chars', minChars],
      ['inconsistency_min_chars', inconsistencyMinChars],
    ];
    const parsed: Record<string, number> = {};
    for (const [key, raw] of numeric) {
      const value = Number(raw);
      if (!Number.isFinite(value)) {
        setError({ message: `Threshold “${key.replace(/_/g, ' ')}” must be a number.` });
        return;
      }
      parsed[key] = value;
    }
    const arabic_profile: ArabicProfile = {
      variety: variety.trim(),
      tone: tone.trim(),
      numerals,
      punctuation,
      gender_policy: genderPolicy,
      default_gender: defaultGender,
    };
    const qa_thresholds: QaThresholds = {
      length_ratio_min: parsed.length_ratio_min,
      length_ratio_max: parsed.length_ratio_max,
      min_length_chars: parsed.min_length_chars,
      inconsistency_min_chars: parsed.inconsistency_min_chars,
      allow_bidi_controls: allowBidi,
      require_arabic_plural_categories: requireArabicPlural,
      icu_enabled: icuEnabled,
    };
    setBusy(true);
    try {
      const { project: updated } = await api.updateProject(project.id, {
        name: name.trim(),
        source_locale: sourceLocale.trim(),
        target_locale: targetLocale.trim(),
        client: client.trim(),
        domain: domain.trim(),
        arabic_profile,
        qa_thresholds,
        offline_locked: true,
      });
      onSaved(updated);
      setSavedAt(new Date().toLocaleTimeString());
      notify('Project settings saved. QA and retrieval scope use the updated values.', 'success');
    } catch (err) {
      setError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card settings-form" onSubmit={handleSubmit}>
      <div className="section-head">
        <h2>Project settings</h2>
        <span className="muted">Local to this installation only</span>
      </div>

      <fieldset>
        <legend>General</legend>
        <div className="form-grid">
          <label className="field">
            <span>Project name</span>
            <input type="text" value={name} onChange={(event) => setName(event.target.value)} maxLength={200} required />
          </label>
          <label className="field">
            <span>Source locale</span>
            <input type="text" value={sourceLocale} onChange={(event) => setSourceLocale(event.target.value)} maxLength={35} />
          </label>
          <label className="field">
            <span>Target locale</span>
            <input type="text" value={targetLocale} onChange={(event) => setTargetLocale(event.target.value)} maxLength={35} />
          </label>
          <label className="field">
            <span>Client</span>
            <input
              type="text"
              value={client}
              onChange={(event) => setClient(event.target.value)}
              placeholder="empty = any client"
              maxLength={120}
            />
          </label>
          <label className="field">
            <span>Domain</span>
            <input
              type="text"
              value={domain}
              onChange={(event) => setDomain(event.target.value)}
              placeholder="empty = any domain"
              maxLength={120}
            />
          </label>
          <label className="field field-check">
            <span>Offline lock</span>
            <span className="check-line">
              <input type="checkbox" checked disabled readOnly />
              <span className="muted">
                Always on — no remote calls. The only allowed socket is a local loopback LLM server; models are never
                downloaded.
              </span>
            </span>
          </label>
        </div>
      </fieldset>

      <fieldset>
        <legend>Arabic language profile</legend>
        <div className="form-grid">
          <label className="field">
            <span>Variety</span>
            <input type="text" value={variety} onChange={(event) => setVariety(event.target.value)} maxLength={60} required />
          </label>
          <label className="field">
            <span>Tone</span>
            <input type="text" value={tone} onChange={(event) => setTone(event.target.value)} maxLength={60} required />
          </label>
          <label className="field">
            <span>Numerals</span>
            <select value={numerals} onChange={(event) => setNumerals(event.target.value)}>
              <option value="arabic-indic">Arabic-Indic (٠١٢٣)</option>
              <option value="western">Western (0123)</option>
            </select>
          </label>
          <label className="field">
            <span>Punctuation</span>
            <select value={punctuation} onChange={(event) => setPunctuation(event.target.value)}>
              <option value="arabic">Arabic (، ؛ ؟)</option>
              <option value="source">Follow source</option>
            </select>
          </label>
          <label className="field">
            <span>Gender policy</span>
            <select value={genderPolicy} onChange={(event) => setGenderPolicy(event.target.value)}>
              <option value="flag">Flag under-specified gender</option>
              <option value="neutral">Use neutral phrasing</option>
              <option value="masculine">Prefer masculine</option>
              <option value="feminine">Prefer feminine</option>
            </select>
          </label>
          <label className="field">
            <span>Default gender</span>
            <select value={defaultGender} onChange={(event) => setDefaultGender(event.target.value)}>
              <option value="neutral">Neutral</option>
              <option value="masculine">Masculine</option>
              <option value="feminine">Feminine</option>
            </select>
          </label>
        </div>
      </fieldset>

      <fieldset>
        <legend>Deterministic QA thresholds</legend>
        <div className="form-grid">
          <label className="field">
            <span>Length ratio — minimum</span>
            <input type="number" step="0.01" min="0.05" max="1" value={ratioMin} onChange={(event) => setRatioMin(event.target.value)} />
          </label>
          <label className="field">
            <span>Length ratio — maximum</span>
            <input type="number" step="0.01" min="1" max="10" value={ratioMax} onChange={(event) => setRatioMax(event.target.value)} />
          </label>
          <label className="field">
            <span>Minimum length checked (chars)</span>
            <input type="number" step="1" min="0" max="1000" value={minChars} onChange={(event) => setMinChars(event.target.value)} />
          </label>
          <label className="field">
            <span>Inconsistency minimum source length</span>
            <input
              type="number"
              step="1"
              min="1"
              max="1000"
              value={inconsistencyMinChars}
              onChange={(event) => setInconsistencyMinChars(event.target.value)}
            />
          </label>
          <label className="field field-check">
            <span>Allow bidi control characters</span>
            <span className="check-line">
              <input type="checkbox" checked={allowBidi} onChange={(event) => setAllowBidi(event.target.checked)} />
              <span className="muted">Off by default: no direction-control characters are added or expected in output.</span>
            </span>
          </label>
          <label className="field field-check">
            <span>Require Arabic plural categories</span>
            <span className="check-line">
              <input
                type="checkbox"
                checked={requireArabicPlural}
                onChange={(event) => setRequireArabicPlural(event.target.checked)}
              />
              <span className="muted">Plural ICU messages in Arabic need zero, one, two, few, many and other.</span>
            </span>
          </label>
          <label className="field field-check">
            <span>Validate ICU MessageFormat</span>
            <span className="check-line">
              <input type="checkbox" checked={icuEnabled} onChange={(event) => setIcuEnabled(event.target.checked)} />
              <span className="muted">Compare ICU arguments, types and selectors when {`{...}`} syntax is used.</span>
            </span>
          </label>
        </div>
      </fieldset>

      {error ? <ErrorBanner message={error.message} code={error.code} /> : null}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={busy}>
          {busy ? 'Saving…' : 'Save settings'}
        </button>
        {savedAt ? <span className="saved-note">Saved at {savedAt}</span> : null}
      </div>
    </form>
  );
}
