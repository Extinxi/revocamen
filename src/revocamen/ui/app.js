// The pages of the window. All text goes in with textContent, never as HTML, because
// requests, paths and file contents can hold anything.
'use strict';

const page = document.getElementById('page');
const WORDS = {
  not_asked: { sign: '✕', word: 'Not asked for' },
  unsure: { sign: '?', word: 'Unsure' },
  needed: { sign: '✓', word: 'Needed for it' },
  asked: { sign: '✓', word: 'Asked for' },
};
const KINDS = { created: 'New file', edited: 'Changed', deleted: 'Deleted', moved: 'Moved' };
const TOOLS = { 'claude-code': 'Claude Code', pasted: 'Pasted request' };
const SHOWN = 100; // tasks in the list
const AT_ONCE = 100; // rows shown before "Show more"
let visit = 0; // goes up with every page, so that a slow answer never lands on another page

// --- Small helpers

function el(name, given, ...children) {
  const node = document.createElement(name);
  for (const [key, value] of Object.entries(given || {})) {
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key in node && key !== 'list') node[key] = value;
    else if (value !== null) node.setAttribute(key, value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== false));
  return node;
}

// Our own line drawings, each on a square of 24 by 24.
const ICONS = {
  tasks: 'M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01',
  paste: 'M9 4h6v3H9zM9 5.5H6V20h12V5.5h-3M9 12h6M9 16h4',
  settings: 'M4 7h9M19 7h1M4 17h1M11 17h9M13 7a3 3 0 1 0 6 0a3 3 0 1 0-6 0M5 17a3 3 0 1 0 6 0a3 3 0 1 0-6 0',
  asked: 'M5 12.5l4.5 4.5L19 7.5',
  not_asked: 'M7 7l10 10M17 7L7 17',
  unsure: 'M9 9.2a3 3 0 1 1 4.4 2.7c-.9.5-1.4 1.1-1.4 2.1M12 17.5h.01',
  problem: 'M12 6v7.5M12 17.5h.01',
  none: 'M7 12h10',
  going: 'M12 7v5l3 2M4 12a8 8 0 1 0 16 0a8 8 0 1 0-16 0',
};
function icon(name) {
  const make = (tag) => document.createElementNS('http://www.w3.org/2000/svg', tag);
  const [drawing, line] = [make('svg'), make('path')];
  drawing.setAttribute('class', 'icon');
  drawing.setAttribute('viewBox', '0 0 24 24');
  drawing.setAttribute('aria-hidden', 'true');
  line.setAttribute('d', ICONS[name]);
  drawing.append(line);
  return drawing;
}

async function call(name, ...given) {
  const answer = await window.pywebview.api[name](...given);
  if (!answer.ok) throw new Error(answer.message);
  return answer.data;
}

function say(text) {
  const line = el('div', {}, text);
  document.getElementById('says').append(line);
  setTimeout(() => line.remove(), 7000);
}

// Runs what a button does. The button can't be pressed twice, and errors are shown.
function press(work) {
  return async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try { await work(event); } catch (error) { say(error.message); } finally { button.disabled = false; }
  };
}

const button = (text, work, kind = 'plain') => el('button', { className: kind, type: 'button', onclick: press(work) }, text);
const many = (number, one, more = `${one}s`) => `${number.toLocaleString()} ${number === 1 ? one : more}`;
const bytes = (n) => n < 1e6 ? `${Math.ceil(n / 1e3)} KB` : n < 1e9 ? `${(n / 1e6).toFixed(0)} MB` : `${(n / 1e9).toFixed(1)} GB`;
const when = (ms) => new Date(ms).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
const lastName = (path) => path.split(/[\\/]/).filter(Boolean).pop() || path;
const card = (...children) => el('div', { className: 'card' }, ...children);
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

// Waits 3 seconds, or until the window can be seen again.
let wake = () => {};
document.addEventListener('visibilitychange', () => wake());
const pause = () => new Promise((done) => { wake = done; setTimeout(done, 3000); });

// Does `work` every 3 seconds for as long as a page is open. Not while the window is hidden.
async function keep(mine, work, atOnce = false) {
  for (let first = atOnce; ; first = false) {
    await (first ? wait(0) : pause());
    if (mine !== visit) return;
    if (!document.hidden) await work().catch(() => {}); // the next time may go well
  }
}

function took(task) {
  if (task.ended_ms === null) return task.ending === 'not seen' ? 'end not seen' : 'still going on';
  const seconds = Math.round((task.ended_ms - task.started_ms) / 1000);
  return seconds < 60 ? `${seconds} s` : `${Math.round(seconds / 60)} min`;
}

function tag(label, text) {
  const { sign, word } = WORDS[label];
  return el('span', { className: `tag ${label}` }, el('span', { 'aria-hidden': 'true' }, `${sign} `), text || word);
}

function path(text, old) {
  const cut = text.lastIndexOf('/') + 1;
  const name = [text.slice(0, cut), el('b', {}, text.slice(cut))];
  return el('span', { className: 'path' }, ...(old ? [`${old} → `] : []), ...name);
}

function note(kind, ...children) { return el('div', { className: `note ${kind}` }, ...children); }

