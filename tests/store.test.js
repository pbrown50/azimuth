import { test, describe, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { createStore, ApiError } from "../app/static/js/store.js";

class MemoryStorage {
  #m = new Map();
  getItem(k) { return this.#m.has(k) ? this.#m.get(k) : null; }
  setItem(k, v) { this.#m.set(k, String(v)); }
  removeItem(k) { this.#m.delete(k); }
}

const json = (status, body) => ({ ok: status < 400, status, json: async () => body });

let calls, responder, unauthorized, store;
beforeEach(() => {
  calls = [];
  unauthorized = 0;
  responder = () => json(200, {});
  const fetch = async (path, init) => {
    calls.push({ path, method: init.method, body: init.body ? JSON.parse(init.body) : undefined, init });
    return responder(path, init);
  };
  store = createStore({ fetch, storage: new MemoryStorage(), onUnauthorized: () => { unauthorized++; } });
});

describe("requests", () => {
  test("sends JSON with same-origin credentials", async () => {
    responder = () => json(200, { email: "a@westpoint.edu", displayName: "A" });
    const user = await store.auth.login({ email: "a@westpoint.edu", password: "pw" });
    assert.equal(user.displayName, "A");
    assert.deepEqual(calls[0].body, { email: "a@westpoint.edu", password: "pw" });
    assert.equal(calls[0].method, "POST");
    assert.equal(calls[0].init.credentials, "same-origin");
    assert.equal(calls[0].init.headers["Content-Type"], "application/json");
  });

  test("GET requests send no body or content type", async () => {
    responder = () => json(200, []);
    await store.chats.list();
    assert.equal(calls[0].init.body, undefined);
    assert.deepEqual(calls[0].init.headers, {});
  });

  test("204 responses resolve to null", async () => {
    responder = () => ({ ok: true, status: 204, json: async () => { throw new Error("no body"); } });
    assert.equal(await store.chats.remove("abc"), null);
  });

  test("ids are URL-encoded in paths", async () => {
    await store.chats.rename("a/b c", "T");
    assert.equal(calls[0].path, "/api/conversations/a%2Fb%20c");
    assert.deepEqual(calls[0].body, { title: "T" });
  });
});

describe("errors", () => {
  test("structured server errors become ApiError with message and code", async () => {
    responder = () => json(403, { detail: { message: "Confirm your email before logging in.", code: "unverified" } });
    const err = await store.auth.login({ email: "a@b.cc", password: "x" }).catch((e) => e);
    assert.ok(err instanceof ApiError);
    assert.equal(err.status, 403);
    assert.equal(err.code, "unverified");
    assert.equal(err.message, "Confirm your email before logging in.");
  });

  test("string details and non-JSON bodies still produce readable errors", async () => {
    responder = () => json(400, { detail: "Bad thing" });
    assert.equal((await store.chats.list().catch((e) => e)).message, "Bad thing");
    responder = () => ({ ok: false, status: 502, json: async () => { throw new Error("html"); } });
    assert.match((await store.chats.list().catch((e) => e)).message, /server had a problem/);
  });

  test("network failures become a friendly ApiError", async () => {
    store = createStore({ fetch: async () => { throw new TypeError("Failed to fetch"); }, storage: new MemoryStorage() });
    const err = await store.chats.list().catch((e) => e);
    assert.equal(err.code, "network");
    assert.match(err.message, /reach the server/);
  });

  test("401 outside /api/auth triggers onUnauthorized; auth endpoints don't", async () => {
    responder = () => json(401, { detail: { message: "Please log in.", code: "unauthenticated" } });
    await store.chats.list().catch(() => {});
    assert.equal(unauthorized, 1);
    await store.auth.login({ email: "a@b.cc", password: "x" }).catch(() => {});
    assert.equal(unauthorized, 1);
  });
});

describe("auth helpers", () => {
  test("currentUser returns null when signed out and rethrows other errors", async () => {
    responder = () => json(401, { detail: { message: "Please log in." } });
    assert.equal(await store.auth.currentUser(), null);
    responder = () => json(500, {});
    await assert.rejects(store.auth.currentUser(), ApiError);
  });

  test("each auth call hits the right endpoint", async () => {
    await store.auth.signup({ email: "e", displayName: "D", password: "p" });
    await store.auth.logout();
    await store.auth.resendVerification("e");
    await store.auth.verifyEmail("tok");
    await store.auth.forgotPassword("e");
    await store.auth.resetPassword("tok", "newpass");
    assert.deepEqual(calls.map((c) => c.path), [
      "/api/auth/signup", "/api/auth/logout", "/api/auth/resend-verification",
      "/api/auth/verify", "/api/auth/forgot-password", "/api/auth/reset-password"]);
    assert.deepEqual(calls[5].body, { token: "tok", password: "newpass" });
  });
});

describe("chats", () => {
  test("get returns null for a missing chat", async () => {
    responder = () => json(404, { detail: { message: "Chat not found.", code: "not_found" } });
    assert.equal(await store.chats.get("x"), null);
    responder = () => json(500, {});
    await assert.rejects(store.chats.get("x"), ApiError);
  });

  test("create sends defaults; setStar, removeAll, update hit the API", async () => {
    await store.chats.create({ id: "id-12345678", title: "T" });
    assert.deepEqual(calls[0].body, { id: "id-12345678", title: "T", workspace: "personal",
                                      label: "unrestricted", messages: [] });
    await store.chats.setStar("id-12345678", true);
    await store.chats.update("id-12345678", { label: "official" });
    await store.chats.removeAll();
    assert.deepEqual(calls.slice(1).map((c) => [c.method, c.path, c.body]), [
      ["PATCH", "/api/conversations/id-12345678", { starred: true }],
      ["PATCH", "/api/conversations/id-12345678", { label: "official" }],
      ["DELETE", "/api/conversations", undefined]]);
  });
});

describe("prefs", () => {
  test("defaults and merges updates", () => {
    assert.deepEqual(store.prefs.get(), { theme: "system", sidebarCollapsed: false });
    store.prefs.set({ theme: "dark" });
    assert.deepEqual(store.prefs.get(), { theme: "dark", sidebarCollapsed: false });
  });
});
