'use strict';
const $ = id => document.getElementById(id);
let session = {}, entries = [], rows = {}, open = null, pollTimer, logTimer, clockSkew = 0;

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k in node ? node[k] = v : node.setAttribute(k, v);
  node.append(...children.filter(c => c != null));
  return node;
}

async function api(method, path, body) {
  const options = { method, headers: {} };
  if (method !== 'GET') {
    options.headers = { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf || '' };
    options.body = JSON.stringify(body || {});
  }
  const response = await fetch('/api/' + path, options);
  clockSkew = Date.parse(response.headers.get('Date')) - Date.now() || 0;
  const data = await response.json();
  if ((response.status === 401 && !['login', 'password'].includes(path)) ||
      (response.status === 403 && data.error === 'Reload the page and try again')) location.reload();
  if (!response.ok) throw Object.assign(new Error(data.error), { conflicts: data.conflicts, status: response.status });
  return data;
}

let toastTimer;
function toast(text) {
  $('toast').textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').textContent = '', 7000);
}

async function begin() {
  session = await api('GET', 'session');
  if (!session.csrf) return passwordForm(true);
  $('top').hidden = $('tools').hidden = false;
  $('settings').hidden = !session.local;
  $('logout').hidden = !session.protected;
  for (const node of document.querySelectorAll('.edit')) node.hidden = !session.edit;
  if (session.edit) discover();
  return poll();
}

function passwordForm(login) {
  const current = el('input', { type: 'password', required: true, autocomplete: 'current-password' });
  const next = el('input', { type: 'password', minLength: 10, maxLength: 200, required: !session.protected, autocomplete: 'new-password' });
  const error = el('p', { className: 'error', role: 'alert' });
  const form = el('form', { className: login ? 'login' : '' },
    el('h2', {}, login ? 'Sign in to Bashpanel' : 'Password'),
    login || session.protected ? field(login ? 'Password' : 'Current password', current) : null,
    login ? null : field('New password', next, session.protected ? 'Leave blank to remove the password. All sessions will end.' : 'Use at least 10 characters. You will need to sign in on every device.'),
    error, buttons(el('button', { className: 'primary' }, login ? 'Sign in' : 'Save password'), login ? null : cancel()));
  form.onsubmit = async event => {
    event.preventDefault();
    try {
      if (login) await api('POST', 'login', { password: current.value });
      else await api('POST', 'password', { old: current.value, new: next.value });
      location.reload();
    } catch (e) { error.textContent = e.message; }
  };
  if (login) $('main').replaceChildren(form); else dialog(form);
  form.querySelector('input').focus();
}

async function discover(show = false) {
  $('scan').disabled = true;
  try {
    const { files, folders, missing } = await api('GET', 'edit/discover');
    const seen = JSON.parse(localStorage.getItem('seenScripts') || '{}');
    const fresh = new Set(files.filter(f => seen[f.path] !== f.modified));
    $('found').hidden = !fresh.size;
    $('found').textContent = fresh.size;
    if (!show) return;
    const list = el('div', { className: 'files results' });
    for (const f of files) {
      const name = f.path.split(/[\\/]/).pop();
      list.append(el('button', { onclick: () => editEntry(null, f.path) },
        el('strong', {}, name), fresh.has(f) ? el('span', { className: 'new' }, seen[f.path] ? 'Changed' : 'New') : null,
        el('div', { className: 'meta' }, f.path + ' · ' + when(f.modified))));
    }
    const onlyNew = el('input', { type: 'checkbox', checked: fresh.size > 0 });
    onlyNew.onchange = () => files.forEach((f, i) => list.children[i].hidden = onlyNew.checked && !fresh.has(f));
    onlyNew.onchange();
    dialog(el('h2', {}, 'Scan results'),
      el('p', {}, `Files found: ${files.length} · Folders scanned: ${folders}`),
      missing.length ? el('p', { className: 'error' }, 'Could not read: ' + missing.join(', ')) : null,
      fresh.size && fresh.size < files.length ? el('label', {}, onlyNew, ' New and changed only (' + fresh.size + ')') : null,
      files.length ? list : el('p', {}, 'No new scripts found.'),
      buttons(el('button', { onclick: editSettings }, 'Edit scan folders'),
        el('button', { onclick: () => $('dialog').close() }, 'Close')));
    localStorage.setItem('seenScripts', JSON.stringify(Object.fromEntries(files.map(f => [f.path, f.modified]))));
    $('found').hidden = true;
  } catch (e) { toast(e.message); }
  finally { $('scan').disabled = false; }
}

