// Professional Candlestick Chart Renderer
function drawCandlestickChart(canvas, candles) {
  const ctx = canvas.getContext('2d');
  const width = canvas.width = canvas.offsetWidth;
  const height = canvas.height = 400;

  if (!candles || candles.length === 0) return;

  const padding = 60;
  const chartWidth = width - 2 * padding;
  const chartHeight = height - 2 * padding;

  // Calculate price range
  const prices = candles.flatMap(c => [c.o, c.h, c.l, c.c]);
  const minPrice = Math.min(...prices);
  const maxPrice = Math.max(...prices);
  const range = maxPrice - minPrice || 1;
  const buffer = range * 0.05;

  const minY = minPrice - buffer;
  const maxY = maxPrice + buffer;
  const priceRange = maxY - minY;

  // Helper: price to Y coordinate
  const priceToY = p => height - padding - ((p - minY) / priceRange) * chartHeight;

  // Clear background
  ctx.fillStyle = '#0f172a';
  ctx.fillRect(0, 0, width, height);

  // Draw grid lines
  ctx.strokeStyle = '#334155';
  ctx.lineWidth = 1;
  ctx.fillStyle = '#94a3b8';
  ctx.font = '12px monospace';
  ctx.textAlign = 'right';

  for (let i = 0; i <= 5; i++) {
    const price = minY + (i / 5) * priceRange;
    const y = priceToY(price);
    ctx.beginPath();
    ctx.moveTo(padding, y);
    ctx.lineTo(width - padding, y);
    ctx.stroke();
    ctx.fillText('₹' + price.toFixed(0), padding - 10, y + 4);
  }

  // Draw candlesticks
  const candleWidth = Math.min(chartWidth / candles.length * 0.7, 20);
  const spacing = chartWidth / candles.length;

  candles.forEach((c, i) => {
    const x = padding + (i + 0.5) * spacing;
    const isUp = c.c >= c.o;

    // Draw wick (high-low line)
    ctx.strokeStyle = isUp ? '#22c55e' : '#ef4444';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x, priceToY(c.h));
    ctx.lineTo(x, priceToY(c.l));
    ctx.stroke();

    // Draw body (open-close rectangle)
    const bodyTop = priceToY(Math.max(c.o, c.c));
    const bodyBottom = priceToY(Math.min(c.o, c.c));
    const bodyHeight = Math.max(bodyBottom - bodyTop, 2);

    ctx.fillStyle = isUp ? '#22c55e' : '#ef4444';
    ctx.fillRect(x - candleWidth / 2, bodyTop, candleWidth, bodyHeight);
  });

  // Draw time labels
  ctx.fillStyle = '#94a3b8';
  ctx.font = '11px monospace';
  ctx.textAlign = 'center';
  const step = Math.ceil(candles.length / 12);
  for (let i = 0; i < candles.length; i += step) {
    const x = padding + (i + 0.5) * spacing;
    ctx.fillText(candles[i].t, x, height - padding + 20);
  }

  // Draw legend
  const legend = [
    { color: '#22c55e', label: '🟢 Up (Close > Open)' },
    { color: '#ef4444', label: '🔴 Down (Close < Open)' }
  ];

  ctx.font = '12px monospace';
  ctx.textAlign = 'left';
  legend.forEach((item, i) => {
    ctx.fillStyle = item.color;
    ctx.fillRect(padding + i * 180, 15, 12, 12);
    ctx.fillStyle = '#94a3b8';
    ctx.fillText(item.label, padding + i * 180 + 20, 24);
  });
}