// Shows a job until it is done, and gives its result. Gives null if `going` says that
// nobody is looking any more. The job itself goes on.
async function follow(id, place, going = () => true) {
  const words = el('p', { className: 'soft' }, 'Starting…');
  const line = el('progress', { 'aria-label': 'Progress' });
  const stop = button('Stop', async () => { await call('stop', id); });
  stop.hidden = true;
  place.replaceChildren(words, line, stop);
  try {
    for (;;) {
      if (!going()) return null;
      const job = await call('job', id);
      if (job.state === 'done') return job.result;
      if (job.state !== 'running') throw new Error(job.message);
      if (words.textContent !== job.message) words.textContent = job.message;
      if (job.total) { line.max = job.total; line.value = job.done; } else line.removeAttribute('value');
      stop.hidden = !job.can_stop;
      await wait(300);
    }
  } finally { place.replaceChildren(); }
}

// Opens a page. `make` returns its nodes, and an error becomes the page.
let current = null; // the page of a task, if that is open
async function open(name, make) {
  const mine = ++visit;
  current = null;
  call('visible_task', null).catch(() => {}); // the page of a task says its own right after
  menu(name);
  let nodes;
  try { nodes = await make(); } catch (error) {
    nodes = [el('h1', {}, 'That didn’t work'), el('p', {}, error.message), button('Go to your tasks', showTasks)];
  }
  if (mine !== visit) return;
  page.replaceChildren(...nodes);
  page.scrollTop = 0;
  page.focus();
}

function menu(current) {
  const pages = [['tasks', 'Tasks', showTasks], ['paste', 'Paste a request', showPaste], ['settings', 'Settings', () => showSettings()]];
  document.getElementById('menu').replaceChildren(...pages.map(([name, text, go]) =>
    el('button', { type: 'button', onclick: go, 'aria-current': name === current ? 'page' : null }, icon(name), text)));
}

// What is set up, at the foot of the menu. A click opens that part of the settings.
async function status() {
  const [seen, ready] = await Promise.all([call('overview'), call('model_ready')]);
  const line = (on, text, part) => el('button', { type: 'button', onclick: () => showSettings(part) },
    el('span', { className: on ? 'dot on' : 'dot', 'aria-hidden': 'true' }), text);
  document.getElementById('status').replaceChildren(
    line(seen.folders.length > 0, `${many(seen.folders.length, 'folder')} protected`, 'folders'),
    line(seen.claude.connected, seen.claude.connected ? 'Claude Code connected' : 'Claude Code not connected', 'tools'),
    line(ready, ready ? 'Local model ready' : 'Local model not found', 'tools'),
  );
}

// Light or dark: what the person chose, or what Windows is set to.
const windowsIsDark = matchMedia('(prefers-color-scheme: dark)');
let look = 'windows';
function paint() {
  document.documentElement.dataset.theme = look === 'dark' || (look === 'windows' && windowsIsDark.matches) ? 'dark' : 'light';
}
windowsIsDark.addEventListener('change', paint);

// --- First start

function showWelcome(step = 1) {
  return open('welcome', async () => {
    const seen = await call('overview');
    const names = ['Choose folders', 'Connect Claude Code', 'Local model'];
    const top = [
      el('h1', {}, 'Check what the AI did, and undo what you didn’t ask for'),
      el('p', { className: 'lead' }, 'Revocamen saves your folders before and after an AI works in them. Everything stays on this PC.'),
      el('ol', { className: 'steps' }, names.map((name, n) => el('li', { 'aria-current': n + 1 === step ? 'step' : null }, el('b', {}, String(n + 1)), name))),
    ];
    if (step === 1) return [...top, ...folders(seen, () => showWelcome(1)),
      el('div', { className: 'bar' }, el('span', { className: 'soft' }, 'You can change this later.'),
        el('button', { type: 'button', className: 'do', disabled: !seen.folders.length, onclick: () => showWelcome(2) }, 'Next'))];
    if (step === 2) return [...top, ...await claude(seen, () => showWelcome(2)),
      el('div', { className: 'bar' }, button('Back', () => showWelcome(1)), button(seen.claude.connected ? 'Next' : 'Skip this', () => showWelcome(3), 'do'))];
    return [...top, ...await model(() => showWelcome(3)), el('h2', {}, 'In the background'), await background(),
      el('div', { className: 'bar' }, button('Back', () => showWelcome(2)), button('Done', async () => { await call('finish_welcome'); status(); showTasks(); }, 'do'))];
  });
}

