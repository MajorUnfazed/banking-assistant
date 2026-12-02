import type {
  ChatHistoryResponse,
  ChatResponse,
  FxModeResponse,
  HealthResponse,
  LoginResponse,
  MeResponse,
} from "./types";

const API_BASE = "";

async function requestJson<T>(
  path: string,
  options: RequestInit = {},
  token?: string | null
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string> | undefined),
  };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });

  if (!res.ok) {
    let detail = "";
    try {
      const body = (await res.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // Non-JSON error (e.g. Vite proxy ECONNREFUSED while backend is starting)
    }
    if (!detail) {
      detail =
        res.status >= 500
          ? "Backend API is starting up or unreachable on port 8000 (HTTP 500). Please wait a few seconds and try again."
          : `Request failed with status ${res.status}`;
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export function login(identifier: string, password: string): Promise<LoginResponse> {
  return requestJson<LoginResponse>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ identifier, password }),
  });
}

export function getMe(token: string): Promise<MeResponse> {
  return requestJson<MeResponse>("/api/auth/me", { method: "GET" }, token);
}

export function logout(token: string): Promise<{ status: string }> {
  return requestJson<{ status: string }>("/api/auth/logout", { method: "POST" }, token);
}

export function getChatHistory(
  token: string,
  sessionId?: string | null
): Promise<ChatHistoryResponse> {
  const query = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  return requestJson<ChatHistoryResponse>(`/api/chat/history${query}`, { method: "GET" }, token);
}

export function sendChatMessage(
  token: string,
  message: string,
  sessionId?: string | null
): Promise<ChatResponse> {
  return requestJson<ChatResponse>(
    "/api/chat",
    {
      method: "POST",
      body: JSON.stringify({ message, session_id: sessionId || undefined }),
    },
    token
  );
}

export function getHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/health", { method: "GET" });
}

export function getFxMode(token: string, adminKey?: string): Promise<FxModeResponse> {
  const headers: Record<string, string> = adminKey ? { "X-Admin-Key": adminKey } : {};
  return requestJson<FxModeResponse>("/api/admin/fx-mode", { method: "GET", headers }, token);
}

export function setFxMode(
  token: string,
  simulateStale: boolean,
  simulateOutage: boolean,
  adminKey?: string
): Promise<FxModeResponse> {
  const headers: Record<string, string> = adminKey ? { "X-Admin-Key": adminKey } : {};
  return requestJson<FxModeResponse>(
    "/api/admin/fx-mode",
    {
      method: "POST",
      headers,
      body: JSON.stringify({
        simulate_stale: simulateStale,
        simulate_outage: simulateOutage,
      }),
    },
    token
  );
}
