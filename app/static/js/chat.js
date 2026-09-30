// Chat view: renders a conversation, streams answers from /api/chat, and
// handles stop / regenerate / edit / copy / feedback / attachments.
//
// Policy rules carried over from the server contract:
//   - A chat is only saved after the policy gate accepts the first message, so
//     a rejected (classified) message never reaches storage, not even as a title.
//   - The session label is sticky: it only escalates within a chat.
//   - PII / CUI chats are never saved on the public site. They live only in
//     this tab (chat.ephemeral) and the server refuses to store them too.
import { renderMarkdown, escapeHtml } from "./markdown.js";
import { ICONS } from "./icons.js";
import { ApiError } from "./store.js";

export const ORDER = ["unrestricted", "official", "pii", "cui", "classified"];
export const LABEL_TEXT = { unrestricted: "Unrestricted", official: "Official", pii: "PII", cui: "CUI", classified: "Classified" };
const ROUTE_TEXT = { genai_mil: "GenAI.mil", anthropic: "Anthropic", ollama: "Ollama",
                     ollama_accredited: "Ollama (accredited)", search: "Search" };
const MAX_MESSAGE = 8000;        // matches ChatRequest.message max_length in app/main.py
const MAX_FILE_BYTES = 200_000;
const SCROLL_SLACK_PX = 120;
const SUGGESTIONS = [
  "Summarize the principles of mission command",
  "Write a Python script to parse a CSV of flight logs",
  "What is DoDI 5200.48?",
];

export const NOT_STORED = new Set(["pii", "cui"]);
const EPHEMERAL_NOTE = "This chat contains PII or CUI, so it isn't saved. It will be gone when you leave or refresh.";

export const higherLabel = (a, b) => (ORDER.indexOf(a) >= ORDER.indexOf(b) ? a : b);
const titleFor = (msg) => msg.content || msg.attachments.map((f) => f.name).join(", ");

export function greeting(name, hour = new Date().getHours()) {
  const part = hour >= 5 && hour < 12 ? "morning" : hour >= 12 && hour < 18 ? "afternoon" : "evening";
  return `Good ${part}, ${name}`;
}

/** Text sent to the server: the typed message plus any attached file contents, capped. */
export function composeForServer(msg) {
  const files = (msg.attachments || []).map((f) => `\n\n[Attached file: ${f.name}]\n${f.text}`);
  return (msg.content + files.join("")).slice(0, MAX_MESSAGE);
}

async function* readEvents(res) {
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) return;
    buf += dec.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const line = buf.slice(0, idx).split("\n").find((l) => l.startsWith("data: "));
      buf = buf.slice(idx + 2);
      if (line) yield JSON.parse(line.slice(6));
    }
  }
}

async function responseError(res) {
  let message = `Server responded ${res.status}.`;
  try { message = (await res.json()).detail?.message || message; } catch { /* not JSON */ }
  if (res.status === 401) location.assign("/");   // session expired: back to log in
  return new ApiError(message, { status: res.status });
}

function el(tag, cls, html) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (html !== undefined) e.innerHTML = html;
  return e;
}

const actionBtn = (act, icon, label, on = false) =>
  `<button type="button" class="act${on ? " on" : ""}" data-act="${act}" title="${label}" aria-label="${label}">${icon}</button>`;

