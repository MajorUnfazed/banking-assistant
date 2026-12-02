import { FormEvent, useEffect, useState } from "react";
import { Landmark, Lock, ShieldCheck, ArrowRight } from "lucide-react";
import { getHealth, login } from "../api";
import type { LoginResponse } from "../types";

interface LoginScreenProps {
  onLoginSuccess: (data: LoginResponse) => void;
}

const DEMO_USERS = [
  {
    cif: "CIF10001",
    name: "Aarav Menon",
    email: "aarav@sandbox.bank",
    segment: "Retail",
    badgeClass: "",
    summary: "2 USD accounts (ACC-A1, ACC-A2) · Cashback Credit •••• 4242",
  },
  {
    cif: "CIF10002",
    name: "Priya Nair",
    email: "priya@sandbox.bank",
    segment: "Premier",
    badgeClass: "premier",
    summary: "1 USD account (ACC-P1) · Premier Credit •••• 8811 · Platinum Debit •••• 7721",
  },
  {
    cif: "CIF10003",
    name: "Rohan Verma",
    email: "rohan@sandbox.bank",
    segment: "Retail",
    badgeClass: "",
    summary: "1 EUR account (ACC-R1) · Classic Debit •••• 3109",
  },
  {
    cif: "CIF10004",
    name: "Meera Iyer",
    email: "meera@sandbox.bank",
    segment: "Senior Citizen",
    badgeClass: "senior",
    summary: "1 USD Savings (ACC-S1) · Gold Debit •••• 6120 · +0.50% Senior FD & Doorstep",
  },
  {
    cif: "CIF10005",
    name: "Vikram Rao",
    email: "vikram@sandbox.bank",
    segment: "Corporate Salary",
    badgeClass: "salary",
    summary: "1 USD Current (ACC-V1) · Gold Credit •••• 5509 · Gold Debit •••• 3390 · $0 MAB",
  },
  {
    cif: "CIF10006",
    name: "Ananya Kapoor",
    email: "ananya@sandbox.bank",
    segment: "NRI",
    badgeClass: "nri",
    summary: "1 USD NRE Savings (ACC-N1) · Platinum Debit •••• 9412 · 0% Forex & Repatriable",
  },
];

export function LoginScreen({ onLoginSuccess }: LoginScreenProps) {
  const [identifier, setIdentifier] = useState("CIF10001");
  const [password, setPassword] = useState("demo123");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [backendReady, setBackendReady] = useState<boolean>(true);

  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;

    async function checkBackend() {
      try {
        await getHealth();
        if (!cancelled) {
          setBackendReady(true);
        }
      } catch {
        if (!cancelled) {
          setBackendReady(false);
          timer = window.setTimeout(() => {
            void checkBackend();
          }, 1500);
        }
      }
    }

    void checkBackend();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, []);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const resp = await login(identifier.trim(), password);
      onLoginSuccess(resp);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setLoading(false);
    }
  }

  async function handleQuickLogin(cif: string) {
    setIdentifier(cif);
    setPassword("demo123");
    setError(null);
    setLoading(true);
    try {
      const resp = await login(cif, "demo123");
      onLoginSuccess(resp);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="login-shell">
      <div className="login-grid">
        <section className="panel-card">
          <div className="sandbox-pill">
            <ShieldCheck size={13} />
            Educational Sandbox · Synthetic Data Only
          </div>

          <div className="brand-row">
            <div className="brand-mark">
              <Landmark size={20} />
            </div>
            <div>
              <div className="brand-title">Horizon Sandbox Bank</div>
              <div className="brand-subtitle">
                Intelligent Conversational Banking Portal (RAG + FastMCP 4)
              </div>
            </div>
          </div>

          {!backendReady && (
            <div className="callout-banner warn" style={{ marginBottom: 14 }}>
              <span>
                Connecting to local FastAPI backend on port 8000 (initializing SQLite, Chroma, and
                FastMCP 4 servers)... Sign-in will enable automatically once ready.
              </span>
            </div>
          )}

          {error && <div className="error-banner">{error}</div>}

          <form onSubmit={handleSubmit}>
            <div className="form-group">
              <label className="form-label" htmlFor="identifier">
                Customer CIF Number or Email
              </label>
              <input
                id="identifier"
                className="form-input mono"
                type="text"
                value={identifier}
                onChange={(e) => setIdentifier(e.target.value)}
                placeholder="e.g. CIF10001 or aarav@sandbox.bank"
                required
                autoComplete="username"
              />
            </div>

            <div className="form-group">
              <label className="form-label" htmlFor="password">
                Password
              </label>
              <input
                id="password"
                className="form-input"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Enter sandbox password"
                required
                autoComplete="current-password"
              />
            </div>

            <button className="btn-primary" type="submit" disabled={loading || !backendReady}>
              <Lock size={15} />
              {!backendReady
                ? "Waiting for Backend..."
                : loading
                  ? "Signing in..."
                  : "Sign in to Authenticated Session"}
              <ArrowRight size={15} />
            </button>
          </form>

          <div className="security-footnote">
            <ShieldCheck size={16} style={{ flexShrink: 0, marginTop: 2 }} />
            <span>
              Zero-trust isolation enforced: sessions bind strictly to your signed HS256 CIF
              token. Account MCP tools verify out-of-band JWT claims server-side and reject any
              cross-customer requests.
            </span>
          </div>
        </section>

        <aside className="panel-card">
          <div className="section-label" style={{ marginBottom: 12 }}>
            <span>Quick Sandbox Demo Switcher</span>
            <span className="mono">Pass: demo123</span>
          </div>
          <p style={{ fontSize: 12, color: "var(--text-secondary)", marginBottom: 14 }}>
            Select any synthetic customer below to launch an isolated session and verify strict
            account &amp; chat-history boundaries across CIFs.
          </p>

          {DEMO_USERS.map((user) => (
            <button
              key={user.cif}
              type="button"
              className="demo-card"
              disabled={loading || !backendReady}
              onClick={() => handleQuickLogin(user.cif)}
            >
              <div className="demo-card-top">
                <span className="demo-name">
                  {user.name} · <span className="mono">{user.cif}</span>
                </span>
                <span className={`segment-tag ${user.badgeClass}`}>
                  {user.segment}
                </span>
              </div>
              <div className="demo-meta">{user.email}</div>
              <div className="demo-meta" style={{ marginTop: 3, color: "var(--text-muted)" }}>
                {user.summary}
              </div>
            </button>
          ))}
        </aside>
      </div>
    </div>
  );
}
