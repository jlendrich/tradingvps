import { useEffect, useState } from "react";
import { Search, StickyNote, Sparkles, Download } from "lucide-react";
import { SideBadge, Empty } from "./Panel";
import { TH, TD } from "./PositionsTable";
import { TradeCard } from "./OperationCards";
import { useIsMobile } from "@/hooks/useIsMobile";
import TradeDetailDialog from "./TradeDetailDialog";
import TradeFilters, { EMPTY_FILTERS, applyFilters } from "./TradeFilters";
import { downloadCsv, fetchAndDownloadTrade } from "./tradesCsv";
import PathBadge from "./PathBadge";
import { http, fmtPrice, fmtSignedUsd, fmtDateTime, pnlClass, REASON_LABELS, STRATEGY_LABELS, fmtPips, PIPS_HINT } from "@/lib/api";

const botLabel = () => {
  const b = http.defaults.baseURL || "";
  return b.endsWith("/api/fx") ? "hotforex" : b.endsWith("/api/fx2") ? "hotforex-v2" : b.endsWith("/api/pepper") ? "pepperstone" : "bybit";
};

const REASON_CLS = {
  TP: "text-emerald-400 border-emerald-500/30",
  SL: "text-rose-400 border-rose-500/30",
  TRAILING: "text-amber-400 border-amber-500/30",
  BREAKEVEN: "text-sky-300 border-sky-500/30",
  MANUAL: "text-slate-300 border-slate-500/30",
};

function TradeRow({ t, onOpen }) {
  const hasNote = !!(t.note || t.tags?.length);
  return (
    <tr data-testid={`trade-row-${t.id}`} className="border-b border-[#1E293B]/60 transition-colors hover:bg-[#111827]">
      <TD className="text-slate-400">
        {fmtDateTime(t.closed_at)}
        {t.period && <span data-testid={`trade-period-${t.id}`} title={t.period} className="mt-0.5 block w-fit rounded-[2px] border border-slate-600/60 px-1 font-mono text-[9px] uppercase tracking-wider text-slate-500">periodo anterior</span>}
      </TD>
      <TD>
        <p className="font-display text-[13px] font-semibold text-slate-100">{t.symbol}</p>
        <p className="text-[10px] text-slate-500">{STRATEGY_LABELS[t.strategy]}</p>
        <PathBadge t={t} />
        {t.exit_mode === "cross" && <span data-testid={`trade-ema-test-${t.id}`} className="mt-0.5 inline-block rounded-sm border border-fuchsia-400/60 bg-fuchsia-500/20 px-1 font-mono text-[9px] font-semibold uppercase text-fuchsia-200">Cruce EMAs Especial</span>}
      </TD>
      <TD><SideBadge side={t.side} /></TD>
      <TD right>{fmtPrice(t.entry_price)}</TD>
      <TD right>{fmtPrice(t.exit_price)}</TD>
      <TD><span className={`rounded-sm border px-1.5 py-0.5 text-[10px] uppercase ${REASON_CLS[t.reason]}`}>{REASON_LABELS[t.reason]}</span>
        {t.mfe_r != null && t.mfe_tp_pct != null && (
          <span data-testid={`trade-mfe-${t.id}`} className={`mt-0.5 block text-[10px] ${t.reason !== "TP" && t.mfe_tp_pct >= 70 ? "text-amber-300" : "text-slate-500"}`}
            title={`Máximo a favor +${t.mfe_r} R (${t.mfe_tp_pct} % del camino al TP) · máximo en contra ${t.mae_r} R${t.partial_tp ? " · con cierre parcial" : ""}`}>
            máx +{t.mfe_r}R · {Math.round(t.mfe_tp_pct)}% TP{t.partial_tp && <span className="ml-1 rounded-sm bg-emerald-500/20 px-1 text-[9px] text-emerald-300">½</span>}
          </span>
        )}
      </TD>
      <TD right className="text-slate-500">{t.fees.toFixed(2)}</TD>
      <TD right className={pnlClass(t.pnl)}>
        {fmtSignedUsd(t.pnl)}
        <span className="block text-[10px]">{t.pnl_pct > 0 ? "+" : ""}{t.pnl_pct.toFixed(2)}%{t.pips != null && <span data-testid={`trade-pips-${t.id}`} className="ml-1" title={PIPS_HINT}>= {fmtPips(t.pips)}</span>}</span>
      </TD>
      <TD right>
        <span className="inline-flex items-center gap-1.5">
          {hasNote && <StickyNote data-testid={`trade-note-icon-${t.id}`} className="h-3 w-3 text-amber-400" title={[...(t.tags || []), t.note].filter(Boolean).join(" · ")} />}
          <button data-testid={`trade-analyze-btn-${t.id}`} onClick={() => onOpen(t, true)} title={t.ai_review ? `Análisis IA: ${t.ai_review.verdict} (${t.ai_review.confidence} %)` : "Pedir a la IA un análisis detallado de esta operación"}
            className={`inline-flex items-center gap-1 rounded-sm border px-1.5 py-1 font-mono text-[10px] uppercase tracking-wider transition-colors ${t.ai_review ? "border-emerald-500/40 text-emerald-300 hover:bg-emerald-500/10" : "border-violet-400/40 text-violet-300 hover:bg-violet-500/10"}`}>
            <Sparkles className="h-3 w-3" strokeWidth={2.2} /> {t.ai_review ? "IA ✓" : "Analizar IA"}
          </button>
          <button data-testid={`trade-download-btn-${t.id}`} onClick={() => fetchAndDownloadTrade(t)} title="Descargar los detalles de esta operación (CSV)"
            className="inline-flex items-center rounded-sm border border-sky-400/40 px-1.5 py-1 text-sky-300 transition-colors hover:bg-sky-500/10">
            <Download className="h-3 w-3" strokeWidth={2.2} />
          </button>
          <button data-testid={`trade-detail-btn-${t.id}`} onClick={() => onOpen(t, false)} title="Ver todos los detalles"
            className="inline-flex items-center gap-1 rounded-sm border border-amber-500/30 px-1.5 py-1 font-mono text-[10px] uppercase tracking-wider text-amber-300 transition-colors hover:bg-amber-500/10">
            <Search className="h-3 w-3" strokeWidth={2.2} /> Ver
          </button>
        </span>
      </TD>
    </tr>
  );
}

