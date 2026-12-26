// Stands in for the network: sends every link and form in the app to the worker and shows the answer.
(() => {
  if (window.tooOld) return;
  navigator.storage.persist?.();  // asks the browser not to clear the saved data
  navigator.serviceWorker?.register('sw.js');
  const status = document.getElementById('status');
  const frame = document.getElementById('page');
  const waiting = new Map();
  let current = '/', nextId = 0, latest = 0;

  const fail = message => { status.textContent = 'Failed: ' + message; };
  const IDLE = 15 * 60 * 1000;
  let worker, unlockFrame, unlocked = false, lastTap = Date.now();
  let ready = false, stopped = false, stuck = false, unsaved = '', locking = false, askedDaily = false;
  const banner = document.getElementById('alert');

  function alertWith(text, label, action) {
    banner.querySelector('p').textContent = text;
    Object.assign(banner.querySelector('button'), { textContent: label, onclick: action });
    banner.hidden = false;
  }

  // The worker died or stopped answering: say so, rather than "Loading..." forever.
  function stop() {
    stopped = true;
    for (const done of waiting.values()) done({ error: 'Alloc stopped' });
    waiting.clear();
    alertWith('Alloc stopped.', 'Reload', () => location.reload());
  }

  function startWorker() {
    worker = new Worker('worker.js', { type: 'module' });
    worker.onerror = e => { fail(e.message || 'the app did not load'); stop(); };
    worker.onmessage = ({ data }) => {
      if (data.ready) return void (ready = true);
      if (!stopped && data.unsaved !== undefined) {
        unsaved = data.unsaved;
        if (unsaved) alertWith(`Couldn't save on this phone: ${unsaved}. Download a backup before locking.`,
          'Lock without saving', () => location.reload());
        else if (!stuck) banner.hidden = true;
      }
      if (data.stuck && !stuck) {
        stuck = true;  // the banner stays: it is the only way to the backup
        alertWith("Alloc couldn't open your data. It is still saved on this phone. Download a backup before you do anything else.",
          'Download a backup', () => showUnlock('#settings'));
      }
      const done = waiting.get(data.id);
      waiting.delete(data.id);
      done?.(data);
    };
  }

  // limit 0: no "Alloc stopped" for work nobody is waiting on. The first answer waits for Python to load.
  // A save can wait 20 s for prices, run again and queue behind a list being read; a lock waits for saves.
  const post = (message, limit = !ready ? 120000 : message.method === 'POST' || message.lock ? 90000 : 30000) => new Promise(resolve => {
    if (stopped) return resolve({ error: 'Alloc stopped' });
    const id = ++nextId;
    const timer = limit && setTimeout(stop, limit);
    waiting.set(id, data => { clearTimeout(timer); resolve(data); });
    worker.postMessage({ id, ...message });
  });

  // Locking reloads the page: the key, the open database and every screen are gone with it.
  // If the changes can't be saved, only the person's own tap (in the banner) throws them away.
  async function lock() {
    if (locking || (stopped && unsaved)) return;
    locking = true;
    frame.hidden = true;
    unlockFrame?.remove();
    unlockFrame = null;
    const { error } = stopped ? {} : await post({ lock: true });
    if (error) {
      locking = frame.hidden = false;
      lastTap = Date.now();
      status.textContent = '';
      return;
    }
    unlocked = false;
    location.reload();
  }

  const idle = () => { if (unlocked && Date.now() - lastTap >= IDLE) lock(); };
  function watch(win) {
    for (const type of ['pointerdown', 'keydown']) win.addEventListener(type, () => { idle(); lastTap = Date.now(); }, true);
  }

  function showUnlock(hash = '') {
    unlockFrame?.remove();
    unlockFrame = Object.assign(document.createElement('iframe'), { id: 'unlock', title: 'Unlock Alloc', src: 'unlock.html' + hash });
    unlockFrame.onload = () => watch(unlockFrame.contentWindow);
    document.body.append(unlockFrame);
  }
  const closeUnlock = () => { unlockFrame.remove(); unlockFrame = null; };

  // What the unlock screen (unlock.js) calls.
  window.alloc = {
    async saveKeys(keys, db) {
      const { error } = await post({ keys, db });
      if (error) throw new Error(error);
    },
    async backup(keys) {
      const { backup, error } = await post({ backup: keys });
      if (error) throw new Error(error);
      return backup;
    },
    unlocked(key) {
      unlocked = true;
      localStorage['alloc-since'] ||= Date.now();
      lastTap = Date.now();
      worker.postMessage({ key, lang: words.lang() });
      go('/');
      closeUnlock();
    },
    close: closeUnlock,
    backedUp() {
      localStorage['alloc-last-backup'] = Date.now();
      frame.contentDocument.getElementById('backup-due')?.remove();
    },
  };

  /** On the Overview, when the last backup (or, with none yet, the first use here) is over 30 days old. */
  function remind(doc) {
    const from = Number(localStorage['alloc-last-backup'] || localStorage['alloc-since']);
    if (current.split(/[?#]/)[0] !== '/' || !(Date.now() - from > 30 * 24 * 60 * 60 * 1000)) return;
    const note = Object.assign(doc.createElement('p'), { id: 'backup-due', className: 'banner' });
    const link = Object.assign(doc.createElement('a'), { textContent: words.t('Download a backup') });
    link.setAttribute('href', '/security');
    note.append(words.t('Your data is only on this phone, with no backup started in the last 30 days.'), ' ', link);
    doc.querySelector('main')?.prepend(note);
  }

  function save({ content, type, disposition }, url) {
    const named = disposition.match(/filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([content], { type }));
    a.download = named ? (named[1] ? decodeURIComponent(named[1]) : named[2]) : url.split(/[?#]/)[0].split('/').pop() || 'download';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  }

  const ask = (method, url, body, type = '') => post({ method, url, body, type });

  function go(url, method = 'GET', body, type = '') {
    const path = url.split(/[?#]/)[0];
    if (path === '/lock') return lock();
    if (path === '/security') return showUnlock('#settings');  // a screen of the web layer, not of the app
    const tap = ++latest;
    status.textContent = 'Loading...';
    return ask(method, url, body, type).then(({ answer, error, plain }) => {
      if (tap !== latest) return;  // a later tap won
      if (plain) return void (status.textContent = stuck ? '' : error);  // stuck: the banner says it
      if (error) return fail(error);
      const attached = answer.disposition.startsWith('attachment');
      if (answer.type.startsWith('text/html') && !attached) {
        current = answer.url;
        frame.srcdoc = new TextDecoder().decode(answer.content);
        return true;  // the screen is being replaced
      }
      if (answer.status !== 200) return fail(new TextDecoder().decode(answer.content) || `answer ${answer.status}`);
      save(answer, answer.url);
      status.textContent = '';
    });
  }

  // Once, after the first screen: today's prices. Failing is silent; the next open tries again.
  async function daily() {
    const tap = latest, touched = lastTap;
    const { answer } = await post({ daily: true }, 0);
    // New numbers are shown only to someone who hasn't touched anything since.
    if (answer?.changed && tap === latest && touched === lastTap && !locking) go(current);
  }

  const inApp = href => { const u = new URL(href, 'http://app' + current); return u.host === 'app' ? u.pathname + u.search + u.hash : null; };

  async function send(form, submitter) {
    const attr = name => submitter?.getAttribute('form' + name) || form.getAttribute(name) || '';
    const url = inApp(attr('action') || current);
    const data = new FormData(form, submitter);
    if (attr('method').toLowerCase() !== 'post') return go(url.split(/[?#]/)[0] + '?' + new URLSearchParams(data) + new URL(url, 'http://app').hash);
    // A second tap while the first save waits for prices would save twice.
    if (form.posting) return;
    form.posting = true;
    const buttons = [...form.querySelectorAll('button:not([type="button"]), input[type="submit"]')].filter(b => !b.disabled);
    buttons.forEach(b => b.disabled = true);
    let replaced;
    try {
      // A Response encodes the body and its content type just as the browser would when sending it.
      status.textContent = 'Loading...';  // before the await, so the old page never looks settled
      const encoded = new Response(attr('enctype') === 'multipart/form-data' ? data : new URLSearchParams(data));
      replaced = await go(url, 'POST', await encoded.arrayBuffer(), encoded.headers.get('content-type'));
    } finally {
      // Enabled again only when this screen stays: after an error or a download.
      if (!replaced) {
        form.posting = false;
        buttons.forEach(b => b.disabled = false);
      }
    }
  }

  // The app's own scripts fetch() pages and lookups: those go to the worker too.
  function wireFetch(win) {
    const native = win.fetch.bind(win);
    win.fetch = async (input, init = {}) => {
      const url = typeof input === 'string' ? inApp(input) : null;
      if (url === null) return native(input, init);
      const encoded = init.body == null ? null : new Response(init.body);
      const { answer, error } = await ask((init.method || 'GET').toUpperCase(), url,
        encoded && await encoded.arrayBuffer(), encoded?.headers.get('content-type') || '');
      if (init.signal?.aborted) throw new win.DOMException('Aborted', 'AbortError');
      if (error) throw new TypeError(error);
      return new win.Response(answer.content, { status: answer.status, headers: { 'content-type': answer.type } });
    };
  }

  function wire(doc) {
    // On the window, so the app's own handlers run first and can cancel.
    doc.defaultView.addEventListener('click', e => {
      const a = e.target.closest('a[href]');
      if (!a || e.defaultPrevented) return;
      const href = a.getAttribute('href');
      if (href.startsWith('#')) { e.preventDefault(); doc.getElementById(href.slice(1))?.scrollIntoView(); return; }
      const url = inApp(href);
      if (url) { e.preventDefault(); go(url); }
    });
    doc.defaultView.addEventListener('submit', e => {
      if (e.defaultPrevented) return;
      e.preventDefault();
      send(e.target, e.submitter).catch(error => fail(String(error)));
    });
  }

  frame.onload = () => {
    let at, lost;
    try {
      at = frame.contentWindow.location;
      if (at.href === 'about:blank') return;
      lost = frame.contentDocument.querySelector('meta[name="alloc-lost"]');
    } catch {
      return go('/');  // the browser's own error page
    }
    // Something navigated the frame for real: send that through the worker instead.
    if (at.href !== 'about:srcdoc') return go(lost ? '/' : at.pathname + at.search + at.hash);
    watch(frame.contentWindow);
    wireFetch(frame.contentWindow);
    wire(frame.contentDocument);
    // The language saved in the app's Settings also goes for the screens before it.
    const shown = frame.contentDocument.documentElement.lang;
    if (shown) localStorage.lang = shown;
    dispatchEvent(new Event('storage'));
    remind(frame.contentDocument);
    const hash = current.split('#')[1];
    if (hash) frame.contentDocument.getElementById(hash)?.scrollIntoView();
    frame.dataset.url = current;
    status.textContent = '';
    if (!askedDaily) { askedDaily = true; daily(); }
  };

  watch(window);
  setInterval(idle, 10000);
  document.addEventListener('visibilitychange', idle);

  // Two tabs would overwrite each other's keys and saves, so only one at a time gets past here.
  const begin = () => {
    status.textContent = '';
    startWorker();
    showUnlock();
    return new Promise(() => {});  // holds the lock until the page goes
  };
  navigator.locks.request('alloc.db', { ifAvailable: true }, got => {
    if (got) return begin();
    status.textContent = 'Alloc is open in another tab. Close it there to use it here.';
    navigator.locks.request('alloc.db', begin);
  });
})();
