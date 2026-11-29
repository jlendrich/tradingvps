import { useEffect, useState } from "react";
import { Search, StickyNote, Sparkles, Download, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { downloadTradeReport } from "./tradeReport";
import { SideBadge, Empty } from "./Panel";
import { TH, TD } from "./PositionsTable";
import TradeDetailDialog from "./TradeDetailDialog";
import TradeFilters, { EMPTY_FILTERS, applyFilters } from "./TradeFilters";
import { downloadCsv } from "./tradesCsv";
import { useIsMobile } from "@/hooks/useIsMobile";
import { http, errMsg, fmtPrice, fmtSignedUsd, fmtDateTime, pnlClass, REASON_LABELS, STRATEGY_LABELS, fmtPips, PIPS_HINT, noTp } from "@/lib/api";

const botLabel = () => {
  const b = http.defaults.baseURL || "";
  return b.endsWith("/api/fx") ? "hotforex" : b.endsWith("/api/pepper") ? "pepperstone" : b.endsWith("/api/lab4h") ? "bybit_lab_4h" : b.endsWith("/api/cripto2") ? "cripto_bot_2" : b.endsWith("/api/lab") ? "bybit_lab" : "bybit";
};

const REASON_CLS = {
  TP: "text-emerald-400 border-emerald-500/30",
  SL: "text-rose-400 border-rose-500/30",
  TRAILING: "text-amber-400 border-amber-500/30",
  BREAKEVEN: "text-sky-300 border-sky-500/30",
  MANUAL: "text-slate-300 border-slate-500/30",
};

function DownloadBtn({ t }) {
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try { await downloadTradeReport(t, botLabel()); } catch (e) { toast.error(errMsg(e)); } finally { setBusy(false); }
  };
  return (
    <button data-testid={`trade-download-btn-${t.id}`} onClick={run} disabled={busy} title="Descargar todos los detalles de esta operación (.txt)"
      className="inline-flex items-center gap-1 rounded-sm border border-sky-500/30 px-1.5 py-1 font-mono text-[10px] uppercase tracking-wider text-sky-300 transition-colors hover:bg-sky-500/10 disabled:opacity-50">
      {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Download className="h-3 w-3" strokeWidth={2.2} />} TXT
    </button>
  );
}

const Actions = ({ t, onOpen }) => (
  <span className="inline-flex items-center gap-1.5">
    {!!(t.note || t.tags?.length) && <StickyNote data-testid={`trade-note-icon-${t.id}`} className="h-3 w-3 text-amber-400" title={[...(t.tags || []), t.note].filter(Boolean).join(" · ")} />}
    <button data-testid={`trade-analyze-btn-${t.id}`} onClick={() => onOpen(t, true)} title={t.ai_review ? `Análisis IA: ${t.ai_review.verdict} (${t.ai_review.confidence} %)` : "Pedir a la IA un análisis detallado de esta operación"}
      className={`inline-flex items-center gap-1 rounded-sm border px-1.5 py-1 font-mono text-[10px] uppercase tracking-wider transition-colors ${t.ai_review ? "border-emerald-500/40 text-emerald-300 hover:bg-emerald-500/10" : "border-violet-400/40 text-violet-300 hover:bg-violet-500/10"}`}>
      <Sparkles className="h-3 w-3" strokeWidth={2.2} /> {t.ai_review ? "IA ✓" : "Analizar IA"}
    </button>
    <button data-testid={`trade-detail-btn-${t.id}`} onClick={() => onOpen(t, false)} title="Ver todos los detalles"
      className="inline-flex items-center gap-1 rounded-sm border border-amber-500/30 px-1.5 py-1 font-mono text-[10px] uppercase tracking-wider text-amber-300 transition-colors hover:bg-amber-500/10">
      <Search className="h-3 w-3" strokeWidth={2.2} /> Ver
    </button>
    <DownloadBtn t={t} />
  </span>
);

/** Small screens: one stacked card per trade instead of the wide table. */
function TradeCard({ t, onOpen }) {
  return (
    <article data-testid={`trade-row-${t.id}`} className="rounded-md border border-[#1E293B] bg-[#0B0F17] p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="flex flex-wrap items-center gap-2 font-display text-[14px] font-semibold text-slate-100">{t.symbol} <SideBadge side={t.side} /></p>
          <p className="mt-0.5 text-[11px] text-slate-500">{STRATEGY_LABELS[t.strategy]} · {fmtDateTime(t.closed_at)}</p>
        </div>
        <div className={`text-right ${pnlClass(t.pnl)}`}>
          <p className="num text-[15px] font-semibold leading-tight">{fmtSignedUsd(t.pnl)}</p>
          <p className="num text-[11px]">{t.pnl_pct > 0 ? "+" : ""}{t.pnl_pct.toFixed(2)}%{t.pips != null && ` · ${fmtPips(t.pips)}`}</p>
        </div>
      </div>
      <div className="num mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-400">
        <span>{fmtPrice(t.entry_price)} → {fmtPrice(t.exit_price)}</span>
        <span className={`rounded-sm border px-1.5 py-0.5 text-[10px] uppercase ${REASON_CLS[t.reason] || "border-slate-600/60 text-slate-300"}`}>{REASON_LABELS[t.reason] || t.reason}</span>
        <span className="text-slate-500">com. {t.fees.toFixed(2)}</span>
      </div>
      <div className="mt-2.5 flex justify-end border-t border-[#1E293B] pt-2.5"><Actions t={t} onOpen={onOpen} /></div>
    </article>
  );
}

