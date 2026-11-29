import { useCallback, useEffect, useState } from "react";
import { Landmark, RefreshCw, Loader2 } from "lucide-react";
import { Panel } from "@/components/bot/Panel";
import { http, fmtUsd, fmtPrice, fmtDateTime } from "@/lib/api";

const CELL = "px-2 py-1.5 font-mono text-[11px]";
const STATE = { ok: ["Conectado", "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"], down: ["Sin conexión", "border-rose-500/40 bg-rose-500/10 text-rose-300"],
  off: ["Modo paper", "border-slate-600 bg-slate-800/40 text-slate-400"] };

function Kpi({ label, value, testid }) {
  return (
    <div className="rounded-sm border border-[#1E293B] bg-[#07090E]/60 px-3 py-2">
      <p className="font-mono text-[10px] uppercase tracking-wider text-slate-500">{label}</p>
      <p data-testid={testid} className="num mt-0.5 text-sm font-semibold text-slate-100">{value}</p>
    </div>
  );
}

function Rows({ title, items, cols, empty, testid }) {
  return (
    <div data-testid={testid}>
      <p className="mb-1 font-mono text-[10px] uppercase tracking-wider text-slate-500">{title} ({items.length})</p>
      {items.length === 0 ? <p className="text-[11px] text-slate-500">{empty}</p> : (
        <div className="overflow-x-auto thin-scroll rounded-sm border border-[#1E293B]">
          <table className="w-full min-w-[520px]">
            <thead className="bg-[#07090E]"><tr>{cols.map(([h]) => <th key={h} className={`${CELL} text-left font-normal uppercase text-slate-500`}>{h}</th>)}</tr></thead>
            <tbody>{items.map((x, i) => <tr key={i} className="border-t border-[#1E293B]">{cols.map(([h, f]) => <td key={h} className={`${CELL} text-slate-200`}>{f(x)}</td>)}</tr>)}</tbody>
          </table>
        </div>
      )}
    </div>
  );
}

const side = (x) => <span className={x.side === "long" ? "text-emerald-300" : "text-rose-300"}>{x.side === "long" ? "LONG" : "SHORT"}</span>;
const POS_COLS = [["Par", (x) => x.symbol], ["Lado", side], ["Tamaño", (x) => x.size], ["Entrada", (x) => fmtPrice(x.entry)], ["Mark", (x) => fmtPrice(x.mark)],
  ["SL", (x) => (x.sl ? fmtPrice(x.sl) : "—")], ["PnL", (x) => <span className={x.unrealised >= 0 ? "text-emerald-300" : "text-rose-300"}>{x.unrealised >= 0 ? "+" : ""}{x.unrealised.toFixed(2)}</span>]];
const ORD_COLS = [["Par", (x) => x.symbol], ["Lado", side], ["Tipo", (x) => `${x.type}${x.stop_type ? ` · ${x.stop_type}` : ""}${x.reduce_only ? " · reduce" : ""}`],
  ["Cantidad", (x) => x.qty], ["Precio", (x) => (x.price ? fmtPrice(x.price) : "mercado")], ["Disparo", (x) => (x.trigger ? fmtPrice(x.trigger) : "—")], ["Estado", (x) => x.status]];

/** Bybit Lab (1h) REAL panel: sub-account balance, positions and open orders straight from Bybit, plus connection status. */
export default function LabExchangePanel() {
  const [d, setD] = useState(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    setBusy(true);
    try { setD((await http.get("/exchange")).data); } catch { setD((x) => x); } finally { setBusy(false); }
  }, []);
  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);
  if (!d) return null;
  const state = d.mode !== "live" ? "off" : d.connected && d.health?.ok !== false ? "ok" : "down";
  const w = d.wallet || {};
  return (
    <Panel title="Bybit · subcuenta del laboratorio" icon={Landmark} className="lg:col-span-12"
      actions={<>
        <span data-testid="lab-exchange-status" className={`rounded-sm border px-2 py-0.5 font-mono text-[10px] uppercase tracking-wider ${STATE[state][1]}`}>{STATE[state][0]}{d.mode === "live" ? ` · ${d.env}` : ""}</span>
        <button data-testid="lab-exchange-refresh" onClick={load} disabled={busy} title="Actualizar" className="rounded-sm border border-[#1E293B] p-1 text-slate-400 transition-colors hover:text-slate-100">
          {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
        </button>
      </>}>
      <div data-testid="lab-exchange-panel" className="space-y-3 p-4">
        {d.mode !== "live" ? (
          <p className="text-[12px] text-slate-400">El laboratorio está en <b className="text-slate-200">modo paper</b>{d.configured ? " · claves guardadas" : " · sin claves de Bybit"}{d.verified_at ? ` · verificadas el ${fmtDateTime(d.verified_at)}` : ""}. Al pasar a REAL verás aquí el saldo, las posiciones y las órdenes abiertas de su subcuenta en Bybit.</p>
        ) : !d.connected ? (
          <p data-testid="lab-exchange-error" className="text-[12px] text-rose-300">No se pudo leer la subcuenta en Bybit: {d.error || d.exchange_error || d.health?.error || "sin respuesta"}{d.health?.down_since ? ` · sin conexión desde ${fmtDateTime(d.health.down_since)}` : ""}</p>
        ) : (<>
          <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
            <Kpi testid="lab-exchange-equity" label="Equidad" value={fmtUsd(w.equity || 0)} />
            <Kpi testid="lab-exchange-available" label="Disponible" value={fmtUsd(w.available || 0)} />
            <Kpi testid="lab-exchange-wallet" label="Saldo de cartera" value={fmtUsd(w.wallet_balance || 0)} />
            <Kpi testid="lab-exchange-unrealised" label="PnL no realizado" value={`${(w.unrealised || 0) >= 0 ? "+" : ""}${(w.unrealised || 0).toFixed(2)} USDT`} />
          </div>
          <Rows testid="lab-exchange-positions" title="Posiciones en Bybit" items={d.positions || []} cols={POS_COLS} empty="Sin posiciones abiertas en la subcuenta." />
          <Rows testid="lab-exchange-orders" title="Órdenes abiertas en Bybit" items={d.orders || []} cols={ORD_COLS} empty="Sin órdenes abiertas (el SL de cada posición va dentro de la propia posición)." />
          <p className="font-mono text-[10px] text-slate-500">Leído de Bybit {fmtDateTime(d.fetched_at)} · se actualiza cada 15 s</p>
        </>)}
      </div>
    </Panel>
  );
}
