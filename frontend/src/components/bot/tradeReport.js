import { http, noTp } from "@/lib/api";
import { COLUMNS } from "./tradesCsv";

const line = (k, v) => (v === "" || v == null ? null : `${k}: ${v}`);
const val = (v) => (v == null ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));
const block = (title, rows) => {
  const body = rows.filter(Boolean);
  return body.length ? [`\n=== ${title} ===`, ...body] : [];
};

function signalLines(s) {
  if (!s) return [];
  return block("Señal que abrió la operación", [
    line("Estrategia", s.strategy), line("Temporalidad", s.timeframe), line("Precio señal", s.price), line("SL / TP señal", `${s.sl} / ${s.tp}`), line("Confirmaciones", s.score),
    line("Motivos", (s.reasons || []).join(" · ")), line("Decisión", s.ai_decision), line("Confianza IA", s.ai_confidence), line("Razonamiento IA", s.ai_reasoning), line("Nota", s.note),
    ...Object.entries(s.indicators || {}).map(([k, v]) => line(`Indicador ${k}`, val(v))),
    ...Object.entries(s.context || {}).map(([k, v]) => line(`Contexto ${k}`, val(v))),
  ]);
}

export function buildTradeReport(d, botLabel) {
  const t = d.trade;
  const cols = noTp() || t.exit_mode === "cross" ? COLUMNS.filter(([h]) => h !== "TP" && h !== "% camino al TP") : COLUMNS;
  const c = d.exit_candle;
  return [
    `DETALLE DE OPERACIÓN · ${botLabel.toUpperCase()} · ${t.symbol} ${t.side === "long" ? "LONG" : "SHORT"}`,
    `Generado: ${new Date().toLocaleString("es-ES", { hour12: false })} · Moneda: ${d.currency || ""}`,
    ...block("Operación", cols.map(([h, f]) => line(h, f(t)))),
    ...block("Vela de salida", c ? Object.entries(c).map(([k, v]) => line(k, val(v))) : []),
    ...signalLines(d.signal),
    ...block("Análisis IA completo", t.ai_review ? Object.entries(t.ai_review).map(([k, v]) => line(k, val(v))) : []),
    "\n=== Datos completos (JSON) ===",
    JSON.stringify(d, null, 2),
  ].join("\r\n");
}

/** Download the full detail of one closed trade as a readable .txt (summary + signal + AI + raw JSON). */
export async function downloadTradeReport(t, botLabel = "bot") {
  const { data } = await http.get(`/trades/${t.id}/detail`);
  const blob = new Blob(["\uFEFF" + buildTradeReport(data, botLabel)], { type: "text/plain;charset=utf-8;" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `operacion_${botLabel}_${t.symbol}_${t.side}_${(t.closed_at || "").slice(0, 16).replace(/[:T]/g, "-")}.txt`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
}
