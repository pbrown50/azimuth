// Azimuth setup wizard. Talks only to the local setup server (onboarding/onboard.py).
const TOKEN = document.querySelector('meta[name="setup-token"]').content;
const POLL_MS = 1200;
const STEPS = 4;

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => [...document.querySelectorAll(sel)];

const ui = {
  step: 0,
  state: null,
  removals: new Set(),   // secret keys the user asked to remove on next save
  formFilled: false,
  restartNeeded: false,
};

// ------------------------------------------------------------------ API

async function api(path, body) {
  const init = { headers: { 'X-Setup-Token': TOKEN } };
  if (body !== undefined) {
    init.method = 'POST';
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch {
    throw new Error('Lost contact with setup. Is the setup window still open?');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.message || `Setup error (HTTP ${res.status}).`);
  return data;
}

// ------------------------------------------------------------------ helpers

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') node.className = v;
    else node.setAttribute(k, v);
  }
  for (const child of children) node.append(child);
  return node;
}

function showResult(node, level, message) {
  node.hidden = !message;
  node.className = `result result-${level}`;
  node.textContent = message || '';
}

function setPill(node, cls, text) {
  node.className = `pill ${cls}`;
  node.textContent = text;
}

function fillLog(pre, lines) {
  const atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
  pre.textContent = lines.join('\n');
  if (atBottom) pre.scrollTop = pre.scrollHeight;
}

function fillSelect(select, options, value) {
  select.replaceChildren(...options.map((o) => el('option', { value: o }, o)));
  if (!options.includes(value)) select.append(el('option', { value }, value));
  select.value = value;
}

// ------------------------------------------------------------------ navigation

function maxStep() {
  if (!ui.state || ui.state.problem) return 0;
  return ui.state.deps.installed ? STEPS - 1 : 1;
}

function go(step) {
  ui.step = Math.max(0, Math.min(step, maxStep()));
  $$('.step').forEach((p) => { p.hidden = p.dataset.panel !== String(ui.step); });
  renderRail();
  if (ui.step === 2) fillForm();
  refresh();
}

function isDone(i) {
  const s = ui.state;
  if (!s) return false;
  return [true, s.deps.installed, s.configured, s.server.state === 'running'][i];
}

function renderRail() {
  $$('#steps li').forEach((li, i) => {
    const btn = li.querySelector('button');
    li.classList.toggle('current', i === ui.step);
    li.classList.toggle('done', isDone(i) && i !== ui.step);
    btn.disabled = i > maxStep();
    if (i === ui.step) btn.setAttribute('aria-current', 'step'); else btn.removeAttribute('aria-current');
  });
}

// ------------------------------------------------------------------ step 1: checks

function renderChecks(s) {
  const item = (level, title, detail) => el('li', {},
    el('span', { class: `ic ${level}` }, { ok: '✓', warn: '!', info: 'i', err: '✗' }[level]),
    el('div', {}, el('b', {}, title), el('span', { class: 'd' }, detail)));
  $('[data-panel="0"] [data-next]').disabled = Boolean(s.problem);
  if (s.problem) {
    $('#checks').replaceChildren(item('err', 'Azimuth files not found', s.problem));
    return;
  }
  $('#checks').replaceChildren(
    item('ok', `Python ${s.python.version}`, `Found at ${s.python.executable}`),
    item('info', `${s.os} · Azimuth folder`, s.root),
    item('info', 'Where setup stores things',
      `Packages: ${s.venv}. Settings: ${s.env_file}` +
      (s.data_in_root ? '' : ' (the Azimuth folder is read-only, so your settings and chats are kept here instead).')),
    s.deps.installed
      ? item('ok', 'Dependencies installed', 'Already set up in .venv. You can skip ahead.')
      : item('info', 'Dependencies not installed yet', 'The next step downloads them.'),
    s.ollama.installed
      ? item('ok', 'Ollama found', 'You can use a free local model in step 3.')
      : item('info', 'Ollama not found (optional)', 'Only needed if you want a model that runs on this computer.'),
  );
}