export default function TradeHistory({ trades, chart }) {
  const mobile = useIsMobile();
  const [all, setAll] = useState(null);
  const [edits, setEdits] = useState({});
  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [selected, setSelected] = useState(null);
  const [autoAnalyze, setAutoAnalyze] = useState(false);
  const open = (t, analyze) => { setAutoAnalyze(!!analyze); setSelected(t); };
  const firstId = trades[0]?.id;
  const base = http.defaults.baseURL;
  useEffect(() => {
    let live = true;
    setAll(null);
    http.get("/trades?limit=500").then((r) => live && setAll(r.data)).catch(() => {});
    return () => { live = false; };
  }, [firstId, trades.length, base]);
  const source = (all || trades).map((t) => (edits[t.id] ? { ...t, ...edits[t.id] } : t));
  if (!source.length) return <Empty testId="trades-empty" text="Aún no hay operaciones cerradas." />;
  const shown = applyFilters(source, filters);
  const onSaved = (r) => setEdits((e) => ({ ...e, [r.id]: { ...(e[r.id] || {}), ...(r.note !== undefined ? { note: r.note, tags: r.tags } : {}), ...(r.ai_review ? { ai_review: r.ai_review } : {}) } }));
  const current = selected && source.find((t) => t.id === selected.id);
  return (
    <div>
      <TradeFilters trades={source} filters={filters} onChange={setFilters} shown={shown.length} onExport={() => downloadCsv(shown, botLabel())} />
      <div className="max-h-[70dvh] overflow-auto thin-scroll">
        {!shown.length ? <Empty testId="trades-filter-empty" text="Ninguna operación coincide con los filtros." /> : mobile ? (
          <div data-testid="trades-cards">{shown.map((t) => <TradeCard key={t.id} t={t} onOpen={open} />)}</div>
        ) : (
          <table data-testid="trades-table" className="w-full text-sm">
            <thead className="sticky top-0 border-b border-[#1E293B] bg-[#0D111A]">
              <tr><TH>Cierre</TH><TH>Símbolo</TH><TH>Lado</TH><TH right>Entrada</TH><TH right>Salida</TH><TH>Motivo</TH><TH right>Comisiones</TH><TH right>PnL</TH><TH right>Detalle</TH></tr>
            </thead>
            <tbody className="num text-[12px]">
              {shown.map((t) => <TradeRow key={t.id} t={t} onOpen={open} />)}
            </tbody>
          </table>
        )}
      </div>
      <TradeDetailDialog trade={current || selected} onClose={() => setSelected(null)} onSaved={onSaved} autoAnalyze={autoAnalyze} chart={chart} />
    </div>
  );
}