function folders(seen, again) {
  const place = el('div', { role: 'status', className: 'place' });
  async function add(pick, name) {
    await follow(await call('protect', pick, []), place);
    say(`${name} is protected.`);
    status();
    again();
  }
  const rows = seen.folders.map((folder) => el('div', { className: 'setting wraps' },
    el('div', {}, el('h3', {}, lastName(folder.path)), el('span', { className: 'soft small' }, folder.path),
      folder.there ? null : el('span', { className: 'small alarm' }, 'This folder is gone'),
      folder.left_out.length ? el('span', { className: 'soft small' }, `Left out: ${folder.left_out.join(', ')}`) : null),
    el('div', { className: 'row' },
      folder.there ? button('Leave something out', () => leaveOut(folder)) : button('Bring it back', async () => showResult(await follow(await call('bring_back', folder.id), place))),
      button('Stop protecting', async () => { await call('unprotect', folder.id); say('No more copies of it are made. The old ones stay.'); status(); again(); }))));
  function leaveOut(folder) {
    const names = el('textarea', { id: 'left-out', className: 'short', value: folder.left_out.join('\n') });
    place.replaceChildren(note('', el('label', { htmlFor: 'left-out' }, `Folders and files in ${folder.path} that shouldn’t be saved, one on each line. Changes there aren’t seen and can’t be undone.`),
      names, el('div', { className: 'row' }, button('Save', async () => {
        const list = names.value.split('\n').map((name) => name.trim()).filter(Boolean);
        await follow(await call('leave_out', folder.id, list), place);
        say('Saved.');
        again();
      }, 'do'), button('Cancel', () => place.replaceChildren()))));
    names.focus();
  }
  const offers = seen.suggested.map((item) => el('div', { className: 'setting wraps' },
    el('div', {}, el('h3', {}, lastName(item.path)), el('span', { className: 'soft small' }, item.path)), button('Protect this', () => add(item.pick, item.path))));
  return [
    rows.length ? el('h2', {}, 'Protected') : null, rows.length ? card(rows) : null,
    place,
    el('h2', {}, rows.length ? 'Add a folder' : 'Not protected yet'),
    card(offers, el('div', { className: 'setting' }, el('div', {}, button(offers.length ? 'Choose another folder' : 'Choose a folder', async () => {
      const chosen = await call('pick');
      if (chosen) await add(chosen.pick, chosen.path);
    })))),
    el('p', { className: 'soft small under' }, 'Files over 500 MB aren’t saved. The first copy of a large folder can take some minutes.'),
  ].filter(Boolean);
}

async function claude(seen, again) {
  if (seen.claude.connected) return [card(el('div', { className: 'setting' },
    el('div', {}, el('h3', {}, 'Connected'), el('span', { className: 'soft small' }, 'Every request you send Claude Code is saved as a task.')),
    button('Disconnect', async () => { await call('disconnect_claude'); say('Disconnected.'); status(); again(); })))];
  const would = await call('claude_preview');
  return [
    seen.claude.problem ? note('alarm', el('p', {}, seen.claude.problem)) : null,
    card(el('div', { className: 'setting' },
      el('div', {}, el('h3', {}, 'Not connected'), el('span', { className: 'soft small' }, 'Claude Code then tells Revocamen when a request starts and ends. Nothing else about it changes.')),
      button('Connect', async () => { await call('connect_claude'); say('Connected.'); status(); again(); }, 'do')),
    el('details', { className: 'more small' }, el('summary', {}, 'What is added'),
      el('p', { className: 'soft' }, 'One command, in ', el('code', {}, would.file)), el('pre', {}, el('span', {}, would.command.join(' '))))),
  ].filter(Boolean);
}

async function model(again) {
  if (await call('model_ready')) return [card(el('div', { className: 'setting' },
    el('div', {}, el('h3', {}, 'Ready'), el('span', { className: 'soft small' }, 'It runs on this PC and says which changes you asked for. It can be wrong, so look at the list yourself too.'))))];
  return [card(el('div', { className: 'setting' },
    el('div', {}, el('h3', {}, 'Not found'), el('span', { className: 'soft small' }, 'You still see every change and can undo it. You just don’t get told which ones you asked for.')),
    button('Look again', again)),
  el('div', { className: 'more small' }, el('p', { className: 'soft' }, 'To get it, install Ollama from ollama.com and run this in a terminal. It is a download of about 3 GB.'),
    el('pre', {}, el('span', {}, 'ollama pull qwen3.5:4b'))))];
}

// The switches. What this copy of the program can't do isn't shown.
async function background() {
  const now = await call('choices');
  const lines = [
    ['check_by_itself', 'Check new tasks by itself', 'The local model looks at the changes when a task ends.'],
    ['notify', 'Show notifications', 'When a check finds something you didn’t ask for, or a deletion it is unsure about.'],
    ['stay_open', 'Keep running when I close the window', 'Quit it from the raven by the clock.'],
    ['start_with_windows', 'Start with Windows', 'It starts without a window when you sign in.'],
  ];
  return card(lines.filter(([name]) => now[name] !== null).map(([name, title, text]) => {
    const box = el('input', { type: 'checkbox', role: 'switch', checked: now[name], onchange: async () => {
      const value = box.checked;
      box.disabled = true;
      try { await call('choose', name, value); } catch (error) { box.checked = !value; say(error.message); } finally { box.disabled = false; }
    } });
    return el('label', { className: 'setting' }, el('span', {}, el('b', {}, title), el('span', { className: 'soft small' }, text)), box);
  }));
}

// --- Tasks

const LATEST = 30; // rows that are looked at again every few seconds
const FILTERS = [['all', 'All'], ['look', 'To look at'], ['fine', 'As you asked'], ['open', 'Not checked']];
let filter = 'all'; // stays when the person comes back from a task

// Which filter a task belongs to, beside "All".
function kind(task) {
  if (!task.settled) return 'going';
  if (task.not_asked || task.unsure || (task.not_asked === null && task.problems.length)) return 'look';
  return task.not_asked === null ? 'open' : 'fine';
}

function dayOf(ms) { return new Date(ms).setHours(0, 0, 0, 0); }
function dayName(day) {
  const ago = Math.round((dayOf(Date.now()) - day) / 86400000); // rounded, because of summer time
  if (ago === 0) return 'Today';
  if (ago === 1) return 'Yesterday';
  return new Date(day).toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long', ...(ago > 300 ? { year: 'numeric' } : {}) });
}