const STATES = {
  running: ['Running', 'good'], starting: ['Starting', 'wait'], stopping: ['Stopping', 'wait'],
  stopped: ['Off', ''], unresponsive: ['Waiting for port', 'bad'], crashed: ['Stopped unexpectedly', 'bad'],
  foreign: ['Port in use', 'bad'], on: ['On', 'good'], ok: ['Done', 'good'], failed: ['Failed', 'bad'], aborted: ['Cancelled', ''],
};
const ACTIVE = ['running', 'starting', 'unresponsive', 'stopping'];

function duration(since) {
  let s = Math.max(0, Math.floor((Date.now() + clockSkew) / 1000 - since));
  const d = Math.floor(s / 86400), h = Math.floor(s / 3600) % 24, m = Math.floor(s / 60) % 60;
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : m ? `${m}m ${s % 60} s` : `${s} s`;
}
const when = t => new Date(t * 1000).toLocaleString('en-GB', { dateStyle: 'short', timeStyle: 'medium' });

function describe(e) {
  let [text, tone] = STATES[e.state];
  if (e.kind === 'task' && e.state === 'stopped') text = 'Never run';
  if (e.kind === 'switch') {
    if (e.state === 'stopped' && !e.run) text = 'Unknown';
    if (e.state === 'starting') text = 'Turning on';
    if (e.state === 'stopping') text = 'Turning off';
    if (e.state === 'failed') text = `${e.run.endsWith('-stop') ? 'Switch off' : 'Switch on'} failed`;
  }
  if (ACTIVE.includes(e.state) && e.since) text += ` for ${duration(e.since)}`;
  if (e.external) text += ', started externally';
  if (e.holder) text += `: ${e.holder}`;
  if (['ok', 'failed', 'crashed'].includes(e.state)) {
    if (e.exit_code != null) text += `, exit code ${e.exit_code}`;
    if (e.ended) text += `, ${when(e.ended)}`;
  }
  return [text, tone];
}

let pollNumber = 0;
async function poll() {
  const number = ++pollNumber;
  clearTimeout(pollTimer);
  try {
    const data = await api('GET', 'status');
    if (number !== pollNumber) return;
    entries = data.entries;
    $('host').textContent = data.host;
    $('offline').hidden = true;
    render();
  } catch (e) {
    if (number !== pollNumber) return;
    $('offline').hidden = false;
    $('offline').textContent = (e.status ? e.message : 'Status unavailable.') + ' Showing the last known state.';
  }
  pollTimer = setTimeout(poll, document.hidden ? 10000 : entries.some(e => e.busy || ['starting', 'stopping'].includes(e.state)) ? 650 : 2000);
}

function render() {
  const shape = JSON.stringify(entries.map(e => [e.id, e.name, e.kind, e.path, e.needs_choice, e.choices, e.group, e.ports]));
  if ($('main').dataset.shape !== shape || !$('main').childElementCount) {
    $('main').dataset.shape = shape;
    rows = {};
    const section = (title, kind, hint) => [el('h2', {}, title, kind === 'service' ? el('span', { id: 'count' }) : null), el('div', { className: 'list ' + kind },
      ...entries.filter(e => e.kind === kind).map(makeRow),
      entries.some(e => e.kind === kind) ? null : el('div', { className: 'empty' }, hint))];
    $('main').replaceChildren(...section('Services', 'service', 'Add a server or a background process to get started.'),
      ...(entries.some(e => e.kind === 'switch') ? section('Switches', 'switch') : []),
      ...section('Tasks', 'task', 'Use Scan to find scripts or Add to link a file.'));
    if (open && rows[open.id]) showLog(open.id, open.run); else open = null;
  }
  const services = entries.filter(e => e.kind === 'service');
  $('count').textContent = services.filter(e => e.state === 'running').length + ' of ' + services.length + ' running';
  for (const e of entries) updateRow(e);
  filterRows();
}

