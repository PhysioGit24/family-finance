// The confirm sheet in the monthly session: drag it down (or press Escape) to cancel.
// Without this script the sheet still shows, and its Cancel link does the same.
(() => {
  const sheet = document.querySelector(".sheet"), cancel = sheet && sheet.querySelector(".sheet-cancel");
  if (!cancel) return;
  // Only the sheet takes the keyboard: the header, steps, menu and footer behind it are off.
  // The footer comes after this script, so wait for the whole page.
  const trap = () => {
    for (let el = sheet; el !== document.body; el = el.parentElement)
      for (const other of el.parentElement.children)
        if (other !== el && !other.matches(".sheet-backdrop, script")) other.inert = true;
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", trap); else trap();
  sheet.focus();
  let y0 = null, dy = 0;
  const end = () => {
    if (y0 === null) return;
    y0 = null; sheet.style.transition = "";
    if (dy > sheet.offsetHeight / 4) { sheet.style.transform = "translateY(100%)"; cancel.click(); }
    else sheet.style.transform = "";
  };
  sheet.addEventListener("touchstart", (e) => { y0 = sheet.scrollTop <= 0 ? e.touches[0].clientY : null; dy = 0; }, { passive: true });
  sheet.addEventListener("touchmove", (e) => {
    if (y0 === null) return;
    dy = Math.max(0, e.touches[0].clientY - y0);
    sheet.style.transition = "none";
    sheet.style.transform = `translateY(${dy}px)`;
  }, { passive: true });
  sheet.addEventListener("touchend", end);
  sheet.addEventListener("touchcancel", end);
  addEventListener("keydown", (e) => { if (e.key === "Escape") cancel.click(); });
})();