function TradeRow({ t, onOpen }) {
  const hideTp = noTp() || t.exit_mode === "cross";
  return (
    <tr data-testid={`trade-row-${t.id}`} className="border-b border-[#1E293B]/60 transition-colors hover:bg-[#111827]">
      <TD className="text-slate-400">
        {fmtDateTime(t.closed_at)}
        {t.period && <span data-testid={`trade-period-${t.id}`} title={t.period} className="mt-0.5 block w-fit rounded-[2px] border border-slate-600/60 px-1 font-mono text-[9px] uppercase tracking-wider text-slate-500">periodo anterior</span>}
      </TD>
      <TD>
        <p className="font-display text-[13px] font-semibold text-slate-100">{t.symbol}</p>
        <p className="text-[10px] text-slate-500">{STRATEGY_LABELS[t.strategy]}</p>
        {t.exit_mode === "cross" && <span data-testid={`trade-ema-test-${t.id}`} className="mt-0.5 inline-block rounded-sm border border-fuchsia-400/60 bg-fuchsia-500/20 px-1 font-mono text-[9px] font-semibold uppercase text-fuchsia-200">Cruce EMAs Especial</span>}
      </TD>
      <TD><SideBadge side={t.side} /></TD>
      <TD right>{fmtPrice(t.entry_price)}</TD>
      <TD right>{fmtPrice(t.exit_price)}</TD>
      <TD><span className={`rounded-sm border px-1.5 py-0.5 text-[10px] uppercase ${REASON_CLS[t.reason]}`}>{REASON_LABELS[t.reason]}</span>
        {t.mfe_r != null && t.mfe_tp_pct != null && (
          <span data-testid={`trade-mfe-${t.id}`} className={`mt-0.5 block text-[10px] ${!hideTp && t.reason !== "TP" && t.mfe_tp_pct >= 70 ? "text-amber-300" : "text-slate-500"}`}
            title={`Máximo a favor +${t.mfe_r} R${hideTp ? "" : ` (${t.mfe_tp_pct} % del camino al TP)`} · máximo en contra ${t.mae_r} R${t.partial_tp ? " · con cierre parcial" : ""}`}>
            máx +{t.mfe_r}R{hideTp ? "" : ` · ${Math.round(t.mfe_tp_pct)}% TP`}{t.partial_tp && <span className="ml-1 rounded-sm bg-emerald-500/20 px-1 text-[9px] text-emerald-300">½</span>}
          </span>
        )}
      </TD>
      <TD right className="text-slate-500">{t.fees.toFixed(2)}</TD>
      <TD right className={pnlClass(t.pnl)}>
        {fmtSignedUsd(t.pnl)}
        <span className="block text-[10px]">{t.pnl_pct > 0 ? "+" : ""}{t.pnl_pct.toFixed(2)}%{t.pips != null && <span data-testid={`trade-pips-${t.id}`} className="ml-1" title={PIPS_HINT}>= {fmtPips(t.pips)}</span>}</span>
      </TD>
      <TD right>
        <Actions t={t} onOpen={onOpen} />
      </TD>
    </tr>
  );
}

export default function TradeHistory({ trades, maxH = "max-h-[420px]" }) {
  const [all, setAll] = useState(null);
  const [edits, setEdits] = useState({});
  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [selected, setSelected] = useState(null);
  const [autoAnalyze, setAutoAnalyze] = useState(false);
  const mobile = useIsMobile();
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
      <div data-testid="trades-scroll" className={`${maxH} overflow-auto thin-scroll`}>
        {!shown.length ? <Empty testId="trades-filter-empty" text="Ninguna operación coincide con los filtros." /> : mobile ? (
          <div data-testid="trades-cards" className="grid gap-3 p-3">{shown.map((t) => <TradeCard key={t.id} t={t} onOpen={open} />)}</div>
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
      <TradeDetailDialog trade={current || selected} onClose={() => setSelected(null)} onSaved={onSaved} autoAnalyze={autoAnalyze} />
    </div>
  );
}
