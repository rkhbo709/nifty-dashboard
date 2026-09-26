let currentDryRun = true;

async function refreshDryRunBanner() {
  const banner = document.getElementById("dry-run-banner");
  try {
    const { dry_run } = await apiGet("/api/settings/dry-run");
    currentDryRun = dry_run;
    banner.className = "dry-run-banner " + (dry_run ? "dry" : "live");
    banner.innerHTML = dry_run
      ? "DRY RUN — orders are simulated, nothing is sent to Zerodha. " +
        '<button id="toggle-dry-run" type="button">Switch to LIVE trading</button>'
      : "LIVE TRADING IS ON — orders will be sent to Zerodha with real money. " +
        '<button id="toggle-dry-run" type="button">Switch to dry run</button>';

    document.getElementById("toggle-dry-run").onclick = async () => {
      const next = !currentDryRun;
      const msg = next
        ? "Switch back to dry-run (simulated orders)?"
        : "This enables LIVE trading with real money. Continue?";
      if (!confirm(msg)) return;
      await apiPost("/api/settings/dry-run", { dry_run: next });
      refreshDryRunBanner();
    };
  } catch (e) {
    banner.textContent = "Could not load trading mode";
  }
}

function _formatKillSwitchUntil(untilEpoch) {
  return new Date(untilEpoch * 1000).toLocaleString("en-IN");
}

async function refreshKillSwitchBanner() {
  const banner = document.getElementById("kill-switch-banner");
  try {
    const { active, until_epoch } = await apiGet("/api/kill-switch/status");
    banner.className = "dry-run-banner " + (active ? "kill-on" : "kill-off");
    banner.innerHTML = active
      ? `KILL SWITCH ACTIVE — ALL orders (new entries and closing open positions) are blocked ` +
        `until ${_formatKillSwitchUntil(until_epoch)}. Close/manage any open position manually via ` +
        `the Zerodha app if needed. ` +
        '<button id="toggle-kill-switch" type="button">Resume trading now</button>'
      : "Kill switch is off — all strategies can trade normally. " +
        '<button id="toggle-kill-switch" type="button" class="danger">Stop all orders for 24h</button>';

    document.getElementById("toggle-kill-switch").onclick = async () => {
      if (active) {
        if (!confirm("Resume trading now? This lifts the kill switch immediately.")) return;
        await apiPost("/api/kill-switch/deactivate", {});
      } else {
        if (!confirm(
          "Block ALL orders - new entries and closing any already-open position - for the next 24 hours? " +
          "You would need to manage any open position manually via the Zerodha app during that time."
        )) return;
        await apiPost("/api/kill-switch/activate", {});
      }
      refreshKillSwitchBanner();
    };
  } catch (e) {
    banner.textContent = "Could not load kill switch status";
  }
}

async function refreshRiskControlBanner() {
  const banner = document.getElementById("risk-control-banner");
  try {
    const { active, until_epoch } = await apiGet("/api/risk-control/status");
    banner.className = "dry-run-banner " + (active ? "paused-on" : "paused-off");
    banner.innerHTML = active
      ? `NEW ENTRIES AUTO-PAUSED — 2+ consecutive losing trades (combined across VWAP/ORB/SMC/Straddle) ` +
        `paused new entries until ${_formatKillSwitchUntil(until_epoch)}. Already-open positions still close/EOD-square-off normally. ` +
        '<button id="toggle-risk-control" type="button">Resume new entries now</button>'
      : "Auto risk control is off — no active losing-streak pause on new entries.";

    const btn = document.getElementById("toggle-risk-control");
    if (btn) {
      btn.onclick = async () => {
        if (!confirm("Resume new entries now? This lifts the auto-pause immediately.")) return;
        await apiPost("/api/risk-control/deactivate", {});
        refreshRiskControlBanner();
      };
    }
  } catch (e) {
    banner.textContent = "Could not load auto risk control status";
  }
}

// These banners now live above the tab bar (see index.html) so the kill
// switch / dry-run toggle stay visible and controllable no matter which tab
// is open - the single most safety-critical control in the app shouldn't
// require switching to Overview first. Plain unconditional polling, not
// pollWhileVisible, since there's no longer a specific tab these "belong" to.
refreshDryRunBanner();
refreshKillSwitchBanner();
refreshRiskControlBanner();
setInterval(refreshDryRunBanner, 20000);
setInterval(refreshKillSwitchBanner, 20000);
setInterval(refreshRiskControlBanner, 20000);