function showTasks() {
  return open('tasks', async () => {
    const mine = visit;
    const tasks = await call('tasks', SHOWN);
    if (!tasks.length) {
      keep(mine, async () => { if ((await call('tasks', 1)).length && mine === visit) showTasks(); });
      return [el('h1', {}, 'Tasks'), el('div', { className: 'card empty' },
        el('span', { className: 'mark' }, icon('tasks')), el('h2', {}, 'No tasks yet'),
        el('p', { className: 'lead' }, 'Send Claude Code a request, and it shows up here. For another AI tool, paste your request first.'),
        button('Paste a request', showPaste, 'do'))];
    }
    const lines = new Map(); // by task
    const days = new Map(); // by the start of the day
    const list = el('div', { className: 'tasks' });
    const lead = el('p', { className: 'lead' });
    const none = el('p', { className: 'soft' }, 'No tasks here.');
    const tabs = FILTERS.map(([name, text]) => {
      const number = el('span', { className: 'number' });
      const tab = el('button', { type: 'button', onclick: () => { filter = name; sift(); } }, text, number);
      return { name, tab, number };
    });

    function dayFor(ms) {
      const start = dayOf(ms);
      if (!days.has(start)) {
        const title = el('h2', {}, dayName(start));
        const rows = card();
        const whole = el('section', {}, title, rows);
        const later = [...days.keys()].filter((day) => day < start);
        list.insertBefore(whole, later.length ? days.get(Math.max(...later)).whole : null);
        days.set(start, { whole, title, rows });
      }
      return days.get(start);
    }
    // Shows what fits the filter, and counts. Texts are only set when they differ, so that a
    // selection stays.
    function sift() {
      const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
      const all = [...lines.values()];
      const sum = (name) => name === 'all' ? all.length : all.filter((line) => kind(line.task()) === name).length;
      for (const { name, tab, number } of tabs) {
        put(number, String(sum(name)));
        if (name === filter) tab.setAttribute('aria-current', 'true'); else tab.removeAttribute('aria-current');
      }
      for (const line of all) line.row.hidden = filter !== 'all' && kind(line.task()) !== filter;
      for (const [start, day] of days) {
        put(day.title, dayName(start));
        day.whole.hidden = ![...day.rows.children].some((row) => !row.hidden);
      }
      none.hidden = [...days.values()].some((day) => !day.whole.hidden);
      const look = sum('look');
      put(lead, look ? `${many(look, 'task has', 'tasks have')} something to look at.` : sum('open') ? 'Nothing stands out in the checked tasks.' : 'Everything looks like what you asked for.');
    }
    // Rows are changed in place and never moved, so the focus and the scroll position stay.
    function show(found) {
      const oldest = found.length < LATEST ? 0 : found[found.length - 1].id;
      const there = new Set(found.map((task) => task.id));
      const edge = page.getBoundingClientRect().top;
      const anchor = [...lines.values()].map((line) => line.row).find((row) => !row.hidden && row.getBoundingClientRect().bottom > edge && there.has(Number(row.dataset.id)));
      const was = anchor ? anchor.getBoundingClientRect().top : 0;
      for (const [id, line] of lines) { // one that changed nothing leaves the list when it ends
        if (id >= oldest && !there.has(id)) { line.row.remove(); lines.delete(id); }
      }
      for (const task of found) {
        if (lines.has(task.id)) { lines.get(task.id).update(task); continue; }
        const line = taskLine(task);
        lines.set(task.id, line);
        // A task that wasn't listed for a while can be older than the first row.
        const { rows } = dayFor(task.started_ms);
        rows.insertBefore(line.row, [...rows.children].find((row) => Number(row.dataset.id) < task.id) || null);
      }
      sift();
      if (anchor && page.scrollTop > 0) page.scrollTop += anchor.getBoundingClientRect().top - was;
    }
    let counting = false;
    async function count() { // one at a time, because each may take a moment
      if (counting) return;
      counting = true;
      for (const id of [...lines.keys()].sort((a, b) => b - a)) {
        if (mine !== visit) return;
        if (lines.has(id)) await lines.get(id).count();
      }
      counting = false;
    }
    show(tasks);
    count();
    keep(mine, async () => {
      const found = await call('tasks', LATEST);
      if (mine !== visit) return;
      if (!found.length) { showTasks(); return; }
      show(found);
      count();
    });
    return [el('h1', {}, 'Tasks'), lead, el('div', { className: 'tabs', role: 'group', 'aria-label': 'Which tasks to show' }, tabs.map(({ tab }) => tab)), none, list];
  });
}

// One row of the list. `update` changes only what is different.
function taskLine(task) {
  const mark = el('span', { className: 'mark' });
  const ask = el('span', { className: 'ask' });
  const about = el('span', { className: 'about soft small' });
  const found = el('span', {});
  const sum = el('span', { className: 'soft small' });
  const row = el('button', { type: 'button', className: 'task', onclick: () => showTask(task.id) },
    mark, el('span', {}, ask, about), el('span', { className: 'sum' }, found, sum));
  row.dataset.id = task.id;
  let number; // of changes. Not set until it is known, and null if they couldn't be compared
  let drawn;
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  function draw() {
    put(ask, task.requests[0]);
    put(sum, !task.settled ? '' : number === undefined ? '…' : number === null ? 'Could not be compared' : number ? many(number, 'change') : 'No changes');
    const time = new Date(task.started_ms).toLocaleTimeString([], { timeStyle: 'short' });
    put(about, [time, TOOLS[task.tool] || task.tool, took(task), task.automatic ? 'looks automatic' : ''].filter(Boolean).join(' · '));
    const word = task.settled ? summary(task) : el('span', { className: 'soft small' }, 'Working…');
    if (found.textContent !== word.textContent) found.replaceChildren(word);
    const sign = !task.settled ? 'going' : task.not_asked ? 'not_asked' : task.unsure ? 'unsure' : task.not_asked !== null ? 'asked' : task.problems.length ? 'problem' : 'none';
    if (sign !== drawn) { drawn = sign; mark.className = `mark ${sign}`; mark.replaceChildren(icon(sign)); }
  }
  function update(now) {
    if (now.version !== task.version) number = undefined;
    task = now;
    if (now.changes !== null) number = now.changes;
    draw();
  }
  async function count() {
    if (number !== undefined || !task.settled) return;
    const { version } = task;
    const answer = await call('count', task.id).catch(() => null);
    if (version !== task.version) return;
    number = answer;
    draw();
  }
  update(task);
  return { row, update, count, task: () => task };
}