export function createChatView({ store, els, user, onSaved, toast }) {
  let chat = null;                 // saved chat, or null for an unsaved new chat
  let pendingId = store.newId();   // id the next new chat will get; also its server session id
  let workspace = "personal";
  let label = "unrestricted";
  let attachments = [];
  let controller = null;
  let turnSeq = 0;                 // bumps on navigation so stale streams don't touch the view

  const busy = () => controller !== null;
  const messages = () => chat?.messages ?? [];

  // ---------- label / workspace ----------

  function showLabel(next) {
    label = next;
    els.label.className = `badge badge-${next}`;
    els.label.textContent = LABEL_TEXT[next];
    const cui = next === "cui";
    els.banner.className = `banner ${cui ? "banner-cui" : "banner-u"}`;
    els.banner.textContent = cui
      ? "CUI — Controlled Unclassified Information session. Routes limited to GenAI.mil."
      : "UNCLASSIFIED — Do not enter classified information";
  }

  function showWorkspace(ws) {
    workspace = ws;
    els.seg.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b.dataset.ws === ws));
  }

  els.seg.addEventListener("click", async (e) => {
    const ws = e.target.closest("button")?.dataset.ws;
    if (!ws || busy()) return;
    showWorkspace(ws);
    if (ws === "official") showLabel(higherLabel(label, "official"));
    if (!chat) return;
    if (chat.ephemeral) { chat = { ...chat, workspace, label }; return; }
    try {
      chat = await store.chats.update(chat.id, { workspace, label });
    } catch (err) {
      toast(`Couldn't save workspace: ${err.message}`);
    }
  });

  // ---------- rendering ----------

  function renderEmpty() {
    els.main.classList.add("is-empty");
    els.thread.innerHTML = "";
    const hero = el("section", "hero");
    hero.innerHTML = `
      <div class="hero-mark">${els.logoSvg}</div>
      <h1>${escapeHtml(greeting(user.displayName))}</h1>
      <div class="suggestions">${SUGGESTIONS.map((s) =>
        `<button type="button" class="sugg">${escapeHtml(s)}</button>`).join("")}</div>`;
    els.thread.append(hero);
  }

  function renderAll(list) {
    els.main.classList.toggle("is-empty", list.length === 0);
    if (!list.length) return renderEmpty();
    els.thread.innerHTML = "";
    if (chat?.ephemeral) showEphemeralNote();
    list.forEach((m, i) => els.thread.append(m.role === "user" ? userNode(m, i) : assistantView(m, i).root));
  }

  function showEphemeralNote() {
    if (els.thread.querySelector(".ephemeral-note")) return;
    els.thread.prepend(el("div", "ephemeral-note", escapeHtml(EPHEMERAL_NOTE)));
  }

  function userNode(msg, index) {
    const root = el("div", "msg msg-user");
    root.dataset.index = index;
    const files = (msg.attachments || []).map((f) =>
      `<span class="file-chip">${ICONS.file}${escapeHtml(f.name)}</span>`).join("");
    root.innerHTML = `
      ${files ? `<div class="msg-files">${files}</div>` : ""}
      ${msg.content ? `<div class="bubble">${escapeHtml(msg.content).replace(/\n/g, "<br>")}</div>` : ""}
      <div class="actions">${actionBtn("copy", ICONS.copy, "Copy")}${actionBtn("edit", ICONS.edit, "Edit")}</div>`;
    return root;
  }

  function assistantView(msg, index, live = false) {
    const root = el("div", "msg msg-assistant");
    root.dataset.index = index;
    const parts = {
      root,
      meta: el("div", "meta"),
      status: el("div", "status", live ? "Checking data policy" : ""),
      answer: el("div", "answer"),
      error: el("div", "error"),
      sources: el("div", "sources"),
      actions: el("div", "actions"),
    };
    root.append(parts.meta, parts.status, parts.answer, parts.error, parts.sources, parts.actions);
    fillAssistant(parts, msg, live);
    return parts;
  }

  function sourceHtml(msgId, s) {
    let host = s.url;
    try { host = new URL(s.url).hostname; } catch { /* keep raw url */ }
    const href = /^https?:\/\//.test(s.url) ? escapeHtml(s.url) : "#";
    return `<a class="src" id="m-${escapeHtml(msgId)}-src-${Number(s.id)}" href="${href}" target="_blank"
               rel="noopener noreferrer"><span class="n">${Number(s.id)}</span>${escapeHtml(s.title)}
               <span class="u">${escapeHtml(host)}</span></a>`;
  }

  function fillAssistant(p, msg, live) {
    const m = msg.meta;
    const chips = [];
    if (m.label) chips.push(`<span class="chip">Data: <b>${LABEL_TEXT[m.label]}</b></span>`);
    (m.steps || []).forEach((s) => chips.push(
      `<span class="chip">${escapeHtml(s.task)}: <b>${ROUTE_TEXT[s.route] || escapeHtml(s.route)}</b></span>`));
    p.meta.innerHTML = chips.join("");
    p.meta.title = m.triggers?.length ? `Triggered by: ${m.triggers.join(", ")}` : "";

    const citeHref = (n) => `#m-${msg.id}-src-${n}`;
    p.answer.innerHTML = renderMarkdown(msg.content, { citeHref }) +
      (live && msg.content ? '<span class="cursor"></span>' : "");
    p.status.hidden = !live || Boolean(msg.content) || Boolean(m.error);
    p.error.hidden = !m.error && !m.stopped;
    p.error.className = m.error ? "error" : "notice";
    p.error.textContent = m.error || (m.stopped ? "Response stopped." : "");
    p.sources.innerHTML = (m.sources || []).map((s) => sourceHtml(msg.id, s)).join("");

    p.actions.hidden = live;
    p.actions.innerHTML = live ? "" :
      actionBtn("copy", ICONS.copy, "Copy") + actionBtn("retry", ICONS.retry, "Retry") +
      actionBtn("up", ICONS.up, "Good response", msg.feedback === "up") +
      actionBtn("down", ICONS.down, "Bad response", msg.feedback === "down");
  }

  // ---------- scrolling ----------

  const nearBottom = () =>
    els.thread.scrollHeight - els.thread.scrollTop - els.thread.clientHeight < SCROLL_SLACK_PX;
  function scrollToBottom(force = false) {
    if (force || nearBottom()) els.thread.scrollTop = els.thread.scrollHeight;
  }
  els.thread.addEventListener("scroll", () => { els.toBottom.hidden = nearBottom(); });
  els.toBottom.addEventListener("click", () => {
    els.thread.scrollTo({ top: els.thread.scrollHeight, behavior: "smooth" });
  });

  // ---------- streaming a turn ----------

  function setBusy(on) {
    els.send.innerHTML = on ? ICONS.stop : ICONS.send;
    els.send.classList.toggle("stop", on);
    els.send.setAttribute("aria-label", on ? "Stop response" : "Send message");
    els.send.title = on ? "Stop (Esc)" : "Send (Enter)";
    els.thread.classList.toggle("is-busy", on);
  }

  // Stores the conversation (creating it on the first accepted message).
  // Returns the saved chat, or null when the server refuses to store it (PII/CUI).
  async function persist(turn, userMsg, messages) {
    if (turn.ephemeral) return null;
    try {
      if (turn.chatId) {
        return await store.chats.update(turn.chatId, { messages, label: turn.label, workspace: turn.workspace });
      }
      const created = await store.chats.create({ id: turn.sessionId, title: titleFor(userMsg),
                                                 workspace: turn.workspace, label: turn.label, messages });
      turn.chatId = created.id;
      if (turn.isCurrent()) {   // user may have navigated away during the await
        pendingId = store.newId();
        history.pushState(null, "", `/chat/${encodeURIComponent(created.id)}`);
      }
      return created;
    } catch (err) {
      if (err instanceof ApiError && err.code === "not_stored") return null;
      throw err;
    }
  }

  // Switches the turn's chat to tab-only mode and deletes any saved copy.
  async function goEphemeral(turn, userMsg, messages) {
    const savedId = turn.chatId;
    turn.ephemeral = true;
    turn.chatId = null;
    if (savedId) await store.chats.remove(savedId).catch((err) => { if (err.status !== 404) throw err; });
    if (!turn.isCurrent()) return;
    chat = { id: turn.sessionId, title: chat?.title || titleFor(userMsg), label: turn.label,
             workspace: turn.workspace, starred: false, messages, ephemeral: true };
    if (location.pathname !== "/") history.replaceState(null, "", "/");
    showEphemeralNote();
    onSaved(chat);
  }

  async function save(turn, userMsg, messages) {
    if (!turn.ephemeral && NOT_STORED.has(turn.label)) await goEphemeral(turn, userMsg, messages);
    const saved = await persist(turn, userMsg, messages);
    if (saved) {
      if (turn.isCurrent()) chat = saved;
      onSaved(saved);
      return;
    }
    if (!turn.ephemeral) await goEphemeral(turn, userMsg, messages);   // server's label was higher
    if (turn.isCurrent()) chat = { ...chat, messages, label: turn.label };
  }

  function applyEvent(assistant, ev, view) {
    const meta = assistant.meta;
    if (ev.type === "plan") assistant.meta = { ...meta, steps: ev.steps };
    else if (ev.type === "source") {
      const { type, ...src } = ev;
      assistant.meta = { ...meta, sources: [...meta.sources, src] };
    } else if (ev.type === "token") assistant.content += ev.text;
    else if (ev.type === "error") assistant.meta = { ...meta, error: ev.text };
    else if (ev.type === "status") view.status.textContent = ev.text;
  }

  async function runTurn(prior, userMsg) {
    // Everything this turn writes is captured here, so a turn abandoned by
    // navigation can finish saving to its own chat without touching the view.
    const seq = ++turnSeq;
    const isCurrent = () => seq === turnSeq;
    const turn = { isCurrent, sessionId: chat?.id ?? pendingId, workspace, label,
                   chatId: chat && !chat.ephemeral ? chat.id : null, ephemeral: Boolean(chat?.ephemeral) };
    const list = [...prior, userMsg];
    renderAll(list);
    const assistant = { id: store.newId(), role: "assistant", content: "", feedback: null,
                        createdAt: Date.now(), meta: { steps: [], sources: [] } };
    const view = assistantView(assistant, list.length, true);
    els.thread.append(view.root);
    scrollToBottom(true);

    const myController = new AbortController();
    controller = myController;
    setBusy(true);
    let rejected = false;
    let accepted = false;   // set once the policy gate accepts this turn
    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: turn.sessionId, message: composeForServer(userMsg),
                               workspace: turn.workspace }),
        signal: myController.signal,
      });
      if (!res.ok || !res.body) throw await responseError(res);
      for await (const ev of readEvents(res)) {
        if (!isCurrent()) break;
        if (ev.type === "policy") {
          assistant.meta = { ...assistant.meta, label: ev.label, triggers: ev.triggers };
          rejected = ev.label === "classified";
          if (!rejected) {
            turn.label = higherLabel(turn.label, ev.label);
            if (isCurrent()) showLabel(turn.label);
            accepted = true;
            await save(turn, userMsg, list);
          }
        } else {
          applyEvent(assistant, ev, view);
        }
        fillAssistant(view, assistant, true);
        scrollToBottom();
      }
    } catch (err) {
      if (err.name === "AbortError") assistant.meta = { ...assistant.meta, stopped: true };
      else assistant.meta = { ...assistant.meta,
        error: err instanceof ApiError ? err.message : `Could not reach the server. ${err.message}` };
    } finally {
      if (controller === myController) {   // a newer turn may already own the controller
        controller = null;
        setBusy(false);
      }
    }

    if (rejected) {
      if (isCurrent()) showRejected(prior.length, view, assistant);
      return;
    }
    if (accepted) {
      try {
        await save(turn, userMsg, [...list, assistant]);
      } catch (err) {
        assistant.meta = { ...assistant.meta, error: `Couldn't save this chat: ${err.message}` };
      }
    }
    if (isCurrent()) {
      fillAssistant(view, assistant, false);
      if (!accepted) view.actions.hidden = true;   // unsaved turn: nothing to retry or rate
    }
  }

  function showRejected(userIndex, view, assistant) {
    const node = els.thread.querySelector(`.msg-user[data-index="${userIndex}"]`);
    if (node) node.innerHTML = '<div class="bubble removed">Message removed — possible classified markings.</div>';
    fillAssistant(view, assistant, false);
    view.actions.hidden = true;
  }

  function stop() {
    controller?.abort();
  }

  // Navigating away abandons the running turn: abort it and free the composer
  // now rather than waiting for its async cleanup (which then leaves us alone).
  function abandonTurn() {
    stop();
    controller = null;
    setBusy(false);
    turnSeq++;
  }

  // ---------- composer ----------

  function autosize() {
    els.input.style.height = "auto";
    els.input.style.height = `${els.input.scrollHeight}px`;
  }

  function renderAttachments() {
    els.attachments.innerHTML = attachments.map((f, i) => `
      <span class="file-chip">${ICONS.file}${escapeHtml(f.name)}
        <button type="button" data-remove="${i}" aria-label="Remove ${escapeHtml(f.name)}">${ICONS.x}</button>
      </span>`).join("");
    els.attachments.hidden = attachments.length === 0;
  }

  async function addFiles(fileList) {
    for (const file of fileList) {
      if (file.size > MAX_FILE_BYTES) { toast(`${file.name} is too large (max 200 KB).`); continue; }
      try {
        attachments = [...attachments, { name: file.name, size: file.size, text: await file.text() }];
      } catch {
        toast(`Could not read ${file.name}.`);
      }
    }
    renderAttachments();
  }

  function send() {
    if (busy()) return stop();
    const content = els.input.value.trim();
    if (!content && !attachments.length) return;
    const userMsg = { id: store.newId(), role: "user", content, attachments, createdAt: Date.now() };
    if (content.length + attachments.reduce((n, f) => n + f.text.length, 0) > MAX_MESSAGE) {
      toast(`Over ${MAX_MESSAGE.toLocaleString()} characters with attachments; the end will be cut off.`);
    }
    els.input.value = "";
    attachments = [];
    renderAttachments();
    autosize();
    runTurn(messages(), userMsg);
  }

  els.input.addEventListener("input", autosize);
  els.input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  els.composer.addEventListener("submit", (e) => { e.preventDefault(); send(); });
  els.attachBtn.addEventListener("click", () => els.fileInput.click());
  els.fileInput.addEventListener("change", async () => {
    await addFiles(els.fileInput.files);
    els.fileInput.value = "";
  });
  els.attachments.addEventListener("click", (e) => {
    const i = e.target.closest("[data-remove]")?.dataset.remove;
    if (i === undefined) return;
    attachments = attachments.filter((_, idx) => idx !== Number(i));
    renderAttachments();
  });
  els.composer.addEventListener("dragover", (e) => { e.preventDefault(); els.composer.classList.add("drag"); });
  els.composer.addEventListener("dragleave", () => els.composer.classList.remove("drag"));
  els.composer.addEventListener("drop", (e) => {
    e.preventDefault();
    els.composer.classList.remove("drag");
    addFiles(e.dataTransfer.files);
  });

  // ---------- message actions ----------

  async function copyText(text, btn) {
    try {
      await navigator.clipboard.writeText(text);
      const prev = btn.innerHTML;
      btn.innerHTML = btn.classList.contains("copy-code") ? "Copied" : ICONS.check;
      setTimeout(() => { btn.innerHTML = prev; }, 1500);
    } catch {
      toast("Copy failed — your browser blocked clipboard access.");
    }
  }

  async function setFeedback(index, value) {
    const feedback = messages()[index].feedback === value ? null : value;
    const updated = messages().map((m, i) => (i === index ? { ...m, feedback } : m));
    try {
      chat = chat.ephemeral ? { ...chat, messages: updated }
                            : await store.chats.update(chat.id, { messages: updated });
    } catch (err) {
      toast(`Couldn't save feedback: ${err.message}`);
      return;
    }
    renderAll(messages());
    if (feedback) toast("Thanks for the feedback");
  }

  function startEdit(index) {
    const msg = messages()[index];
    const node = els.thread.querySelector(`.msg-user[data-index="${index}"]`);
    if (!msg || !node) return;
    node.classList.add("editing");
    node.innerHTML = `
      <textarea class="edit-box" maxlength="${MAX_MESSAGE}" aria-label="Edit message"></textarea>
      <div class="edit-actions">
        <button type="button" class="btn-ghost" data-edit="cancel">Cancel</button>
        <button type="button" class="btn-primary" data-edit="save">Send</button>
      </div>`;
    const box = node.querySelector(".edit-box");
    box.value = msg.content;
    box.style.height = `${Math.min(box.scrollHeight, 300)}px`;
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
    const save = () => {
      const content = box.value.trim();
      if (content || msg.attachments?.length) {
        runTurn(messages().slice(0, index), { ...msg, id: store.newId(), content, createdAt: Date.now() });
      }
    };
    node.addEventListener("click", (e) => {
      const act = e.target.closest("[data-edit]")?.dataset.edit;
      if (act === "cancel") renderAll(messages());
      if (act === "save") save();
    });
    box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); save(); }
      if (e.key === "Escape") { e.stopPropagation(); renderAll(messages()); }
    });
  }

  els.thread.addEventListener("click", (e) => {
    const sugg = e.target.closest(".sugg");
    if (sugg) { els.input.value = sugg.textContent; send(); return; }

    const codeBtn = e.target.closest(".copy-code");
    if (codeBtn) { copyText(codeBtn.closest(".code-block").querySelector("code").textContent, codeBtn); return; }

    const btn = e.target.closest(".act");
    if (!btn || busy()) return;
    const index = Number(btn.closest(".msg").dataset.index);
    const msg = messages()[index];
    if (!msg) return;
    const act = btn.dataset.act;
    if (act === "copy") copyText(msg.content, btn);
    if (act === "edit") startEdit(index);
    if (act === "retry") runTurn(messages().slice(0, index - 1), messages()[index - 1]);
    if (act === "up" || act === "down") setFeedback(index, act);
  });

  // Highlight the source card when hovering a citation.
  const highlight = (on) => (e) => {
    const c = e.target.closest(".cite");
    if (c) document.getElementById(c.getAttribute("href").slice(1))?.classList.toggle("hl", on);
  };
  els.thread.addEventListener("mouseover", highlight(true));
  els.thread.addEventListener("mouseout", highlight(false));

  // ---------- navigation ----------

  function newChat() {
    abandonTurn();
    chat = null;
    pendingId = store.newId();
    attachments = [];
    renderAttachments();
    showWorkspace("personal");
    showLabel("unrestricted");
    renderAll([]);
    els.input.focus();
  }

  async function open(id) {
    abandonTurn();
    let found = null;
    try {
      found = await store.chats.get(id);
      if (!found) toast("That chat doesn't exist or was deleted.");
    } catch (err) {
      toast(`Couldn't open that chat: ${err.message}`);
    }
    if (!found) { newChat(); return false; }
    chat = found;
    showWorkspace(chat.workspace || "personal");
    showLabel(chat.label || "unrestricted");
    renderAll(chat.messages);
    scrollToBottom(true);
    els.input.focus();
    return true;
  }

  function refreshTitle(updated) {
    if (chat && updated && chat.id === updated.id) chat = { ...chat, title: updated.title };
  }

  setBusy(false);
  renderAttachments();
  return { newChat, open, stop, busy, refreshTitle, currentId: () => chat?.id ?? null,
           currentTitle: () => chat?.title ?? "",
           hasUnsaved: () => Boolean(chat?.ephemeral && chat.messages.length) };
}
