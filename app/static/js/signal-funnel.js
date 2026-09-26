// VWAP Signal Funnel tab: per-day breakdown of compute_signal_funnel's
// stage counts (see app.services.vwap_strategy.compute_signal_funnel and
// backtest.run_signal_funnel_report) - answers "why didn't anything fire"
// with where the funnel actually died, not just a bare 0.
let signalFunnelDays = 14;

function _funnelDeathStage(row) {
  if (row.confirmed > 0) return { label: "Fired", cls: "good" };
  if (row.pending_formed > 0) return { label: "Filtered after pending (distance/bias)", cls: "critical" };
  if (row.rejects > 0) return { label: "Volume filter", cls: "critical" };
  if (row.touches > 0) return { label: "No valid reject candle", cls: "muted" };
  return { label: "No zone touch", cls: "muted" };
}

async function refreshSignalFunnel() {
  const el = document.getElementById("signal-funnel-table");
  const emptyEl = document.getElementById("signal-funnel-empty");
  try {
    const data = await apiGet(`/api/backtest/signal-funnel?days=${signalFunnelDays}`);
    const rows = data.days || [];
    if (!rows.length) {
      el.textContent = "";
      emptyEl.textContent = "No trading days with data in this window.";
      return;
    }
    emptyEl.textContent = "";
    const rowsHtml = rows
      .slice()
      .reverse()
      .map((r) => {
        const stage = _funnelDeathStage(r);
        return `<tr>
          <td>${r.date}</td>
          <td>${r.day_range_points.toFixed(1)}</td>
          <td>${r.touches}</td>
          <td>${r.rejects}</td>
          <td>${r.volume_fails}</td>
          <td>${r.pending_formed}</td>
          <td>${r.dropped_bias_flip}</td>
          <td>${r.dropped_distance}</td>
          <td class="${r.confirmed > 0 ? "good" : ""}">${r.confirmed}</td>
          <td class="${stage.cls}">${stage.label}</td>
        </tr>`;
      })
      .join("");
    el.innerHTML = `<table class="criteria-table">
      <thead><tr>
        <th>Date</th><th>Day range (pts)</th><th>Touches</th><th>Rejects</th><th>Volume fails</th>
        <th>Pending formed</th><th>Dropped (bias flip)</th><th>Dropped (distance)</th>
        <th>Confirmed</th><th>Where it mostly died</th>
      </tr></thead>
      <tbody>${rowsHtml}</tbody>
    </table>`;
  } catch (e) {
    el.textContent = "";
    emptyEl.textContent = "Signal funnel unavailable: " + e.message;
  }
}

document.getElementById("signal-funnel-days-row").addEventListener("click", (e) => {
  const btn = e.target.closest(".tf-btn");
  if (!btn) return;
  document.querySelectorAll("#signal-funnel-days-row .tf-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
  });
  signalFunnelDays = parseInt(btn.dataset.days, 10);
  refreshSignalFunnel();
});

pollWhileVisible("signal-funnel", refreshSignalFunnel, 60000);
