const g = (v) => Number(v).toString();

const entry = (p) => (p.ema_test_confirm_enabled
  ? `Confirmada · ADX > ${g(p.ema_test_confirm_adx)} · EMAs ≤ ${g(p.ema_test_confirm_dist_atr)}×ATR · ${g(p.ema_test_confirm_bars)} velas`
  : p.ema_test_adx_filter ? `Cruce · ADX ≥ ${g(p.ema_test_adx_min)}` : "Cruce directo");

const ema27 = (p) => [
  p.ema27_close_candle_on && !p.ema27_touch_close_on && "Cierre de vela",
  p.ema27_touch_close_on && `Toque + ${g(p.ema27_touch_close_atr)}×ATR`,
  p.ema27_touch_partial_on && `Parcial al toque ${g(p.ema27_touch_partial_pct)}%`,
  p.ema27_safety_close_on && `Seguridad ${g(p.ema27_safety_close_atr)}×ATR`,
].filter(Boolean);

const exits = (p) => [
  p.ema_partial_on && `Parcial ${g(p.ema_partial_pct)}% a +${g(p.ema_partial_at_atr)}×ATR`,
  p.ema_be_on && `BE a +${g(p.ema_be_atr)}×ATR`,
  p.ema_trail_on && `Trailing ${g(p.ema_trail_atr)}×ATR`,
].filter(Boolean);

const TH = "px-2 py-1.5 text-left font-mono text-[10px] font-normal uppercase tracking-wider text-slate-500";
const TD = "px-2 py-1.5 align-top text-[11px] text-slate-300";

/** Bybit Labs: compact read-only table of the per-pair EMA-cross params (they override the general values below for those pairs). */
export const EmaSymbolParamsSummary = ({ form }) => {
  const params = form.ema_symbol_params || {};
  const active = form.ema_test_symbols || [];
  const syms = [...active.filter((s) => params[s]), ...Object.keys(params).filter((s) => !active.includes(s))];
  if (!syms.length) return null;
  return (
    <div data-testid="ema-symbol-params-summary" className="mt-3 rounded-sm border border-emerald-500/30 bg-[#07090E]/60 p-2.5">
      <p className="text-sm text-slate-200">Parámetros personalizados por par <span className="ml-1 rounded-sm bg-emerald-500/20 px-1 text-[9px] text-emerald-200">{syms.length} PARES</span></p>
      <p className="text-[11px] text-slate-500">Estos pares usan sus propias reglas de entrada, stop y salida (preset Walk-Forward 4Y), tanto en paper como en REAL y en el backtest. Los controles generales de abajo solo se aplican a los pares sin parámetros propios.</p>
      <div className="mt-2 overflow-x-auto">
        <table className="w-full min-w-[640px] border-collapse">
          <thead>
            <tr className="border-b border-[#1E293B]">
              <th className={TH}>Par</th><th className={TH}>Entrada</th><th className={TH}>SL</th><th className={TH}>Regla EMA27</th><th className={TH}>Salidas ATR</th>
            </tr>
          </thead>
          <tbody>
            {syms.map((s) => {
              const p = { ...form, ...params[s] };
              const on = active.includes(s);
              return (
                <tr key={s} data-testid={`ema-symbol-params-row-${s}`} className={`border-b border-[#1E293B]/60 last:border-0 ${on ? "" : "opacity-50"}`}>
                  <td className={`${TD} whitespace-nowrap font-mono text-emerald-200`}>{s.replace("USDT", "")}{!on && <span className="ml-1 text-[9px] text-slate-500">(apagado)</span>}</td>
                  <td className={TD}>{entry(p)}</td>
                  <td className={`${TD} num whitespace-nowrap`}>{g(p.ema_sl_atr)}×ATR</td>
                  <td className={TD}>{ema27(p).join(" · ") || "—"}</td>
                  <td className={TD}>{exits(p).join(" · ") || "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
};
