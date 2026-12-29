export interface TextToken {
  kind: 'text';
  text: string;
}

export interface TagToken {
  kind: 'tag';
  raw: string;
  name: string;
  role: 'open' | 'close' | 'single' | 'raw';
  code: boolean;
  attrs: Record<string, string>;
  ns?: string | null;
  [key: string]: unknown;
}

export type Token = TextToken | TagToken;

export interface ArabicProfile {
  variety: string;
  tone: string;
  numerals: string;
  punctuation: string;
  gender_policy: string;
  default_gender: string;
}

export interface QaThresholds {
  length_ratio_min: number;
  length_ratio_max: number;
  min_length_chars: number;
  inconsistency_min_chars: number;
  allow_bidi_controls: boolean;
  require_arabic_plural_categories: boolean;
  icu_enabled: boolean;
}

export interface RuleBreakdown {
  title: string;
  severity: string;
  category: string;
  open: number;
  dismissed: number;
}

export interface QaSummary {
  checked_segments: number;
  skipped_locked_segments: number;
  total_issues: number;
  open_issues: number;
  dismissed_issues: number;
  open_errors: number;
  open_warnings: number;
  open_info: number;
  dismissed_errors: number;
  dismissed_warnings: number;
  dismissed_info: number;
  by_rule: Record<string, RuleBreakdown>;
}

export interface QaIssue {
  segment_db_id: number;
  ordinal: number;
  unit_id: string;
  segment_id: string;
  rule_id: string;
  rule_title: string;
  category: string;
  severity: string;
  message: string;
  details: Record<string, unknown>;
  fingerprint: string;
  dismissed: boolean;
  dismiss_reason: string | null;
  dismissed_at: string | null;
}

export interface IssueCounts {
  open: number;
  open_errors: number;
  open_warnings: number;
  dismissed: number;
}

export interface SegmentVersion {
  version_no: number;
  author: string;
  action: string;
  target_text: string;
  target_tokens: Token[];
  created_at: string;
}

export interface SegmentSummary {
  id: number;
  document_id: number;
  ordinal: number;
  unit_ordinal: number;
  unit_id: string;
  segment_id: string;
  segment_key: string;
  editable: boolean;
  locked: boolean;
  vendor_status: string | null;
  source_locale: string | null;
  target_locale: string | null;
  source_text: string;
  target_text: string;
  status: string;
  current_version_no: number;
  approved_version_no: number | null;
  approved_at: string | null;
  approved_by: string | null;
  created_at: string;
  updated_at: string;
  issues: QaIssue[];
  issue_counts: IssueCounts;
}

export interface SegmentDetail extends SegmentSummary {
  source_tokens: Token[];
  target_tokens: Token[];
  versions: SegmentVersion[];
  qa_summary: QaSummary;
}

export interface DocumentSummary {
  id: number;
  project_id: number;
  filename: string;
  format_label: string;
  vendor: string;
  xliff_version: string;
  root_version: string | null;
  source_locale: string | null;
  target_locale: string | null;
  datatype: string | null;
  original: string | null;
  sha256: string;
  byte_size: number;
  unit_count: number;
  locked_unit_count: number;
  segment_count: number;
  editable_segment_count: number;
  imported_at: string;
  imported_by: string;
  status_counts: Record<string, number>;
  editable_status_counts: Record<string, number>;
  qa_summary?: QaSummary;
}

export interface Project {
  id: number;
  name: string;
  source_locale: string;
  target_locale: string;
  client: string;
  domain: string;
  arabic_profile: ArabicProfile;
  qa_thresholds: QaThresholds;
  offline_locked: boolean;
  created_at: string;
  updated_at: string;
  document_count?: number;
  documents?: DocumentSummary[];
}

