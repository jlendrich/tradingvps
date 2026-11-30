import { SideBadge } from "@/components/bot/Panel";
import { fmtPrice, fmtTime } from "@/lib/api";

const STATE = {
  forming: ["Rango en formación", "text-slate-300 border-slate-500/30"],
  waiting: ["Esperando ruptura", "text-sky-300 border-sky-500/30"],
  executed: ["Ejecutada", "text-emerald-300 border-emerald-500/40"],
  rejected: ["Descartada", "text-amber-300 border-amber-500/30"],
  done: ["Evaluada", "text-slate-300 border-slate-500/30"],
  missed: ["Disparó antes", "text-slate-400 border-slate-600/40"],
  blocked: ["Bloqueada", "text-amber-300 border-amber-500/30"],
  triggered: ["Disparada · bot detenido", "text-fuchsia-300 border-fuchsia-500/30"],
  expired: ["Sin ruptura · ventana cerrada", "text-slate-500 border-slate-600/40"],
  error: ["Sin datos", "text-rose-300 border-rose-500/30"],
};
const SESSION = { asia: "Asia", london: "Londres", newyork: "Nueva York" };

function Detail({ r }) {
  if (r.state === "waiting") return <>a {r.dist_pips} pips del nivel</>;
  if (r.state === "forming" || r.state === "error") return <>{r.text}</>;
  return <>{r.bar_time ? `vela de las ${fmtTime(r.bar_time)}` : ""}{r.reason ? ` · ${r.reason}` : ""}</>;
}

/** Live state of every pair × setup of the active sessions (scanner + entry timer). */
export default function V2Pairs({ pairs = [], setups = {} }) {
  if (!pairs.length) return <p data-testid="v2-pairs-empty" className="px-1 py-6 text-center text-sm text-slate-500">Ninguna sesión V2 activa ahora mismo · el escáner arranca con la próxima apertura.</p>;
  return (
    <div className="overflow-x-auto thin-scroll">
      <table data-testid="v2-pairs-table" className="w-full min-w-[720px] font-mono text-[11px]">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wider text-slate-500">
            {["Par", "Sesión", "Setup", "Rango", "Estado", "Detalle"].map((h) => <th key={h} className="px-3 py-2 font-medium">{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {pairs.map((r) => {
            const [label, cls] = STATE[r.state] || [r.state, "text-slate-300 border-slate-500/30"];
            const id = `${r.session}-${r.symbol}-${r.setup}`;
            return (
              <tr key={id} data-testid={`v2-pair-${id}`} className="border-t border-[#1E293B]/70 transition-colors hover:bg-[#111827]/60">
                <td className="px-3 py-2 font-semibold text-slate-100">{r.symbol} {r.side && <SideBadge side={r.side} />}</td>
                <td className="px-3 py-2 text-slate-400">{SESSION[r.session] || r.session}</td>
                <td className="px-3 py-2 text-slate-300">{setups[r.setup] || r.setup}</td>
                <td className="num px-3 py-2 text-slate-300">{r.hi != null ? `${fmtPrice(r.lo)} – ${fmtPrice(r.hi)}` : "—"}</td>
                <td className="px-3 py-2"><span data-testid={`v2-pair-state-${id}`} className={`rounded-sm border px-1.5 py-0.5 text-[10px] uppercase tracking-wider ${cls}`}>{label}</span></td>
                <td className="px-3 py-2 text-slate-400"><Detail r={r} /></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
