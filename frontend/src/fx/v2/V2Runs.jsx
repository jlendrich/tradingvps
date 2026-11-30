import { useEffect, useState } from "react";
import { SideBadge } from "@/components/bot/Panel";
import { http, fmtPrice, fmtTime } from "@/lib/api";
import V2FanChart from "./V2FanChart";

const DECISION = {
  APROBADA: ["Aprobada", "border-emerald-500/40 text-emerald-300"],
  PASS: ["Descartada", "border-amber-500/30 text-amber-300"],
  BLOQUEADA: ["Bloqueada", "border-slate-500/30 text-slate-300"],
};
const pct = (v) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);

function Odds({ mc }) {
  const parts = [["Objetivo", mc.p_target, "bg-emerald-400"], ["Stop", mc.p_stop, "bg-rose-400"], ["Sin tocar", mc.p_neither, "bg-slate-500"]];
  return (
    <div>
      <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-[#1E293B]">
        {parts.map(([k, v, c]) => <span key={k} className={c} style={{ width: `${v * 100}%` }} />)}
      </div>
      <div className="mt-1 flex flex-wrap gap-x-3 font-mono text-[10px] text-slate-400">
        {parts.map(([k, v]) => <span key={k}>{k} <span className="num text-slate-200">{pct(v)}</span></span>)}
        <span>R medio <span className={`num ${mc.avg_r > 0 ? "text-emerald-300" : "text-rose-300"}`}>{mc.avg_r >= 0 ? "+" : ""}{mc.avg_r.toFixed(3)}</span></span>
      </div>
    </div>
  );
}

function RunDetail({ run }) {
  const v = run.verdict, h = run.history;
  return (
    <div data-testid="v2-run-detail" className="rounded-md border border-[#1E293B] bg-[#0B0F17] p-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-display text-sm font-bold text-slate-100">{run.symbol}</span><SideBadge side={run.side} />
        <span className="font-mono text-[10px] text-slate-500">entrada {fmtPrice(run.plan.entry)} · SL {fmtPrice(run.plan.sl)} · TP {fmtPrice(run.plan.tp)} · {fmtTime(run.created_at)}</span>
      </div>
      <p data-testid="v2-run-verdict" className={`mt-2 text-[13px] font-semibold ${v.pass ? "text-emerald-300" : "text-amber-300"}`}>
        {v.label} · objetivo primero {pct(run.mc.resolved_target)} de los casos resueltos (exigido {pct(v.required)}, ventaja {v.edge_pts >= 0 ? "+" : ""}{v.edge_pts} pts)
      </p>
      {v.reason && <p className="mt-1 text-[12px] text-slate-400">{v.reason}</p>}
      <div className="mt-3"><Odds mc={run.mc} /></div>
      <V2FanChart run={run} />
      <p className="mt-2 font-mono text-[10px] text-slate-500">
        {run.mc.replays.toLocaleString("es")} simulaciones · semilla {run.seed} · {run.pool_days} {run.pool === "conditioned" ? "sesiones con la misma ruptura" : "sesiones"} · cierre a las {fmtTime(run.until)} ·
        Historial real: {h.fired} disparos en {h.sessions} sesiones · {h.target} objetivo · {h.stop} stop · {h.neither} sin tocar{h.avg_r != null ? ` · R medio ${h.avg_r >= 0 ? "+" : ""}${h.avg_r}` : ""}
      </p>
      <p className="mt-1 text-[10px] text-slate-600">Simulación construida con los últimos ~60 días del propio par: no es una predicción. Noticias o eventos que esos días no tuvieron pueden cambiarlo todo.</p>
    </div>
  );
}

/** Time Machine runs: last 20 with odds; the selected one (latest by default) with its fan chart and history. */
export default function V2Runs({ runs = [] }) {
  const [sel, setSel] = useState(null);
  const [full, setFull] = useState(null);
  const current = sel || runs[0]?.id;
  useEffect(() => {
    if (!current) return;
    const cached = runs.find((r) => r.id === current && r.mc?.bands);
    if (cached) { setFull(cached); return; }
    http.get(`/v2/runs/${current}`).then((r) => setFull(r.data)).catch(() => setFull(null));
  }, [current, runs]);
  if (!runs.length) return <p data-testid="v2-runs-empty" className="py-6 text-center text-sm text-slate-500">Todavía no hay simulaciones. Cada ruptura válida pasa por la Máquina del tiempo antes de abrir: aparecerá aquí con sus probabilidades.</p>;
  return (
    <div className="grid grid-cols-1 gap-4 xl:grid-cols-5">
      <div className="max-h-[440px] space-y-1.5 overflow-y-auto thin-scroll xl:col-span-2">
        {runs.map((r) => {
          const [label, cls] = DECISION[r.decision] || [r.decision, "border-slate-500/30 text-slate-300"];
          return (
            <button key={r.id} data-testid={`v2-run-${r.id}`} onClick={() => setSel(r.id)}
              className={`w-full rounded-md border px-3 py-2 text-left transition-colors duration-200 ${r.id === current ? "border-fuchsia-500/50 bg-fuchsia-500/[0.06]" : "border-[#1E293B] hover:border-slate-600"}`}>
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 font-mono text-[11px] text-slate-100">{r.symbol} <SideBadge side={r.side} /></span>
                <span className={`rounded-sm border px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider ${cls}`}>{label}</span>
              </div>
              <p className="mt-1 font-mono text-[10px] text-slate-500">{fmtTime(r.created_at)} · objetivo primero {pct(r.mc.resolved_target)} · exigido {pct(r.verdict.required)}</p>
            </button>
          );
        })}
      </div>
      <div className="xl:col-span-3">{full && <RunDetail run={full} />}</div>
    </div>
  );
}
