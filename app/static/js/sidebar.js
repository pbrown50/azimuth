// Sidebar: chat history grouped by date, search, star/rename/delete, collapse.
import { escapeHtml } from "./markdown.js";
import { ICONS } from "./icons.js";

const DAY_MS = 24 * 60 * 60 * 1000;
const GROUP_ORDER = ["Starred", "Today", "Yesterday", "Previous 7 days", "Previous 30 days", "Older"];
const MOBILE_QUERY = "(max-width: 800px)";

/** Date bucket for a chat's last activity, like other chat apps' history lists. */
export function groupOf(ts, now = Date.now()) {
  const today = new Date(now);
  today.setHours(0, 0, 0, 0);
  const t0 = today.getTime();
  if (ts >= t0) return "Today";
  if (ts >= t0 - DAY_MS) return "Yesterday";
  if (ts >= t0 - 7 * DAY_MS) return "Previous 7 days";
  if (ts >= t0 - 30 * DAY_MS) return "Previous 30 days";
  return "Older";
}

/** Groups chat summaries (already sorted newest first), filtered by a search query. */
export function groupChats(chats, query = "", now = Date.now()) {
  const q = query.trim().toLowerCase();
  const groups = new Map(GROUP_ORDER.map((g) => [g, []]));
  for (const c of chats) {
    if (q && !c.title.toLowerCase().includes(q)) continue;
    groups.get(c.starred ? "Starred" : groupOf(c.updatedAt, now)).push(c);
  }
  return [...groups].filter(([, items]) => items.length);
}

