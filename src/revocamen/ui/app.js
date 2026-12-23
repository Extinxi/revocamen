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
  return el('span', { className: `tag ${label}` }, el('span', { 'aria-hidden': 'true' }, sign), text || word);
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
  const pages = [['tasks', 'Tasks', showTasks], ['paste', 'Paste a request', showPaste], ['settings', 'Settings', showSettings]];
  document.getElementById('menu').replaceChildren(...pages.map(([name, text, go]) =>
    el('button', { type: 'button', onclick: go, 'aria-current': name === current ? 'page' : null }, text)));
}

async function status() {
  const place = document.getElementById('status');
  const seen = await call('overview');
  const lines = [
    many(seen.folders.length, 'folder') + ' protected',
    seen.claude.connected ? 'Claude Code connected' : 'Claude Code not connected',
  ];
  place.replaceChildren(...lines.map((text) => el('p', {}, text)));
  const ready = await call('model_ready');
  place.append(el('p', {}, ready ? 'Local model ready' : 'Local model not found'));
}

// --- First start

function showWelcome(step = 1) {
  return open('welcome', async () => {
    const seen = await call('overview');
    const names = ['Choose folders', 'Connect Claude Code', 'Local model'];
    const top = [
      el('h1', {}, 'Check what the AI did, and undo what you didn’t ask for'),
      el('p', { className: 'lead' }, 'Revocamen saves your folders before and after an AI works in them. Everything stays on this PC.'),
      el('ol', { className: 'steps' }, names.map((name, n) => el('li', { 'aria-current': n + 1 === step ? 'step' : null }, `${n + 1}. ${name}`))),
    ];
    if (step === 1) return [...top, ...folders(seen, () => showWelcome(1)),
      el('div', { className: 'bar' }, el('span', { className: 'soft' }, 'You can change this later.'),
        el('button', { type: 'button', className: 'do', disabled: !seen.folders.length, onclick: () => showWelcome(2) }, 'Next'))];
    if (step === 2) return [...top, ...await claude(seen, () => showWelcome(2)),
      el('div', { className: 'bar' }, button('Back', () => showWelcome(1)), button(seen.claude.connected ? 'Next' : 'Skip this', () => showWelcome(3), 'do'))];
    return [...top, ...await model(() => showWelcome(3)), el('h2', {}, 'In the background'), ...await background(),
      el('div', { className: 'bar' }, button('Back', () => showWelcome(2)), button('Done', async () => { await call('finish_welcome'); status(); showTasks(); }, 'do'))];
  });
}

