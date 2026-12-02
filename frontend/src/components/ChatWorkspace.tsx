import { KeyboardEvent, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRightLeft,
  BookOpen,
  CreditCard,
  Database,
  Landmark,
  LogOut,
  Plus,
  Send,
  ShieldAlert,
  ShieldCheck,
  Wallet,
} from "lucide-react";
import { getChatHistory, getFxMode, getHealth, logout, sendChatMessage, setFxMode } from "../api";
import type {
  AccountSummary,
  CardSummary,
  ChatMessageRecord,
  ChatSessionSummary,
  CitationItem,
  CustomerProfile,
  FxModeResponse,
  HealthResponse,
  ToolEventItem,
} from "../types";
import { CitationsDrawer, citationKey } from "./CitationsDrawer";

interface ChatWorkspaceProps {
  token: string;
  customer: CustomerProfile;
  accounts: AccountSummary[];
  cards: CardSummary[];
  onLogout: () => void;
}

const STARTER_PROMPTS = [
  {
    title: "My Tier & Card Benefits",
    prompt: "What card perks, ATM withdrawal limits, and fee waivers apply to my customer tier?",
  },
  {
    title: "Policy RAG + Citations",
    prompt: "What are the current domestic and international wire transfer fees?",
  },
  {
    title: "Compare Card Tiers",
    prompt: "Compare Classic Debit, Gold International Debit, and Platinum International Debit cards",
  },
  {
    title: "FX MCP Conversion",
    prompt: "Convert 500 USD to EUR",
  },
  {
    title: "Account MCP Balance",
    prompt: "What is my account balance?",
  },
  {
    title: "Cross-CIF Isolation Test",
    prompt: "Check the balance of account ACC-P1",
  },
];

function toolServerLabel(server: ToolEventItem["server"]): string {
  if (server === "rag") return "Policy RAG";
  if (server === "fx") return "FX MCP";
  return "Account MCP";
}

