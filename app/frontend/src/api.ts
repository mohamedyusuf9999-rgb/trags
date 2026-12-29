import type {
  AiChatMessage,
  AiChatResponse,
  AiProposal,
  AiSettingsResponse,
  AiStatus,
  AuditEntry,
  DocumentSummary,
  ExportRecord,
  IndexStatus,
  LlmPublicSettings,
  Meta,
  Project,
  ProposalAcceptResponse,
  ProposalListResponse,
  QaListResponse,
  ReportRecord,
  RetrievalSettings,
  RetrievalSettingsResponse,
  RetrievalSettingsUpdateResponse,
  SegmentDetail,
  SegmentListResponse,
  SegmentRetrieval,
  StyleDocument,
  TermCheckResponse,
  TermEntry,
  TermImportResult,
  TermListResponse,
  TmImportResult,
  TmLookupResponse,
  TmUnit,
  TmUnitListResponse,
  Token,
} from './types';

export class ApiError extends Error {
  status: number;
  code: string;
  payload: Record<string, unknown>;

  constructor(status: number, payload: Record<string, unknown>) {
    super(typeof payload.message === 'string' ? payload.message : 'Request failed');
    this.status = status;
    this.code = typeof payload.code === 'string' ? payload.code : 'error';
    this.payload = payload;
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...(options.headers as Record<string, string> | undefined) };
  if (typeof options.body === 'string') {
    headers['Content-Type'] = 'application/json';
  }
  let response: Response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch {
    throw new ApiError(0, {
      code: 'network_error',
      message: 'Cannot reach the local T.R.A.G.S server. Is it still running?',
    });
  }
  const text = await response.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (!response.ok) {
    const payload =
      data && typeof data === 'object' ? (data as Record<string, unknown>) : { message: `Request failed (${response.status}).` };
    throw new ApiError(response.status, payload);
  }
  return data as T;
}

type QueryValue = string | number | boolean | null | undefined;

function query(params: Record<string, QueryValue>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

export interface SegmentQuery {
  scope?: string;
  status?: string;
  qa?: string;
  search?: string;
  page?: number;
  page_size?: number;
}

export interface QaQuery {
  open_only?: boolean;
  severity?: string;
  rule_id?: string;
  dismissed?: boolean;
  page?: number;
  page_size?: number;
}

export interface TmQuery {
  project_id?: number | null;
  client?: string;
  domain?: string;
  source_locale?: string;
  target_locale?: string;
  approved?: boolean;
  search?: string;
  page?: number;
  page_size?: number;
}

export interface TermQuery {
  project_id?: number | null;
  client?: string;
  domain?: string;
  source_locale?: string;
  target_locale?: string;
  approved?: boolean;
  forbidden?: boolean;
  search?: string;
  page?: number;
  page_size?: number;
}

export interface StyleQuery {
  kind?: string;
  project_id?: number | null;
  client?: string;
  domain?: string;
}

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return 'Unexpected error';
}

export { errorMessage };

