import { test } from "node:test";
import assert from "node:assert/strict";
import { renderMarkdown, escapeHtml } from "../app/static/js/markdown.js";

test("escapes HTML so model output cannot inject tags", () => {
  const html = renderMarkdown('<img src=x onerror="alert(1)"> **hi**');
  assert.ok(!html.includes("<img"));
  assert.ok(html.includes("&lt;img"));
  assert.ok(html.includes("<strong>hi</strong>"));
});

test("escapeHtml covers all five special characters", () => {
  assert.equal(escapeHtml(`&<>"'`), "&amp;&lt;&gt;&quot;&#39;");
});

test("paragraphs split on blank lines; single newlines become <br>", () => {
  assert.equal(renderMarkdown("a\nb\n\nc"), "<p>a<br>b</p><p>c</p>");
});

test("bold, italic, and inline code", () => {
  const html = renderMarkdown("**b** *i* _j_ `x < y`");
  assert.ok(html.includes("<strong>b</strong>"));
  assert.ok(html.includes("<em>i</em>"));
  assert.ok(html.includes("<em>j</em>"));
  assert.ok(html.includes("<code>x &lt; y</code>"));
});

test("markup inside inline code is left alone", () => {
  assert.ok(renderMarkdown("`**not bold**`").includes("<code>**not bold**</code>"));
});

test("snake_case words are not italicized", () => {
  assert.ok(!renderMarkdown("use my_var_name here").includes("<em>"));
});

test("fenced code block with language and copy button", () => {
  const html = renderMarkdown("before\n```python\nprint('<hi>')\n```\nafter");
  assert.ok(html.includes('<div class="code-block">'));
  assert.ok(html.includes("<span>python</span>"));
  assert.ok(html.includes("print(&#39;&lt;hi&gt;&#39;)"));
  assert.ok(html.includes('class="copy-code"'));
  assert.ok(html.startsWith("<p>before</p>"));
  assert.ok(html.endsWith("<p>after</p>"));
});

test("unclosed fence while streaming still renders as code", () => {
  const html = renderMarkdown("```js\nconst a = 1;");
  assert.ok(html.includes("<pre><code>const a = 1;</code></pre>"));
});

test("headings map to h3-h6", () => {
  assert.equal(renderMarkdown("# Title"), "<h3>Title</h3>");
  assert.equal(renderMarkdown("### Sub"), "<h5>Sub</h5>");
});

test("unordered and ordered lists", () => {
  assert.equal(renderMarkdown("- a\n- b"), "<ul><li>a</li><li>b</li></ul>");
  assert.equal(renderMarkdown("1. a\n2. b"), "<ol><li>a</li><li>b</li></ol>");
});

test("blockquote and horizontal rule", () => {
  assert.equal(renderMarkdown("> quoted"), "<blockquote><p>quoted</p></blockquote>");
  assert.equal(renderMarkdown("---"), "<hr>");
});

test("only http(s) links become anchors", () => {
  const ok = renderMarkdown("[doc](https://armypubs.army.mil/x)");
  assert.ok(ok.includes('<a href="https://armypubs.army.mil/x" target="_blank" rel="noopener noreferrer">doc</a>'));
  const bad = renderMarkdown("[x](javascript:alert(1))");
  assert.ok(!bad.includes("<a "));
});

test("citations link to sources when citeHref is given", () => {
  const html = renderMarkdown("claim [2]", { citeHref: (n) => `#t1-src-${n}` });
  assert.ok(html.includes('<a class="cite" href="#t1-src-2" data-n="2">2</a>'));
  assert.equal(renderMarkdown("claim [2]"), "<p>claim [2]</p>");
});
