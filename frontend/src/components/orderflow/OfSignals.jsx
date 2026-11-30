import { SideBadge } from "@/components/bot/Panel";
import { fmtTime } from "@/lib/api";

const DEC = {
  APROBADA: ["Aprobada · orden límite", "border-emerald-500/40 text-emerald-300"],
  PASS: ["Vetada por la IA", "border-amber-500/30 text-amber-300"],
  BLOQUEADA: ["Bloqueada", "border-slate-500/30 text-slate-300"],
};
const px = (v) => (v == null ? "—" : Number(v).toPrecision(6));

/** Every signal of the validated setups with the AI verdict; click one to see the context it was judged with. */
export default function OfSignals({ signals = [], selected, onSelect }) {
  if (!signals.length) return <p data-testid="of-signals-empty" className="py-8 text-center text-sm text-slate-500">Aún no hay señales. El bot evalúa cada vela de 15m de ETH y SOL con los setups validados; cada señal pasa por la IA antes de colocar la orden límite.</p>;
  return (
    <div className="max-h-[560px] space-y-1.5 overflow-y-auto thin-scroll">
      {signals.map((s) => {
        const [label, cls] = DEC[s.decision] || [s.decision, "border-slate-500/30 text-slate-300"];
        return (
          <button key={s.id} data-testid={`of-signal-${s.id}`} onClick={() => onSelect(s)}
            className={`w-full rounded-md border p-3 text-left transition-colors duration-200 ${selected?.id === s.id ? "border-cyan-500/50 bg-cyan-500/[0.05]" : "border-[#1E293B] hover:border-slate-600"}`}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="flex items-center gap-2 font-mono text-[12px] font-semibold text-slate-100">{s.symbol} <SideBadge side={s.side === 1 ? "long" : "short"} /></span>
              <span className={`rounded-sm border px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-wider ${cls}`}>{label}</span>
            </div>
            <p className="mt-1 text-[12px] text-slate-300">{s.setup_name}</p>
            <p className="mt-0.5 font-mono text-[10px] text-slate-500">{fmtTime(s.created_at)} · límite {px(s.entry)} · SL {px(s.sl)} · TP {px(s.tp)}
              {s.ai && ` · IA ${s.ai.decision} ${s.ai.confidence} %`}{s.executed && " · ejecutada"}</p>
            {s.ai?.reasoning && <p className="mt-1 line-clamp-3 text-[11px] text-slate-400">{s.ai.reasoning}</p>}
            {s.note && <p className="mt-1 text-[11px] text-amber-300/80">{s.note}</p>}
          </button>
        );
      })}
    </div>
  );
}
