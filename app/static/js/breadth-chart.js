let breadthChart = null;

function renderBreadthChart(advances, declines, unchanged) {
  const ctx = document.getElementById("breadth-chart");
  if (!ctx) return;

  const data = {
    labels: ["Advances", "Declines", "Unchanged"],
    datasets: [
      {
        data: [advances, declines, unchanged],
        backgroundColor: ["#10b981", "#ef4444", "#9ca3af"],
        borderColor: ["#059669", "#dc2626", "#6b7280"],
        borderWidth: 2,
      },
    ],
  };

  if (breadthChart) {
    breadthChart.data = data;
    breadthChart.update();
  } else {
    breadthChart = new Chart(ctx, {
      type: "doughnut",
      data: data,
      options: {
        responsive: true,
        maintainAspectRatio: true,
        plugins: {
          legend: {
            position: "bottom",
            labels: { padding: 12, font: { size: 12 } },
          },
        },
      },
    });
  }
}

document.addEventListener("DOMContentLoaded", () => {
  if (typeof pollBreadth === "function") {
    pollBreadth();
  }
});