function summary(task) {
  const plain = (text) => el('span', { className: 'soft small' }, text);
  if (task.problems.length && task.not_asked === null) return el('span', { className: 'tag not_asked' }, 'Has a problem');
  if (task.not_asked === null) return plain('Not checked');
  if (task.not_asked) return tag('not_asked', `${task.not_asked} not asked for`);
  if (task.unsure) return tag('unsure', `${task.unsure} unsure`);
  return plain('As you asked');
}

// After a click on a notification. If the task is open already, the person's ticks stay.
function showFound(id) {
  if (current && current.id === id) current.renew('The check is done.'); else showTask(id);
}

// `kept` holds the ticks from before the person looked at the undo and pressed Cancel.
function showTask(id, kept = null) {
  return open('tasks', async () => {
    const mine = visit;
    const task = await call('task', id);
    const place = el('div', { role: 'status', className: 'place' });
    const ticked = new Set();
    const over = task.settled;
    const tell = el('span', { className: 'row', role: 'status' });
    let check = null; // the button
    let touched = false; // whether the person has ticked or unticked something
    let busy = false; // whether a job is being followed on this page
    let told = '';
    // Shows the page again with what is new. Ticks that the person made are never thrown
    // away, so then it only says that there is something new.
    function renew(text) {
      if (mine !== visit || text === told) return;
      if (!touched) { showTask(id); return; }
      told = text;
      tell.replaceChildren(text, button('Show it', () => showTask(id), 'link'));
    }
    current = { id, renew };
    async function look() {
      const now = await call('visible_task', id);
      if (mine !== visit || busy || !now.settled) return;
      if (!over || now.version !== task.version) { renew('This task has changed.'); return; }
      if (task.checked) return;
      if (now.checked) { renew('The check is done.'); return; }
      if (now.checking === null || !check) return;
      busy = check.disabled = true;
      try {
        if (await follow(now.checking, place, () => mine === visit)) renew('The check is done.');
      } catch { /* It failed or was stopped, so the task stays unchecked. */ } finally { busy = check.disabled = false; }
    }
    keep(mine, look, true);
    const count = el('span', { className: 'soft', 'aria-live': 'polite' });
    const undo = button('Undo the ones I ticked', async () => showPlan(await call('plan_undo', id, task.version, [...ticked]), () => showTask(id, { version: task.version, ticks: [...ticked] })), 'do');
    const update = () => { count.textContent = ticked.size ? `${many(ticked.size, 'change')} ticked` : 'Tick what you want to undo'; undo.disabled = !ticked.size || !over; };
    const touch = () => { touched = true; update(); };

    const top = [
      el('div', { className: 'back' }, el('button', { type: 'button', className: 'link', onclick: showTasks }, '← All tasks')),
      el('h1', { className: 'request' }, task.requests.join('\n\n')),
      el('p', { className: 'soft small' }, [when(task.started_ms), TOOLS[task.tool] || task.tool, took(task)].join(' · ')),
    ];
    const unknown = task.folders.flatMap((folder) => folder.unknown.map((item) => ({ ...item, folder: folder.path })));
    const lost = unknown.filter((item) => item.path === '');
    const going = task.ended_ms === null; // only means something if it isn't over
    const known = over ? [...task.problems, ...lost.map((item) => `${item.folder}: ${item.reason}`)] : going ? task.problems : [];
    const problems = [...new Set(known)];
    if (problems.length) top.push(note('alarm', el('p', {}, 'Not everything is known about this task:'), el('ul', {}, problems.map((text) => el('li', {}, text)))));
    if (task.automatic) top.push(note('', el('p', {}, 'This looks like a message that was sent automatically, not by you. Claude Code doesn’t say which ones are.')));
    if (task.overlaps.length) top.push(note('doubt', el('p', {}, 'Another task ran at the same time, so some of these changes may be from that one.')));
    const skipped = unknown.filter((item) => item.path !== '');
    if (skipped.length) top.push(el('details', { className: 'note' }, el('summary', {}, `${many(skipped.length, 'place')} not saved, so changes there are not shown`),
      el('ul', {}, skipped.slice(0, 200).map((item) => el('li', {}, `${item.path}: ${item.reason}`)))));

    if (!over) return [...top,
      el('p', {}, going ? 'The work is still going on. The changes show up here when it is done.' : 'The work is done. What changed is being saved, and shows up here in a moment.'),
      going && task.tool === 'pasted' ? button('The work is done', async () => {
        busy = true;
        try { await follow(await call('end_pasted', id), place); } finally { busy = false; }
        showTask(id);
      }, 'do') : null, place].filter(Boolean);
    if (!task.changes.length) return [...top, lost.length ? el('p', {}, 'The changes can’t be shown.') : el('p', {}, 'Nothing changed in your protected folders.')];

    check = button(task.checked ? 'Check again' : 'Check what I asked for', async () => {
      busy = true;
      try { await follow(await call('check', id), place); renew('The check is done.'); } finally { busy = false; }
    }, task.checked ? 'plain' : 'do');
    const labels = ['not_asked', 'unsure', 'needed', 'asked'].map((label) => [label, task.changes.filter((c) => c.label === label).length]).filter(([, n]) => n);
    top.push(card(el('div', { className: 'setting wraps' }, el('div', {},
      el('div', { className: 'row' }, task.checked ? labels.map(([label, n]) => tag(label, `${n.toLocaleString()} ${WORDS[label].word.toLowerCase()}`)) : el('b', {}, many(task.changes.length, 'change'))),
      el('span', { className: 'soft small' }, task.checked ? 'The local model can be wrong. Read the list before you undo.' : 'The local model can say which ones you asked for. It takes about half a minute.')), check)), place);

    const first = task.changes.filter((c) => c.on_top);
    const rest = task.changes.filter((c) => !c.on_top);
    const groups = [['Look at these first', first, true]];
    if (task.checked) for (const label of ['not_asked', 'unsure', 'needed', 'asked']) groups.push([WORDS[label].word, rest.filter((c) => c.label === label), label === 'not_asked' || label === 'unsure']);
    else groups.push([first.length ? 'All other changes' : 'Changes', rest, true]);
    if (kept && kept.version === task.version) { touched = true; kept.ticks.forEach((change) => ticked.add(change)); }
    else for (const change of task.changes) if (task.checked && change.label === 'not_asked') ticked.add(change.id);
    update();
    const several = task.folders.length > 1;
    return [...top, ...groups.filter(([, changes]) => changes.length).map(([title, changes, wide]) =>
      group(title, changes, wide, ticked, touch, (change) => row(task, change, ticked, touch, several))),
      el('div', { className: 'bar' }, count, tell, undo)];
  });
}

