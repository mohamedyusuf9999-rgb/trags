import { useState, type FormEvent } from 'react';
import { api, errorMessage } from '../api';
import type { Meta, Project } from '../types';
import { formatDate } from '../utils';
import { ErrorBanner, Loading, type Notify } from './ui';

interface HomeViewProps {
  meta: Meta | null;
  projects: Project[];
  loading: boolean;
  onOpenProject: (id: number) => void;
  onCreated: (project: Project) => void;
  notify: Notify;
}

export function HomeView({ meta, projects, loading, onOpenProject, onCreated, notify }: HomeViewProps) {
  const [name, setName] = useState('');
  const [sourceLocale, setSourceLocale] = useState('en');
  const [targetLocale, setTargetLocale] = useState('ar');
  const [client, setClient] = useState('');
  const [domain, setDomain] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ message: string; code?: string } | null>(null);

  async function handleCreate(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const { project } = await api.createProject({
        name: name.trim(),
        source_locale: sourceLocale.trim() || 'en',
        target_locale: targetLocale.trim() || 'ar',
        client: client.trim(),
        domain: domain.trim(),
      });
      setName('');
      setClient('');
      setDomain('');
      onCreated(project);
      notify(`Project “${project.name}” created.`, 'success');
    } catch (err) {
      const code = (err as { code?: string }).code;
      setError({ message: errorMessage(err), code });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="home">
      <section className="hero card">
        <div className="hero-main">
          <span className="eyebrow">Phase 3 · English → Arabic localization workspace</span>
          <h1>Translate XLIFF locally with retrieval context, local AI proposals and deterministic QA.</h1>
          <p>
            T.R.A.G.S imports XLIFF 1.2 and 2.x files, retrieves translation memory, approved terms and style
            rules for every segment, lets a local loopback model draft proposals that only a human can accept,
            checks every editable segment with explainable rules, and writes exports that leave every untouched
            byte in place. Inline tags can be repositioned but never added, removed or edited.
          </p>
          <div className="chips">
            <span className="chip chip-solid">Offline by default</span>
            <span className="chip">XLIFF 1.2 · 2.0 · 2.1</span>
            <span className="chip">Deterministic QA · 17 rules</span>
            <span className="chip">TM · term base · style retrieval</span>
            <span className="chip">Local AI proposals · human approval</span>
          </div>
        </div>
        <div className="hero-steps">
          <h3>How Phase 3 works</h3>
          <ol>
            <li>
              <span>1</span> Import a vendor or standard XLIFF file.
            </li>
            <li>
              <span>2</span> Add translation memory, terms and style rules in the project’s Knowledge tab.
            </li>
            <li>
              <span>3</span> Edit with bidi-safe chips for inline tags — drag or use Alt+Arrows to reposition them.
            </li>
            <li>
              <span>4</span> Review the persisted retrieval context; optionally draft a local AI proposal and
              accept or reject it.
            </li>
            <li>
              <span>5</span> Approve deliberately, then export losslessly and download QA reports.
            </li>
          </ol>
        </div>
      </section>

      <div className="home-grid">
        <section className="card">
          <div className="section-head">
            <h2>Projects</h2>
            <span className="muted">{projects.length} local project{projects.length === 1 ? '' : 's'}</span>
          </div>
          {loading ? (
            <Loading label="Loading projects…" />
          ) : projects.length === 0 ? (
            <div className="empty-state">
              <strong>No projects yet</strong>
              <p className="muted">Create a project to start importing XLIFF files.</p>
            </div>
          ) : (
            <div className="project-list">
              {projects.map((project) => (
                <button
                  key={project.id}
                  type="button"
                  className="project-card"
                  onClick={() => onOpenProject(project.id)}
                >
                  <div className="project-card-top">
                    <strong>{project.name}</strong>
                    <span className="pill pill-offline" title="Offline by default: loopback AI server only, no downloads">
                      Offline lock
                    </span>
                  </div>
                  <div className="project-card-meta">
                    <span>
                      {project.source_locale} → {project.target_locale}
                    </span>
                    {project.client ? <span>Client: {project.client}</span> : null}
                    {project.domain ? <span>Domain: {project.domain}</span> : null}
                    <span>
                      {project.document_count ?? 0} document{(project.document_count ?? 0) === 1 ? '' : 's'}
                    </span>
                    <span>Updated {formatDate(project.updated_at)}</span>
                  </div>
                  <span className="project-card-open">Open project →</span>
                </button>
              ))}
            </div>
          )}
        </section>

        <section className="card">
          <div className="section-head">
            <h2>New project</h2>
            <span className="muted">Stored locally</span>
          </div>
          <form className="form" onSubmit={handleCreate}>
            <label className="field">
              <span>Project name</span>
              <input
                type="text"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="e.g. Mobile app — Arabic (Egypt)"
                maxLength={200}
                required
                autoFocus
              />
            </label>
            <div className="field-row">
              <label className="field">
                <span>Source locale</span>
                <input
                  type="text"
                  value={sourceLocale}
                  onChange={(event) => setSourceLocale(event.target.value)}
                  placeholder="en"
                  maxLength={35}
                />
              </label>
              <label className="field">
                <span>Target locale</span>
                <input
                  type="text"
                  value={targetLocale}
                  onChange={(event) => setTargetLocale(event.target.value)}
                  placeholder="ar or ar-EG"
                  maxLength={35}
                />
              </label>
            </div>
            <div className="field-row">
              <label className="field">
                <span>Client (optional)</span>
                <input
                  type="text"
                  value={client}
                  onChange={(event) => setClient(event.target.value)}
                  placeholder="scopes TM, terms, style and retrieval"
                  maxLength={120}
                />
              </label>
              <label className="field">
                <span>Domain (optional)</span>
                <input
                  type="text"
                  value={domain}
                  onChange={(event) => setDomain(event.target.value)}
                  placeholder="e.g. ui, legal, marketing"
                  maxLength={120}
                />
              </label>
            </div>
            {error ? <ErrorBanner message={error.message} code={error.code} /> : null}
            <button type="submit" className="btn btn-primary" disabled={busy || !name.trim()}>
              {busy ? 'Creating…' : 'Create project'}
            </button>
          </form>
          <p className="hint">
            New projects use Modern Standard Arabic, Arabic-Indic numerals (٠١٢٣), Arabic punctuation (، ؛ ؟), a
            flag-gender policy and the offline lock permanently on. Client and domain are optional scope labels used
            to match shared and project-specific TM, terms, style rules and retrieval. Everything except the lock can
            be tuned later in project settings.
          </p>
        </section>
      </div>

      {meta ? (
        <section className="card">
          <div className="section-head">
            <h2>Deterministic QA rules in this build</h2>
            <span className="muted">
              {meta.qa_rules.length} rules · run on every editable segment, no models involved
            </span>
          </div>
          <div className="rule-grid">
            {meta.qa_rules.map((rule) => (
              <div key={rule.id} className="rule-card">
                <div className="rule-card-head">
                  <code>{rule.id}</code>
                  <span className={`pill sev-${rule.severity}`}>{rule.severity}</span>
                </div>
                <strong>{rule.title}</strong>
                <p className="muted">{rule.description}</p>
              </div>
            ))}
          </div>
        </section>
      ) : null}
    </div>
  );
}
