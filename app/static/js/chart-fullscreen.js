// Fullscreen mode for a strategy's chart panel (VWAP/ORB/SMC) - expands the
// future+option charts (plus indicator toggles/oscillator panes) to fill the
// screen. The future and option charts already show simultaneously in the
// normal scrolling page, which is unchanged; the Future/Option switch row is
// only shown while fullscreen (see .chart-view-switch in style.css) so a
// full-height single-chart view is available there without cluttering the
// regular page with a toggle nobody needs outside fullscreen.
//
// Both charts are real lightweight-charts instances that persist across
// refreshes (see price-chart.js) - switching which one is visible is just a
// display:none toggle plus the same synthetic "resize" event tabs.js already
// dispatches on every tab switch, since a chart created (or left) at
// clientWidth 0 needs that nudge to size itself correctly once visible again.
function setupChartFullscreen(panelId, btnId, switchRowId) {
  const panel = document.getElementById(panelId);
  const btn = document.getElementById(btnId);
  if (!panel || !btn) return;

  btn.addEventListener("click", () => {
    if (document.fullscreenElement === panel) {
      document.exitFullscreen();
    } else {
      panel.requestFullscreen();
    }
  });

  const switchRow = document.getElementById(switchRowId);
  if (switchRow) {
    switchRow.addEventListener("click", (e) => {
      const viewBtn = e.target.closest("[data-chart-view-btn]");
      if (!viewBtn) return;
      const view = viewBtn.dataset.chartViewBtn;
      switchRow.querySelectorAll("[data-chart-view-btn]").forEach((b) => b.classList.toggle("active", b === viewBtn));
      panel.querySelectorAll("[data-chart-view]").forEach((el) => {
        el.style.display = el.dataset.chartView === view ? "" : "none";
      });
      requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
    });
  }

  document.addEventListener("fullscreenchange", () => {
    if (document.fullscreenElement !== panel) {
      // Left fullscreen - restore the normal "both charts visible" layout
      // rather than leaving whichever single view was last selected in
      // fullscreen hidden on the regular page.
      panel.querySelectorAll("[data-chart-view]").forEach((el) => { el.style.display = ""; });
      if (switchRow) {
        switchRow.querySelectorAll("[data-chart-view-btn]").forEach((b, i) => b.classList.toggle("active", i === 0));
      }
    }
    requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  });
}