function group(title, changes, wide, ticked, update, make) {
  const list = card();
  let shown = 0;
  const more = el('div', { className: 'more' }, el('button', { type: 'button', className: 'link', onclick: add }));
  list.append(more);
  function add() {
    more.before(...changes.slice(shown, shown + AT_ONCE).map(make));
    shown = Math.min(changes.length, shown + AT_ONCE);
    more.firstChild.textContent = `Show more (${(changes.length - shown).toLocaleString()} left)`;
    more.hidden = shown === changes.length;
  }
  const toggle = el('button', { type: 'button', className: 'link', 'aria-expanded': String(wide), 'aria-label': `Show ${title}`, onclick: () => {
    if (!shown) add();
    list.hidden = !list.hidden;
    toggle.textContent = list.hidden ? 'Show' : 'Hide';
    toggle.setAttribute('aria-expanded', String(!list.hidden));
  } }, wide ? 'Hide' : 'Show');
  // Ticks the whole group, also what "Show more" still hides, or unticks it if all are.
  const all = el('button', { type: 'button', className: 'link', onclick: () => {
    const on = !changes.every((change) => ticked.has(change.id));
    for (const change of changes) if (on) ticked.add(change.id); else ticked.delete(change.id);
    list.querySelectorAll('.change > input').forEach((box) => { box.checked = on; });
    update();
  } }, 'Tick all or none');
  if (wide) add(); else list.hidden = true;
  return el('section', {}, el('div', { className: 'head' }, el('h2', {}, title), el('span', { className: 'soft' }, changes.length.toLocaleString()),
    el('span', { className: 'end' }, changes.length > 1 ? all : null, toggle)), list);
}

function row(task, change, ticked, update, several) {
  const box = el('input', { type: 'checkbox', checked: ticked.has(change.id), 'aria-label': `Undo ${change.path}`, onchange: () => {
    if (box.checked) ticked.add(change.id); else ticked.delete(change.id);
    update();
  } });
  const details = el('div', { hidden: true });
  const toggle = el('button', { type: 'button', className: 'link', 'aria-expanded': 'false', onclick: press(async () => {
    if (!details.childNodes.length) {
      const found = (await call('facts', task.id, task.version, [change.id]))[change.id];
      details.append(el('ul', { className: 'facts' }, found.facts.map((fact) => el('li', {}, fact))));
      if (found.excerpt) details.append(el('pre', {}, found.excerpt.split('\n').map((line) =>
        el('span', { className: line.startsWith('- ') ? 'out' : line.startsWith('+ ') ? 'in' : '' }, line))));
    }
    details.hidden = !details.hidden;
    toggle.textContent = details.hidden ? 'Show what changed' : 'Hide';
    toggle.setAttribute('aria-expanded', String(!details.hidden));
  }) }, 'Show what changed');
  return el('div', { className: 'change' }, box, el('div', {},
    el('div', { className: 'row space' }, path(change.path, change.old_path), task.checked ? tag(change.label) : null),
    el('div', { className: 'kind' }, KINDS[change.kind] + (several ? ` in ${task.folders[change.folder].path}` : '')),
    task.checked || change.on_top ? el('div', { className: 'why' }, change.reason) : null,
    toggle, details));
}

