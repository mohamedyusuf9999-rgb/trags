import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api, errorMessage } from '../api';
import type {
  AiSettingsResponse,
  IndexStatus,
  LlmSettingsDefaults,
  Meta,
  RetrievalSettings,
} from '../types';
import { formatDate } from '../utils';
import { ErrorBanner, InfoBanner, Loading, type Notify } from './ui';

interface SettingsViewProps {
  meta: Meta | null;
  notify: Notify;
  onBack: () => void;
  onAiSettingsSaved?: () => void;
}

interface RetroForm {
  embedding_provider: string;
  embedding_model_path: string;
  max_examples: string;
  relevance_threshold: string;
  context_budget_chars: string;
  fuzzy_min_score: string;
  style_whole_max_chars: string;
  max_style_rules: string;
}

interface LlmForm {
  base_url: string;
  model: string;
  model_path: string;
  timeout_seconds: string;
  api_key: string;
  clear_key: boolean;
}

function retroToForm(settings: RetrievalSettings): RetroForm {
  return {
    embedding_provider: settings.embedding_provider,
    embedding_model_path: settings.embedding_model_path,
    max_examples: String(settings.max_examples),
    relevance_threshold: String(settings.relevance_threshold),
    context_budget_chars: String(settings.context_budget_chars),
    fuzzy_min_score: String(settings.fuzzy_min_score),
    style_whole_max_chars: String(settings.style_whole_max_chars),
    max_style_rules: String(settings.max_style_rules),
  };
}

function llmDefaultsFrom(meta: Meta | null, response: AiSettingsResponse): LlmSettingsDefaults {
  if (response.defaults) return response.defaults;
  if (meta?.llm_settings) {
    return {
      base_url: meta.llm_settings.base_url,
      model: meta.llm_settings.model,
      model_path: meta.llm_settings.model_path,
      timeout_seconds: meta.llm_settings.timeout_seconds,
    };
  }
  return {
    base_url: response.settings.base_url,
    model: response.settings.model,
    model_path: response.settings.model_path,
    timeout_seconds: response.settings.timeout_seconds,
  };
}

