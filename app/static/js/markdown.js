// Small, safe Markdown renderer for model output.
//
// All text is HTML-escaped before any markup is added, so model output can
// never inject tags. Supports what chat answers actually use: fenced code
// (including an unclosed fence mid-stream), headings, lists, quotes, rules,
// bold/italic, inline code, http(s) links, and [n] citations.

const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ESC[c]);

const FENCE_RE = /```([\w+-]*)[^\n]*\n([\s\S]*?)(?:```|$)/g;

function renderInline(text, citeHref) {
  const codes = [];
  let out = escapeHtml(text).replace(/`([^`\n]+)`/g, (_, c) => {
    codes.push(c);
    return `\u0000${codes.length - 1}\u0000`;
  });
  out = out
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/\[(\d{1,2})\](?!\()/g, (_, n) =>
      citeHref ? `<a class="cite" href="${citeHref(n)}" data-n="${n}">${n}</a>` : `[${n}]`)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*\w])\*(?!\s)(.+?)\*(?!\w)/g, "$1<em>$2</em>")
    .replace(/(^|[^_\w])_(?!\s)(.+?)_(?!\w)/g, "$1<em>$2</em>");
  return out.replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${codes[+i]}</code>`);
}

function codeBlock(lang, body) {
  const label = escapeHtml(lang || "text");
  return `<div class="code-block"><div class="code-head"><span>${label}</span>` +
    `<button type="button" class="copy-code">Copy</button></div>` +
    `<pre><code>${escapeHtml(body.replace(/\n$/, ""))}</code></pre></div>`;
}

const LIST_ITEM = { ul: /^\s*[-*+]\s+(.*)$/, ol: /^\s*\d+[.)]\s+(.*)$/ };

function renderBlocks(text, citeHref) {
  const lines = text.split("\n");
  const html = [];
  let para = [];
  const inline = (s) => renderInline(s, citeHref);
  const flush = () => {
    if (para.length) html.push(`<p>${para.map(inline).join("<br>")}</p>`);
    para = [];
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const heading = line.match(/^(#{1,4})\s+(.*)$/);
    const listType = LIST_ITEM.ul.test(line) ? "ul" : LIST_ITEM.ol.test(line) ? "ol" : null;

    if (!line.trim()) { flush(); continue; }
    if (heading) {
      flush();
      const level = heading[1].length + 2; // # -> h3; chat answers never need h1/h2
      html.push(`<h${level}>${inline(heading[2])}</h${level}>`);
    } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      flush();
      html.push("<hr>");
    } else if (listType) {
      flush();
      const items = [];
      while (i < lines.length && LIST_ITEM[listType].test(lines[i])) {
        items.push(`<li>${inline(lines[i].match(LIST_ITEM[listType])[1])}</li>`);
        i++;
      }
      i--;
      html.push(`<${listType}>${items.join("")}</${listType}>`);
    } else if (/^>\s?/.test(line)) {
      flush();
      const quoted = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) quoted.push(lines[i++].replace(/^>\s?/, ""));
      i--;
      html.push(`<blockquote>${renderBlocks(quoted.join("\n"), citeHref)}</blockquote>`);
    } else {
      para.push(line);
    }
  }
  flush();
  return html.join("");
}

/**
 * @param {string} src  Markdown text (may be partial while streaming)
 * @param {{citeHref?: (n: string) => string}} [opts]
 * @returns {string} safe HTML
 */
export function renderMarkdown(src, { citeHref } = {}) {
  const out = [];
  let last = 0;
  for (const m of String(src).matchAll(FENCE_RE)) {
    out.push(renderBlocks(src.slice(last, m.index), citeHref));
    out.push(codeBlock(m[1], m[2]));
    last = m.index + m[0].length;
  }
  out.push(renderBlocks(String(src).slice(last), citeHref));
  return out.join("");
}
