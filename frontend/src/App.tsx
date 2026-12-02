import { useEffect, useState } from "react";
import { getMe } from "./api";
import { ChatWorkspace } from "./components/ChatWorkspace";
import { LoginScreen } from "./components/LoginScreen";
import type { AccountSummary, CardSummary, CustomerProfile, LoginResponse } from "./types";

const TOKEN_STORAGE_KEY = "horizon_sandbox_jwt";

interface AuthState {
  token: string;
  customer: CustomerProfile;
  accounts: AccountSummary[];
  cards: CardSummary[];
}

export function App() {
  const [auth, setAuth] = useState<AuthState | null>(null);
  const [booting, setBooting] = useState(true);

  useEffect(() => {
    const saved = sessionStorage.getItem(TOKEN_STORAGE_KEY);
    if (!saved) {
      setBooting(false);
      return;
    }
    getMe(saved)
      .then((me) => {
        setAuth({
          token: saved,
          customer: me.customer,
          accounts: me.accounts,
          cards: me.cards,
        });
      })
      .catch(() => {
        sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      })
      .finally(() => setBooting(false));
  }, []);

  function handleLoginSuccess(data: LoginResponse) {
    sessionStorage.setItem(TOKEN_STORAGE_KEY, data.access_token);
    setAuth({
      token: data.access_token,
      customer: data.customer,
      accounts: data.accounts,
      cards: data.cards,
    });
  }

  function handleLogout() {
    sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    setAuth(null);
  }

  if (booting) {
    return (
      <div className="login-shell" style={{ color: "var(--text-secondary)" }}>
        Initializing Horizon Sandbox Portal...
      </div>
    );
  }

  if (!auth) {
    return <LoginScreen onLoginSuccess={handleLoginSuccess} />;
  }

  return (
    <ChatWorkspace
      token={auth.token}
      customer={auth.customer}
      accounts={auth.accounts}
      cards={auth.cards}
      onLogout={handleLogout}
    />
  );
}
