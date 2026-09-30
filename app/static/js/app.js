// Entry point: auth gate, routing (/ and /chat/:id), shortcuts, settings.
import { createStore } from "./store.js";
import { createAuthView } from "./auth.js";
import { createSidebar } from "./sidebar.js";
import { createChatView } from "./chat.js";

const APP_NAME = "Azimuth";
const TOAST_MS = 2400;
const $ = (s) => document.querySelector(s);
// A 401 mid-session (expired or revoked login) sends the user back to log in.
const store = createStore({ onUnauthorized: () => location.assign("/") });

// ---------- shared UI helpers ----------

function applyTheme(theme) {
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
}

let toastTimer;
function toast(text) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), TOAST_MS);
}

function confirmDialog({ title, body, confirmText = "Confirm" }) {
  const dlg = $("#confirmDialog");
  $("#confirmTitle").textContent = title;
  $("#confirmBody").textContent = body;
  $("#confirmOk").textContent = confirmText;
  dlg.returnValue = "";
  dlg.showModal();
  // Resolve from the synchronous submit (button) or cancel (Esc) events rather than
  // "close", which Chrome can defer while the tab is hidden. First one wins.
  return new Promise((resolve) => {
    const form = dlg.querySelector("form");
    const finish = (ok) => {
      form.removeEventListener("submit", onSubmit);
      dlg.removeEventListener("cancel", onCancel);
      dlg.removeEventListener("close", onClose);
      resolve(ok);
    };
    const onSubmit = (e) => finish(e.submitter?.value === "ok");
    const onCancel = () => finish(false);
    const onClose = () => finish(dlg.returnValue === "ok");
    form.addEventListener("submit", onSubmit);
    dlg.addEventListener("cancel", onCancel);
    dlg.addEventListener("close", onClose);
  });
}

const chatIdFromPath = () => {
  const m = location.pathname.match(/^\/chat\/([^/]+)$/);
  return m ? decodeURIComponent(m[1]) : null;
};