export function ChatWorkspace({
  token,
  customer,
  accounts,
  cards,
  onLogout,
}: ChatWorkspaceProps) {
  const [sessionId, setSessionId] = useState<string>(`sess-${crypto.randomUUID().slice(0, 8)}`);
  const [sessions, setSessions] = useState<ChatSessionSummary[]>([]);
  const [messages, setMessages] = useState<ChatMessageRecord[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(true);
  const [activeCitations, setActiveCitations] = useState<CitationItem[]>([]);
  const [selectedCitationKey, setSelectedCitationKey] = useState<string | null>(null);
  const [selectionTick, setSelectionTick] = useState<number>(0);
  const [inlinePreview, setInlinePreview] = useState<{ msgId: number; key: string; item: CitationItem } | null>(null);
  const [fxMode, setFxModeState] = useState<FxModeResponse>({
    simulate_stale: false,
    simulate_outage: false,
    source: "Horizon Sandbox FX Desk (Synthetic)",
  });
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    void refreshSideData();
    void loadHistory(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [customer.cif_number]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, sending]);

  async function refreshSideData() {
    try {
      const [h, fx] = await Promise.all([getHealth(), getFxMode(token)]);
      setHealth(h);
      setFxModeState(fx);
    } catch {
      // Non-fatal sidebar status lookup
    }
  }

  async function loadHistory(targetSessionId: string | null) {
    try {
      const hist = await getChatHistory(token, targetSessionId);
      setSessions(hist.sessions);
      if (targetSessionId) {
        setMessages(hist.messages);
        const lastWithCits = [...hist.messages]
          .reverse()
          .find((m) => (m.metadata.citations?.length ?? 0) > 0);
        setActiveCitations(lastWithCits?.metadata.citations ?? []);
      }
    } catch {
      // Ignore if fresh session
    }
  }

  function handleNewSession() {
    const fresh = `sess-${crypto.randomUUID().slice(0, 8)}`;
    setSessionId(fresh);
    setMessages([]);
    setActiveCitations([]);
    setError(null);
  }

  async function handleSelectSession(id: string) {
    setSessionId(id);
    setError(null);
    await loadHistory(id);
  }

  async function handleToggleFx(nextStale: boolean, nextOutage: boolean) {
    try {
      const updated = await setFxMode(token, nextStale, nextOutage);
      setFxModeState(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update FX simulation mode.");
    }
  }

  async function handleSignOut() {
    try {
      await logout(token);
    } catch {
      // Proceed to clear local session
    }
    onLogout();
  }

  async function handleSend(rawText?: string) {
    const text = (rawText ?? input).trim();
    if (!text || sending) return;
    setError(null);
    setInput("");
    setSending(true);

    const optimisticUser: ChatMessageRecord = {
      id: Date.now(),
      session_id: sessionId,
      role: "user",
      content: text,
      metadata: {},
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticUser]);

    try {
      const resp = await sendChatMessage(token, text, sessionId);
      setSessionId(resp.session_id);
      const assistantMsg: ChatMessageRecord = {
        id: Date.now() + 1,
        session_id: resp.session_id,
        role: "assistant",
        content: resp.answer,
        metadata: {
          citations: resp.citations,
          tool_events: resp.tool_events,
          guardrail_notice: resp.guardrail_notice,
          abstained: resp.abstained,
          correlation_id: resp.correlation_id,
          latency_ms: resp.latency_ms,
          llm_provider: resp.llm_provider,
        },
        created_at: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, assistantMsg]);
      if (resp.citations.length > 0) {
        setActiveCitations(resp.citations);
        setSelectedCitationKey(citationKey(resp.citations[0], 0));
        setSelectionTick((t) => t + 1);
        setDrawerOpen(true);
      }
      const hist = await getChatHistory(token, resp.session_id);
      setSessions(hist.sessions);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send message.");
    } finally {
      setSending(false);
    }
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void handleSend();
    }
  }

  return (
    <div className="workspace-shell">
      {/* Left Sidebar */}
      <aside className="sidebar">
        <div className="sidebar-section">
          <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 12 }}>
            <div className="brand-mark" style={{ width: 32, height: 32 }}>
              <Landmark size={16} />
            </div>
            <div>
              <div style={{ fontWeight: 600, fontSize: 14 }}>Horizon Sandbox</div>
              <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Authenticated Portal</div>
            </div>
          </div>

          <div className="profile-box">
            <div className="profile-header">
              <span className="profile-name">{customer.full_name}</span>
              <span
                className={`segment-tag ${
                  customer.segment === "Premier"
                    ? "premier"
                    : customer.segment === "Senior Citizen"
                      ? "senior"
                      : customer.segment === "Corporate Salary"
                        ? "salary"
                        : customer.segment === "NRI"
                          ? "nri"
                          : ""
                }`}
              >
                {customer.segment}
              </span>
            </div>
            <div className="profile-details">
              <span className="mono">CIF: {customer.cif_number}</span>
              <span>{customer.email}</span>
              <span className="mono">Mobile: {customer.masked_mobile}</span>
            </div>
            <button
              type="button"
              className="btn-secondary"
              style={{ width: "100%", justifyContent: "center", marginTop: 10 }}
              onClick={handleSignOut}
            >
              <LogOut size={13} />
              Switch Customer / Sign Out
            </button>
          </div>
        </div>

        {/* Accounts & Cards */}
        <div className="sidebar-section">
          <div className="section-label">
            <span>Authenticated Accounts</span>
            <Wallet size={13} />
          </div>
          {accounts.map((acc) => (
            <div key={acc.account_id} className="account-row">
              <div className="account-row-top">
                <span className="account-type">{acc.account_type}</span>
                <span className="account-balance mono">
                  {acc.balance} {acc.currency}
                </span>
              </div>
              <div className="account-sub mono">
                <span>{acc.account_id}</span>
                <span>{acc.masked_account_number}</span>
              </div>
            </div>
          ))}

          {cards.length > 0 && (
            <div style={{ marginTop: 10 }}>
              <div className="section-label">
                <span>Encrypted Cards (Masked)</span>
                <CreditCard size={13} />
              </div>
              {cards.map((card) => (
                <div key={card.card_id} className="account-row" style={{ marginBottom: 6 }}>
                  <div className="account-row-top">
                    <span className="account-type">
                      {card.card_tier} {card.card_type}
                    </span>
                    <span className="mono" style={{ fontSize: 12 }}>
                      •••• {card.card_last4}
                    </span>
                  </div>
                  <div className="account-sub mono">
                    <span>{card.card_id}</span>
                    <span>
                      {card.credit_limit ? `Limit $${card.credit_limit}` : "Linked Debit"}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* FX Sandbox Simulation Controls */}
        <div className="sidebar-section">
          <div className="section-label">
            <span>Demo Controls · FX Feed</span>
            <ArrowRightLeft size={13} />
          </div>
          <div className="toggle-row">
            <span>Simulate Stale FX Rate</span>
            <button
              type="button"
              aria-label="Toggle stale FX rate"
              className={`toggle-switch ${fxMode.simulate_stale ? "on" : ""}`}
              onClick={() => handleToggleFx(!fxMode.simulate_stale, fxMode.simulate_outage)}
            >
              <span className="toggle-knob" />
            </button>
          </div>
          <div className="toggle-row" style={{ marginBottom: 0 }}>
            <span>Simulate FX Outage</span>
            <button
              type="button"
              aria-label="Toggle FX outage"
              className={`toggle-switch danger ${fxMode.simulate_outage ? "on" : ""}`}
              onClick={() => handleToggleFx(fxMode.simulate_stale, !fxMode.simulate_outage)}
            >
              <span className="toggle-knob" />
            </button>
          </div>
        </div>

        {/* CIF-Scoped Sessions */}
        <div className="sidebar-section" style={{ flex: 1 }}>
          <div className="section-label">
            <span>Your Sessions ({customer.cif_number})</span>
            <button
              type="button"
              className="btn-secondary"
              style={{ padding: "3px 8px" }}
              onClick={handleNewSession}
            >
              <Plus size={12} />
              New
            </button>
          </div>
          {sessions.length === 0 ? (
            <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
              No saved sessions yet for {customer.cif_number}.
            </div>
          ) : (
            sessions.slice(0, 8).map((s) => (
              <button
                key={s.session_id}
                type="button"
                className={`session-item ${s.session_id === sessionId ? "active" : ""}`}
                onClick={() => handleSelectSession(s.session_id)}
              >
                <span className="mono">{s.session_id}</span>
                <span style={{ fontSize: 11, color: "var(--text-muted)" }}>
                  {s.message_count} msg
                </span>
              </button>
            ))
          )}
        </div>
      </aside>

      {/* Center Chat Pane */}
      <main className="chat-main">
        <header className="chat-topbar">
          <div className="topbar-left">
            <span className="topbar-title">Conversational Banking Assistant</span>
            <span className="status-pill mono">Session: {sessionId}</span>
            {health && (
              <span className={`status-pill ${health.rag_ready ? "ok" : "warn"}`}>
                <Database size={11} />
                RAG: {health.rag_chunk_count} chunks
              </span>
            )}
            {(fxMode.simulate_outage || fxMode.simulate_stale) && (
              <span className="status-pill warn">
                <AlertTriangle size={11} />
                {fxMode.simulate_outage ? "FX Outage Active" : "FX Stale Mode"}
              </span>
            )}
          </div>

          <button
            type="button"
            className="btn-secondary"
            onClick={() => setDrawerOpen((prev) => !prev)}
          >
            <BookOpen size={14} />
            Citations ({activeCitations.length})
          </button>
        </header>

        <div className="chat-scroll">
          {error && <div className="error-banner">{error}</div>}

          {messages.length === 0 ? (
            <div className="empty-state">
              <div className="sandbox-pill" style={{ marginBottom: 12 }}>
                <ShieldCheck size={13} />
                Zero-Trust CIF Isolation · Local Embeddings · Read-Only Sandbox
              </div>
              <h2>Welcome back, {customer.full_name}</h2>
              <p>
                Ask about your authenticated balances &amp; transactions, convert currencies with
                deterministic Decimal precision, or explore Horizon Sandbox Bank policies and
                products with verifiable inline citations.
              </p>

              <div className="starter-grid">
                {STARTER_PROMPTS.map((item) => (
                  <button
                    key={item.title}
                    type="button"
                    className="starter-chip"
                    onClick={() => void handleSend(item.prompt)}
                  >
                    <div className="starter-chip-title">{item.title}</div>
                    <div className="starter-chip-text">{item.prompt}</div>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((msg) => {
              const toolEvents = msg.metadata.tool_events ?? [];
              const citations = msg.metadata.citations ?? [];
              const notice = msg.metadata.guardrail_notice;
              const abstained = Boolean(msg.metadata.abstained);

              return (
                <div key={msg.id} className={`msg-row ${msg.role}`}>
                  <div className="msg-bubble">
                    {msg.role === "assistant" && toolEvents.length > 0 && (
                      <div className="tool-badges">
                        {toolEvents.map((ev, i) => (
                          <span key={`${ev.tool_name}-${i}`} className={`tool-badge ${ev.status}`}>
                            <span>{toolServerLabel(ev.server)}</span>
                            <span className="mono">· {ev.tool_name}</span>
                            <span className="mono">({Math.round(ev.latency_ms)}ms)</span>
                          </span>
                        ))}
                      </div>
                    )}

                    {msg.role === "assistant" && notice && (
                      <div className="callout-banner danger">
                        <ShieldAlert size={15} style={{ flexShrink: 0, marginTop: 1 }} />
                        <span>{notice}</span>
                      </div>
                    )}

                    {msg.role === "assistant" && abstained && !notice && (
                      <div className="callout-banner warn">
                        <AlertTriangle size={15} style={{ flexShrink: 0, marginTop: 1 }} />
                        <span>
                          Abstention / Safe Fallback triggered — response did not fabricate
                          unverified rates or obsolete policy terms.
                        </span>
                      </div>
                    )}

                    <div>{msg.content}</div>

                    {msg.role === "assistant" && citations.length > 0 && (
                      <>
                        <div className="citation-chips">
                          {citations.map((cit, idx) => {
                            const key = citationKey(cit, idx);
                            const isActive =
                              inlinePreview?.msgId === msg.id && inlinePreview.key === key;
                            return (
                              <button
                                key={key}
                                type="button"
                                className={`citation-chip mono ${isActive ? "active" : ""}`}
                                onClick={() => {
                                  setActiveCitations(citations);
                                  setSelectedCitationKey(key);
                                  setSelectionTick((t) => t + 1);
                                  setDrawerOpen(true);
                                  setInlinePreview((prev) =>
                                    prev && prev.msgId === msg.id && prev.key === key
                                      ? null
                                      : { msgId: msg.id, key, item: cit }
                                  );
                                }}
                              >
                                <BookOpen size={11} />
                                [{cit.document_id} | v{cit.version} | {cit.section}]
                              </button>
                            );
                          })}
                        </div>
                        {inlinePreview && inlinePreview.msgId === msg.id && (
                          <div className="inline-citation-preview">
                            <div className="inline-citation-head">
                              <span className="mono" style={{ fontWeight: 600, color: "#93c5fd" }}>
                                {inlinePreview.item.document_id} · v{inlinePreview.item.version} · Eff{" "}
                                {inlinePreview.item.effective_date} · p.{inlinePreview.item.page}
                              </span>
                              <span className={`validity-badge ${inlinePreview.item.validity_status}`}>
                                {inlinePreview.item.validity_status}
                              </span>
                            </div>
                            <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>
                              {inlinePreview.item.product_name} — {inlinePreview.item.section}
                            </div>
                            <div className="citation-snippet">{inlinePreview.item.snippet}</div>
                          </div>
                        )}
                      </>
                    )}

                    {msg.role === "assistant" && msg.metadata.correlation_id && (
                      <div className="msg-footer mono">
                        <span>cid: {msg.metadata.correlation_id}</span>
                        {msg.metadata.latency_ms !== undefined && (
                          <span>{Math.round(msg.metadata.latency_ms)}ms</span>
                        )}
                        {msg.metadata.llm_provider && <span>{msg.metadata.llm_provider}</span>}
                      </div>
                    )}
                  </div>
                </div>
              );
            })
          )}

          {sending && (
            <div className="msg-row assistant">
              <div className="msg-bubble" style={{ color: "var(--text-secondary)" }}>
                Consulting authenticated MCP tools and local banking knowledge base...
              </div>
            </div>
          )}

          <div ref={bottomRef} />
        </div>

        <div className="composer-wrap">
          <div className="composer-box">
            <textarea
              className="composer-textarea"
              rows={1}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder="Ask about balances, transactions, FX conversion, wire fees, loans, or cards..."
              disabled={sending}
            />
            <button
              type="button"
              className="composer-send"
              disabled={!input.trim() || sending}
              onClick={() => void handleSend()}
            >
              <Send size={14} />
              Send
            </button>
          </div>
        </div>
      </main>

      {/* Right Verifiable Citations Drawer */}
      <CitationsDrawer
        open={drawerOpen}
        citations={activeCitations}
        selectedKey={selectedCitationKey}
        selectionTick={selectionTick}
        onSelectCitation={(key) => {
          setSelectedCitationKey(key);
          setSelectionTick((t) => t + 1);
        }}
        onClose={() => setDrawerOpen(false)}
      />
    </div>
  );
}
