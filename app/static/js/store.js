// Data layer: thin client for the Azimuth REST API (see app/auth.py and
// app/conversations.py). The session lives in an HttpOnly cookie the browser
// sends automatically; nothing sensitive is kept in localStorage.

const KEY_PREFS = "azimuth.prefs";

export class ApiError extends Error {
  constructor(message, { status = 0, code = null } = {}) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function errorFrom(res) {
  let detail = null;
  try { detail = (await res.json()).detail; } catch { /* non-JSON error body */ }
  const message = typeof detail === "string" ? detail
    : detail?.message || (res.status >= 500 ? "The server had a problem. Try again." : `Request failed (${res.status}).`);
  return new ApiError(message, { status: res.status, code: detail?.code ?? null });
}

export function createStore({ fetch: fetchImpl = globalThis.fetch?.bind(globalThis),
                              storage = globalThis.localStorage, crypto = globalThis.crypto,
                              onUnauthorized = () => {} } = {}) {
  async function api(method, path, body) {
    let res;
    try {
      res = await fetchImpl(path, {
        method,
        credentials: "same-origin",
        headers: body === undefined ? {} : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new ApiError("Can't reach the server. Check your connection.", { status: 0, code: "network" });
    }
    if (!res.ok) {
      const err = await errorFrom(res);
      if (res.status === 401 && !path.startsWith("/api/auth/")) onUnauthorized();
      throw err;
    }
    return res.status === 204 ? null : res.json();
  }

  const enc = encodeURIComponent;

  // ---------- auth ----------

  const auth = {
    signup: ({ email, displayName, password }) => api("POST", "/api/auth/signup", { email, displayName, password }),
    login: ({ email, password }) => api("POST", "/api/auth/login", { email, password }),
    logout: () => api("POST", "/api/auth/logout"),
    resendVerification: (email) => api("POST", "/api/auth/resend-verification", { email }),
    verifyEmail: (token) => api("POST", "/api/auth/verify", { token }),
    forgotPassword: (email) => api("POST", "/api/auth/forgot-password", { email }),
    resetPassword: (token, password) => api("POST", "/api/auth/reset-password", { token, password }),
    async currentUser() {
      try {
        return await api("GET", "/api/auth/me");
      } catch (err) {
        if (err.status === 401) return null;
        throw err;
      }
    },
  };

  // ---------- conversations ----------

  const chats = {
    list: () => api("GET", "/api/conversations"),
    async get(id) {
      try {
        return await api("GET", `/api/conversations/${enc(id)}`);
      } catch (err) {
        if (err.status === 404) return null;
        throw err;
      }
    },
    create: ({ id, title, workspace = "personal", label = "unrestricted", messages = [] }) =>
      api("POST", "/api/conversations", { id, title, workspace, label, messages }),
    update: (id, fields) => api("PATCH", `/api/conversations/${enc(id)}`, fields),
    rename: (id, title) => api("PATCH", `/api/conversations/${enc(id)}`, { title }),
    setStar: (id, starred) => api("PATCH", `/api/conversations/${enc(id)}`, { starred }),
    remove: (id) => api("DELETE", `/api/conversations/${enc(id)}`),
    removeAll: () => api("DELETE", "/api/conversations"),
  };

  // ---------- preferences (per browser, non-sensitive) ----------

  const read = () => { try { return JSON.parse(storage.getItem(KEY_PREFS)) ?? {}; } catch { return {}; } };
  const prefs = {
    get: () => ({ theme: "system", sidebarCollapsed: false, ...read() }),
    set(patch) {
      const next = { ...prefs.get(), ...patch };
      try { storage.setItem(KEY_PREFS, JSON.stringify(next)); } catch { /* storage unavailable */ }
      return next;
    },
  };

  return { newId: () => crypto.randomUUID(), auth, chats, prefs };
}