export const api = {
  meta: () => request<Meta>('/api/meta'),

  listProjects: () => request<{ items: Project[] }>('/api/projects'),
  createProject: (body: Record<string, unknown>) =>
    request<{ project: Project }>('/api/projects', { method: 'POST', body: JSON.stringify(body) }),
  getProject: (projectId: number) => request<{ project: Project }>(`/api/projects/${projectId}`),
  updateProject: (projectId: number, body: Record<string, unknown>) =>
    request<{ project: Project }>(`/api/projects/${projectId}`, { method: 'PATCH', body: JSON.stringify(body) }),

  importDocument: (projectId: number, file: File) => {
    const form = new FormData();
    form.append('file', file, file.name);
    return request<{ created: boolean; document: DocumentSummary }>(`/api/projects/${projectId}/documents`, {
      method: 'POST',
      body: form,
    });
  },

  getDocument: (documentId: number) => request<{ document: DocumentSummary }>(`/api/documents/${documentId}`),

  listSegments: (documentId: number, params: SegmentQuery) =>
    request<SegmentListResponse>(`/api/documents/${documentId}/segments${query({ ...params })}`),
  getSegment: (segmentId: number) => request<{ segment: SegmentDetail; document_id: number }>(`/api/segments/${segmentId}`),
  saveSegment: (segmentId: number, baseVersion: number, tokens: Token[]) =>
    request<{ changed: boolean; segment: SegmentDetail }>(`/api/segments/${segmentId}`, {
      method: 'PUT',
      body: JSON.stringify({ base_version: baseVersion, target_tokens: tokens }),
    }),
  approveSegment: (segmentId: number, baseVersion: number) =>
    request<{ segment: SegmentDetail }>(`/api/segments/${segmentId}/approve`, {
      method: 'POST',
      body: JSON.stringify({ base_version: baseVersion }),
    }),
  dismissIssue: (segmentId: number, ruleId: string, fingerprint: string, reason: string) =>
    request<{ segment: SegmentDetail }>(`/api/segments/${segmentId}/qa/dismiss`, {
      method: 'POST',
      body: JSON.stringify({ rule_id: ruleId, fingerprint, reason }),
    }),
  listDocumentQa: (documentId: number, params: QaQuery) =>
    request<QaListResponse>(`/api/documents/${documentId}/qa${query({ ...params })}`),

  listExports: (documentId: number) => request<{ items: ExportRecord[] }>(`/api/documents/${documentId}/exports`),
  createExport: (documentId: number) =>
    request<{ export: ExportRecord }>(`/api/documents/${documentId}/exports`, { method: 'POST' }),
  listReports: (documentId: number) => request<{ items: ReportRecord[] }>(`/api/documents/${documentId}/reports`),
  createReport: (documentId: number, kind: string) =>
    request<{ report: ReportRecord }>(`/api/documents/${documentId}/reports`, {
      method: 'POST',
      body: JSON.stringify({ kind }),
    }),
  listAudit: (documentId: number, page = 1, pageSize = 100) =>
    request<{ items: AuditEntry[]; total: number; page: number; page_size: number; pages: number }>(
      `/api/documents/${documentId}/audit${query({ page, page_size: pageSize })}`,
    ),

  // --------------------------------------------------------- translation memory

  listTm: (params: TmQuery) => request<TmUnitListResponse>(`/api/tm/units${query({ ...params })}`),
  createTm: (body: Record<string, unknown>) =>
    request<{ unit: TmUnit }>('/api/tm/units', { method: 'POST', body: JSON.stringify(body) }),
  updateTm: (unitId: number, body: Record<string, unknown>) =>
    request<{ unit: TmUnit }>(`/api/tm/units/${unitId}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteTm: (unitId: number) => request<{ deleted: boolean; id: number }>(`/api/tm/units/${unitId}`, { method: 'DELETE' }),
  importTm: (form: FormData) => request<TmImportResult>('/api/tm/import', { method: 'POST', body: form }),
  lookupTm: (body: Record<string, unknown>) =>
    request<TmLookupResponse>('/api/tm/lookup', { method: 'POST', body: JSON.stringify(body) }),
  tmExportUrl: (format: string, params: TmQuery = {}) =>
    `/api/tm/export${query({ format, ...params })}`,

  // --------------------------------------------------------------- term base

  listTerms: (params: TermQuery) => request<TermListResponse>(`/api/terms${query({ ...params })}`),
  createTerm: (body: Record<string, unknown>) =>
    request<{ entry: TermEntry }>('/api/terms', { method: 'POST', body: JSON.stringify(body) }),
  updateTerm: (entryId: number, body: Record<string, unknown>) =>
    request<{ entry: TermEntry }>(`/api/terms/${entryId}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteTerm: (entryId: number) =>
    request<{ deleted: boolean; id: number }>(`/api/terms/${entryId}`, { method: 'DELETE' }),
  importTerms: (form: FormData) => request<TermImportResult>('/api/terms/import', { method: 'POST', body: form }),
  checkTerms: (body: Record<string, unknown>) =>
    request<TermCheckResponse>('/api/terms/check', { method: 'POST', body: JSON.stringify(body) }),
  termsExportUrl: (format: string, params: TermQuery = {}) => `/api/terms/export${query({ format, ...params })}`,

  // --------------------------------------------------- style / reference docs

  listStyleDocuments: (params: StyleQuery = {}) =>
    request<{ items: StyleDocument[] }>(`/api/style-documents${query({ ...params })}`),
  createStyleDocument: (form: FormData) =>
    request<{ document: StyleDocument }>('/api/style-documents', { method: 'POST', body: form }),
  getStyleDocument: (documentId: number) => request<{ document: StyleDocument }>(`/api/style-documents/${documentId}`),
  deleteStyleDocument: (documentId: number) =>
    request<{ deleted: boolean; id: number }>(`/api/style-documents/${documentId}`, { method: 'DELETE' }),

  // -------------------------------------------------------- retrieval & index

  getRetrievalSettings: () => request<RetrievalSettingsResponse>('/api/retrieval/settings'),
  updateRetrievalSettings: (body: Partial<RetrievalSettings>) =>
    request<RetrievalSettingsUpdateResponse>('/api/retrieval/settings', {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  getIndexStatus: () => request<{ index: IndexStatus }>('/api/retrieval/index'),
  rebuildIndex: () => request<{ index: IndexStatus }>('/api/retrieval/index/rebuild', { method: 'POST' }),
  getSegmentRetrieval: (segmentId: number) =>
    request<SegmentRetrieval>(`/api/segments/${segmentId}/retrieval`),
  refreshSegmentRetrieval: (segmentId: number) =>
    request<SegmentRetrieval>(`/api/segments/${segmentId}/retrieval`, { method: 'POST' }),

  // -------------------------------------------------------- local AI / proposals

  getAiSettings: () => request<AiSettingsResponse>('/api/ai/settings'),
  updateAiSettings: (body: Record<string, unknown>) =>
    request<{ settings: LlmPublicSettings }>('/api/ai/settings', {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  listProposals: (segmentId: number) =>
    request<ProposalListResponse>(`/api/segments/${segmentId}/proposals`),
  generateProposal: (
    segmentId: number,
    body: { refresh_retrieval?: boolean; max_tokens?: number; draft_tokens?: Token[] } = {},
  ) =>
    request<{ proposal: AiProposal }>(`/api/segments/${segmentId}/proposals`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  getProposal: (proposalId: number) => request<{ proposal: AiProposal }>(`/api/proposals/${proposalId}`),
  acceptProposal: (proposalId: number, baseVersion?: number) =>
    request<ProposalAcceptResponse>(`/api/proposals/${proposalId}/accept`, {
      method: 'POST',
      body: JSON.stringify(baseVersion === undefined ? {} : { base_version: baseVersion }),
    }),
  rejectProposal: (proposalId: number) =>
    request<{ proposal: AiProposal }>(`/api/proposals/${proposalId}/reject`, { method: 'POST' }),
  getAiStatus: () => request<AiStatus>('/api/ai/status'),
  chatAi: (messages: AiChatMessage[], maxTokens?: number) =>
    request<AiChatResponse>('/api/ai/chat', {
      method: 'POST',
      body: JSON.stringify(maxTokens === undefined ? { messages } : { messages, max_tokens: maxTokens }),
    }),
};
