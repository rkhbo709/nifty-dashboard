// Position Manager Module
const PositionManager = (() => {
  const REFRESH_INTERVAL = 5000; // 5 seconds
  let refreshTimer = null;

  // Initialize position manager
  function init() {
    loadPositionStatus();
    loadActivePositions();
    loadClosedPositions();
    startAutoRefresh();
  }

  // Start auto-refresh
  function startAutoRefresh() {
    if (refreshTimer) clearInterval(refreshTimer);
    refreshTimer = setInterval(() => {
      const activeTab = document.querySelector('.tab-btn.active');
      if (activeTab && activeTab.getAttribute('data-tab') === 'position-manager') {
        loadPositionStatus();
        loadActivePositions();
        loadClosedPositions();
      }
    }, REFRESH_INTERVAL);
  }

  // Load position capacity status
  async function loadPositionStatus() {
    try {
      const response = await apiGet('/api/positions/status');
      const data = response.data || response;

      // Update capacity display
      document.getElementById('swing-active').textContent = data.swing_active || 0;
      document.getElementById('swing-max').textContent = data.max_swing || 1;
      document.getElementById('intraday-active').textContent = data.intraday_active || 0;
      document.getElementById('intraday-max').textContent = data.max_intraday || 1;
      document.getElementById('total-active').textContent = data.active_count || 0;
      document.getElementById('total-max').textContent = data.max_total || 2;

      // Update capacity bars
      updateCapacityBar('swing-bar', data.swing_active || 0, data.max_swing || 1);
      updateCapacityBar('intraday-bar', data.intraday_active || 0, data.max_intraday || 1);
      updateCapacityBar('total-bar', data.active_count || 0, data.max_total || 2);

      // Update status message
      const freeSlots = (data.max_total || 2) - (data.active_count || 0);
      const statusText = freeSlots > 0
        ? `Status: Ready (${freeSlots} of ${data.max_total || 2} slots free)`
        : `Status: FULL (0 slots free)`;
      document.getElementById('position-status').textContent = statusText;
      document.getElementById('position-status').style.color = freeSlots > 0 ? 'var(--good)' : 'var(--critical)';

      // Update timestamp
      updateTimestamp('position-manager-updated-at');
    } catch (error) {
      console.error('Error loading position status:', error);
    }
  }

  // Update capacity bar width
  function updateCapacityBar(elementId, active, max) {
    const bar = document.getElementById(elementId);
    if (bar && max > 0) {
      const percentage = (active / max) * 100;
      bar.style.width = percentage + '%';
    }
  }

  // Format currency
  function formatCurrency(value) {
    return '₹' + Math.abs(value).toFixed(0);
  }

  // Format time ago
  function getTimeAgo(timestamp) {
    if (!timestamp) return '–';
    const now = new Date();
    const time = new Date(timestamp);
    const diffMs = now - time;
    const diffMins = Math.floor(diffMs / 60000);
    const diffHours = Math.floor(diffMins / 60);
    const diffDays = Math.floor(diffHours / 24);

    if (diffMins < 1) return 'just now';
    if (diffMins < 60) return diffMins + 'm';
    if (diffHours < 24) return diffHours + 'h';
    return diffDays + 'd';
  }

  // Load active positions
  async function loadActivePositions() {
    try {
      const response = await apiGet('/api/positions/active');
      const positions = response.active_positions || (Array.isArray(response) ? response : []);

      const tbody = document.querySelector('#active-positions-table tbody');
      tbody.innerHTML = '';

      if (positions.length === 0) {
        document.getElementById('no-active-positions').style.display = 'block';
        return;
      }

      document.getElementById('no-active-positions').style.display = 'none';

      positions.forEach((pos, index) => {
        // Calculate P&L
        const entryPremium = parseFloat(pos.entry_premium) || 0;
        const currentPremium = parseFloat(pos.current_premium) || 0;
        const quantity = parseFloat(pos.quantity) || 1;
        const pnl = (currentPremium - entryPremium) * quantity * 100; // 100 lot multiplier for NIFTY options

        // Calculate ROI %
        const maxLoss = parseFloat(pos.max_loss) || 1;
        const roiPercent = maxLoss > 0 ? ((pnl / maxLoss) * 100).toFixed(1) : '0.0';

        // Time since entry
        const timeAgo = getTimeAgo(pos.entry_time);

        const row = document.createElement('tr');
        row.innerHTML = `
          <td>${pos.mode || 'Intraday'}</td>
          <td>${pos.strike || '–'}</td>
          <td>${pos.entry_premium ? '₹' + parseFloat(pos.entry_premium).toFixed(2) : '–'}</td>
          <td>${pos.current_premium ? '₹' + parseFloat(pos.current_premium).toFixed(2) : '–'}</td>
          <td style="color: ${pnl >= 0 ? 'var(--good)' : 'var(--critical)'}; font-weight: 600;">
            ${formatCurrency(pnl)} (${roiPercent}%)
          </td>
          <td>${timeAgo}</td>
          <td>
            <button onclick="PositionManager.closePositionPrompt('${pos.id}', '${pos.strike || ''}')">Close</button>
          </td>
        `;
        tbody.appendChild(row);
      });

      updateTimestamp('position-manager-updated-at');
    } catch (error) {
      console.error('Error loading active positions:', error);
    }
  }

  // Load closed positions history
  async function loadClosedPositions() {
    try {
      const response = await apiGet('/api/positions/history');
      const positions = response.closed_positions || (Array.isArray(response) ? response : []);

      const tbody = document.querySelector('#closed-positions-table tbody');
      tbody.innerHTML = '';

      // Take last 10 positions, reversed so newest appears first
      positions.slice(0, 10).forEach((pos) => {
        const pnl = parseFloat(pos.pnl) || 0;
        const maxLoss = parseFloat(pos.max_loss) || 1;
        const roiPercent = maxLoss > 0 ? ((pnl / maxLoss) * 100).toFixed(1) : '0.0';

        // Format exit time
        const exitTime = pos.exit_time ? new Date(pos.exit_time).toLocaleTimeString('en-IN', {
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit'
        }) : '–';

        const row = document.createElement('tr');
        row.innerHTML = `
          <td>${pos.mode || 'Intraday'}</td>
          <td>${pos.strike || '–'}</td>
          <td>${pos.entry_premium ? '₹' + parseFloat(pos.entry_premium).toFixed(2) : '–'}</td>
          <td>${pos.exit_premium ? '₹' + parseFloat(pos.exit_premium).toFixed(2) : '–'}</td>
          <td style="color: ${pnl >= 0 ? 'var(--good)' : 'var(--critical)'}; font-weight: 600;">
            ${formatCurrency(pnl)}
          </td>
          <td style="color: ${roiPercent >= 0 ? 'var(--good)' : 'var(--critical)'}; font-weight: 600;">
            ${roiPercent}%
          </td>
          <td>${exitTime}</td>
        `;
        tbody.appendChild(row);
      });

      updateTimestamp('position-manager-updated-at');
    } catch (error) {
      console.error('Error loading closed positions:', error);
    }
  }

  // Close position with user input
  function closePositionPrompt(positionId, strike) {
    const currentPremium = prompt(`Enter current premium to close ${strike} position at:`);
    if (!currentPremium || isNaN(currentPremium)) return;

    closePosition(positionId, parseFloat(currentPremium));
  }

  // Close position
  async function closePosition(positionId, exitPremium) {
    try {
      const response = await apiPost('/api/positions/close', {
        position_id: positionId,
        exit_premium: exitPremium,
        reason: 'manual_close'
      });

      const pnl = response.pnl || response.result?.pnl;
      alert(`Position closed! P&L: ${formatCurrency(pnl)}`);

      // Refresh all data
      loadActivePositions();
      loadClosedPositions();
      loadPositionStatus();
    } catch (error) {
      alert('Error closing position: ' + error.message);
      console.error('Error closing position:', error);
    }
  }

  // Update timestamp
  function updateTimestamp(elementId) {
    const element = document.getElementById(elementId);
    if (!element) return;

    const now = new Date();
    const timeStr = now.toLocaleTimeString('en-IN', {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit'
    });
    element.textContent = `Updated at ${timeStr}`;
  }

  // Public API
  return {
    init,
    closePositionPrompt,
    startAutoRefresh
  };
})();

// Initialize when DOM is ready
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => PositionManager.init());
} else {
  PositionManager.init();
}
