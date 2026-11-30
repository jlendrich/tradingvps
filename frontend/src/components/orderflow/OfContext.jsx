import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import OfHeatmap from "./OfHeatmap";
import { OfCalendar, OfCot, OfGamma, OfWalls } from "./OfContextParts";

const Box = ({ title, children, testId }) => (
  <div data-testid={testId} className="rounded-md border border-[#1E293B] bg-[#0B0F17] p-3">
    <p className="mb-2 font-mono text-[10px] uppercase tracking-wider text-slate-500">{title}</p>{children}
  </div>
);

function Tape({ tape = [] }) {
  if (!tape.length) return <p className="text-[11px] text-slate-500">Sin operaciones grandes todavía.</p>;
  return (
    <div className="max-h-40 overflow-y-auto thin-scroll font-mono text-[11px]">
      {tape.map((t, i) => (
        <div key={i} className="flex justify-between"><span className={t.side === "buy" ? "text-teal-300" : "text-rose-300"}>{t.side === "buy" ? "COMPRA" : "VENTA"} {t.price}</span>
          <span className="text-slate-400">${t.usd.toLocaleString("es")}</span><span className="text-slate-600">{new Date(t.t * 1000).toLocaleTimeString("es")}</span></div>
      ))}
    </div>
  );
}

/** Live context of one pair (heatmap, tape, profile) + the context stored with the selected signal (what the AI saw). */
export default function OfContext({ symbol, signal }) {
  const [live, setLive] = useState(null);
  useEffect(() => {
    let on = true;
    const load = () => api.get(`/of/context/${symbol}`).then((r) => on && setLive(r.data)).catch(() => {});
    load();
    const id = setInterval(load, 30000);
    return () => { on = false; clearInterval(id); };
  }, [symbol]);
  const ctx = signal?.context || live;
  if (!ctx) return <p className="py-6 text-center text-xs text-slate-500">Cargando contexto…</p>;
  const last = live?.bars?.[live.bars.length - 1];
  return (
    <div data-testid="of-context" className="grid grid-cols-1 gap-3 lg:grid-cols-2">
      <Box title={`Mapa de calor del libro · ${symbol} (última hora, en vivo)`} testId="of-context-heatmap"><OfHeatmap heat={live?.heatmap || []} />
        {last && <p className="mt-1.5 font-mono text-[10px] text-slate-500">VWAP {last.vwap} · delta 15m {last.delta} · CVD día {last.cvd} · desequilibrios apilados {last.stb}↑ {last.sts}↓
          {live.profile && ` · ayer POC ${live.profile.poc.toPrecision(6)} VAH ${live.profile.vah.toPrecision(6)} VAL ${live.profile.val.toPrecision(6)}`}</p>}
      </Box>
      <Box title="Exposición gamma (Deribit, ≤ 45 días)" testId="of-context-gamma"><OfGamma g={ctx.gamma} /></Box>
      <Box title="Liquidez del libro" testId="of-context-walls"><OfWalls book={ctx.book} /><div className="mt-3"><p className="mb-1 font-mono text-[10px] uppercase tracking-wider text-slate-500">Cinta · operaciones grandes (en vivo)</p><Tape tape={live?.tape} /></div></Box>
      <div className="space-y-3">
        <Box title="Instituciones · COT de la CFTC" testId="of-context-cot"><OfCot c={ctx.cot} /></Box>
        <Box title="Noticias rojas · USD" testId="of-context-calendar"><OfCalendar cal={ctx.calendar} /></Box>
      </div>
    </div>
  );
}
