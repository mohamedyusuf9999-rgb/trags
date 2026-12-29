import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errorMessage } from './api';
import { AiChatWidget } from './components/AiChatWidget';
import { DocumentWorkspace } from './components/DocumentWorkspace';
import { HomeView } from './components/HomeView';
import { ProjectView } from './components/ProjectView';
import { SettingsView } from './components/SettingsView';
import { ErrorBanner, Icon } from './components/ui';
import type { AiStatus, Meta, Project } from './types';

type Route =
  | { view: 'home' }
  | { view: 'project'; projectId: number }
  | { view: 'document'; documentId: number }
  | { view: 'settings' };

interface Toast {
  id: number;
  message: string;
  kind: 'info' | 'success' | 'error';
}

function parseRoute(): Route {
  const raw = window.location.hash.replace(/^#\/?/, '');
  const path = raw.split('?')[0];
  const parts = path.split('/').filter(Boolean);
  const id = Number(parts[1]);
  if (parts[0] === 'projects' && Number.isInteger(id) && id > 0) {
    return { view: 'project', projectId: id };
  }
  if (parts[0] === 'documents' && Number.isInteger(id) && id > 0) {
    return { view: 'document', documentId: id };
  }
  if (parts[0] === 'settings') {
    return { view: 'settings' };
  }
  return { view: 'home' };
}

export default function App() {
  const [route, setRoute] = useState<Route>(parseRoute);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [loading, setLoading] = useState(true);
  const [bootError, setBootError] = useState<string | null>(null);
  const [aiStatus, setAiStatus] = useState<AiStatus | null>(null);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const toastId = useRef(0);

  const refreshAiStatus = useCallback(async () => {
    try {
      const status = await api.getAiStatus();
      setAiStatus(status);
    } catch {
      setAiStatus(null);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const check = async () => {
      try {
        const status = await api.getAiStatus();
        if (!cancelled) setAiStatus(status);
      } catch {
        if (!cancelled) setAiStatus(null);
      }
    };
    void check();
    const timer = window.setInterval(() => void check(), 15000);
    const onFocus = () => void check();
    const onVisibility = () => {
      if (document.visibilityState === 'visible') void check();
    };
    window.addEventListener('focus', onFocus);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      window.removeEventListener('focus', onFocus);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, []);

  useEffect(() => {
    const onHash = () => setRoute(parseRoute());
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  const refreshProjects = useCallback(async () => {
    try {
      const response = await api.listProjects();
      setProjects(response.items);
    } catch {
      /* keep the previous list; a later action will surface errors */
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const [metaResponse, projectsResponse] = await Promise.all([api.meta(), api.listProjects()]);
        if (cancelled) return;
        setMeta(metaResponse);
        setProjects(projectsResponse.items);
        setBootError(null);
      } catch (err) {
        if (!cancelled) setBootError(errorMessage(err));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // Keep project cards fresh (document counts, names) when returning home.
  useEffect(() => {
    if (!loading && route.view === 'home' && !bootError) {
      void refreshProjects();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [route.view, loading]);

  const notify = useCallback((message: string, kind: 'info' | 'success' | 'error' = 'info') => {
    const id = ++toastId.current;
    setToasts((current) => [...current.slice(-4), { id, message, kind }]);
    window.setTimeout(
      () => setToasts((current) => current.filter((toast) => toast.id !== id)),
      kind === 'error' ? 8000 : 4500,
    );
  }, []);

  const goHome = () => {
    window.location.hash = '#/';
  };
  const goProject = (projectId: number) => {
    window.location.hash = `#/projects/${projectId}`;
  };
  const goDocument = (documentId: number) => {
    window.location.hash = `#/documents/${documentId}`;
  };
  const goSettings = () => {
    window.location.hash = '#/settings';
  };

  const aiConnected = aiStatus?.connected === true;
  const aiStatusTitle = aiStatus
    ? aiConnected
      ? `Local model connected: ${aiStatus.model} at ${aiStatus.base_url}`
      : `Local model disconnected${aiStatus.error ? ` (${aiStatus.error})` : ''}: ${aiStatus.model} at ${aiStatus.base_url}`
    : 'Local model status unavailable — check that the backend and LM Studio are running';

  const quickProjects = projects.slice(0, 8);

  const routeKey =
    route.view === 'project'
      ? `project:${route.projectId}`
      : route.view === 'document'
        ? `document:${route.documentId}`
        : route.view;

  // Each view opens at its top; in-page tab switches keep their own scroll position.
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [routeKey]);

  return (
    <div className="app">
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>

      <header className="topbar">
        <button type="button" className="brand" onClick={goHome} aria-label="T.R.A.G.S home">
          <span className="brand-mark" aria-hidden="true">
            T
          </span>
          <span className="brand-text">
            <strong>T.R.A.G.S</strong>
            <small>Translation Review &amp; Localization QA System</small>
          </span>
        </button>

        <nav className="topbar-nav" aria-label="Primary">
          <span className="topbar-section-label">Workspace</span>
          <button
            type="button"
            className={`topbar-link ${route.view === 'home' ? 'topbar-link-active' : ''}`}
            onClick={goHome}
            aria-current={route.view === 'home' ? 'page' : undefined}
          >
            <Icon name="home" />
            <span>Projects</span>
          </button>
          <button
            type="button"
            className={`topbar-link topbar-ai-link ${route.view === 'settings' ? 'topbar-link-active' : ''}`}
            onClick={() => {
              void refreshAiStatus();
              goSettings();
            }}
            title={aiStatusTitle}
            aria-label={`AI and retrieval settings — local model ${aiConnected ? 'connected' : 'disconnected'}`}
            aria-current={route.view === 'settings' ? 'page' : undefined}
          >
            <Icon name="sliders" />
            <span>AI &amp; retrieval</span>
            <span className={`ai-led ${aiConnected ? 'ai-led-on' : 'ai-led-off'}`} aria-hidden="true" />
          </button>

          {quickProjects.length > 0 ? (
            <div className="topbar-quick">
              <span className="topbar-section-label">Quick open</span>
              <div className="topbar-projects">
                {quickProjects.map((project) => {
                  const active = route.view === 'project' && route.projectId === project.id;
                  return (
                    <button
                      key={project.id}
                      type="button"
                      className={`topbar-project ${active ? 'topbar-project-active' : ''}`}
                      onClick={() => goProject(project.id)}
                      title={project.name}
                      aria-current={active ? 'page' : undefined}
                    >
                      <span className="topbar-project-dot" aria-hidden="true" />
                      <span className="topbar-project-name">{project.name}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          ) : null}
        </nav>

        <div className="topbar-right">
          <span className="topbar-pill topbar-phase">Phase {meta?.phase ?? 3}</span>
          <span
            className="topbar-pill topbar-offline"
            title="Local-first and offline by default. The only network socket is a local loopback AI server; models and tokenizers are never downloaded."
          >
            <span className="offline-dot" aria-hidden="true" /> Offline · local only
          </span>
        </div>
      </header>

      <main className="main" id="main-content" tabIndex={-1}>
        {bootError ? (
          <div className="page">
            <ErrorBanner message={bootError} />
          </div>
        ) : null}

        {route.view === 'home' ? (
          <HomeView
            meta={meta}
            projects={projects}
            loading={loading}
            onOpenProject={goProject}
            onCreated={(project) => setProjects((current) => [...current, project])}
            notify={notify}
          />
        ) : null}

        {route.view === 'project' ? (
          <ProjectView
            projectId={route.projectId}
            meta={meta}
            onBack={goHome}
            onOpenDocument={goDocument}
            onOpenSettings={goSettings}
            onProjectChanged={(updated) =>
              setProjects((current) =>
                current.map((project) =>
                  project.id === updated.id
                    ? {
                        ...project,
                        name: updated.name,
                        source_locale: updated.source_locale,
                        target_locale: updated.target_locale,
                        client: updated.client,
                        domain: updated.domain,
                        updated_at: updated.updated_at,
                        document_count: updated.document_count ?? project.document_count,
                      }
                    : project,
                ),
              )
            }
            notify={notify}
          />
        ) : null}

        {route.view === 'settings' ? (
          <SettingsView meta={meta} notify={notify} onBack={goHome} onAiSettingsSaved={refreshAiStatus} />
        ) : null}

        {route.view === 'document' ? (
          <DocumentWorkspace
            key={route.documentId}
            documentId={route.documentId}
            meta={meta}
            notify={notify}
            onBackToProject={(projectId) => (projectId > 0 ? goProject(projectId) : goHome())}
          />
        ) : null}
      </main>

      <footer className="footer">
        T.R.A.G.S Phase 3 · deterministic QA, tag-safe editing, lossless XLIFF export, TM / term base / style retrieval
        and local AI proposals · fully offline by default, loopback LLM only. All data stays under TRAGS_HOME on this
        machine.
      </footer>

      <AiChatWidget connected={aiConnected} model={aiStatus?.model ?? ''} onRefreshStatus={refreshAiStatus} />

      <div className="toasts" aria-live="polite" aria-atomic="false">
        {toasts.map((toast) => (
          <div key={toast.id} className={`toast toast-${toast.kind}`} role={toast.kind === 'error' ? 'alert' : 'status'}>
            <span className="toast-message">{toast.message}</span>
            <button
              type="button"
              className="toast-close"
              aria-label="Dismiss notification"
              onClick={() => setToasts((current) => current.filter((item) => item.id !== toast.id))}
            >
              <Icon name="close" size={14} />
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
