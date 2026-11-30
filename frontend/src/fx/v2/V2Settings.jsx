import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";

const SESSIONS = [["asia", "Asia (Tokio)"], ["london", "Londres"], ["newyork", "Nueva York"]];
const CHOICES = [
  { k: "v2_target_r", label: "Objetivo (R)", opts: [1, 1.5, 2, 2.5], hint: "Distancia del TP en múltiplos del riesgo. A mayor R, menor % de aciertos necesario (equilibrio 1 / (1 + R))." },
  { k: "v2_edge_min", label: "Ventaja mínima (pts)", opts: [5, 10, 15, 20], hint: "Puntos por encima del equilibrio que exige la Máquina del tiempo (10 = estricta)." },
  { k: "v2_or_minutes", label: "Rango de apertura (min)", opts: [5, 10, 15, 30], hint: "Minutos iniciales de la sesión que forman el rango." },
  { k: "v2_max_trades_day", label: "Máx. operaciones / día", opts: [2, 4, 6, 8, 10], hint: "Entradas V2 por día (UTC), sumando las tres sesiones." },
  { k: "v2_replays", label: "Simulaciones", opts: [5000, 10000, 20000], hint: "Repeticiones del resto de la sesión por cada señal." },
];
const TOGGLES = [
  { k: "v2_trend_filter", label: "Filtro de tendencia 1H", hint: "Solo rupturas a favor de la EMA50 de 1H (también en el historial)." },
  { k: "v2_asia_range", label: "Ruptura del rango asiático", hint: "En Londres, además de la apertura, opera la ruptura del rango de Tokio." },
];
const chip = (on) => `rounded-sm border px-2.5 py-1 font-mono text-[11px] transition-colors duration-200 ${on ? "border-fuchsia-500/60 bg-fuchsia-500/15 text-fuchsia-200" : "border-[#1E293B] text-slate-400 hover:border-slate-600"}`;

/** Hotforex V2 strategy settings (sessions, R, strictness, opening range, day limit, filters). */
export default function V2Settings({ settings, onSave }) {
  const [f, setF] = useState(settings);
  useEffect(() => setF(settings), [settings]);
  if (!f) return null;
  const dirty = JSON.stringify(f) !== JSON.stringify(settings);
  const set = (k, v) => setF((s) => ({ ...s, [k]: v }));
  const toggleSession = (id) => set("v2_sessions", f.v2_sessions.includes(id) ? f.v2_sessions.filter((x) => x !== id) : [...f.v2_sessions, id]);
  return (
    <div data-testid="v2-settings" className="space-y-4">
      <div>
        <p className="mb-1.5 font-mono text-[10px] uppercase tracking-wider text-slate-500">Sesiones</p>
        <div className="flex flex-wrap gap-1.5">
          {SESSIONS.map(([id, name]) => <button key={id} data-testid={`v2-settings-session-${id}`} onClick={() => toggleSession(id)} className={chip(f.v2_sessions.includes(id))}>{name}</button>)}
        </div>
      </div>
      {CHOICES.map((c) => (
        <div key={c.k} title={c.hint}>
          <p className="mb-1.5 font-mono text-[10px] uppercase tracking-wider text-slate-500">{c.label}</p>
          <div className="flex flex-wrap gap-1.5">
            {c.opts.map((o) => <button key={o} data-testid={`v2-settings-${c.k}-${o}`} onClick={() => set(c.k, o)} className={chip(f[c.k] === o)}>{o.toLocaleString("es")}</button>)}
          </div>
        </div>
      ))}
      {TOGGLES.map((t) => (
        <label key={t.k} className="flex items-start justify-between gap-3">
          <span><span className="text-[13px] text-slate-200">{t.label}</span><span className="block text-[11px] text-slate-500">{t.hint}</span></span>
          <Switch data-testid={`v2-settings-${t.k}`} checked={!!f[t.k]} onCheckedChange={(v) => set(t.k, v)} />
        </label>
      ))}
      <Button data-testid="v2-settings-save" disabled={!dirty || !f.v2_sessions.length} onClick={() => onSave(f)}
        className="h-8 rounded-sm bg-fuchsia-500 font-mono text-[11px] font-bold uppercase tracking-wider text-[#07090E] hover:bg-fuchsia-400">Guardar estrategia V2</Button>
    </div>
  );
}
