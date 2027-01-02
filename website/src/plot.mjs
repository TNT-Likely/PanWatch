// Synthetic sample series shared by the website and its link previews.
export const prices = {
  '510300.SH': [
    4.062, 4.064, 4.061, 4.067, 4.065, 4.074, 4.078, 4.074, 4.079, 4.077,
    4.071, 4.075, 4.069, 4.063, 4.067, 4.064, 4.067, 4.078, 4.081, 4.087,
    4.085, 4.095, 4.094, 4.101, 4.099, 4.103, 4.096, 4.099, 4.088, 4.091,
    4.086, 4.081, 4.084, 4.083, 4.089, 4.091, 4.097, 4.095, 4.107, 4.106,
    4.114, 4.11, 4.113, 4.122, 4.119, 4.126, 4.121, 4.118, 4.121, 4.114,
    4.119, 4.118, 4.126, 4.124, 4.128,
  ],
  '00700.HK': [
    428.4, 427.9, 428.6, 428.2, 427.1, 426.8, 427.2, 426.3, 427.6, 427.3,
    428, 428.8, 428.6, 429.9, 430.2, 431.8, 431.1, 432.3, 431.7, 432.2,
    431.3, 432.6, 434.3, 433.1, 434.2, 433.9, 434.5, 434.6, 433.7, 434,
    432.8, 432.9, 431.9, 432.4, 431.6, 432.2, 432.1, 433.4, 434.1, 433.6,
    435.8, 435.6, 436.1, 437.2, 436.7, 438, 439.1, 438.5, 439.8, 439,
    437.9, 437.1, 437.5, 437.3, 438.6,
  ],
  'NVDA': [
    144, 143.8, 144.3, 143.9, 144.5, 145.1, 144.9, 145.4, 145.2, 145.8,
    145.6, 146.4, 146.1, 146.8, 146.4, 146.6, 145.8, 145.5, 145.7, 145,
    144.7, 145.2, 144.8, 145.8, 145.3, 145.7, 145.2, 144.4, 144.5, 144.1,
    144.2, 143.4, 143.9, 143.7, 143, 143.4, 144.1, 144, 144.2, 143.8,
    143.9, 143.3, 142.6, 143, 142.1, 141.9, 141.3, 141.7, 141.4, 141.8,
    142.6, 142.1, 142.8, 142.4, 142.8,
  ],
};

// A fixed viewBox keeps the line, cursor and price scale in the same coordinate space.
/** @param {number[]} series */
export function plot(series) {
  const low = Math.min(...series);
  const range = Math.max(...series) - low;
  const points = series.map((v, i) => ({
    x: Math.round(i * 558 / (series.length - 1)),
    y: Math.round(238 - 200 * (v - low) / range),
  }));
  const last = points[points.length - 1];
  const line = 'M' + points.map(({ x, y }) => `${x} ${y}`).join('L');
  return { points, line, last };
}

/** @param {{x: number, y: number}[]} points */
export function contours(points) {
  // Let the finer traces gradually lose detail towards the foot of the plot.
  return Array.from({ length: 38 }, (_, row) => {
    const t = (row + 1) / 39;
    const curve = points.map(({ x, y }, i) => {
      const prev = points[Math.max(0, i - 1)].y;
      const next = points[Math.min(i + 1, points.length - 1)].y;
      const ridge = (prev + y * 2 + next) / 4;
      const wave = 20 * Math.sin(x / 52 - t * 5) + 8 * Math.cos(x / 19 + t * 6);
      return {
        x: Math.round(x + t * (x - 200) * 0.36),
        y: Math.round(ridge * (1 - t) + 310 * t + wave * Math.sin(t * Math.PI)),
      };
    });
    // Quadratic splines between successive midpoints.
    return 'M' + curve.map(({ x, y }, i) => {
      const next = curve[i + 1];
      if (!next) return '';
      if (i === 0) return `${x} ${y}`;
      return `Q${x} ${y} ${Math.round((x + next.x) / 2)} ${Math.round((y + next.y) / 2)}`;
    }).join('');
  }).join('');
}