// --- Undo

function showPlan(plan, back) {
  return open('tasks', async () => {
    const place = el('div', { role: 'status', className: 'place' });
    const yes = new Set();
    const name = (step) => path(step.path);
    const list = (title, steps, extra) => steps.length ? el('section', {}, el('h2', {}, `${title} (${steps.length.toLocaleString()})`),
      el('ul', { className: 'files card' }, steps.slice(0, 500).map((step) => el('li', {}, name(step), step.reason ? el('div', { className: 'soft small' }, step.reason) : null, extra ? extra(step) : null))),
      steps.length > 500 ? el('p', { className: 'soft' }, `and ${(steps.length - 500).toLocaleString()} more`) : null) : null;
    const pick = (state, action) => plan.steps.filter((s) => s.state === state && (!action || s.action === action));
    const question = (step) => {
      const choose = (value) => () => { if (value) yes.add(step.id); else yes.delete(step.id); update(); };
      const what = step.action === 'write' ? 'Replace it with the old version' : 'Remove it';
      return el('div', { className: 'answer' },
        el('label', {}, el('input', { type: 'radio', name: step.id, checked: true, onchange: choose(false) }), 'Leave it as it is'),
        el('label', {}, el('input', { type: 'radio', name: step.id, onchange: choose(true) }), what));
    };
    const ready = pick('ready').length;
    const go = button('', async () => {
      const buttons = page.querySelectorAll('button, input');
      buttons.forEach((b) => { b.disabled = true; });
      try { showResult(await follow(await call('undo', plan.token, [...yes]), place)); } finally { buttons.forEach((b) => { b.disabled = false; }); }
    }, 'do');
    const update = () => { const n = ready + yes.size; go.textContent = n ? `Undo ${many(n, 'file')}` : 'Nothing to undo'; go.disabled = !n; };
    update();
    return [
      el('h1', {}, 'This is what the undo will do'),
      el('p', { className: 'lead' }, 'Nothing has happened yet. Your files are saved once more first, so you can take the undo back.'),
      note('doubt', el('p', {}, plan.warning)),
      list('Needs an answer from you', pick('conflict'), question),
      list('Gets its old content back', pick('ready', 'write')),
      list('Is removed', pick('ready', 'remove')),
      list('Is left alone', [...pick('refused'), ...pick('done')]),
      place,
      el('div', { className: 'bar' }, button('Cancel', back), go),
    ].filter(Boolean);
  });
}

function showResult(result) {
  return open('tasks', async () => {
    const groups = [
      ['Could not be put back', 'failed'], ['Left as it was', 'skipped'], ['Got its old content back', 'restored'],
      ['Removed', 'removed'], ['Was already right', 'already'],
    ];
    const bad = result.files.filter((f) => f.status === 'failed').length + (result.problems || []).length;
    const changed = result.files.filter((f) => f.status === 'restored' || f.status === 'removed').length;
    return [
      el('h1', {}, bad ? 'Some files could not be undone' : changed ? 'Done' : 'Nothing was changed'),
      el('p', { className: 'lead' }, changed ? `${many(changed, 'file')} put right.` : 'All files are as they were before.'),
      result.problems && result.problems.length ? note('alarm', el('ul', {}, result.problems.map((text) => el('li', {}, text)))) : null,
      ...groups.map(([title, status]) => {
        const files = result.files.filter((f) => f.status === status);
        return files.length ? el('section', {}, el('h2', {}, `${title} (${files.length.toLocaleString()})`), el('ul', { className: 'files card' },
          files.slice(0, 500).map((f) => el('li', {}, path(f.path), f.reason ? el('div', { className: 'soft small' }, f.reason) : null)))) : null;
      }),
      result.folders && result.folders.length ? el('section', {}, el('h2', {}, `Empty folders removed (${result.folders.length.toLocaleString()})`),
        el('ul', { className: 'files card' }, result.folders.slice(0, 500).map((name) => el('li', {}, path(name))))) : null,
      el('div', { className: 'bar' },
        el('span', { className: 'row' }, (result.restores || []).map((id) => button('Undo this undo', async () => showPlan(await call('plan_undo_restore', id), showTasks)))),
        button('Go to your tasks', showTasks, 'do')),
    ].filter(Boolean);
  });
}

// --- Paste a request

function showPaste() {
  return open('paste', async () => {
    const place = el('div', { role: 'status', className: 'place' });
    const text = el('textarea', { 'aria-label': 'Your request', placeholder: 'For example: sort my photos from the summer by month' });
    return [
      el('h1', {}, 'Paste a request'),
      el('p', { className: 'lead' }, 'For AI tools that aren’t connected.'),
      el('ol', { className: 'steps' }, ['Paste what you’ll ask for', 'Press Start and let the AI work', 'Come back and press “The work is done”'].map((text, n) => el('li', {}, el('b', {}, String(n + 1)), text))),
      text, el('p', {}),
      button('Start', async () => { const { task } = await follow(await call('start_pasted', text.value), place); say('Saved. The AI can start now.'); showTask(task); }, 'do'),
      place,
    ];
  });
}

// --- Settings

const PARTS = [['general', 'General', general], ['folders', 'Folders', (again) => call('overview').then((seen) => folders(seen, again))],
  ['tools', 'AI tools', tools], ['copies', 'Saved copies', copies], ['about', 'About', about]];