function folders(seen, again) {
  const place = el('div', { role: 'status' });
  async function add(pick, name) {
    await follow(await call('protect', pick, []), place);
    say(`${name} is protected.`);
    status();
    again();
  }
  const rows = seen.folders.map((folder) => el('div', { className: 'setting row space' },
    el('div', {}, el('p', {}, folder.path), el('p', { className: 'soft small' }, !folder.there ? 'This folder is gone'
      : folder.left_out.length ? `Protected, without ${folder.left_out.join(', ')}` : 'Protected')),
    el('div', { className: 'row' },
      folder.there ? button('Leave something out', () => leaveOut(folder)) : null,
      folder.there ? null : button('Bring it back', async () => showResult(await follow(await call('bring_back', folder.id), place))),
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
  const offers = seen.suggested.map((item) => el('div', { className: 'setting row space' },
    el('p', {}, item.path), button('Protect this', () => add(item.pick, item.path))));
  return [
    ...rows, ...offers,
    el('div', { className: 'setting' }, button('Choose another folder', async () => {
      const chosen = await call('pick');
      if (chosen) await add(chosen.pick, chosen.path);
    })),
    place,
    el('p', { className: 'soft small' }, 'Files over 500 MB aren’t saved. The first copy of a large folder can take some minutes.'),
  ];
}

async function claude(seen, again) {
  if (seen.claude.connected) return [el('p', {}, 'Claude Code is connected. Every request you send it is saved as a task.'),
    button('Disconnect', async () => { await call('disconnect_claude'); say('Disconnected.'); status(); again(); })];
  const would = await call('claude_preview');
  return [
    el('p', {}, 'When it is connected, Claude Code tells Revocamen when a request starts and ends. Nothing else about Claude Code changes.'),
    seen.claude.problem ? note('alarm', el('p', {}, seen.claude.problem)) : null,
    el('p', { className: 'soft small' }, 'This is added to ', el('code', {}, would.file), ':'),
    el('pre', {}, el('span', {}, would.command.join(' '))),
    button('Connect Claude Code', async () => { await call('connect_claude'); say('Connected.'); status(); again(); }, 'do'),
  ].filter(Boolean);
}

async function model(again) {
  if (await call('model_ready')) return [el('p', {}, 'The local model is ready. It reads the changes on this PC and says which ones you asked for. It can be wrong, so look at the list yourself too.')];
  return [
    el('p', {}, 'Without the local model you still see every change and can undo it. You just don’t get told which ones you asked for.'),
    el('p', {}, 'To get it: install Ollama from ollama.com, then run this in a terminal. It is a download of about 3 GB.'),
    el('pre', {}, el('span', {}, 'ollama pull qwen3.5:4b')),
    button('Look again', again),
  ];
}

// Three switches. What this copy of the program can't do isn't shown.
async function background() {
  const now = await call('choices');
  const lines = [
    ['check_by_itself', 'Check new tasks by itself', 'When a task ends, the local model looks at its changes. You get a notification if there are some you didn’t ask for, or a deletion it is unsure about.'],
    ['stay_open', 'Keep running when I close the window', 'Revocamen goes on in the background. Quit it from the icon by the clock.'],
    ['start_with_windows', 'Start with Windows', 'It starts in the background when you sign in.'],
  ];
  return lines.filter(([name]) => now[name] !== null).map(([name, title, text]) => {
    const box = el('input', { type: 'checkbox', role: 'switch', checked: now[name], onchange: async () => {
      const value = box.checked;
      box.disabled = true;
      try { await call('choose', name, value); } catch (error) { box.checked = !value; say(error.message); } finally { box.disabled = false; }
    } });
    return el('label', { className: 'setting switch' }, el('span', {}, title, el('span', { className: 'soft small' }, text)), box);
  });
}

// --- Tasks

const LATEST = 30; // rows that are looked at again every few seconds

function showTasks() {
  return open('tasks', async () => {
    const mine = visit;
    const tasks = await call('tasks', 100);
    if (!tasks.length) {
      keep(mine, async () => { if ((await call('tasks', 1)).length && mine === visit) showTasks(); });
      return [el('h1', {}, 'No tasks yet'),
        el('p', { className: 'lead' }, 'Send Claude Code a request, and it shows up here. For another AI tool, paste your request first.'),
        button('Paste a request', showPaste, 'do')];
    }
    const lines = new Map(); // by task, the oldest first
    const list = el('div', { className: 'tasks' });
    // Rows are changed in place and never moved, so the focus and the scroll position stay.
    function show(found) {
      const oldest = found.length < LATEST ? 0 : found[found.length - 1].id;
      const there = new Set(found.map((task) => task.id));
      for (const [id, line] of lines) { // one that changed nothing leaves the list when it ends
        if (id >= oldest && !there.has(id)) { line.row.remove(); lines.delete(id); }
      }
      const first = list.firstChild;
      const was = first ? first.getBoundingClientRect().top : 0;
      for (const task of [...found].reverse()) {
        if (lines.has(task.id)) { lines.get(task.id).update(task); continue; }
        const line = taskLine(task);
        lines.set(task.id, line);
        // A task that wasn't listed for a while can be older than the first row.
        const older = Math.max(0, ...[...lines.keys()].filter((id) => id < task.id));
        list.insertBefore(line.row, older ? lines.get(older).row : null);
      }
      if (first && page.scrollTop > 0) page.scrollTop += first.getBoundingClientRect().top - was;
    }
    let counting = false;
    async function count() { // one at a time, because each may take a moment
      if (counting) return;
      counting = true;
      for (const line of [...lines.values()].reverse()) {
        if (mine !== visit) return;
        await line.count();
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
    return [el('h1', {}, 'Tasks'), list];
  });
}

// One row of the list. `update` changes only what is different.
function taskLine(task) {
  const ask = el('span', { className: 'ask' });
  const sum = el('span', { className: 'sum' });
  const about = el('span', { className: 'soft small' });
  const found = el('span', { className: 'sum small' });
  const row = el('button', { type: 'button', className: 'task', onclick: () => showTask(task.id) }, ask, sum, about, found);
  let number; // of changes. Not set until it is known, and null if they couldn't be compared
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  function draw() {
    put(ask, task.requests[0]);
    put(sum, !task.settled || number === undefined ? '…' : number === null ? 'Could not be compared' : number ? many(number, 'change') : 'No changes');
    put(about, `${task.automatic ? 'Looks like an automatic message, ' : ''}${TOOLS[task.tool] || task.tool}, ${when(task.started_ms)}, ${took(task)}`);
    const word = task.settled ? summary(task) : el('span', {});
    if (found.textContent !== word.textContent) found.replaceChildren(word);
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
  return { row, update, count };
}

function summary(task) {
  if (task.problems.length && task.not_asked === null) return el('span', { className: 'alarm' }, 'Has a problem');
  if (task.not_asked === null) return el('span', { className: 'soft' }, 'Not checked');
  if (task.not_asked) return tag('not_asked', `${task.not_asked} not asked for`);
  if (task.unsure) return tag('unsure', `${task.unsure} unsure`);
  return el('span', { className: 'soft' }, 'As you asked');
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
    const place = el('div', { role: 'status' });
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
      el('div', { className: 'soft small' }, el('button', { type: 'button', className: 'link', onclick: showTasks }, '← All tasks')),
      el('h1', { className: 'request' }, task.requests.join('\n\n')),
      el('p', { className: 'soft small' }, `${TOOLS[task.tool] || task.tool}, ${when(task.started_ms)}, ${took(task)}`),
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
    top.push(el('div', { className: 'row' }, check, task.checked ? el('span', { className: 'soft small' }, 'The local model can be wrong. Read the list before you undo.')
      : el('span', { className: 'soft small' }, 'The local model on this PC looks at each change. It takes about half a minute.')), place);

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
      group(title, changes, wide, (change) => row(task, change, ticked, touch, several))),
      el('div', { className: 'bar' }, count, tell, undo)];
  });
}

function group(title, changes, wide, make) {
  const list = el('div', {});
  let shown = 0;
  const more = el('button', { type: 'button', className: 'link', onclick: add });
  function add() {
    list.append(...changes.slice(shown, shown + AT_ONCE).map(make));
    shown = Math.min(changes.length, shown + AT_ONCE);
    more.textContent = `Show more (${(changes.length - shown).toLocaleString()} left)`;
    more.hidden = shown === changes.length;
  }
  const toggle = el('button', { type: 'button', className: 'link', 'aria-expanded': String(wide), onclick: () => {
    if (!shown) add();
    list.hidden = !list.hidden;
    more.hidden = list.hidden || shown === changes.length;
    toggle.textContent = list.hidden ? 'Show' : 'Hide';
    toggle.setAttribute('aria-expanded', String(!list.hidden));
  } }, wide ? 'Hide' : 'Show');
  if (wide) add(); else { list.hidden = true; more.hidden = true; }
  return el('section', { className: 'group' }, el('div', { className: 'head' }, el('h2', {}, title), el('span', { className: 'soft' }, String(changes.length)), toggle), list, more);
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
    el('div', { className: 'soft small' }, KINDS[change.kind] + (several ? ` in ${task.folders[change.folder].path}` : '')),
    task.checked || change.on_top ? el('div', {}, change.reason) : null,
    toggle, details));
}

