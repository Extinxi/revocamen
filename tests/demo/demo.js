// Stands in for Python, so that the window can be looked at in a browser. Everything here
// is invented. See make.py.
'use strict';
(() => {
  const now = new Date().setHours(19, 40, 0, 0);
  const change = (id, kind, path, label, reason, extra) => ({ id, folder: 0, kind, path, old_path: null, label, reason, source: 'model', on_top: false, ...extra });
  const changes = [
    change('0:0', 'deleted', 'Photos/2023/garden-07.jpg', 'not_asked', 'You asked to sort the photos, not to delete any. It deletes or empties a file, and the request does not clearly ask for that.', { on_top: true }),
    change('0:1', 'edited', 'Photos/albums.txt', 'not_asked', 'The list of albums was reworded, and the request only mentions sorting the summer photos.'),
    change('0:2', 'moved', 'Photos/Summer/08 August/beach-02.jpg', 'unsure', 'The checks of this change did not agree. One says: the photo was taken in September.', { old_path: 'Photos/beach-02.jpg' }),
    change('0:3', 'created', 'Photos/Summer/index.html', 'needed', 'A page that shows the sorted folders.'),
    ...Array.from({ length: 24 }, (_, n) => change(`0:${n + 4}`, 'moved', `Photos/Summer/0${6 + n % 3} ${['June', 'July', 'August'][n % 3]}/holiday-${String(n + 1).padStart(2, '0')}.jpg`, 'asked', 'It moves a summer photo to the folder of its month.', { old_path: `Photos/holiday-${String(n + 1).padStart(2, '0')}.jpg` })),
    change('0:28', 'edited', 'Photos/viewer/viewer.log', 'aside', 'Programs write files like this by themselves.', { source: 'rule' }),
    change('0:29', 'created', 'Recipes/soup.md', 'aside', 'Another Claude task that ran at the same time changed this file.', { source: 'rule' }),
  ];
  const base = { tool: 'claude-code', ending: 'done', overlaps: [], problems: [], version: '1/2', settled: true };
  const list = [
    { ...base, id: 4, requests: ['Sort my summer photos into one folder per month'], started_ms: now - 6e5, ended_ms: now - 4.6e5, changes: 30, not_asked: 2, unsure: 1, aside: 2 },
    { ...base, id: 3, requests: ['make the prices in the cart show two decimals'], started_ms: now - 9e6, ended_ms: now - 8.9e6, changes: 3, not_asked: 0, unsure: 0 },
    { ...base, id: 2, requests: ['Correct the spelling in my essay about owls. Only the spelling, please.'], started_ms: now - 9e7, ended_ms: now - 8.96e7, changes: 1, not_asked: null, unsure: null },
    { ...base, id: 1, requests: ['clean up the downloads folder'], started_ms: now - 2e8, ended_ms: null, ending: 'not seen', changes: null, not_asked: null, unsure: null, problems: ['Its end was not seen. Its changes run up to the next copy, so later ones may be among them.'] },
  ];
  const folder = { id: 'a', path: 'C:\\Users\\Kim\\Pictures', left_out: [], largest: 524288000, there: true };
  const welcome = location.hash === '#welcome';
  let job = null;
  const answers = {
    overview: () => ({ folders: welcome ? [] : [folder], suggested: welcome ? [{ pick: 'd', path: 'C:\\Users\\Kim\\Documents' }, { pick: 'e', path: 'C:\\Users\\Kim\\Desktop' }] : [], claude: { connected: !welcome, problem: '' }, welcome_done: !welcome, running: [] }),
    model_ready: () => true, finish_welcome: () => null, pick: () => null,
    choices: () => ({ check_by_itself: true, notify: true, stay_open: true, start_with_windows: false }), choose: () => null,
    look: () => 'windows', choose_look: () => null, open_project: () => null,
    version: () => ({ version: '1.3.0', guide: true }), open_guide: () => null,
    visible_task: (id) => id === null ? null : ({ version: '1/2', settled: true, checked: id === 4 || id === 3, checking: null }),
    tasks: () => list, count: () => null,
    claude_preview: () => ({ file: 'C:\\Users\\Kim\\.claude\\settings.json', command: ['Revocamen.exe', 'hook'] }),
    task: (id) => ({ ...list.find((t) => t.id === id), version: '1/2', checked: id === 4 || id === 3, folders: [{ path: folder.path, unknown: id === 1 ? [{ path: '', reason: 'No copy has been made since the task.' }] : [] }], changes: id === 1 ? [] : id === 4 ? changes : changes.slice(4, 7) }),
    facts: (id, version, ids) => ({ [ids[0]]: { facts: ['2 lines added, 1 line removed'], excerpt: '  Summer 2025\n- Beach, garden, lake\n+ Our beautiful days at the beach\n+ Garden and lake' } }),
    check: () => { job = { steps: 6, name: 'check', result: { task: 4 } }; return 1; },
    plan_undo: () => ({ token: 't', warning: 'Files that you made or changed yourself while the task ran look like the task\'s own. Check the list before you undo.', folders: [folder.path], steps: [
      { id: '0:0', folder: 0, path: 'Photos/2023/garden-07.jpg', action: 'write', state: 'ready', reason: '' },
      { id: '0:1', folder: 0, path: 'Photos/albums.txt', action: 'write', state: 'conflict', reason: 'It was changed after the task' }] }),
    undo: () => { job = { steps: 2, name: 'undo', result: { files: [{ folder: folder.path, path: 'Photos/2023/garden-07.jpg', status: 'restored', reason: '' }, { folder: folder.path, path: 'Photos/albums.txt', status: 'skipped', reason: 'It was changed after the task' }], problems: [], restores: [1] } }; return 1; },
    job: () => { job.steps -= 1; return { id: 1, name: job.name, state: job.steps > 0 ? 'running' : 'done', message: 'Looking at each change', done: 6 - job.steps, total: 6, can_stop: job.name === 'check', result: job.result }; },
    storage_used: () => ({ bytes: 1.84e9, copies: 41, oldest_ms: now - 3e9, place: 'C:\\ProgramData\\Revocamen' }),
    restores: () => [{ id: 1, task: 4, folder: folder.path, done_ms: now - 3e5 }],
    plan_clean_up: () => ({ token: 'c', copies: 12, frees: 3.2e8, kept: 2, newest_ms: now - 95 * 864e5 }),
  };
  const api = {};
  for (const [name, make] of Object.entries(answers)) api[name] = async (...given) => ({ ok: true, data: make(...given) });
  window.pywebview = { api };
})();
