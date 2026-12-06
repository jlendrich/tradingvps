import { Table2 } from "lucide-react";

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

/** Bybit Labs: EMA-cross config of every active pair of the plan (each one trades with its own profile). */
export const EmaSymbolParamsSummary = ({ form }) => {
  const params = form.ema_symbol_params || {};
  if (!Object.keys(params).length) return null;
  return (
    <div data-testid="ema-symbol-params-summary" className="mt-3 rounded-sm border border-emerald-500/30 bg-[#07090E]/60 p-2.5">
      <p className="flex flex-wrap items-center gap-2 text-sm text-slate-200">
        <Table2 className="h-4 w-4 text-emerald-300" /> Parámetros activos por par (Combo Walk-Forward)
        <span data-testid="ema-symbol-params-count" className="rounded-sm bg-emerald-500/20 px-1 font-mono text-[9px] text-emerald-200">{customPairs(form).length} ACTIVOS DE {Object.keys(params).length} DEL PLAN</span>
      </p>
      <p className="text-[11px] text-slate-500">Configuración con la que opera cada par activo, en paper, en REAL y en el backtest. Cada par usa su propio perfil del plan Walk-Forward 4Y; el laboratorio no admite pares fuera del plan. Para apagar o encender un par, usa los botones de pares de abajo.</p>
      <div className="mt-2 overflow-x-auto">
        <table className="w-full min-w-[760px] border-collapse">
          <thead>
            <tr className="border-b border-[#1E293B]">
              {["Par", "Filtro entrada", "SL ×ATR", "Regla EMA27", "Parcial", "Breakeven", "Trailing"].map((t) => <th key={t} className={TH}>{t}</th>)}
            </tr>
          </thead>
          <tbody>
            {customPairs(form).map((s) => {
              const p = { ...form, ...params[s] };
              return (
                <tr key={s} data-testid={`ema-symbol-params-row-${s}`} className="border-b border-[#1E293B]/60 last:border-0">
                  <td className={`${TD} whitespace-nowrap font-mono text-slate-100`}>{s.replace("USDT", "")}</td>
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
