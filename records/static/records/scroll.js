(function () {
  const KEY = "omron-scroll:" + window.location.pathname;

  document.addEventListener("click", function (event) {
    const target = event.target;
    if (!target || !target.closest) return;
    const link = target.closest("a[href]");
    if (!link) return;
    const url = new URL(link.getAttribute("href"), window.location.href);
    if (url.pathname === window.location.pathname) {
      window.sessionStorage.setItem(KEY, String(window.scrollY));
    }
  });

  function restore() {
    const saved = window.sessionStorage.getItem(KEY);
    if (saved === null) return;
    window.sessionStorage.removeItem(KEY);
    window.scrollTo(0, Number(saved) || 0);
  }

  function revealCurrent() {
    const rows = document.querySelectorAll(".segmented");
    for (const row of rows) {
      if (row.scrollWidth <= row.clientWidth) continue;
      const current = row.querySelector(".segmented-item.is-current");
      if (!current) continue;
      const offset = current.getBoundingClientRect().left - row.getBoundingClientRect().left;
      row.scrollLeft += offset - (row.clientWidth - current.offsetWidth) / 2;
    }
  }

  function settle() {
    revealCurrent();
    restore();
  }

  document.addEventListener("DOMContentLoaded", settle);
  window.addEventListener("pageshow", settle);

  const popover = document.getElementById("custom-range-popover");
  const popoverButton = document.querySelector('button[popovertarget="custom-range-popover"]');
  if (popover && popoverButton) {
    popover.addEventListener("toggle", function (event) {
      popoverButton.setAttribute("aria-expanded", String(event.newState === "open"));
    });
  }
})();