function filterRows() {
  const q = $('filter').value.trim().toLowerCase();
  const active = $('active').getAttribute('aria-pressed') === 'true';
  for (const e of entries) {
    rows[e.id].node.hidden = ![e.name, e.path, e.group, ...e.ports].join(' ').toLowerCase().includes(q)
      || (active && !ACTIVE.includes(e.state) && e.state !== 'on');
  }
  for (const list of document.querySelectorAll('.list')) {
    list.previousElementSibling.hidden = list.hidden = !!(q || active) && !list.querySelector('.row:not([hidden])');
  }
  $('none').hidden = !!document.querySelector('.list:not([hidden])');
}

function makeRow(e) {
  const r = rows[e.id] = {};
  r.state = el('div', { className: 'state' });
  r.start = el('button', { onclick: () => act(e.id, 'start') }, { task: 'Run', switch: 'On', service: 'Start' }[e.kind]);
  r.restart = el('button', { onclick: () => act(e.id, 'restart') }, 'Restart');
  r.stop = el('button', { onclick: () => act(e.id, 'stop') });
  r.choice = e.needs_choice ? el('select', { 'aria-label': `Choose a file for ${e.name}` },
    el('option', { value: '' }, e.choices.length ? 'Choose a file' : 'No files found'),
    ...e.choices.map(c => el('option', { value: c }, c))) : null;
  r.logButton = el('button', { onclick: () => open?.id === e.id ? closeLog() : showLog(e.id), 'aria-expanded': 'false' }, 'Log');
  const facts = [e.ports.length ? 'Port ' + e.ports.join(', ') : '', e.group, e.path.split(/[\\/]/).pop()];
  r.node = el('div', { className: 'row' },
    el('div', {}, el('div', { className: 'name' }, e.name, r.state), el('div', { className: 'meta', title: e.path }, facts.filter(Boolean).join(' · '))),
    el('div', { className: 'buttons' }, r.choice, r.start, e.kind === 'service' ? r.restart : null, r.stop, r.logButton,
      session.edit ? el('button', { className: 'pencil', title: 'Edit', 'aria-label': e.name + ' settings', onclick: () => editEntry(e.id) }, '✎') : null));
  return r.node;
}

function updateRow(e) {
  const r = rows[e.id], active = ACTIVE.includes(e.state), [text, tone] = describe(e);
  if (r.state.textContent !== text) r.state.textContent = text;
  r.state.className = 'state ' + tone;
  r.stop.className = active || e.state === 'on' ? 'danger' : '';
  r.start.hidden = active;
  r.start.disabled = e.busy || e.state === 'foreign';
  r.start.className = active ? '' : 'primary';
  r.restart.hidden = !active; r.restart.disabled = e.busy;
  r.stop.hidden = !active && e.state !== 'crashed'; r.stop.disabled = e.busy;
  if (!active && open?.id === e.id && open.run === e.run && e.exit_code != null && open.option)
    open.option.textContent = open.option.textContent.replace(/running$/, `exit code ${e.exit_code}`);
  r.stop.textContent = e.state === 'crashed' ? 'Dismiss' : e.kind === 'task' ? 'Cancel' : 'Stop';
  if (e.kind === 'switch') {
    const unknown = e.state === 'failed' || (e.state === 'stopped' && !e.run);
    r.start.hidden = e.state !== 'stopped' && !unknown;
    r.stop.hidden = e.state === 'stopped' && !unknown;
    r.stop.textContent = active ? 'Cancel' : 'Off';
  }
}

async function act(id, action, more = {}) {
  const e = entries.find(x => x.id === id), body = { ...more };
  if (action !== 'stop' && rows[id].choice) {
    body.choice = rows[id].choice.value;
    if (!body.choice) { rows[id].choice.focus(); return toast('Choose a file first.'); }
  }
  for (const b of [rows[id].start, rows[id].stop, rows[id].restart]) b.disabled = true;
  setTimeout(poll, 250);
  try {
    await api('POST', `entries/${id}/${action}`, body);
    if (action !== 'stop' && (e.kind === 'task' || open?.id === id)) showLog(id);
    else if (e.kind === 'switch' && open?.id === id) showLog(id);
  } catch (error) {
    if (error.conflicts && await confirmBox(`Stop ${error.conflicts.join(', ')} and start ${e.name}?`,
      'Only one member of this group can run at a time.', 'Stop and start'))
      return act(id, action, { switch: true });
    if (!error.conflicts) toast(error.message);
  }
  poll();
}

