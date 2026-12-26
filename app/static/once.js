// Pressing Save twice would save twice: a button's second send is ignored until the page changes.
(() => {
  const sent = new Set();
  // On the window, so the page's own handlers have run and may have cancelled.
  addEventListener('submit', (event) => {
    const by = event.submitter || event.target;
    const method = event.submitter?.getAttribute('formmethod') || event.target.getAttribute('method') || '';
    if (event.defaultPrevented || method.toLowerCase() !== 'post') return;
    if (sent.has(by)) return event.preventDefault();
    sent.add(by);
    setTimeout(() => sent.delete(by), 10000);  // a download or a failed send leaves the page open
  });
  addEventListener('pageshow', () => sent.clear());  // back from the browser's history
})();
