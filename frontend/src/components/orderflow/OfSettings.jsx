import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";

const FIELDS = [
  { k: "risk_pct", label: "Riesgo por operación (%)", opts: [0.5, 1, 1.5, 2] },
  { k: "min_confidence", label: "Confianza mínima de la IA (%)", opts: [50, 55, 60, 65, 70] },
  { k: "max_positions", label: "Máx. posiciones", opts: [1, 2, 3] },
  { k: "order_ttl_bars", label: "Validez de la orden límite (velas 15m)", opts: [1, 2, 3, 4] },
];
const chip = (on) => `rounded-sm border px-2.5 py-1 font-mono text-[11px] transition-colors duration-200 ${on ? "border-cyan-500/60 bg-cyan-500/15 text-cyan-200" : "border-[#1E293B] text-slate-400 hover:border-slate-600"}`;

/** Paper settings of the Order Flow bot. */
export default function OfSettings({ settings, onSave }) {
  const [f, setF] = useState(settings);
  useEffect(() => setF(settings), [settings]);
  const dirty = FIELDS.some(({ k }) => f[k] !== settings[k]);
  return (
    <div data-testid="of-settings" className="space-y-3">
      {FIELDS.map((c) => (
        <div key={c.k}>
          <p className="mb-1.5 font-mono text-[10px] uppercase tracking-wider text-slate-500">{c.label}</p>
          <div className="flex flex-wrap gap-1.5">{c.opts.map((o) => <button key={o} data-testid={`of-settings-${c.k}-${o}`} onClick={() => setF({ ...f, [c.k]: o })} className={chip(f[c.k] === o)}>{o}</button>)}</div>
        </div>
      ))}
      <Button data-testid="of-settings-save" disabled={!dirty} onClick={() => onSave(Object.fromEntries(FIELDS.map(({ k }) => [k, f[k]])))}
        className="h-8 rounded-sm bg-cyan-500 font-mono text-[11px] font-bold uppercase tracking-wider text-[#07090E] hover:bg-cyan-400">Guardar</Button>
    </div>
  );
}
