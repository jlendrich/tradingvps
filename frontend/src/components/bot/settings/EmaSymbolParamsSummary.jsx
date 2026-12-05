import { useState } from "react";
import { ChevronDown, SlidersHorizontal, Table2 } from "lucide-react";

const g = (v) => Number(v).toString();

const entry = (p) => (p.ema_test_confirm_enabled
  ? `Confirmada · ADX > ${g(p.ema_test_confirm_adx)} · EMAs ≤ ${g(p.ema_test_confirm_dist_atr)}×ATR · ${g(p.ema_test_confirm_bars)} velas`
  : p.ema_test_adx_filter ? `ADX ≥ ${g(p.ema_test_adx_min)}` : "Sin filtro (cruce directo)");

const ema27 = (p) => [
  p.ema27_close_candle_on && !p.ema27_touch_close_on && "Cierre de vela",
  p.ema27_touch_close_on && `Toque + ${g(p.ema27_touch_close_atr)}×ATR`,
  p.ema27_touch_partial_on && `Parcial al toque ${g(p.ema27_touch_partial_pct)}%`,
  p.ema27_safety_close_on && `Seguridad ${g(p.ema27_safety_close_atr)}×ATR`,
].filter(Boolean).join(" · ") || "—";

const TH = "px-2 py-1.5 text-left font-mono text-[10px] font-normal uppercase tracking-wider text-slate-500";
const TD = "px-2 py-1.5 align-top text-[11px] text-slate-300";

export const customPairs = (form) => (form.ema_test_symbols || []).filter((s) => form.ema_symbol_params?.[s]);

/** Bybit Labs: effective EMA-cross config of every active pair (own profile, or the global fallback values). */
export const EmaSymbolParamsSummary = ({ form }) => {
  const params = form.ema_symbol_params || {};
  const active = form.ema_test_symbols || [];
  if (!Object.keys(params).length) return null;
  return (
    <div data-testid="ema-symbol-params-summary" className="mt-3 rounded-sm border border-emerald-500/30 bg-[#07090E]/60 p-2.5">
      <p className="flex flex-wrap items-center gap-2 text-sm text-slate-200">
        <Table2 className="h-4 w-4 text-emerald-300" /> Parámetros activos por par (Combo Walk-Forward)
        <span data-testid="ema-symbol-params-count" className="rounded-sm bg-emerald-500/20 px-1 font-mono text-[9px] text-emerald-200">{customPairs(form).length}/{active.length} CON PERFIL PROPIO</span>
      </p>
      <p className="text-[11px] text-slate-500">Configuración efectiva con la que opera cada par activo, en paper, en REAL y en el backtest. Un par «Personalizado» usa siempre su propio perfil; uno de «Respaldo global» usa los ajustes globales del desplegable del final.</p>
      <div className="mt-2 overflow-x-auto">
        <table className="w-full min-w-[860px] border-collapse">
          <thead>
            <tr className="border-b border-[#1E293B]">
              {["Par", "Perfil", "Filtro entrada", "SL ×ATR", "Regla EMA27", "Parcial", "Breakeven", "Trailing"].map((t) => <th key={t} className={TH}>{t}</th>)}
            </tr>
          </thead>
          <tbody>
            {active.map((s) => {
              const own = !!params[s];
              const p = { ...form, ...(params[s] || {}) };
              return (
                <tr key={s} data-testid={`ema-symbol-params-row-${s}`} className="border-b border-[#1E293B]/60 last:border-0">
                  <td className={`${TD} whitespace-nowrap font-mono text-slate-100`}>{s.replace("USDT", "")}</td>
                  <td className={`${TD} whitespace-nowrap`}>
                    <span data-testid={`ema-symbol-profile-${s}`} className={`rounded-sm px-1 font-mono text-[9px] uppercase ${own ? "bg-emerald-500/20 text-emerald-200" : "bg-slate-700 text-slate-300"}`}>{own ? "Personalizado" : "Respaldo global"}</span>
                  </td>
                  <td className={TD}>{entry(p)}</td>
                  <td className={`${TD} num whitespace-nowrap`}>{g(p.ema_sl_atr)}</td>
                  <td className={TD}>{ema27(p)}</td>
                  <td className={`${TD} whitespace-nowrap`}>{p.ema_partial_on ? `${g(p.ema_partial_pct)}% a +${g(p.ema_partial_at_atr)}×ATR` : "—"}</td>
                  <td className={`${TD} whitespace-nowrap`}>{p.ema_be_on ? `a +${g(p.ema_be_atr)}×ATR` : "—"}</td>
                  <td className={`${TD} whitespace-nowrap`}>{p.ema_trail_on ? `${g(p.ema_trail_atr)}×ATR` : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
};

/** Wraps the global EMA cards: collapsed by default while the bot has per-pair profiles; plain (always open) otherwise. */
export const GlobalFallback = ({ collapsed, form, children }) => {
  const [open, setOpen] = useState(false);
  if (!collapsed) return children;
  const active = (form.ema_test_symbols || []).length;
  const own = customPairs(form).length;
  return (
    <div data-testid="ema-global-fallback" className="mt-3 rounded-sm border border-[#1E293B] bg-[#0D111A]">
      <button type="button" data-testid="ema-global-fallback-toggle" aria-expanded={open} onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between gap-3 px-3 py-2.5 text-left transition-colors hover:bg-[#111827]">
        <span className="flex items-start gap-2">
          <SlidersHorizontal className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />
          <span>
            <span className="block text-sm text-slate-200">Ajustes globales de respaldo (solo aplican a pares sin perfil propio)</span>
            <span data-testid="ema-global-fallback-count" className="block text-[11px] text-slate-500">{own}/{active} pares usan perfil propio · {own === active ? "estos controles no afectan a los pares optimizados" : `estos controles solo afectan a ${active - own} par${active - own === 1 ? "" : "es"} sin perfil propio`}</span>
          </span>
        </span>
        <ChevronDown className={`h-4 w-4 shrink-0 text-slate-400 transition-transform ${open ? "rotate-180" : ""}`} />
      </button>
      {open && <div data-testid="ema-global-fallback-content" className="border-t border-[#1E293B] px-3 pb-3">{children}</div>}
    </div>
  );
};