// --- Undo

function showPlan(plan, back) {
  return open('tasks', async () => {
    const place = el('div', { role: 'status' });
    const yes = new Set();
    const name = (step) => path(step.path);
    const list = (title, steps, extra) => steps.length ? el('section', {}, el('h2', {}, `${title} (${steps.length.toLocaleString()})`),
      el('ul', { className: 'files' }, steps.slice(0, 500).map((step) => el('li', {}, name(step), step.reason ? el('div', { className: 'soft small' }, step.reason) : null, extra ? extra(step) : null))),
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
        return files.length ? el('section', {}, el('h2', {}, `${title} (${files.length.toLocaleString()})`), el('ul', { className: 'files' },
          files.slice(0, 500).map((f) => el('li', {}, path(f.path), f.reason ? el('div', { className: 'soft small' }, f.reason) : null)))) : null;
      }),
      result.folders && result.folders.length ? el('section', {}, el('h2', {}, `Empty folders removed (${result.folders.length.toLocaleString()})`),
        el('ul', { className: 'files' }, result.folders.slice(0, 500).map((name) => el('li', {}, path(name))))) : null,
      el('div', { className: 'bar' },
        el('span', { className: 'row' }, (result.restores || []).map((id) => button('Undo this undo', async () => showPlan(await call('plan_undo_restore', id), showTasks)))),
        button('Go to your tasks', showTasks, 'do')),
    ].filter(Boolean);
  });
}

