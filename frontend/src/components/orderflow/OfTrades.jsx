import { Button } from "@/components/ui/button";
import { SideBadge } from "@/components/bot/Panel";
import { fmtSignedUsd, fmtTime } from "@/lib/api";

const px = (v) => (v == null ? "—" : Number(v).toPrecision(6));
const REASON = { target: "Objetivo", stop: "Stop", time: "Tiempo", manual: "Manual" };
const Th = ({ cols }) => <thead><tr className="text-left text-[10px] uppercase tracking-wider text-slate-500">{cols.map((h) => <th key={h} className="px-2 py-1 font-medium">{h}</th>)}</tr></thead>;

/** Open paper positions, pending maker limit orders and closed trades. */
export default function OfTrades({ positions = [], orders = [], trades = [], onClose }) {
  return (
    <div className="space-y-4 overflow-x-auto thin-scroll">
      <table data-testid="of-positions-table" className="w-full min-w-[640px] font-mono text-[11px]">
        <Th cols={["Par", "Lado", "Entrada", "SL", "TP", "Actual", "P&L", "R", ""]} />
        <tbody>
          {orders.map((o) => (
            <tr key={o.id} data-testid={`of-order-${o.id}`} className="border-t border-[#1E293B]/60 text-slate-400">
              <td className="px-2 py-1.5 text-slate-100">{o.symbol}</td><td className="px-2"><SideBadge side={o.side === 1 ? "long" : "short"} /></td>
              <td className="px-2">límite {px(o.limit)}</td><td className="px-2">{px(o.sl)}</td><td className="px-2">{px(o.tp)}</td><td className="px-2" colSpan={4}>esperando ejecución (maker)</td>
            </tr>
          ))}
          {positions.map((p) => (
            <tr key={p.id} data-testid={`of-position-${p.id}`} className="border-t border-[#1E293B]/60">
              <td className="px-2 py-1.5 text-slate-100">{p.symbol}{p.live && <span data-testid={`of-position-live-${p.id}`} className="ml-1 rounded-sm bg-rose-500/20 px-1 text-[9px] text-rose-300">REAL</span>}</td><td className="px-2"><SideBadge side={p.side === 1 ? "long" : "short"} /></td>
              <td className="num px-2">{px(p.entry)}</td><td className="num px-2">{px(p.sl)}</td><td className="num px-2">{px(p.tp)}</td><td className="num px-2">{px(p.last)}</td>
              <td className={`num px-2 ${p.upnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>{fmtSignedUsd(p.upnl)}</td><td className="num px-2">{p.r_now}</td>
              <td className="px-2"><Button data-testid={`of-close-${p.id}`} size="sm" variant="outline" onClick={() => onClose(p.id)} className="h-6 rounded-sm border-[#1E293B] px-2 font-mono text-[10px]">Cerrar</Button></td>
            </tr>
          ))}
          {!orders.length && !positions.length && <tr><td colSpan={9} className="px-2 py-4 text-center text-slate-500">Sin posiciones ni órdenes abiertas.</td></tr>}
        </tbody>
      </table>
      <table data-testid="of-trades-table" className="w-full min-w-[640px] font-mono text-[11px]">
        <Th cols={["Cierre", "Par", "Lado", "Setup", "Entrada", "Salida", "Motivo", "Comisiones", "P&L", "R"]} />
        <tbody>
          {trades.map((t) => (
            <tr key={t.id} data-testid={`of-trade-${t.id}`} className="border-t border-[#1E293B]/60">
              <td className="px-2 py-1.5 text-slate-500">{fmtTime(t.closed_at)}</td><td className="px-2 text-slate-100">{t.symbol}{t.live && <span data-testid={`of-trade-live-${t.id}`} className="ml-1 rounded-sm bg-rose-500/20 px-1 text-[9px] text-rose-300">REAL</span>}</td><td className="px-2"><SideBadge side={t.side === 1 ? "long" : "short"} /></td>
              <td className="px-2 text-slate-400">{t.setup}</td><td className="num px-2">{px(t.entry)}</td><td className="num px-2">{px(t.exit)}</td><td className="px-2">{REASON[t.reason] || t.reason}</td>
              <td className="num px-2 text-slate-500">{fmtSignedUsd(-t.fees)}</td><td className={`num px-2 ${t.pnl >= 0 ? "text-emerald-300" : "text-rose-300"}`}>{fmtSignedUsd(t.pnl)}</td>
              <td className={`num px-2 ${t.r >= 0 ? "text-emerald-300" : "text-rose-300"}`}>{t.r >= 0 ? "+" : ""}{t.r}</td>
            </tr>
          ))}
          {!trades.length && <tr><td colSpan={10} className="px-2 py-4 text-center text-slate-500">Todavía no hay operaciones cerradas.</td></tr>}
        </tbody>
      </table>
    </div>
  );
}