export interface SegmentListResponse {
  document_id: number;
  items: SegmentSummary[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
  scope: string;
  status: string | null;
  qa_filter: string;
  search: string;
  qa_summary: QaSummary;
}

export interface QaListResponse {
  items: QaIssue[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
  summary: QaSummary;
}

export interface ExportRecord {
  id: number;
  document_id: number;
  filename: string;
  sha256: string;
  byte_size: number;
  edited_segment_count: number;
  validation: Record<string, unknown>;
  created_by: string;
  created_at: string;
  download_url: string;
}

export interface ReportRecord {
  id: number;
  document_id: number;
  kind: string;
  filename: string;
  issue_count: number;
  created_by: string;
  created_at: string;
  download_url: string;
}

export interface AuditEntry {
  id: number;
  action: string;
  project_id: number | null;
  document_id: number | null;
  segment_id: number | null;
  actor: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface QaRuleMeta {
  id: string;
  title: string;
  description: string;
  severity: string;
  category: string;
}

export interface Meta {
  name: string;
  version: string;
  phase: number;
  offline_locked: boolean;
  features: Record<string, boolean>;
  statuses: string[];
  qa_filters: string[];
  scopes: string[];
  qa_rules: QaRuleMeta[];
  default_arabic_profile: ArabicProfile;
  default_qa_thresholds: QaThresholds;
  default_retrieval_settings?: RetrievalSettings;
  retrieval_settings?: RetrievalSettings;
  llm_settings?: LlmPublicSettings;
  supported_formats: string[];
  unsupported_formats: string[];
  max_upload_bytes: number;
  max_segment_chars: number;
  tag_policy: string;
}

// ---------------------------------------------------------------------------
// Translation memory / term base / style & reference documents

export interface TmUnit {
  id: number;
  project_id: number | null;
  client: string;
  domain: string;
  source_locale: string;
  target_locale: string;
  source_text: string;
  target_text: string;
  approved: boolean;
  origin: string;
  note: string;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface TmLookupItem extends TmUnit {
  match: 'exact' | 'fuzzy';
  score: number;
}

export interface TmUnitListResponse {
  items: TmUnit[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
  stats: { total_units: number; approved_units: number };
}

export interface TmImportResult {
  format: string;
  added: number;
  skipped: number;
  total: number;
  units: TmUnit[];
}

export interface TmLookupResponse {
  source_locale: string;
  target_locale: string;
  project_id: number | null;
  client: string;
  domain: string;
  min_score: number;
  exact: TmLookupItem[];
  fuzzy: TmLookupItem[];
  total_exact: number;
  total_fuzzy: number;
}

export interface TermEntry {
  id: number;
  project_id: number | null;
  client: string;
  domain: string;
  source_locale: string;
  target_locale: string;
  source_term: string;
  target_term: string;
  forbidden: boolean;
  approved: boolean;
  case_sensitive: boolean;
  note: string;
  created_at: string;
  updated_at: string;
}

export interface TermListResponse {
  items: TermEntry[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
  stats: { total_entries: number; approved_entries: number; forbidden_entries: number };
}

export interface TermImportResult {
  format: string;
  added: number;
  skipped: number;
  total: number;
  entries: TermEntry[];
}

export interface TermCheckItem {
  entry_id: number;
  source_term: string;
  target_term: string;
  required: boolean;
  in_source: boolean;
  in_target: boolean;
  missing: boolean;
  case_sensitive: boolean;
  note: string;
  project_id: number | null;
  client: string;
  domain: string;
  approved: boolean;
}

export interface ForbiddenCheckItem {
  entry_id: number;
  source_term: string;
  target_term: string;
  present_in_target: boolean;
  matched: string | null;
  case_sensitive: boolean;
  note: string;
  project_id: number | null;
  client: string;
  domain: string;
  approved: boolean;
}

export interface TermCheckResponse {
  source_locale: string;
  target_locale: string;
  project_id: number | null;
  client: string;
  domain: string;
  terms: TermCheckItem[];
  required: TermCheckItem[];
  missing: TermCheckItem[];
  forbidden: ForbiddenCheckItem[];
  used_forbidden: ForbiddenCheckItem[];
  summary: {
    applicable_terms: number;
    required: number;
    missing: number;
    forbidden: number;
    used_forbidden: number;
  };
}

export interface StyleSection {
  id: number;
  document_id: number;
  ordinal: number;
  heading: string;
  content: string;
  char_count: number;
  content_hash: string;
}

export interface StyleDocument {
  id: number;
  project_id: number | null;
  client: string;
  domain: string;
  kind: 'style' | 'reference' | string;
  title: string;
  filename: string;
  source_locale: string;
  target_locale: string;
  char_count: number;
  section_count: number;
  created_at: string;
  updated_at: string;
  sections?: StyleSection[];
}

// ---------------------------------------------------------------------------
// Retrieval / embeddings / index

export interface RetrievalSettings {
  embedding_provider: 'auto' | 'hash' | 'bge-m3' | string;
  embedding_model_path: string;
  max_examples: number;
  relevance_threshold: number;
  context_budget_chars: number;
  fuzzy_min_score: number;
  style_whole_max_chars: number;
  max_style_rules: number;
}

export interface BgeAvailability {
  model_path: string;
  path_exists: boolean;
  runtime_installed: boolean;
  available: boolean;
  reason: string;
}

export interface ActiveProviderInfo {
  name: string;
  model_id: string;
  dim: number;
  error?: string;
  [key: string]: unknown;
}

export interface StoredIndexInfo {
  embedding_model: string;
  provider: string;
  dim: number;
  item_counts: Record<string, number>;
  rebuild_count: number;
  last_rebuild_reason: string;
  previous_model: string;
  built_at: string | null;
}

export interface IndexStatus {
  configured_provider: string;
  embedding_model_path: string;
  bge_m3: BgeAvailability;
  active_provider: ActiveProviderInfo;
  db_counts: { tm_units: number; style_sections: number };
  index: StoredIndexInfo | null;
  needs_rebuild: boolean;
}

export interface RetrievalSettingsResponse {
  settings: RetrievalSettings;
  index: IndexStatus;
}

export interface RetrievalSettingsUpdateResponse {
  settings: RetrievalSettings;
  rebuilt: boolean;
  index: IndexStatus;
}

export interface RetrievalScopeFlags {
  project?: boolean;
  client?: boolean;
  domain?: boolean;
}

export interface RetrievalExample {
  unit_id: number;
  project_id: number | null;
  client: string;
  domain: string;
  source_text: string;
  target_text: string;
  approved: boolean;
  origin: string;
  updated_at: string;
  scope: RetrievalScopeFlags;
  exact: boolean;
  score: number;
  rank_score: number;
  fuzzy_score: number;
  fulltext_score: number;
  vector_score: number;
  matched_by: string[];
}

export interface RetrievalStyleSection {
  section_id: number;
  document_id: number;
  document_title: string;
  kind: string;
  heading: string;
  content: string;
  char_count: number;
  score: number;
  vector_score: number;
  lexical_score: number;
  standing: boolean;
  scope: RetrievalScopeFlags;
  ordinal: number;
}

export interface RetrievalNeighbor {
  segment_id: number;
  ordinal: number;
  relation: 'prev' | 'next';
  source_text: string;
  target_text: string;
  status: string;
  truncated: boolean;
}

export interface RetrievalTerms {
  required: TermCheckItem[];
  forbidden: ForbiddenCheckItem[];
  other: TermCheckItem[];
  summary: TermCheckResponse['summary'];
}

export interface RetrievalPayload {
  format: string;
  segment_id: number;
  segment_version: number;
  document_id: number;
  project_id: number;
  source_locale: string;
  target_locale: string;
  query: {
    project_id: number;
    client: string;
    domain: string;
    source_locale: string;
    target_locale: string;
  };
  embedding_model: string;
  provider: string;
  relevance_threshold: number;
  max_examples: number;
  max_style_rules: number;
  settings_digest: string;
  examples: RetrievalExample[];
  style_rules: RetrievalStyleSection[];
  reference_sections: RetrievalStyleSection[];
  terms: RetrievalTerms;
  neighbors: RetrievalNeighbor[];
  stats: Record<string, number>;
}

export interface SegmentRetrieval {
  id: number;
  segment_id: number;
  segment_version: number;
  embedding_model: string;
  tm_revision: number;
  style_revision: number;
  created_at: string;
  cached: boolean;
  retrieval: RetrievalPayload;
}

// ---------------------------------------------------------------------------
// Local AI settings and proposals

export interface LlmPublicSettings {
  base_url: string;
  model: string;
  model_path: string;
  timeout_seconds: number;
  api_key_set: boolean;
  loopback_only: boolean;
}

export interface LlmSettingsDefaults {
  base_url: string;
  model: string;
  model_path: string;
  timeout_seconds: number;
}

export interface AiSettingsResponse {
  settings: LlmPublicSettings;
  defaults?: LlmSettingsDefaults;
}

export interface AiStatus {
  connected: boolean;
  status: 'connected' | 'disconnected' | string;
  base_url: string;
  model: string;
  model_available: boolean;
  models: string[];
  latency_ms: number;
  error: string | null;
  checked_at: string;
  http_status?: number;
}

export interface AiChatMessage {
  role: 'user' | 'assistant';
  content: string;
}

export interface AiChatUsage {
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  total_tokens?: number | null;
}

export interface AiChatResponse {
  message: AiChatMessage;
  model: string;
  usage: AiChatUsage | null;
  latency_ms: number;
}

export interface PromptMeta {
  prompt_version?: string;
  prompt_chars?: number;
  prompt_hash?: string;
  budget_used_chars?: number;
  context_budget_chars?: number;
  trimmed?: boolean;
  examples_included?: number;
  examples_omitted?: number;
  example_ids?: number[];
  style_included?: number;
  style_omitted?: number;
  style_section_ids?: number[];
  references_included?: number;
  references_omitted?: number;
  reference_section_ids?: number[];
  neighbors_included?: number;
  neighbors_omitted?: number;
  terms_required?: number[];
  terms_forbidden?: number[];
  markers?: number[];
  embedding_model?: string;
  source_chars?: number;
  user_chars?: number;
  llm_model?: string;
  usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number } | null;
  latency_ms?: number;
  retrieval_id?: number;
  retrieval_examples?: number;
  output_format?: string;
  applicable?: boolean;
  invalid_reason?: string | null;
  [key: string]: unknown;
}

export interface AiProposal {
  id: number;
  document_id: number;
  segment_id: number;
  base_version: number;
  kind: string;
  provider: string;
  model: string;
  proposed_text: string;
  target_tokens: Token[] | null;
  applicable: boolean;
  invalid_reason: string | null;
  status: 'pending' | 'accepted' | 'rejected' | string;
  qa_issues: QaIssue[];
  qa_summary: QaSummary;
  prompt_meta: PromptMeta;
  retrieval_id: number | null;
  accepted_version_no: number | null;
  decided_at: string | null;
  created_at: string;
  updated_at: string;
  stale?: boolean;
}

export interface ProposalListResponse {
  items: AiProposal[];
  segment_id: number;
  current_version_no: number;
}

export interface ProposalAcceptResponse {
  proposal: AiProposal;
  segment: SegmentDetail;
  changed: boolean;
}