// --- Paste a request

function showPaste() {
  return open('paste', async () => {
    const place = el('div', { role: 'status' });
    const text = el('textarea', { 'aria-label': 'Your request', placeholder: 'For example: sort my photos from the summer by month' });
    return [
      el('h1', {}, 'Paste a request'),
      el('p', { className: 'lead' }, 'For AI tools that aren’t connected. Paste what you are going to ask, press Start, and let the AI work. Come back and press “The work is done”.'),
      text, el('p', {}),
      button('Start', async () => { const { task } = await follow(await call('start_pasted', text.value), place); say('Saved. The AI can start now.'); showTask(task); }, 'do'),
      place,
    ];
  });
}

// --- Settings

function showSettings() {
  return open('settings', async () => {
    const [seen, used, undos, about] = await Promise.all([call('overview'), call('storage_used'), call('restores'), call('version')]);
    const place = el('div', { role: 'status' });
    const age = el('select', { 'aria-label': 'How old' }, [[30, '30 days'], [90, '90 days'], [180, '6 months'], [365, 'a year']].map(([days, text]) => el('option', { value: days }, text)));
    age.value = '90';
    const clean = button('Remove copies older than', async () => {
      const plan = await call('plan_clean_up', Date.now() - Number(age.value) * 86400000);
      if (!plan.copies) { place.replaceChildren(el('p', {}, 'There is nothing that old to remove.')); return; }
      place.replaceChildren(note('alarm', el('p', {}, `This removes ${many(plan.copies, 'old copy', 'old copies')} and frees about ${bytes(plan.frees)}. The newest of them is from ${when(plan.newest_ms)}. Tasks from before then can’t be undone any more. This can’t be taken back.`),
        el('div', { className: 'row' }, button('Remove them', async () => { const { freed } = await follow(await call('clean_up', plan.token), place); say(`${bytes(freed)} came free.`); showSettings(); }, 'do'),
          button('Keep them', () => place.replaceChildren()))));
    });
    return [
      el('h1', {}, 'Settings'),
      el('h2', {}, 'Protected folders'), ...folders(seen, showSettings),
      el('h2', {}, 'Claude Code'), ...await claude(seen, showSettings),
      el('h2', {}, 'Local model'), ...await model(showSettings),
      el('h2', {}, 'In the background'), ...await background(),
      el('h2', {}, 'Saved copies'),
      el('p', {}, `${bytes(used.bytes)} in ${many(used.copies, 'copy', 'copies')}`, used.oldest_ms ? `, the oldest from ${when(used.oldest_ms)}.` : '.'),
      el('p', { className: 'soft small' }, 'They are in ', el('code', {}, used.place), '. Only you can open them. The two newest copies of each folder always stay.'),
      el('div', { className: 'row' }, clean, age), place,
      ...(undos.length ? [el('h2', {}, 'Earlier undos'), el('ul', { className: 'files' }, undos.slice(0, 10).map((undo) => el('li', { className: 'row space' },
        el('span', {}, `${when(undo.done_ms)}, ${undo.folder}`), button('Take it back', async () => showPlan(await call('plan_undo_restore', undo.id), showSettings)))))] : []),
      el('p', { className: 'soft small about' }, `Revocamen ${about.version} `, about.guide ? button('Read the guide', () => call('open_guide'), 'link') : null),
    ];
  });
}

// --- Start

async function start() {
  menu('');
  status().catch(() => {});
  const seen = await call('overview').catch(() => null);
  if (seen && !seen.welcome_done) showWelcome(); else showTasks();
}
if (window.pywebview && window.pywebview.api && window.pywebview.api.overview) start();
else window.addEventListener('pywebviewready', start, { once: true });