// ------------------------------------------------------------------ step 2: install

function renderInstall(s) {
  const job = s.deps.job;
  const pill = $('#installPill');
  const btn = $('#installBtn');
  if (job === 'running') setPill(pill, 'busy', 'Installing…');
  else if (job === 'failed') setPill(pill, 'bad', 'Install failed');
  else if (s.deps.installed) setPill(pill, 'ok', 'Installed');
  else setPill(pill, '', 'Not installed');
  btn.disabled = job === 'running';
  btn.textContent = job === 'failed' ? 'Try again' : s.deps.installed ? 'Reinstall' : 'Install dependencies';
  btn.className = s.deps.installed && job !== 'failed' ? 'btn-ghost' : 'btn-primary';
  $('#installNext').disabled = !s.deps.installed || job === 'running';
}

async function startInstall() {
  $('#installLog').hidden = false;
  $('#installLog').textContent = 'Starting…';
  try {
    await api('/api/install', {});
  } catch (err) {
    $('#installLog').textContent = err.message;
  }
  refresh();
}

// ------------------------------------------------------------------ step 3: keys

function fillForm() {
  const s = ui.state;
  if (!s) return;
  const c = s.config;
  renderSaved('anthropic', 'ANTHROPIC_API_KEY', c.ANTHROPIC_API_KEY);
  renderSaved('genai', 'STARK_API_KEY', c.STARK_API_KEY);
  if (ui.formFilled) return;
  ui.formFilled = true;
  fillSelect($('#anthropicModel'), s.options.anthropic_models, c.ANTHROPIC_MODEL);
  fillSelect($('#anthropicEffort'), s.options.efforts, c.ANTHROPIC_EFFORT);
  $('#genaiModel').value = c.GENAI_MIL_MODEL;
  $('#ollamaOn').checked = Boolean(c.OLLAMA_MODEL);
  $('#ollamaModel').value = c.OLLAMA_MODEL || s.options.defaults.OLLAMA_MODEL;
  renderOllama();
}

function renderSaved(prefix, key, info) {
  const box = $(`#${prefix}Saved`);
  const input = $(`#${prefix}Key`);
  const removing = ui.removals.has(key);
  box.hidden = !info.set;
  box.classList.toggle('removing', removing);
  box.querySelector('span').textContent = removing
    ? `Saved key ${info.masked} will be removed when you save.`
    : `✓ Saved key ${info.masked}. Leave the box empty to keep it.`;
  box.querySelector('button').textContent = removing ? 'Keep it' : 'Remove';
  input.placeholder = info.set ? 'Paste a new key to replace the saved one' : input.dataset.placeholder;
}

function renderOllama() {
  const s = ui.state;
  $('#ollamaFields').hidden = !$('#ollamaOn').checked;
  $('#ollamaGet').hidden = Boolean(s?.ollama.installed);
  const pulling = s?.ollama.pull === 'running';
  $('#pullBtn').disabled = pulling;
  $('#pullBtn').textContent = pulling ? 'Downloading…' : 'Download model';
  if (pulling) $('#pullBtn').hidden = false;
}

function secretValue(prefix, key) {
  const typed = $(`#${prefix}Key`).value.trim();
  if (typed) return typed;
  return ui.removals.has(key) ? '' : null;   // "" removes, null keeps
}

function collectSettings() {
  return {
    ANTHROPIC_API_KEY: secretValue('anthropic', 'ANTHROPIC_API_KEY'),
    ANTHROPIC_MODEL: $('#anthropicModel').value,
    ANTHROPIC_EFFORT: $('#anthropicEffort').value,
    STARK_API_KEY: secretValue('genai', 'STARK_API_KEY'),
    GENAI_MIL_MODEL: $('#genaiModel').value.trim(),
    OLLAMA_MODEL: $('#ollamaOn').checked ? $('#ollamaModel').value.trim() : '',
  };
}