function closeLog() {
  clearTimeout(logTimer);
  if (open) { rows[open.id]?.log?.remove(); rows[open.id]?.logButton.setAttribute('aria-expanded', 'false'); }
  open = null;
}

async function showLog(id, wanted) {
  closeLog();
  const mine = open = { id, run: wanted }, e = entries.find(x => x.id === id);
  const pre = el('pre', { tabIndex: 0, 'aria-label': `Log for ${e.name}` });
  const select = el('select', { 'aria-label': 'Run' });
  const box = rows[id].log = el('div', { className: 'log' }, el('div', { className: 'bar' }, select), pre);
  rows[id].node.append(box);
  rows[id].logButton.setAttribute('aria-expanded', 'true');
  let runs;
  try { runs = await api('GET', `entries/${id}/runs`); } catch (error) { return toast(error.message); }
  if (open !== mine) return;
  for (const r of runs) {
    const result = r.alive ? 'running' : r.exit_code == null ? 'no result' : `exit code ${r.exit_code}`;
    select.append(el('option', { value: r.id }, `${e.kind === 'switch' ? (r.stop ? 'Off, ' : 'On, ') : r.stop ? 'Stop script, ' : ''}${when(r.started)}, ${result}`));
  }
  if (e.external_log) select.append(el('option', { value: 'external' }, 'External log file'));
  if (!select.options.length) { pre.textContent = 'No runs yet.'; return; }
  select.value = wanted || (e.external && e.external_log && 'external') || runs.find(r => !r.stop || e.kind === 'switch')?.id || select.options[0].value;
  if (!select.value) select.selectedIndex = 0;
  select.onchange = () => showLog(id, select.value);
  const run = mine.run = select.value;
  mine.option = select.selectedOptions[0];
  let cursor = '';
  (async function follow() {
    if (open !== mine) return;
    let delay = 1000;
    try {
      const data = await api('GET', `entries/${id}/log?run=${run}&cursor=${cursor}`);
      if (open !== mine) return;
      cursor = data.cursor;
      if (data.text) { append(pre, data.text, run === 'external'); delay = 200; }
      else if (!pre.childElementCount) pre.textContent = 'No output yet.';
    } catch (error) { delay = 3000; }
    logTimer = setTimeout(follow, delay);
  })();
}