export function createSidebar({ store, els, onSelect, onDeleted, onRenamed, confirm, toast }) {
  let chats = [];
  let activeId = null;
  let menuFor = null;
  const isMobile = () => window.matchMedia(MOBILE_QUERY).matches;

  // ---------- render ----------

  function render() {
    const groups = groupChats(chats, els.search.value);
    if (!groups.length) {
      els.list.innerHTML = `<p class="sb-empty">${chats.length ? "No matching chats" : "No chats yet"}</p>`;
      return;
    }
    els.list.innerHTML = groups.map(([name, items]) => `
      <div class="sb-group">
        <div class="sb-group-title">${name}</div>
        ${items.map(itemHtml).join("")}
      </div>`).join("");
  }

  function itemHtml(c) {
    const dot = c.label && c.label !== "unrestricted"
      ? `<span class="sb-dot dot-${c.label}" title="${c.label.toUpperCase()} session"></span>` : "";
    return `<a class="sb-item${c.id === activeId ? " active" : ""}" href="/chat/${encodeURIComponent(c.id)}"
               data-id="${escapeHtml(c.id)}" title="${escapeHtml(c.title)}">
        ${dot}<span class="sb-title">${escapeHtml(c.title)}</span>
        <button type="button" class="sb-more" aria-label="Chat options" data-more>${ICONS.dots}</button>
      </a>`;
  }

  async function refresh(nextActiveId = activeId) {
    activeId = nextActiveId;
    chats = await store.chats.list();
    render();
  }

  function setActive(id) {
    activeId = id;
    els.list.querySelectorAll(".sb-item").forEach((a) => a.classList.toggle("active", a.dataset.id === id));
  }

  // ---------- item menu ----------

  function openMenu(id, anchor) {
    const chat = chats.find((c) => c.id === id);
    if (!chat) return;
    menuFor = id;
    els.itemMenu.innerHTML = `
      <button type="button" data-act="star">${ICONS.star}${chat.starred ? "Unstar" : "Star"}</button>
      <button type="button" data-act="rename">${ICONS.edit}Rename</button>
      <button type="button" data-act="delete" class="danger">${ICONS.trash}Delete</button>`;
    els.itemMenu.hidden = false;
    const r = anchor.getBoundingClientRect();
    const top = Math.min(r.bottom + 4, window.innerHeight - els.itemMenu.offsetHeight - 8);
    els.itemMenu.style.top = `${top}px`;
    els.itemMenu.style.left = `${Math.max(8, r.right - els.itemMenu.offsetWidth)}px`;
  }

  function closeMenu() {
    els.itemMenu.hidden = true;
    menuFor = null;
  }

  function startRename(id) {
    const item = els.list.querySelector(`.sb-item[data-id="${CSS.escape(id)}"]`);
    const chat = chats.find((c) => c.id === id);
    if (!item || !chat) return;
    const input = document.createElement("input");
    input.className = "sb-rename";
    input.value = chat.title;
    input.maxLength = 80;
    input.setAttribute("aria-label", "Chat title");
    item.querySelector(".sb-title").replaceWith(input);
    input.focus();
    input.select();

    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      try {
        if (save && input.value.trim() && input.value.trim() !== chat.title) {
          onRenamed(await store.chats.rename(id, input.value));
        }
      } catch (err) {
        toast(`Couldn't rename chat: ${err.message}`);
      }
      await refresh();
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      if (e.key === "Escape") { e.preventDefault(); finish(false); }
    });
    input.addEventListener("blur", () => finish(true));
    input.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); });
  }

  async function deleteChat(id) {
    const chat = chats.find((c) => c.id === id);
    const ok = await confirm({
      title: "Delete chat?",
      body: `“${chat?.title ?? "This chat"}” will be permanently deleted.`,
      confirmText: "Delete",
    });
    if (!ok) return;
    await store.chats.remove(id);
    await refresh();
    toast("Chat deleted");
    onDeleted(id);
  }

  els.itemMenu.addEventListener("click", async (e) => {
    const act = e.target.closest("[data-act]")?.dataset.act;
    const id = menuFor;
    closeMenu();
    if (!act || !id) return;
    try {
      if (act === "star") {
        await store.chats.setStar(id, !chats.find((c) => c.id === id)?.starred);
        await refresh();
      }
      if (act === "rename") startRename(id);
      if (act === "delete") await deleteChat(id);
    } catch (err) {
      toast(`Couldn't update chat: ${err.message}`);
    }
  });

  // ---------- list clicks ----------

  els.list.addEventListener("click", (e) => {
    const item = e.target.closest(".sb-item");
    if (!item || e.target.closest(".sb-rename")) return;
    e.preventDefault();
    if (e.target.closest("[data-more]")) {
      e.stopPropagation();
      menuFor === item.dataset.id ? closeMenu() : openMenu(item.dataset.id, e.target.closest("[data-more]"));
      return;
    }
    onSelect(item.dataset.id);
    if (isMobile()) close();
  });

  document.addEventListener("click", (e) => {
    if (!els.itemMenu.hidden && !els.itemMenu.contains(e.target)) closeMenu();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); });
  els.list.addEventListener("scroll", closeMenu);
  els.search.addEventListener("input", render);

  // ---------- open / collapse ----------

  function applyCollapsed(collapsed) {
    document.body.classList.toggle("sb-collapsed", collapsed);
  }

  function toggle() {
    if (isMobile()) {
      document.body.classList.contains("sb-open") ? close() : open();
    } else {
      const collapsed = !document.body.classList.contains("sb-collapsed");
      applyCollapsed(collapsed);
      store.prefs.set({ sidebarCollapsed: collapsed });
    }
  }

  function open() {
    if (isMobile()) { document.body.classList.add("sb-open"); els.scrim.hidden = false; }
    else { applyCollapsed(false); store.prefs.set({ sidebarCollapsed: false }); }
  }

  function close() {
    document.body.classList.remove("sb-open");
    els.scrim.hidden = true;
  }

  els.scrim.addEventListener("click", close);
  applyCollapsed(store.prefs.get().sidebarCollapsed);

  return { refresh, setActive, toggle, open, close, focusSearch: () => { open(); els.search.focus(); } };
}
