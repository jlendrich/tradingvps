import { createPortal } from "react-dom";
import { X } from "lucide-react";
import { SideBadge } from "./Panel";
import PriceChart from "./PriceChart";
import { fmtPrice, fmtSignedUsd, pnlClass, REASON_LABELS } from "@/lib/api";

const LEVELS = [
  ["entry_price", "ENTRADA", "#F8FAFC"], ["exit_price", "SALIDA", "#F7A600"], ["tp", "TP", "#10B981"], ["initial_sl", "SL inicial", "#EF4444"], ["sl", "SL final", "#FB7185"],
];
const unix = (iso) => Math.floor(new Date(iso).getTime() / 1000);

const Level = ({ label, value, cls = "text-slate-100" }) => (
  <span className="whitespace-nowrap">{label} <span className={`num ${cls}`}>{value}</span></span>
);

/** Full chart of one closed trade: same tools as the main chart (timeframes, indicators, drawings, style, screenshot), centred on the trade. */
export default function TradeChartDialog({ trade: t, chart, onClose }) {
  if (!t) return null;
  const seen = new Set();
  const lines = LEVELS.filter(([k]) => t[k] && !seen.has(t[k]) && seen.add(t[k])).map(([k, title, color]) => ({ price: t[k], title, color }));
  const anchor = { opened: unix(t.opened_at), closed: unix(t.closed_at) };
  return createPortal(
    <div data-testid="trade-chart-dialog" className="fixed inset-0 z-[60] flex flex-col bg-[#07090E]/95 p-2 backdrop-blur-sm sm:p-4" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-md border border-[#1E293B] bg-[#0D111A] px-3 py-2 font-mono text-[11px] text-slate-400">
        <span className="font-display text-sm font-semibold text-slate-100">{t.symbol}</span>
        <SideBadge side={t.side} />
        <Level label="Entrada" value={fmtPrice(t.entry_price)} />
        <Level label="Salida" value={fmtPrice(t.exit_price)} cls="text-amber-300" />
        {t.initial_sl ? <Level label="SL" value={fmtPrice(t.initial_sl)} cls="text-rose-400" /> : null}
        {t.tp ? <Level label="TP" value={fmtPrice(t.tp)} cls="text-emerald-400" /> : null}
        <span>{REASON_LABELS[t.reason] || t.reason}</span>
        <span data-testid="trade-chart-pnl" className={`num ${pnlClass(t.pnl)}`}>{fmtSignedUsd(t.pnl)}</span>
        <button data-testid="trade-chart-close" onClick={onClose} title="Cerrar gráfico"
          className="ml-auto inline-flex items-center gap-1 rounded-sm border border-[#1E293B] px-2 py-1 uppercase tracking-wider text-slate-300 transition-colors hover:border-amber-500/60 hover:text-amber-300">
          <X className="h-3.5 w-3.5" /> Cerrar
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto thin-scroll">
        <PriceChart tid="trade-" anchor={anchor} lines={lines} symbol={t.symbol} defaultTf={chart?.tf || "15m"} tfs={chart?.tfs} kind="operación cerrada" className="" heightClass="h-[calc(100dvh-190px)] min-h-[320px]" />
      </div>
    </div>,
    document.body,
  );
}