function testBody(provider) {
  if (provider === 'anthropic') {
    return { provider, key: $('#anthropicKey').value, model: $('#anthropicModel').value };
  }
  if (provider === 'genai') return { provider, key: $('#genaiKey').value, model: $('#genaiModel').value };
  return { provider, model: $('#ollamaModel').value };
}

async function testProvider(provider, button) {
  const out = $(`[data-result="${provider}"]`);
  button.disabled = true;
  showResult(out, 'busy', 'Testing…');
  try {
    const r = await api('/api/test', testBody(provider));
    showResult(out, r.level, r.message);
    if (provider === 'ollama') $('#pullBtn').hidden = !(r.needs_pull && r.installed);
  } catch (err) {
    showResult(out, 'error', err.message);
  } finally {
    button.disabled = false;
  }
}

async function pullModel() {
  $('#pullLog').hidden = false;
  $('#pullLog').textContent = 'Starting download…';
  try {
    await api('/api/pull', { model: $('#ollamaModel').value });
  } catch (err) {
    $('#pullLog').textContent = err.message;
  }
  refresh();
}

async function save() {
  const btn = $('#saveBtn');
  btn.disabled = true;
  showResult($('#saveError'), 'error', '');
  try {
    const r = await api('/api/save', collectSettings());
    ui.removals.clear();
    $('#anthropicKey').value = '';
    $('#genaiKey').value = '';
    ui.restartNeeded = r.restart;
    await refresh();
    go(3);
  } catch (err) {
    showResult($('#saveError'), 'error', err.message);
  } finally {
    btn.disabled = false;
  }
}

// ------------------------------------------------------------------ step 4: launch

const SERVER_PILLS = {
  stopped: ['', 'Stopped'],
  starting: ['busy', 'Starting…'],
  running: ['ok', 'Running'],
  failed: ['bad', 'Stopped with an error'],
};

function renderServer(s) {
  const sv = s.server;
  const [cls, text] = SERVER_PILLS[sv.state] || SERVER_PILLS.stopped;
  const live = sv.state === 'running' || sv.state === 'starting';
  setPill($('#serverPill'), cls, text);
  $('#serverUrl').textContent = sv.state === 'running' ? sv.url : '';
  $('#launchBtn').hidden = live;
  $('#launchBtn').textContent = sv.state === 'failed' ? 'Try again' : 'Start Azimuth';
  $('#openBtn').hidden = sv.state !== 'running';
  if (sv.url) $('#openBtn').href = sv.url;
  $('#stopBtn').hidden = !live;
  $('#restartNote').hidden = !(ui.restartNeeded && sv.state === 'running');
  if (sv.state === 'failed' && !ui.failShown) {
    ui.failShown = true;
    showResult($('#launchError'), 'error', 'Azimuth stopped unexpectedly. Open the server log below to see why.');
    $('.log-wrap').open = true;
  } else if (sv.state === 'running') {
    ui.failShown = false;
    showResult($('#launchError'), 'error', '');
  }
  renderLinks(sv.links);
}

function renderLinks(links) {
  $('#noLinks').hidden = links.length > 0;
  const key = links.map((l) => l.url).join('|');
  if (key === ui.linksKey) return;   // don't rebuild (and steal focus) every poll
  ui.linksKey = key;
  $$('.link-item').forEach((n) => n.remove());
  for (const link of links) {
    const isVerify = link.kind === 'verify';
    const who = link.to ? ` for ${link.to}` : '';
    const when = new Date(link.at * 1000).toLocaleTimeString();
    const a = el('a', { class: 'btn-primary sm', href: link.url, target: '_blank', rel: 'noopener' },
      isVerify ? 'Confirm ↗' : 'Reset ↗');
    $('#links').append(el('div', { class: 'link-item' },
      el('div', {}, el('b', {}, (isVerify ? 'Confirm account' : 'Reset password') + who),
        el('span', {}, `Received ${when}`)), a));
  }
}

