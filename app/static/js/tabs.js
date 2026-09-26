// Top-level page tabs (Overview / VWAP / ORB / SMC / Straddle / Backtest /
// Strategy Log / P&L Report) and the Backtest tab's own per-strategy
// sub-tabs. Charts created while their tab is hidden (display:none) get
// created with clientWidth 0 by lightweight-charts, so switching tabs
// dispatches a synthetic "resize" - every chart already registers a window
// resize listener that re-reads its container's current clientWidth (see
// price-chart.js), so this is enough to fix them up without touching
// chart-creation code at all.
//
// pollWhileVisible below is the other half of this file's job: every
// strategy's own JS used to call setInterval(refresh, ms) unconditionally,
// regardless of whether that tab was ever actually being looked at - with
// 4 strategies plus the Overview/Log/P&L tabs, that meant ~30 concurrent
// requests firing on every single poll cycle no matter which one tab was
// visible, a real, growing cost as strategies were added. Tabs register
// their refresh functions here instead of polling directly; each interval
// only actually fires while its tab is the active one, and switching TO a
// tab immediately catches it up rather than waiting for the next tick.
const _tabVisibilityCallbacks = {};

function isTabVisible(tabName) {
  const panel = document.querySelector(`.tab-panel[data-tab-panel="${tabName}"]`);
  return !!panel && panel.classList.contains("active");
}

function onTabVisible(tabName, callback) {
  if (!_tabVisibilityCallbacks[tabName]) _tabVisibilityCallbacks[tabName] = [];
  _tabVisibilityCallbacks[tabName].push(callback);
}

function pollWhileVisible(tabName, refreshFn, intervalMs) {
  if (isTabVisible(tabName)) refreshFn();
  onTabVisible(tabName, refreshFn);
  setInterval(() => {
    if (isTabVisible(tabName)) refreshFn();
  }, intervalMs);
}

const STRATEGY_TAB_NAMES = ["vwap", "orb", "smc", "straddle", "credit", "future", "vwap-slope", "claude-strategy"];

function _activateTab(name) {
  document.querySelectorAll("#main-tab-bar .tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === name);
  });
  document.querySelectorAll(".tab-panel[data-tab-panel]").forEach((p) => {
    p.classList.toggle("active", p.dataset.tabPanel === name);
  });

  // The 4 strategy tabs live behind one dropdown (see index.html) rather
  // than their own buttons - keep it showing the actual active strategy, or
  // reset to the placeholder when a non-strategy tab (Overview/Backtest/...)
  // is what's actually active, so it never silently shows a stale selection.
  const strategySelect = document.getElementById("strategy-tab-select");
  if (strategySelect) {
    strategySelect.value = STRATEGY_TAB_NAMES.includes(name) ? name : "";
  }

  requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  (_tabVisibilityCallbacks[name] || []).forEach((cb) => cb());
}

function _activateSubtab(group, name) {
  document.querySelectorAll(`.subtab-btn[data-subtab-group="${group}"]`).forEach((b) => {
    b.classList.toggle("active", b.dataset.subtab === name);
  });
  document.querySelectorAll(`.subtab-panel[data-subtab-group="${group}"]`).forEach((p) => {
    p.classList.toggle("active", p.dataset.subtab === name);
  });
  requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
}

document.getElementById("main-tab-bar").addEventListener("click", (e) => {
  const btn = e.target.closest(".tab-btn");
  if (!btn) return;
  _activateTab(btn.dataset.tab);
});

document.getElementById("strategy-tab-select").addEventListener("change", (e) => {
  if (e.target.value) _activateTab(e.target.value);
});

document.getElementById("backtest-subtab-bar").addEventListener("click", (e) => {
  const btn = e.target.closest(".subtab-btn");
  if (!btn) return;
  _activateSubtab("backtest", btn.dataset.subtab);
});