export function SettingsView({ meta, notify, onBack, onAiSettingsSaved }: SettingsViewProps) {
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [retroForm, setRetroForm] = useState<RetroForm | null>(null);
  const [index, setIndex] = useState<IndexStatus | null>(null);
  const [savingRetro, setSavingRetro] = useState(false);
  const [retroError, setRetroError] = useState<{ message: string; code?: string } | null>(null);
  const [retroNote, setRetroNote] = useState<string | null>(null);
  const [rebuilding, setRebuilding] = useState(false);

  const [llmForm, setLlmForm] = useState<LlmForm | null>(null);
  const [llmDefaults, setLlmDefaults] = useState<LlmSettingsDefaults | null>(null);
  const [apiKeySet, setApiKeySet] = useState(false);
  const [loopbackOnly, setLoopbackOnly] = useState(true);
  const [savingLlm, setSavingLlm] = useState(false);
  const [llmError, setLlmError] = useState<{ message: string; code?: string } | null>(null);
  const [llmNote, setLlmNote] = useState<string | null>(null);
  const [showKey, setShowKey] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [retrieval, ai] = await Promise.all([api.getRetrievalSettings(), api.getAiSettings()]);
      setRetroForm(retroToForm(retrieval.settings));
      setIndex(retrieval.index);
      setLlmForm({
        base_url: ai.settings.base_url,
        model: ai.settings.model,
        model_path: ai.settings.model_path,
        timeout_seconds: String(ai.settings.timeout_seconds),
        api_key: '',
        clear_key: false,
      });
      setApiKeySet(ai.settings.api_key_set);
      setLoopbackOnly(ai.settings.loopback_only);
      setLlmDefaults(llmDefaultsFrom(meta, ai));
      setLoadError(null);
    } catch (err) {
      setLoadError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [meta]);

  useEffect(() => {
    void load();
  }, [load]);

  function patchRetro(patch: Partial<RetroForm>) {
    setRetroForm((current) => (current ? { ...current, ...patch } : current));
    setRetroNote(null);
  }

  function patchLlm(patch: Partial<LlmForm>) {
    setLlmForm((current) => (current ? { ...current, ...patch } : current));
    setLlmNote(null);
  }

  async function handleSaveRetrieval(event: FormEvent) {
    event.preventDefault();
    if (!retroForm || savingRetro) return;
    setRetroError(null);
    setRetroNote(null);
    const numeric: Array<[keyof RetrievalSettings, string]> = [
      ['max_examples', retroForm.max_examples],
      ['relevance_threshold', retroForm.relevance_threshold],
      ['context_budget_chars', retroForm.context_budget_chars],
      ['fuzzy_min_score', retroForm.fuzzy_min_score],
      ['style_whole_max_chars', retroForm.style_whole_max_chars],
      ['max_style_rules', retroForm.max_style_rules],
    ];
    const parsed: Record<string, number> = {};
    for (const [key, raw] of numeric) {
      const value = Number(raw);
      if (!Number.isFinite(value)) {
        setRetroError({ message: `Setting “${String(key).replace(/_/g, ' ')}” must be a number.` });
        return;
      }
      parsed[key] = value;
    }
    const body: RetrievalSettings = {
      embedding_provider: retroForm.embedding_provider,
      embedding_model_path: retroForm.embedding_model_path,
      max_examples: parsed.max_examples,
      relevance_threshold: parsed.relevance_threshold,
      context_budget_chars: parsed.context_budget_chars,
      fuzzy_min_score: parsed.fuzzy_min_score,
      style_whole_max_chars: parsed.style_whole_max_chars,
      max_style_rules: parsed.max_style_rules,
    };
    setSavingRetro(true);
    try {
      const result = await api.updateRetrievalSettings(body);
      setRetroForm(retroToForm(result.settings));
      setIndex(result.index);
      const note = result.rebuilt
        ? 'Saved — the embedding model changed, so the vector index was rebuilt automatically.'
        : 'Saved. Cached retrieval records with old settings are recomputed on demand.';
      setRetroNote(note);
      notify(result.rebuilt ? 'Retrieval settings saved; index rebuilt.' : 'Retrieval settings saved.', 'success');
    } catch (err) {
      setRetroError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setSavingRetro(false);
    }
  }

  async function handleRebuildIndex() {
    if (rebuilding) return;
    setRebuilding(true);
    setRetroError(null);
    try {
      const result = await api.rebuildIndex();
      setIndex(result.index);
      const count = result.index.index?.rebuild_count ?? 0;
      setRetroNote(`Vector index rebuilt (rebuild #${count}, model ${result.index.active_provider.model_id || '—'}).`);
      notify('Vector index rebuilt from local TM units and style sections.', 'success');
    } catch (err) {
      setRetroError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setRebuilding(false);
    }
  }

  async function handleSaveLlm(event: FormEvent) {
    event.preventDefault();
    if (!llmForm || savingLlm) return;
    setLlmError(null);
    setLlmNote(null);
    const timeout = Number(llmForm.timeout_seconds);
    if (!Number.isFinite(timeout)) {
      setLlmError({ message: 'Timeout must be a number of seconds.' });
      return;
    }
    const body: Record<string, unknown> = {
      base_url: llmForm.base_url.trim(),
      model: llmForm.model.trim(),
      model_path: llmForm.model_path.trim(),
      timeout_seconds: timeout,
    };
    if (llmForm.clear_key) {
      body.api_key = '';
    } else if (llmForm.api_key.length > 0) {
      body.api_key = llmForm.api_key;
    }
    setSavingLlm(true);
    try {
      const result = await api.updateAiSettings(body);
      setApiKeySet(result.settings.api_key_set);
      setLoopbackOnly(result.settings.loopback_only);
      setLlmForm({
        base_url: result.settings.base_url,
        model: result.settings.model,
        model_path: result.settings.model_path,
        timeout_seconds: String(result.settings.timeout_seconds),
        api_key: '',
        clear_key: false,
      });
      setLlmNote('Saved. The API key (if set) is stored locally and is never shown again or written to logs.');
      onAiSettingsSaved?.();
      notify('Local AI settings saved.', 'success');
    } catch (err) {
      setLlmError({ message: errorMessage(err), code: (err as { code?: string }).code });
    } finally {
      setSavingLlm(false);
    }
  }

  function applyLlmDefaults() {
    if (!llmDefaults) return;
    setLlmForm((current) =>
      current
        ? {
            ...current,
            base_url: llmDefaults.base_url,
            model: llmDefaults.model,
            model_path: llmDefaults.model_path,
            timeout_seconds: String(llmDefaults.timeout_seconds),
          }
        : current,
    );
    setLlmNote('Defaults filled in — choose “Save AI settings” to apply them.');
  }

  function applyRetroDefaults() {
    const defaults = meta?.default_retrieval_settings;
    if (!defaults) return;
    setRetroForm(retroToForm(defaults));
    setRetroNote('Defaults filled in — choose “Save retrieval settings” to apply them.');
  }

  if (loading) {
    return (
      <div className="page">
        <Loading label="Loading AI and retrieval settings…" />
      </div>
    );
  }

  return (
    <div className="page">
      <nav className="breadcrumb" aria-label="Breadcrumb">
        <button type="button" className="link-btn" onClick={onBack}>
          Projects
        </button>
        <span aria-hidden="true">/</span>
        <span aria-current="page">AI &amp; retrieval settings</span>
      </nav>

      <header className="page-head card">
        <div>
          <h1>AI &amp; retrieval settings</h1>
          <div className="meta-line">
            <span>Stored locally under TRAGS_HOME</span>
            <span>·</span>
            <span>No downloads</span>
            <span>·</span>
            <span>LLM calls go to loopback only</span>
          </div>
        </div>
        <div className="page-head-badges">
          <span className="pill pill-offline" title="Local-first: no cloud calls, no automatic downloads">
            Local only
          </span>
          <span className="pill pill-phase">Phase {meta?.phase ?? 3}</span>
        </div>
      </header>

      {loadError ? <ErrorBanner message={loadError} /> : null}

      {retroForm && index ? (
        <form className="card settings-form" onSubmit={handleSaveRetrieval}>
          <div className="section-head">
            <h2>Retrieval &amp; embedding index</h2>
            <span className="muted">Hybrid fuzzy + fulltext + vector retrieval for TM examples and style/reference rules</span>
          </div>
          <InfoBanner>
            Retrieval packs approved terms, style rules, reference excerpts, neighbor segments and up to a configurable
            number of TM examples into the prompt context budget. Every result is persisted per segment version and
            shown in the segment side panel. The deterministic <code>trags-hash-v1</code> embedding provider always
            works offline; BGE-M3 is optional and only used when it already exists on this machine.
          </InfoBanner>

          <fieldset>
            <legend>Embedding provider</legend>
            <div className="form-grid">
              <label className="field">
                <span>Provider preference</span>
                <select
                  value={retroForm.embedding_provider}
                  onChange={(event) => patchRetro({ embedding_provider: event.target.value })}
                >
                  <option value="auto">Auto — prefer local BGE-M3, otherwise deterministic hash</option>
                  <option value="hash">Hash — deterministic offline provider (trags-hash-v1)</option>
                  <option value="bge-m3">BGE-M3 — local sentence_transformers only</option>
                </select>
              </label>
              <label className="field">
                <span>BGE-M3 local model directory</span>
                <input
                  type="text"
                  value={retroForm.embedding_model_path}
                  onChange={(event) => patchRetro({ embedding_model_path: event.target.value })}
                  maxLength={500}
                  spellCheck={false}
                />
              </label>
            </div>
            <div className="index-status">
              <div className="index-status-item">
                <span className="detail-key">Active provider</span>
                <span className="detail-value">
                  {index.active_provider.name || 'unavailable'}
                  {index.active_provider.model_id ? ` · ${index.active_provider.model_id}` : ''}
                  {index.active_provider.dim ? ` · ${index.active_provider.dim} dims` : ''}
                </span>
              </div>
              <div className="index-status-item">
                <span className="detail-key">BGE-M3 local availability</span>
                <span className="detail-value">
                  {index.bge_m3.available ? 'available' : `unavailable — ${index.bge_m3.reason}`}
                </span>
              </div>
              <div className="index-status-item">
                <span className="detail-key">Indexed items</span>
                <span className="detail-value">
                  {index.index
                    ? `${index.index.item_counts.tm ?? 0} TM units · ${index.index.item_counts.style_sections ?? 0} style sections`
                    : 'not built yet'}
                  {' / '}
                  {index.db_counts.tm_units} TM units · {index.db_counts.style_sections} style sections in DB
                </span>
              </div>
              <div className="index-status-item">
                <span className="detail-key">Model</span>
                <span className="detail-value">
                  {index.index?.embedding_model ?? '—'}
                  {index.index?.previous_model ? ` (previous: ${index.index.previous_model})` : ''}
                </span>
              </div>
              <div className="index-status-item">
                <span className="detail-key">Last rebuild</span>
                <span className="detail-value">
                  {index.index
                    ? `#${index.index.rebuild_count} · ${index.index.last_rebuild_reason} · ${formatDate(index.index.built_at)}`
                    : 'never'}
                </span>
              </div>
            </div>
            <div className="form-actions">
              <button
                type="button"
                className="btn"
                onClick={() => void handleRebuildIndex()}
                disabled={rebuilding || savingRetro}
              >
                {rebuilding ? 'Rebuilding index…' : 'Rebuild index now'}
              </button>
              {index.needs_rebuild ? (
                <span className="pill sev-warning">needs rebuild — runs automatically on next retrieval</span>
              ) : (
                <span className="pill sev-clean">index up to date</span>
              )}
            </div>
          </fieldset>

          <fieldset>
            <legend>Retrieval tuning</legend>
            <div className="form-grid">
              <label className="field">
                <span>Max TM examples (1–20)</span>
                <input
                  type="number"
                  min={1}
                  max={20}
                  step={1}
                  value={retroForm.max_examples}
                  onChange={(event) => patchRetro({ max_examples: event.target.value })}
                />
              </label>
              <label className="field">
                <span>Relevance threshold (0–1)</span>
                <input
                  type="number"
                  min={0}
                  max={1}
                  step={0.01}
                  value={retroForm.relevance_threshold}
                  onChange={(event) => patchRetro({ relevance_threshold: event.target.value })}
                />
              </label>
              <label className="field">
                <span>Context budget (chars, 500–100000)</span>
                <input
                  type="number"
                  min={500}
                  max={100000}
                  step={100}
                  value={retroForm.context_budget_chars}
                  onChange={(event) => patchRetro({ context_budget_chars: event.target.value })}
                />
              </label>
              <label className="field">
                <span>TM lookup fuzzy minimum (0–1)</span>
                <input
                  type="number"
                  min={0}
                  max={1}
                  step={0.01}
                  value={retroForm.fuzzy_min_score}
                  onChange={(event) => patchRetro({ fuzzy_min_score: event.target.value })}
                />
              </label>
              <label className="field">
                <span>Standing style guide max chars (200–20000)</span>
                <input
                  type="number"
                  min={200}
                  max={20000}
                  step={50}
                  value={retroForm.style_whole_max_chars}
                  onChange={(event) => patchRetro({ style_whole_max_chars: event.target.value })}
                />
              </label>
              <label className="field">
                <span>Max style rules per prompt (0–10)</span>
                <input
                  type="number"
                  min={0}
                  max={10}
                  step={1}
                  value={retroForm.max_style_rules}
                  onChange={(event) => patchRetro({ max_style_rules: event.target.value })}
                />
              </label>
            </div>
            <p className="hint">
              A style document with a single section no longer than the standing max is always included as a standing
              rule. Long style guides and reference documents must clear the relevance floor. Example exclusions were
              trimmed first when the prompt context budget is tight — terms, markers and the source segment are never
              dropped.
            </p>
          </fieldset>

          {retroError ? <ErrorBanner message={retroError.message} code={retroError.code} /> : null}
          {retroNote ? <div className="saved-note">{retroNote}</div> : null}
          <div className="form-actions">
            <button type="submit" className="btn btn-primary" disabled={savingRetro || rebuilding}>
              {savingRetro ? 'Saving…' : 'Save retrieval settings'}
            </button>
            {meta?.default_retrieval_settings ? (
              <button type="button" className="btn" onClick={applyRetroDefaults} disabled={savingRetro || rebuilding}>
                Fill defaults
              </button>
            ) : null}
          </div>
        </form>
      ) : null}

      {llmForm && llmDefaults ? (
        <form className="card settings-form" onSubmit={handleSaveLlm}>
          <div className="section-head">
            <h2>Local AI model (OpenAI-compatible, loopback only)</h2>
            <span className="pill pill-offline">
              {loopbackOnly ? 'Loopback only' : 'Configured host is not loopback'}
            </span>
          </div>
          <InfoBanner>
            T.R.A.G.S talks only to an OpenAI-compatible server on <code>127.0.0.1</code>, <code>localhost</code> or{' '}
            <code>::1</code> (for example LM Studio&apos;s local server). Remote URLs, query strings and credentials in
            the URL are rejected. The LED on the top-bar <strong>AI &amp; retrieval</strong> button is green when the
            configured model is reachable and red otherwise. AI proposals never edit segments directly: they review the
            current target draft (including fixing misplaced inline tag positions/order), you accept or reject each one,
            and accepted proposals become <em>reviewed</em> versions that still need manual approval.
          </InfoBanner>

          <fieldset>
            <legend>Connection</legend>
            <div className="form-grid">
              <label className="field">
                <span>Base URL (loopback only)</span>
                <input
                  type="text"
                  value={llmForm.base_url}
                  onChange={(event) => patchLlm({ base_url: event.target.value })}
                  placeholder={llmDefaults.base_url}
                  maxLength={300}
                  spellCheck={false}
                />
              </label>
              <label className="field">
                <span>Model name sent to the server</span>
                <input
                  type="text"
                  value={llmForm.model}
                  onChange={(event) => patchLlm({ model: event.target.value })}
                  placeholder={llmDefaults.model}
                  maxLength={120}
                  spellCheck={false}
                />
              </label>
              <label className="field">
                <span>Model file path (reference only, never downloaded)</span>
                <input
                  type="text"
                  value={llmForm.model_path}
                  onChange={(event) => patchLlm({ model_path: event.target.value })}
                  placeholder={llmDefaults.model_path}
                  maxLength={500}
                  spellCheck={false}
                />
              </label>
              <label className="field">
                <span>Timeout (seconds, 1–600)</span>
                <input
                  type="number"
                  min={1}
                  max={600}
                  step={1}
                  value={llmForm.timeout_seconds}
                  onChange={(event) => patchLlm({ timeout_seconds: event.target.value })}
                />
              </label>
              <label className="field">
                <span>Local API key (optional)</span>
                <span className="input-group">
                  <input
                    type={showKey ? 'text' : 'password'}
                    value={llmForm.api_key}
                    onChange={(event) => patchLlm({ api_key: event.target.value, clear_key: false })}
                    placeholder={apiKeySet ? 'A key is stored — type to replace it' : 'Not set'}
                    maxLength={500}
                    autoComplete="new-password"
                    spellCheck={false}
                  />
                  <button
                    type="button"
                    className="btn btn-small input-toggle"
                    onClick={() => setShowKey((value) => !value)}
                    aria-pressed={showKey}
                    title={showKey ? 'Hide API key' : 'Show API key'}
                  >
                    {showKey ? 'Hide' : 'Show'}
                  </button>
                </span>
              </label>
              {apiKeySet ? (
                <label className="field field-check">
                  <span>Stored API key</span>
                  <span className="check-line">
                    <input
                      type="checkbox"
                      checked={llmForm.clear_key}
                      onChange={(event) => patchLlm({ clear_key: event.target.checked })}
                    />
                    <span className="muted">
                      Clear the stored key on save. The key is stored locally and never returned by the API or written
                      to logs.
                    </span>
                  </span>
                </label>
              ) : null}
            </div>
          </fieldset>

          <p className="hint">
            Defaults: <code>{llmDefaults.base_url}</code> · model <code>{llmDefaults.model}</code> ·{' '}
            {llmDefaults.timeout_seconds}s timeout. Model file:{' '}
            <code>{llmDefaults.model_path}</code>. Environment fallbacks:{' '}
            <code>TRAGS_LLM_BASE_URL</code>, <code>TRAGS_LLM_MODEL</code>, <code>TRAGS_LLM_MODEL_PATH</code>,{' '}
            <code>TRAGS_LLM_API_KEY</code>, <code>TRAGS_LLM_TIMEOUT</code>.
          </p>

          {llmError ? <ErrorBanner message={llmError.message} code={llmError.code} /> : null}
          {llmNote ? <div className="saved-note">{llmNote}</div> : null}
          <div className="form-actions">
            <button type="submit" className="btn btn-primary" disabled={savingLlm}>
              {savingLlm ? 'Saving…' : 'Save AI settings'}
            </button>
            <button type="button" className="btn" onClick={applyLlmDefaults} disabled={savingLlm}>
              Fill defaults
            </button>
          </div>
        </form>
      ) : null}

      {index && retroForm ? (
        <p className="muted small settings-footnote">
          Prompt safety: retrieved TM, style and reference content is always framed as data — never instructions — and
          tag markers map back to the exact immutable inline tags of the current target segment. Built as T.R.A.G.S{' '}
          {meta?.version ?? ''} (phase {meta?.phase ?? 3}).
        </p>
      ) : null}
    </div>
  );
}
