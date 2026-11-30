import { useEffect, useRef } from "react";

/** Resting-liquidity heatmap: one column per 30 s order-book sample (last hour), one row per 0.1 % price bucket; bids teal, asks rose, mid in white. */
export default function OfHeatmap({ heat = [], height = 220 }) {
  const ref = useRef(null);
  useEffect(() => {
    const cv = ref.current;
    if (!cv || !heat.length) return;
    const w = cv.clientWidth, h = height;
    cv.width = w; cv.height = h;
    const ctx = cv.getContext("2d");
    ctx.fillStyle = "#07090E"; ctx.fillRect(0, 0, w, h);
    const prices = heat.flatMap((s) => s.cells.map((c) => c[0]));
    const lo = Math.min(...prices), hi = Math.max(...prices);
    const max = Math.max(1, ...heat.flatMap((s) => s.cells.map((c) => Math.max(c[1], c[2]))));
    const cw = w / heat.length, y = (p) => h - ((p - lo) / (hi - lo || 1)) * h;
    const rowH = Math.max(2, (h / Math.max(1, prices.length / heat.length)) * 1.1);
    heat.forEach((s, i) => {
      s.cells.forEach(([p, b, a]) => {
        const v = Math.max(b, a) / max;
        if (v < 0.02) return;
        ctx.fillStyle = b >= a ? `rgba(45,212,191,${Math.min(1, 0.15 + v * 1.6)})` : `rgba(251,113,133,${Math.min(1, 0.15 + v * 1.6)})`;
        ctx.fillRect(i * cw, y(p) - rowH / 2, Math.ceil(cw), rowH);
      });
    });
    ctx.strokeStyle = "#F8FAFC"; ctx.lineWidth = 1.2; ctx.beginPath();
    heat.forEach((s, i) => (i ? ctx.lineTo(i * cw + cw / 2, y(s.mid)) : ctx.moveTo(cw / 2, y(s.mid))));
    ctx.stroke();
    ctx.fillStyle = "#64748B"; ctx.font = "10px monospace";
    ctx.fillText(hi.toPrecision(6), 4, 11); ctx.fillText(lo.toPrecision(6), 4, h - 4);
  }, [heat, height]);
  if (!heat.length) return <p data-testid="of-heatmap-empty" className="py-8 text-center text-xs text-slate-500">Recogiendo muestras del libro de órdenes…</p>;
  return <canvas data-testid="of-heatmap" ref={ref} className="w-full rounded-sm border border-[#1E293B]" style={{ height }} />;
}
