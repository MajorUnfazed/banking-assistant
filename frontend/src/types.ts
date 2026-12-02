export interface CustomerProfile {
  cif_number: string;
  full_name: string;
  email: string;
  masked_mobile: string;
  segment: string;
}

export interface AccountSummary {
  account_id: string;
  masked_account_number: string;
  account_type: string;
  currency: string;
  balance: string;
  status: string;
}

export interface CardSummary {
  card_id: string;
  card_type: string;
  card_tier: string;
  card_last4: string;
  masked_card_number: string;
  credit_limit: string | null;
  status: string;
}

export interface LoginResponse {
  access_token: string;
  token_type: "bearer";
  customer: CustomerProfile;
  accounts: AccountSummary[];
  cards: CardSummary[];
}

export interface MeResponse {
  customer: CustomerProfile;
  accounts: AccountSummary[];
  cards: CardSummary[];
}

export interface CitationItem {
  document_id: string;
  source: string;
  version: string;
  effective_date: string;
  validity_status: string;
  section: string;
  page: number | null;
  product_name: string;
  product_category: string;
  segment: string;
  score: number;
  citation: string;
  snippet: string;
}

export interface ToolEventItem {
  tool_name: string;
  server: "rag" | "fx" | "account";
  status: "ok" | "stale" | "denied" | "error";
  latency_ms: number;
  summary: string;
}

export interface ChatResponse {
  session_id: string;
  answer: string;
  citations: CitationItem[];
  tool_events: ToolEventItem[];
  guardrail_notice: string | null;
  abstained: boolean;
  correlation_id: string;
  latency_ms: number;
  llm_provider: string;
}

export interface ChatMessageMetadata {
  citations?: CitationItem[];
  tool_events?: ToolEventItem[];
  guardrail_notice?: string | null;
  abstained?: boolean;
  correlation_id?: string;
  latency_ms?: number;
  llm_provider?: string;
}

export interface ChatMessageRecord {
  id: number;
  session_id: string;
  role: "user" | "assistant";
  content: string;
  metadata: ChatMessageMetadata;
  created_at: string;
}

export interface ChatSessionSummary {
  session_id: string;
  message_count: number;
  started_at: string;
  last_activity_at: string;
}

export interface ChatHistoryResponse {
  cif_number: string;
  session_id: string | null;
  sessions: ChatSessionSummary[];
  messages: ChatMessageRecord[];
}

export interface FxModeResponse {
  simulate_stale: boolean;
  simulate_outage: boolean;
  source: string;
}

export interface HealthResponse {
  status: "ok" | "degraded";
  database_ready: boolean;
  rag_ready: boolean;
  rag_chunk_count: number;
  fx_simulate_stale: boolean;
  fx_simulate_outage: boolean;
  llm_model: string;
  llm_fallback_model: string;
  llm_configured: boolean;
}
