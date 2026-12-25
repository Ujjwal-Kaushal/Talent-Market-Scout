// Draw the decorative contour lines once per resize, without a render loop.
const canvas = document.querySelector("canvas");
const ctx = canvas.getContext("2d");

function draw() {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const scale = Math.min(devicePixelRatio, 2);
  canvas.width = width * scale;
  canvas.height = height * scale;
  ctx.scale(scale, scale);
  const intro = document.querySelector(".intro");
  const room = intro.offsetHeight ? height - intro.offsetTop - intro.offsetHeight : height;
  const depth = Math.min(height * 0.46, width * 0.7, room);
  const horizon = height - depth;
  const y = (x, t) => horizon + depth * (
    0.36 + t * 0.95 - 0.19 * Math.cos(7 * x + 4 * t + 0.75)
    - 0.11 * Math.sin(11 * x - 3 * t) - 0.13 * x
  );
  const gradient = ctx.createLinearGradient(0, horizon, 0, height);
  gradient.addColorStop(0, "#abd791");
  gradient.addColorStop(0.5, "#63d6ac");
  gradient.addColorStop(1, "#226b5e");
  ctx.lineWidth = 0.85;
  for (let i = 0; i <= 85; i++) {
    const t = i / 85;
    ctx.beginPath();
    for (let px = 0; px <= width + 2; px += 2) {
      ctx.lineTo(px, y(px / width, t));
    }
    ctx.strokeStyle = gradient;
    ctx.globalAlpha = 0.65;
    ctx.stroke();
    ctx.lineTo(width, height);
    ctx.lineTo(0, height);
    ctx.fillStyle = "#022c2c";
    ctx.globalAlpha = 0.035;
    ctx.fill();
  }
  ctx.globalAlpha = 1;
  for (const [x, t] of [[0.15, 0.16], [0.39, 0.23], [0.72, 0.06], [0.88, 0.46]]) {
    const cx = x * width;
    const cy = y(x, t);
    const size = height < 200 ? 2.5 : 4.5;
    for (const [radius, color] of [[4, "#cbff9c1a"], [2.4, "#cbff9c32"], [1, "#d9ffae"]]) {
      ctx.beginPath();
      ctx.arc(cx, cy, size * radius, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
    }
  }
}
if (ctx) new ResizeObserver(draw).observe(canvas);