function append(pre, text, raw) {
  const atEnd = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
  if (!pre.childElementCount) pre.textContent = '';
  const part = document.createDocumentFragment();
  for (const line of text.replace(/\n$/, '').split('\n')) {
    const [time, stream, ...rest] = raw ? ['', 'O', line] : line.split('\t');
    const clean = rest.join('\t').replace(/\x1b\[[0-9;?]*[A-Za-z]/g, '').replace(/\r/g, '');
    part.append(el('div', { className: stream === 'E' ? 'e' : '' }, raw ? null : el('span', { className: 't' }, time + ' '), clean));
  }
  pre.append(part);
  while (pre.childElementCount > 5000) pre.firstChild.remove();
  if (atEnd) pre.scrollTop = pre.scrollHeight;
}

function dialog(...content) {
  $('dialog').replaceChildren(...content.filter(Boolean));
  if (!$('dialog').open) $('dialog').showModal();
  $('dialog').scrollTop = 0;
}

function confirmBox(title, text, yes) {
  return new Promise(resolve => {
    const done = value => { $('dialog').onclose = null; $('dialog').close(); resolve(value); };
    dialog(el('h2', {}, title), el('p', {}, text), el('div', { className: 'buttons' },
      el('button', { className: 'primary', onclick: () => done(true) }, yes), el('button', { onclick: () => done(false) }, 'Cancel')));
    $('dialog').onclose = () => { $('dialog').onclose = null; resolve(false); };
  });
}

const lines = v => v.split('\n').map(x => x.replace(/\r$/, '')).filter(x => x.trim());
const number = v => v === '' ? null : Number(v);

function field(label, input, hint) {
  return el('label', {}, label, hint ? el('small', {}, hint) : null, input);
}
const text = (value = '', props = {}) => el('input', { type: 'text', value: value ?? '', spellcheck: false, ...props });
const area = (value = []) => el('textarea', { value: value.join('\n'), spellcheck: false });
const num = (value, props = {}) => el('input', { type: 'number', value: value ?? '', min: 1, ...props });
const buttons = (...b) => el('div', { className: 'buttons' }, ...b);
const cancel = () => el('button', { type: 'button', onclick: () => $('dialog').close() }, 'Cancel');

async function editEntry(id, path) {
  let config;
  try { config = await api('GET', 'edit/config'); } catch (e) { return toast(e.message); }
  const e = config.entries.find(x => x.id === id) || {}, f = {};
  f.name = text(e.name, { required: true });
  f.kind = el('select', {}, el('option', { value: 'service' }, 'Service (start and stop)'), el('option', { value: 'switch' }, 'Switch (on and off)'), el('option', { value: 'task' }, 'Task (run once)'));
  f.kind.value = e.kind || 'service';
  f.path = text(e.path, { required: true }); f.args = area(e.args);
  f.stop_path = text(e.stop_path); f.stop_args = area(e.stop_args);
  f.ports = text((e.ports || []).join(', ')); f.match = text(e.match);
  f.group = text(e.group); f.cwd = text(e.cwd); f.interpreter = text(e.interpreter);
  f.env = area(Object.entries(e.env || {}).map(([k, v]) => `${k}=${v}`));
  f.requires = el('select', {}, el('option', { value: '' }, 'None'),
    ...config.entries.filter(x => x.kind === 'service' && x.id !== id).map(x => el('option', { value: x.id }, x.name)));
  f.requires.value = e.requires || '';
  f.log_file = text(e.log_file); f.choice_glob = text(e.choice_glob); f.redact = area(e.redact);
  f.start_timeout = num(e.start_timeout); f.stop_timeout = num(e.stop_timeout);
  const error = el('p', { className: 'error', role: 'alert' });
  const picker = input => el('div', { className: 'pick' }, input, el('button', { type: 'button', onclick: () => browse(input, form) }, 'Browse'));
  const args = field('Arguments', f.args, 'One per line');
  const stopArgs = field('Off arguments', f.stop_args, 'One per line');
  const ports = field('Ports', f.ports, 'The first port determines status. Leave blank to track the process instead.');
  const group = field('Exclusive group', f.group, 'Only one entry in the group can run at a time');
  const stopScript = field('Stop script', picker(f.stop_path), 'Leave blank to stop the process tree. Switches reuse the same script.');
  const warning = el('p', { className: 'error', role: 'status' });
  const byKind = () => {
    const kind = f.kind.value;
    args.firstChild.textContent = kind === 'switch' ? 'On arguments' : 'Arguments';
    stopArgs.firstChild.textContent = kind === 'switch' ? 'Off arguments' : 'Stop arguments';
    stopArgs.hidden = stopScript.hidden = kind === 'task';
    ports.hidden = kind !== 'service';
    group.hidden = kind === 'switch';
  };
  f.kind.onchange = byKind;
  f.path.onchange = async () => {
    warning.textContent = '';
    if (!f.path.value) return;
    let s;
    try { s = await api('GET', 'edit/suggest?path=' + encodeURIComponent(f.path.value)); }
    catch (x) { warning.textContent = x.message; return; }
    warning.textContent = s.warning;
    if (id) return;
    f.name.value ||= s.name;
    if (s.port && !f.ports.value) {
      f.ports.value = s.port;
      const other = config.entries.find(x => x.ports.includes(s.port));
      if (other) {
        f.group.value ||= other.group;
        warning.textContent = 'Shares a port with ' + other.name + '. Check the exclusive group.';
      }
    }
    if (s.kind && !f.args.value && !f.stop_args.value) {
      f.kind.value = s.kind; f.args.value = s.args.join('\n'); f.stop_args.value = s.stop_args.join('\n');
      f.stop_path.value = s.stop_path;
      byKind();
    }
  };
  byKind();
  const form = el('form', {}, el('h2', {}, id ? `${e.name} settings` : 'Add entry'),
    field('Script', picker(f.path), 'Link an existing file: ' + session.extensions.join(', ')), warning,
    el('div', { className: 'two' }, field('Name', f.name), field('Type', f.kind)),
    args, stopArgs, ports,
    el('details', {}, el('summary', {}, 'Advanced'),
      group, stopScript,
      field('Interpreter', f.interpreter, 'Defaults to the configured interpreter. Example: py -3.12'),
      field('Working directory', f.cwd, 'Defaults to the script folder'),
      field('Environment variables', f.env, 'NAME=value, one per line'),
      field('Process pattern', f.match, 'Regex for the process listening on the port. Defaults to the script folder.'),
      field('Requires', f.requires, 'Start this service first'),
      field('External log file', f.log_file),
      field('File picker', f.choice_glob, 'Append a filename as the last argument. Example: C:\\files\\*.txt'),
      field('Redact in logs', f.redact, 'One regex per line. Use a capture group to hide just that part.'),
      el('div', { className: 'two' }, field('Start timeout (s)', f.start_timeout, 'Default if blank'), field('Stop timeout (s)', f.stop_timeout, 'Default if blank'))),
    error, buttons(el('button', { className: 'primary' }, 'Save'), cancel(),
      id ? el('button', { type: 'button', onclick: () => move(id, -1) }, 'Move up') : null,
      id ? el('button', { type: 'button', onclick: () => move(id, 1) }, 'Move down') : null,
      id ? el('button', { type: 'button', className: 'danger', onclick: () => remove(id, e.name) }, 'Remove') : null));
  form.onsubmit = async event => {
    event.preventDefault();
    const value = Object.fromEntries(Object.entries(f).map(([k, n]) => [k, n.value]));
    for (const k of ['args', 'stop_args', 'redact']) value[k] = lines(value[k]);
    for (const k of ['start_timeout', 'stop_timeout']) value[k] = number(value[k]);
    value.ports = value.ports.split(/[\s,;]+/).filter(Boolean).map(Number);
    value.env = Object.fromEntries(lines(value.env).map(l => { const i = l.indexOf('='); return i < 0 ? [l + '=', ''] : [l.slice(0, i).trim(), l.slice(i + 1)]; }));
    try {
      await api(id ? 'PUT' : 'POST', 'edit/entries' + (id ? '/' + id : ''), value);
      $('dialog').close(); toast('Saved.'); poll();
    } catch (e) { error.textContent = e.message; error.scrollIntoView({ block: 'nearest' }); }
  };
  dialog(form);
  if (path) {
    f.kind.value = 'task';
    byKind();
    f.path.value = path;
    await f.path.onchange();
  }
}

async function move(id, delta) {
  try { await api('POST', `edit/entries/${id}/move`, { delta }); poll(); } catch (e) { toast(e.message); }
}

async function remove(id, name) {
  if (!await confirmBox(`Remove ${name}?`, 'This unlinks the entry. The script and previous logs stay on disk.', 'Remove')) return;
  try { await api('DELETE', 'edit/entries/' + id); poll(); } catch (e) { toast(e.message); }
}

async function browse(input, back) {
  const list = el('div', { className: 'files' }), here = el('p', { className: 'meta' });
  const base = p => p.split(/[\\/]/).filter(Boolean).pop() || p;
  async function go(path) {
    let data;
    try { data = await api('GET', 'edit/browse?path=' + encodeURIComponent(path)); }
    catch (e) { if (path) return go(''); return toast(e.message); }
    here.textContent = data.path || 'Drives';
    list.replaceChildren(...(data.parent == null ? [] : [el('button', { onclick: () => go(data.parent) }, '↑ Parent folder')]),
      ...data.folders.map(p => el('button', { onclick: () => go(p) }, data.path ? base(p) + '/' : p)),
      ...data.files.map(p => el('button', { className: 'file', onclick: () => { input.value = p; dialog(back); input.onchange?.(); } }, base(p))));
  }
  dialog(el('h2', {}, 'Choose a script'), here, list, buttons(el('button', { onclick: () => dialog(back) }, 'Back')));
  go(input.value.replace(/[^\\/]*$/, ''));
}

async function editSettings() {
  const parts = [el('h2', {}, 'Settings')];
  if (session.edit) {
    let config;
    try { config = await api('GET', 'edit/config'); } catch (e) { return toast(e.message); }
    const s = config.settings, f = {}, error = el('p', { className: 'error', role: 'alert' });
    const check = (value, label) => { const box = el('input', { type: 'checkbox', checked: value }); return [box, el('label', { className: 'check' }, box, label)]; };
    const [auto, autoLabel] = check(config.autostart, 'Start Bashpanel at sign-in');
    const [remote, remoteLabel] = check(s.remote_edit, 'Allow editing over LAN');
    for (const k of ['port', 'keep_runs', 'log_mb', 'start_timeout', 'stop_timeout', 'session_hours']) f[k] = num(s[k], { required: true });
    for (const k of ['bind', 'interpreter_ps1', 'interpreter_py', 'interpreter_sh']) f[k] = text(s[k], { required: true });
    for (const k of ['networks', 'hosts', 'scan_dirs']) f[k] = area(s[k]);
    const scope = el('select', {}, el('option', {value:'127.0.0.1'}, 'This PC only'),
      el('option', {value:'0.0.0.0'}, 'Local network'), el('option', {value:'custom'}, 'Custom IP'));
    scope.value = ['127.0.0.1', '0.0.0.0'].includes(s.bind) ? s.bind : 'custom';
    const address = field('Bind address', f.bind);
    const notice = el('p', { className: 'meta' }, session.protected ? 'HTTP is unencrypted. Use a trusted network only.' : 'Anyone on an allowed network can run entries and read logs without a password.');
    scope.onchange = () => {
      address.hidden = scope.value !== 'custom';
      if (address.hidden) f.bind.value = scope.value;
      notice.hidden = scope.value === '127.0.0.1';
    };
    scope.onchange();
    remote.disabled = !session.protected;
    const form = el('form', {}, autoLabel,
      field('Additional scan folders', f.scan_dirs, 'One folder per line. Linked script folders are scanned automatically, without subfolders.'),
      el('div', { className: 'two' }, field('Access', scope), field('Port', f.port)), address, notice,
      el('button', { type: 'button', onclick: () => passwordForm(false) }, session.protected ? 'Change or remove password' : 'Set password'),
      el('details', {}, el('summary', {}, 'Network and permissions'), remoteLabel,
        el('p', { className: 'meta' }, 'Remote editing requires a password and allows running arbitrary scripts on this PC.'),
        field('Session lifetime (hours)', f.session_hours), field('Allowed networks', f.networks, 'One private CIDR per line'),
        field('Additional hostnames', f.hosts, 'Optional local aliases')),
      el('details', {}, el('summary', {}, 'Logs and timeouts'), el('div', { className: 'two' },
        field('Runs to keep', f.keep_runs, 'Per entry'), field('Log size per run (MB)', f.log_mb),
        field('Start timeout (s)', f.start_timeout), field('Stop timeout (s)', f.stop_timeout))),
      el('details', {}, el('summary', {}, 'Interpreters'), field('PowerShell', f.interpreter_ps1), field('Python', f.interpreter_py), field('Bash', f.interpreter_sh)),
      error, buttons(el('button', { className: 'primary' }, 'Save'), cancel()));
    form.onsubmit = async event => {
      event.preventDefault();
      const value = { autostart: auto.checked, remote_edit: remote.checked };
      for (const [k, n] of Object.entries(f)) value[k] = Array.isArray(s[k]) ? lines(n.value) : typeof s[k] === 'number' ? Number(n.value) : n.value;
      try {
        const r = await api('PUT', 'edit/settings', value);
        if (r.port !== s.port || s.bind !== value.bind) {
          const ip = ({'0.0.0.0':'127.0.0.1', '::':'::1'})[value.bind] || value.bind;
          location.href = 'http://' + (ip.includes(':') ? '[' + ip + ']' : ip) + ':' + r.port + '/';
        }
        else { $('dialog').close(); toast('Saved.'); discover(); }
      } catch (e) { error.textContent = e.message; }
    };
    parts.push(form);
  }
  dialog(...parts);
}

$('add').onclick = () => editEntry();
$('scan').onclick = () => discover(true);
$('filter').oninput = filterRows;
$('active').onclick = () => {
  $('active').setAttribute('aria-pressed', $('active').getAttribute('aria-pressed') !== 'true');
  filterRows();
};
$('settings').onclick = editSettings;
$('logout').onclick = async () => { await api('POST', 'logout'); location.reload(); };
document.addEventListener('visibilitychange', () => { if (!document.hidden && session.csrf) poll(); });
begin().catch(() => { $('offline').hidden = false; setTimeout(() => location.reload(), 5000); });