async function serverAction(path) {
  showResult($('#launchError'), 'error', '');
  ui.failShown = false;
  try {
    await api(path, {});
    if (path === '/api/launch') ui.restartNeeded = false;
  } catch (err) {
    showResult($('#launchError'), 'error', err.message);
  }
  refresh();
}

async function quit() {
  try {
    await api('/api/quit', {});
  } catch { /* already gone */ }
  clearInterval(ui.timer);
  $$('.step').forEach((p) => { p.hidden = p.dataset.panel !== 'bye'; });
  $$('#steps button').forEach((b) => { b.disabled = true; });
}

// ------------------------------------------------------------------ polling

async function refreshLogs(s) {
  const jobs = [];
  if (ui.step === 1 && s.deps.job !== 'idle') jobs.push(['install', $('#installLog')]);
  if (ui.step === 2 && s.ollama.pull !== 'idle') jobs.push(['pull', $('#pullLog')]);
  if (ui.step === 3 && s.server.state !== 'stopped') jobs.push(['server', $('#serverLog')]);
  for (const [name, pre] of jobs) {
    try {
      const job = await api(`/api/job?name=${name}`);
      pre.hidden = false;
      fillLog(pre, job.lines);
    } catch { /* next poll retries */ }
  }
}

async function refresh() {
  if (ui.refreshing) return;
  ui.refreshing = true;
  try {
    const s = await api('/api/state');
    $('#loading').hidden = true;
    ui.state = s;
    renderRail();
    renderChecks(s);
    renderInstall(s);
    renderServer(s);
    if (ui.step === 2) { fillForm(); renderOllama(); }
    await refreshLogs(s);
  } catch (err) {
    $('#loading').hidden = false;
    $('#loading').textContent = err.message;
  } finally {
    ui.refreshing = false;
  }
}

function firstStep(s) {
  if (s.problem) return 0;
  if (s.deps.installed && s.configured) return 3;
  if (s.deps.installed) return 2;
  return 0;
}

// ------------------------------------------------------------------ wiring

function wire() {
  $$('#steps button').forEach((b) => b.addEventListener('click', () => go(Number(b.dataset.step))));
  $$('[data-next]').forEach((b) => b.addEventListener('click', () => go(ui.step + 1)));
  $$('[data-back]').forEach((b) => b.addEventListener('click', () => go(ui.step - 1)));
  $('#installBtn').addEventListener('click', startInstall);
  $$('[data-test]').forEach((b) => b.addEventListener('click', () => testProvider(b.dataset.test, b)));
  $$('[data-reveal]').forEach((b) => b.addEventListener('click', () => {
    const input = $(`#${b.dataset.reveal}`);
    input.type = input.type === 'password' ? 'text' : 'password';
    b.textContent = input.type === 'password' ? 'Show' : 'Hide';
  }));
  $$('[data-remove]').forEach((b) => b.addEventListener('click', () => {
    const key = b.dataset.remove;
    if (ui.removals.has(key)) ui.removals.delete(key); else ui.removals.add(key);
    fillForm();
  }));
  $$('#anthropicKey, #genaiKey').forEach((i) => { i.dataset.placeholder = i.placeholder; });
  $('#ollamaOn').addEventListener('change', renderOllama);
  $('#pullBtn').addEventListener('click', pullModel);
  $('#keysForm').addEventListener('submit', (e) => { e.preventDefault(); save(); });
  $('#saveBtn').addEventListener('click', save);
  $('#launchBtn').addEventListener('click', () => serverAction('/api/launch'));
  $('#stopBtn').addEventListener('click', () => serverAction('/api/stop'));
  $('#quitBtn').addEventListener('click', quit);
}

async function init() {
  wire();
  await refresh();
  if (ui.state) go(firstStep(ui.state));
  ui.timer = setInterval(refresh, POLL_MS);
}

init();
