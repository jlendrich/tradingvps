import { Area, ComposedChart, Line, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { fmtPrice } from "@/lib/api";

/** Fan chart of the 10,000 replays: 5–95 % and 25–75 % price bands per 5m candle, median, entry, stop and target. */
export default function V2FanChart({ run }) {
  const bands = run?.mc?.bands || [];
  if (!bands.length) return null;
  const data = bands.map((b, i) => ({ k: i + 1, outer: [b[0], b[4]], inner: [b[1], b[3]], median: b[2] }));
  const { entry, sl, tp } = run.plan;
  const lo = Math.min(sl, tp, ...bands.map((b) => b[0]));
  const hi = Math.max(sl, tp, ...bands.map((b) => b[4]));
  const pad = (hi - lo) * 0.05;
  return (
    <div data-testid="v2-fan-chart" className="h-56 w-full">
      <ResponsiveContainer>
        <ComposedChart data={data} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
          <XAxis dataKey="k" tick={{ fill: "#64748B", fontSize: 10 }} tickLine={false} axisLine={{ stroke: "#1E293B" }} />
          <YAxis domain={[lo - pad, hi + pad]} tick={{ fill: "#64748B", fontSize: 10 }} tickFormatter={(v) => fmtPrice(v)} width={64} tickLine={false} axisLine={false} />
          <Tooltip contentStyle={{ background: "#0D111A", border: "1px solid #1E293B", fontSize: 11 }} labelFormatter={(k) => `Vela ${k} tras la entrada`}
            formatter={(v) => (Array.isArray(v) ? `${fmtPrice(v[0])} – ${fmtPrice(v[1])}` : fmtPrice(v))} />
          <Area dataKey="outer" name="5–95 %" stroke="none" fill="#d946ef" fillOpacity={0.12} isAnimationActive={false} />
          <Area dataKey="inner" name="25–75 %" stroke="none" fill="#d946ef" fillOpacity={0.25} isAnimationActive={false} />
          <Line dataKey="median" name="Mediana" stroke="#f0abfc" dot={false} strokeWidth={1.5} isAnimationActive={false} />
          <ReferenceLine y={entry} stroke="#94A3B8" strokeDasharray="4 3" />
          <ReferenceLine y={tp} stroke="#34D399" strokeDasharray="4 3" />
          <ReferenceLine y={sl} stroke="#FB7185" strokeDasharray="4 3" />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}