function showSettings(part = 'general') {
  return open('settings', async () => {
    const again = () => showSettings(part);
    const [, , make] = PARTS.find(([name]) => name === part);
    return [
      el('h1', {}, 'Settings'),
      el('div', { className: 'tabs', role: 'group', 'aria-label': 'Parts of the settings' }, PARTS.map(([name, text]) =>
        el('button', { type: 'button', 'aria-current': name === part ? 'true' : null, onclick: () => showSettings(name) }, text))),
      ...await make(again),
    ];
  });
}

async function general() {
  const looks = el('select', { 'aria-label': 'Look', onchange: async () => {
    look = looks.value;
    paint();
    try { await call('choose_look', look); } catch (error) { say(error.message); }
  } }, [['windows', 'Same as Windows'], ['light', 'Light'], ['dark', 'Dark']].map(([name, text]) => el('option', { value: name }, text)));
  looks.value = look;
  return [
    el('h2', {}, 'Look'), card(el('div', { className: 'setting' }, el('div', {}, el('b', {}, 'Light or dark')), looks)),
    el('h2', {}, 'In the background'), await background(),
  ];
}

async function tools(again) {
  const seen = await call('overview');
  return [
    el('h2', {}, 'Claude Code'), ...await claude(seen, again),
    el('h2', {}, 'Local model'), ...await model(again),
    el('h2', {}, 'Other AI tools'), card(el('div', { className: 'setting' },
      el('div', {}, el('h3', {}, 'Paste the request'), el('span', { className: 'soft small' }, 'Works with any tool that changes files on this PC.')), button('Paste a request', showPaste))),
  ];
}

async function copies(again) {
  const [used, undos] = await Promise.all([call('storage_used'), call('restores')]);
  const place = el('div', { role: 'status', className: 'place' });
  const age = el('select', { 'aria-label': 'How old' }, [[30, '30 days'], [90, '90 days'], [180, '6 months'], [365, 'a year']].map(([days, text]) => el('option', { value: days }, text)));
  age.value = '90';
  const clean = button('Remove', async () => {
    const plan = await call('plan_clean_up', Date.now() - Number(age.value) * 86400000);
    if (!plan.copies) { place.replaceChildren(note('', el('p', {}, 'There is nothing that old to remove.'))); return; }
    place.replaceChildren(note('alarm', el('p', {}, `This removes ${many(plan.copies, 'old copy', 'old copies')} and frees about ${bytes(plan.frees)}. The newest of them is from ${when(plan.newest_ms)}. Tasks from before then can’t be undone any more. This can’t be taken back.`),
      el('div', { className: 'row' }, button('Remove them', async () => { const { freed } = await follow(await call('clean_up', plan.token), place); say(`${bytes(freed)} came free.`); again(); }, 'do'),
        button('Keep them', () => place.replaceChildren()))));
  });
  return [
    el('h2', {}, 'Room on the disk'),
    card(
      el('div', { className: 'setting' }, el('div', {}, el('h3', {}, bytes(used.bytes)), el('span', { className: 'soft small' }, many(used.copies, 'copy', 'copies') + (used.oldest_ms ? `, the oldest from ${when(used.oldest_ms)}` : '')))),
      el('div', { className: 'setting wraps' }, el('div', {}, el('h3', {}, 'Remove old copies'), el('span', { className: 'soft small' }, 'The two newest of each folder always stay.')),
        el('div', { className: 'row' }, el('span', { className: 'soft small' }, 'Older than'), age, clean)),
      el('div', { className: 'setting' }, el('div', {}, el('h3', {}, 'Where they are'), el('span', { className: 'soft small' }, el('code', {}, used.place), '. Other users of this PC can’t open them.')))),
    place,
    el('h2', {}, 'Earlier undos'),
    undos.length ? card(undos.slice(0, 10).map((undo) => el('div', { className: 'setting' },
      el('div', {}, el('h3', {}, when(undo.done_ms)), el('span', { className: 'soft small' }, undo.folder)), button('Take it back', async () => showPlan(await call('plan_undo_restore', undo.id), again)))))
      : el('p', { className: 'soft' }, 'You haven’t undone anything yet.'),
  ];
}

async function about() {
  const { version, guide } = await call('version');
  const line = (title, text, ...end) => el('div', { className: 'setting' }, el('div', {}, el('h3', {}, title), el('span', { className: 'soft small' }, text)), ...end);
  return [
    card(
      line(`Revocamen ${version}`, 'Checks whether an AI did what you asked, and undoes what you didn’t.'),
      guide ? line('Guide', 'How everything works, and what to do when something is wrong.', button('Read the guide', () => call('open_guide'))) : null,
      line('Project page', 'New versions, the code and the license. Opens in your browser.', button('Open', () => call('open_project')))),
    el('h2', {}, 'Good to know'),
    card(
      line('Everything stays on this PC', 'No account, and nothing is sent anywhere.'),
      line('It isn’t a backup', 'The copies are on the same disk as your files.'),
      line('It can’t undo everything', 'Not what happened online, in sent messages or in folders you didn’t protect.')),
  ];
}

// --- Start

paint();
async function start() {
  look = await call('look').catch(() => look);
  paint();
  menu('');
  status().catch(() => {});
  const seen = await call('overview').catch(() => null);
  if (seen && !seen.welcome_done) showWelcome(); else showTasks();
}
if (window.pywebview && window.pywebview.api && window.pywebview.api.overview) start();
else window.addEventListener('pywebviewready', start, { once: true });
