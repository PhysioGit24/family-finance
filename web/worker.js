// Loads Python and the app, then answers each tap: {id, method, url, body, type} in, the app's answer out.
// Also takes the data key and picked language {key, lang}, saves the key file {id, keys, db}, makes a backup file {id, backup}
// and finishes saving before a lock {id, lock}. Replies carry `unsaved`: why the last save failed, or ''.
// A tap that fails in the app gets a plain sentence with `plain`, and `stuck` when the app never started.
import * as store from './store.js';
import { RELAY } from './relay.js';  // '' when this build fetches no prices

let request, changes, snapshot, job, jobCount, newTap, missing;
let savedChanges = 0;

let giveKey;
const keyGiven = new Promise(resolve => { giveKey = resolve; });  // Python loads while the unlock screen is up

async function start() {
  const file = async url => {
    const r = await fetch(url);
    if (!r.ok) throw new Error(`${url}: ${r.status}`);
    return r.arrayBuffer();
  };
  const { loadPyodide } = await import('./pyodide.mjs');
  const here = new URL('./', self.location).href;
  const py = await loadPyodide({ indexURL: here, stdLibURL: `${here}stdlib.zip` });
  const site = py.runPython('import site; site.getsitepackages()[0]');
  py.unpackArchive(await file('site.zip'), 'zip', { extractDir: site });
  py.FS.mkdirTree('/srv');
  py.unpackArchive(await file('app.zip'), 'zip', { extractDir: '/srv' });
  await py.runPythonAsync(new TextDecoder().decode(await file('boot.py')));
  const { key, lang } = await keyGiven;
  py.globals.get('start')(await store.open(key), lang);
  [request, changes, snapshot, job] = ['request', 'changes', 'snapshot', 'job'].map(name => py.globals.get(name));
  if (RELAY) {
    py.globals.get('use_relay')();
    missing = py.globals.get('missing');
    jobCount = py.runPython('len(JOBS)');
    newTap = py.runPython('attempts.Tap');
  }
  postMessage({ ready: true });
}

// With data on the device, a failed start leaves only the backup; `changes` is never set, so nothing is saved.
let stuck = false;
const started = start().catch(async e => {
  stuck = await store.exists();
  throw e;
});
const CRASH = 'Something went wrong. Your saved data is safe. Go back and try again.';

let unsaved = '';
async function saveIfChanged() {
  if (!changes) return;  // the app never loaded, so there is nothing to save
  const now = changes();
  if (now === savedChanges) return;
  try {
    await store.save(snapshot());
    savedChanges = now;  // only after it worked, so a failed save is tried again
    unsaved = '';
  } catch (e) {
    unsaved = e.message || String(e);
  }
}

// One at a time, so two saves never write the file together.
let queue = Promise.resolve();
function turn(work) {
  const done = queue.then(work);
  queue = done.catch(() => {});
  return done;
}

const plain = result => {
  const value = result.toJs({ dict_converter: Object.fromEntries });
  result.destroy();
  return value;
};

// How long one piece of work may keep asking for more. The relay closes a connection after 120 s.
const TAP = { rounds: 6, ms: 20000 }, JOB = { rounds: 10, ms: 100000, job: true };
let net;  // loaded only once something has to be fetched, so it never delays the first screen

/** Attempts `once(tap)` until it asks for nothing more; the fetching happens between turns, so other taps are answered. */
async function attempts(once, { rounds, ms, job: background }) {
  await started;
  const tap = newTap?.();
  let round = 0, fetched = false;
  for (;;) {
    const answer = await turn(async () => {
      try {
        return plain(await once(tap));
      } finally {
        await saveIfChanged();  // before the reply: what the screen shows is on the device
      }
    });
    if (!answer.wanted) { tap?.destroy(); return { answer, fetched }; }
    const wanted = JSON.parse(answer.wanted);
    try {
      net ||= await import('./net.js');
      // In net.js's own eights, so what has arrived is kept when the time runs out.
      for (let i = 0; i < wanted.length && ms > 0; i += 8) {
        const some = wanted.slice(i, i + 8), at = performance.now();
        let timer;
        const got = await Promise.race([net.get(some, RELAY), new Promise(late => { timer = setTimeout(late, ms); })]);
        clearTimeout(timer);
        ms -= performance.now() - at;
        if (!got) break;
        tap.fill(JSON.stringify(some), JSON.stringify(got));
        fetched ||= got.some(a => a.status >= 200 && a.status < 300);
      }
    } catch {
      ms = 0;  // net.js didn't load
    }
    // Offline or the relay down: a job that got nothing at all leaves no trace, and the next open tries again.
    if (background && !fetched && !round) { tap.destroy(); return { fetched }; }
    if (++round >= rounds || ms <= 0) tap.close();
  }
}

const saving = new Set();  // POSTs still under way, maybe waiting for prices: a lock waits for them
const QUIET = 5000;
let tapped = 0;

/** The daily job, then the lists. Answers after the job itself: that is what can change a screen. */
async function daily(answer) {
  await started;
  if (!RELAY) return answer(false);
  for (let i = 0; i < jobCount; i++) {
    // Reading a list holds up taps for a moment, so not while someone is tapping around,
    // unless there is no list yet: their searches find nothing until it is here.
    while (i && !missing(i) && performance.now() - tapped < QUIET) await new Promise(r => setTimeout(r, tapped + QUIET - performance.now()));
    const { fetched } = await attempts(tap => job(i, tap), JOB);
    if (i === 0) answer(fetched);
  }
}

onmessage = ({ data }) => {
  const reply = extra => postMessage({ id: data.id, unsaved, ...extra });
  const failed = e => reply({ error: String(e) });
  // For taps: no traceback on the screen. Saving, backup and restore keep their own messages.
  const tapFailed = e => {
    if (!stuck && e.name !== 'PythonError') return failed(e);
    console.error(e);
    reply({ error: CRASH, plain: true, stuck });
  };
  if (data.key) return giveKey(data);
  // From a backup, the database is staged first, so being cut off at any point leaves nothing half-there.
  if (data.keys) return Promise.resolve(data.db && store.stageRestore(data.db))
    .then(() => store.saveKeys(data.keys)).then(() => data.db && store.finishRestore()).then(() => reply(), failed);
  // Answered once earlier taps are saved; a save that failed is tried once more.
  if (data.lock) return Promise.allSettled([...saving]).then(() => turn(saveIfChanged)).then(() => reply(unsaved ? { error: unsaved } : {}), failed);
  // From memory, not the saved file, so it has the changes even when saving fails.
  // If the app never started, the saved database goes into the backup as it is.
  if (data.backup) return turn(async () => {
    const bytes = await started.then(() => snapshot(), async e => {
      if (!stuck) throw e;
      return store.open((await keyGiven).key);
    });
    return store.backup(data.backup, bytes);
  }).then(backup => reply({ backup }), failed);
  if (data.daily) return daily(changed => reply({ answer: { changed } })).catch(failed);
  tapped = performance.now();
  const work = attempts(tap => request(data.method, data.url, new Uint8Array(data.body || 0), data.type, tap), TAP)
    .then(({ answer }) => reply({ answer }), tapFailed);
  if (data.method === 'POST') saving.add(work), work.finally(() => saving.delete(work));
};