const initials = (name) =>
  name.split(/[\s._-]+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "?";

// ---------- auth gate ----------

// A /chat/:id deep link survives logging in: startApp routes to it afterwards.
function showAuth(opts = {}) {
  $("#appView").hidden = true;
  const auth = createAuthView({
    store,
    els: {
      view: $("#authView"), loginForm: $("#loginForm"), signupForm: $("#signupForm"),
      forgotForm: $("#forgotForm"), resetForm: $("#resetForm"), verifyBtn: $("#verifyBtn"),
      resendBtn: $("#resendBtn"), unverifiedResend: $("#unverifiedResend"), sentText: $("#sentText"),
      error: $("#authError"), info: $("#authInfo"),
    },
    onAuthed: (user) => { auth.hide(); startApp(user); },
  });
  auth.show(opts);
}

// ---------- main app ----------

function startApp(user) {
  $("#appView").hidden = false;
  $("#avatar").textContent = initials(user.displayName);
  $("#userName").textContent = user.displayName;
  $("#userHandle").textContent = user.email;

  const setTitle = (title) => {
    $("#chatTitle").textContent = title || "";
    document.title = title ? `${title} — ${APP_NAME}` : APP_NAME;
  };

  const chatView = createChatView({
    store, user, toast,
    els: {
      main: $("#main"), thread: $("#thread"), composer: $("#composer"), input: $("#input"),
      send: $("#sendBtn"), attachBtn: $("#attachBtn"), fileInput: $("#fileInput"),
      attachments: $("#attachments"), toBottom: $("#toBottom"), seg: $("#workspaceSeg"),
      label: $("#label"), banner: $("#banner"), logoSvg: $("#logoTpl").innerHTML,
    },
    // A turn can finish saving after the user moved to another chat; only
    // retitle the page when the saved chat is the one on screen.
    onSaved: (chat) => {
      sidebar.refresh(chatView.currentId());
      if (chat.id === chatView.currentId()) setTitle(chat.title);
    },
  });

  const sidebar = createSidebar({
    store, toast, confirm: confirmDialog,
    els: { list: $("#chatList"), search: $("#searchInput"), itemMenu: $("#itemMenu"), scrim: $("#scrim") },
    onSelect: (id) => navigate(`/chat/${encodeURIComponent(id)}`),
    onDeleted: (id) => { if (id === chatView.currentId()) navigate("/"); },
    onRenamed: (chat) => {
      chatView.refreshTitle(chat);
      if (chat.id === chatView.currentId()) setTitle(chat.title);
    },
  });

  async function route() {
    const id = chatIdFromPath();
    if (id && await chatView.open(id)) {
      sidebar.setActive(id);
      setTitle(chatView.currentTitle());
      return;
    }
    if (id) history.replaceState(null, "", "/");
    chatView.newChat();
    sidebar.setActive(null);
    setTitle("");
  }

  const confirmLeaveUnsaved = () => confirmDialog({
    title: "Leave this chat?",
    body: "It contains PII or CUI, so it isn't saved. Leaving will discard it.",
    confirmText: "Discard chat",
  });

  async function navigate(path) {
    if (location.pathname === path && path !== "/") return;
    if (chatView.hasUnsaved() && !(await confirmLeaveUnsaved())) return;
    history.pushState(null, "", path);
    route();
  }

  window.addEventListener("popstate", route);
  window.addEventListener("beforeunload", (e) => { if (chatView.hasUnsaved()) e.preventDefault(); });
  const newChat = () => { navigate("/"); sidebar.close(); };
  $("#newChatBtn").addEventListener("click", newChat);
  $("#topNewChat").addEventListener("click", newChat);
  $("#collapseBtn").addEventListener("click", () => sidebar.toggle());
  $("#openSidebarBtn").addEventListener("click", () => sidebar.toggle());
  $("#brandLink").addEventListener("click", (e) => { e.preventDefault(); newChat(); });

  // ---------- user menu + settings ----------

  const userMenu = $("#userMenu");
  $("#userBtn").addEventListener("click", (e) => { e.stopPropagation(); userMenu.hidden = !userMenu.hidden; });
  document.addEventListener("click", (e) => { if (!userMenu.contains(e.target)) userMenu.hidden = true; });
  userMenu.addEventListener("click", async (e) => {
    const act = e.target.closest("[data-action]")?.dataset.action;
    userMenu.hidden = true;
    if (act === "settings") openSettings();
    if (act === "logout") {
      if (chatView.hasUnsaved() && !(await confirmLeaveUnsaved())) return;
      try { await store.auth.logout(); } catch { /* cookie is cleared server-side on next request anyway */ }
      location.assign("/");
    }
  });

  const settings = $("#settingsDialog");
  function openSettings() {
    settings.querySelector(`input[name="theme"][value="${store.prefs.get().theme}"]`).checked = true;
    $("#settingsUser").textContent = `${user.displayName} (${user.email})`;
    settings.showModal();
  }
  settings.addEventListener("change", (e) => {
    if (e.target.name !== "theme") return;
    store.prefs.set({ theme: e.target.value });
    applyTheme(e.target.value);
  });
  $("#deleteAllBtn").addEventListener("click", async () => {
    settings.close();
    const ok = await confirmDialog({ title: "Delete all chats?",
      body: "Every chat in this account will be permanently deleted.", confirmText: "Delete all" });
    if (!ok) return;
    await store.chats.removeAll();
    await sidebar.refresh(null);
    navigate("/");
    toast("All chats deleted");
  });

  // ---------- keyboard shortcuts ----------

  document.addEventListener("keydown", (e) => {
    const mod = e.ctrlKey || e.metaKey;
    const key = e.key.toLowerCase();
    if (mod && e.shiftKey && key === "o") { e.preventDefault(); newChat(); }
    else if (mod && !e.shiftKey && key === "k") { e.preventDefault(); sidebar.focusSearch(); }
    else if (mod && !e.shiftKey && key === "b") { e.preventDefault(); sidebar.toggle(); }
    else if (e.key === "Escape" && chatView.busy()) chatView.stop();
  });

  sidebar.refresh(chatIdFromPath()).then(route);
}

// ---------- boot ----------

applyTheme(store.prefs.get().theme);
document.querySelectorAll(".logo").forEach((slot) => { slot.innerHTML = $("#logoTpl").innerHTML; });
async function boot() {
  const linkMode = { "/verify": "verify", "/reset": "reset" }[location.pathname];
  if (linkMode) {
    // Emailed links carry the token in the #fragment so it never reaches server logs.
    const token = new URLSearchParams(location.hash.slice(1)).get("token");
    showAuth({ mode: linkMode, token });
    return;
  }
  try {
    const user = await store.auth.currentUser();
    if (user) startApp(user);
    else showAuth();
  } catch (err) {
    showAuth({ error: err.message });
  }
}
boot();
