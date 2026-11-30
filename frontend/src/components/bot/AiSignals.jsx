import { Sparkles } from "lucide-react";
import { Panel, SideBadge, Empty } from "./Panel";
import { fmtPrice, fmtTime, STRATEGY_LABELS } from "@/lib/api";

const DECISION_CLS = {
  APROBADA: "bg-emerald-500/10 text-emerald-400 border-emerald-500/30",
  PASS: "bg-slate-500/10 text-slate-300 border-slate-500/30",
  TARDIA: "bg-amber-500/10 text-amber-300 border-amber-500/30",
  CONTRA_4H: "bg-amber-500/10 text-amber-300 border-amber-500/30",
  BAJA_CONFIANZA: "bg-purple-500/10 text-purple-300 border-purple-500/30",
  RECHAZADA: "bg-rose-500/10 text-rose-400 border-rose-500/30",
  ERROR: "bg-orange-500/10 text-orange-400 border-orange-500/30",
  SIN_IA: "bg-slate-500/10 text-slate-300 border-slate-500/30",
  BLOQUEADA: "bg-amber-500/10 text-amber-300 border-amber-500/30",
  NOTICIAS: "bg-fuchsia-500/10 text-fuchsia-300 border-fuchsia-500/30",
  FUNDING: "bg-cyan-500/10 text-cyan-300 border-cyan-500/30",
  MERCADO: "bg-slate-500/10 text-slate-300 border-slate-500/30",
  SESION: "bg-sky-500/10 text-sky-300 border-sky-500/30",
  REGIMEN: "bg-indigo-500/10 text-indigo-300 border-indigo-500/30",
  ROTACION: "bg-teal-500/10 text-teal-300 border-teal-500/30",
  EXPOSICION: "bg-orange-500/10 text-orange-300 border-orange-500/30",
  ROLLOVER: "bg-slate-500/10 text-slate-300 border-slate-500/30",
  VOLATILIDAD: "bg-fuchsia-500/10 text-fuchsia-300 border-fuchsia-500/30",
  ESTACIONAL: "bg-cyan-500/10 text-cyan-300 border-cyan-500/30",
  REGIMEN_USD: "bg-indigo-500/10 text-indigo-300 border-indigo-500/30",
  FOMC: "bg-red-500/10 text-red-300 border-red-500/30",
  PRECIO_EXTENDIDO: "bg-amber-500/10 text-amber-300 border-amber-500/30",
  RR_BAJO: "bg-slate-500/10 text-slate-300 border-slate-500/30",
  SPREAD: "bg-slate-500/10 text-slate-300 border-slate-500/30",
};

const NO_AI_BAR = ["SIN_IA", "ERROR", "BLOQUEADA", "NOTICIAS", "FUNDING", "MERCADO", "SESION", "REGIMEN", "ROTACION", "EXPOSICION", "ROLLOVER", "VOLATILIDAD", "ESTACIONAL", "REGIMEN_USD", "FOMC", "PRECIO_EXTENDIDO", "RR_BAJO", "SPREAD"];
const RISK_CLS = { BAJO: "text-emerald-400", MEDIO: "text-amber-300", ALTO: "text-rose-400" };
const GATE_TIP = "Se ejecuta solo si la confianza del modelo potente supera «Confianza IA para abrir operación»; si no, se sigue como operación sombra.";

function SignalCard({ s, minConfidence, rulesOnly, gateLabel }) {
  const min = s.ai_min_confidence ?? minConfidence;
  const belowMin = s.ai_decision === "APROBADA" && !s.executed && Number.isInteger(min) && s.ai_confidence < min;
  const showMin = Number.isInteger(min) && ["APROBADA", "BAJA_CONFIANZA", "PASS", "CONTRA_4H", "TARDIA"].includes(s.ai_decision);
  return (
    <article data-testid={`ai-signal-${s.id}`} className="border-b border-[#1E293B]/70 px-4 py-3.5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="font-display text-sm font-semibold text-slate-100">{s.symbol}</span>
          <SideBadge side={s.side} />
          <span className="font-mono text-[10px] text-slate-500">{s.timeframe}</span>
          {s.context?.funnel?.range_edge && (
            <span data-testid={`ai-range-${s.id}`} title={s.context.funnel.range_edge === "EXTREMO_OFERTA" ? "Extremo de oferta del rango" : "Extremo de demanda del rango"}
              className="rounded-sm border border-sky-500/30 bg-sky-500/10 px-1.5 py-0.5 font-mono text-[10px] font-bold uppercase tracking-wider text-sky-300">Rango</span>
          )}
        </div>
        <span data-testid={`ai-decision-${s.id}`} title={belowMin ? GATE_TIP : undefined}
          className={`rounded-sm border px-1.5 py-0.5 font-mono text-[10px] font-bold uppercase tracking-wider ${belowMin ? DECISION_CLS.BLOQUEADA : DECISION_CLS[s.ai_decision]}`}>
          {s.ai_decision === "SIN_IA" ? (rulesOnly ? "Entrada directa" : "Sin IA") : rulesOnly && s.ai_decision === "RECHAZADA" ? "Bloqueada por regla" : rulesOnly && s.ai_decision === "APROBADA" ? "Pasa las reglas" : s.ai_decision === "SESION" ? "Sesión" : s.ai_decision === "BAJA_CONFIANZA" ? "Sombra · confianza baja" : s.ai_decision === "PASS" ? "PASS · sin operación" : s.ai_decision === "CONTRA_4H" ? "Bloqueada · contra 4H" : s.ai_decision === "TARDIA" ? "Descartada · entrada tardía" : belowMin ? "Aprobada · bajo mínimo" : s.ai_decision}
        </span>
      </div>
      <p className="mt-1 font-mono text-[10px] text-slate-500">
        {STRATEGY_LABELS[s.strategy]} · {fmtPrice(s.price)}{s.sl ? ` · SL ${fmtPrice(s.sl)} · TP ${fmtPrice(s.tp)}` : ""} · {fmtTime(s.created_at)}
      </p>
      {!NO_AI_BAR.includes(s.ai_decision) && !rulesOnly && (
        <div data-testid={`ai-gate-${s.id}`} title={GATE_TIP} className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[10px]">
          <span className="flex min-w-[180px] flex-1 items-center gap-2">
            <span className="uppercase tracking-wider text-slate-500">{gateLabel}</span>
            <span className="relative h-1 flex-1 overflow-hidden rounded-full bg-[#1E293B]">
              <span className={`absolute inset-y-0 left-0 ${belowMin ? "bg-amber-400" : "bg-purple-500"}`} style={{ width: `${s.ai_confidence}%` }} />
              {showMin && <span className="absolute inset-y-0 w-px bg-slate-200/70" style={{ left: `${min}%` }} />}
            </span>
            <span data-testid={`ai-confidence-${s.id}`} className={`num ${belowMin ? "text-amber-300" : "text-purple-300"}`}>
              {s.ai_confidence}%{showMin && <span className="text-slate-500"> (umbral {min}%)</span>}
            </span>
          </span>
        </div>
      )}
      {s.ai_reasoning && <p className="mt-2 text-[12px] leading-relaxed text-slate-300">{s.ai_reasoning}</p>}
      {s.ai_stage != null && (
        <p data-testid={`ai-stage-${s.id}`} className="mt-1 font-mono text-[10px] text-slate-500">
          {rulesOnly ? "Filtro de reglas" : `Etapa ${s.ai_stage}`} · {s.ai_model} · {s.ai_ms} ms
          {s.ai_levels_applied
            ? <span data-testid={`signal-levels-applied-${s.id}`} className="text-sky-300"> · SL/TP propuestos por la IA</span>
            : (s.ai_adjusted_sl || s.ai_adjusted_tp) && <span className="text-slate-500"> · IA sugirió{s.ai_adjusted_sl ? ` SL ${fmtPrice(s.ai_adjusted_sl)}` : ""}{s.ai_adjusted_tp ? ` TP ${fmtPrice(s.ai_adjusted_tp)}` : ""} (no aplicado: SL/TP fijos por ATR o fuera de rango)</span>}
        </p>
      )}
      {s.note && <p className="mt-1.5 text-[11px] text-orange-300">{s.note}</p>}
      <div className="mt-2 flex flex-wrap gap-1">
        {s.reasons.map((r) => (
          <span key={r} className="rounded-sm bg-[#111827] px-1.5 py-0.5 text-[10px] text-slate-400">{r}</span>
        ))}
        {s.executed && <span className="rounded-sm bg-amber-500 px-1.5 py-0.5 font-mono text-[10px] font-bold uppercase text-[#07090E]">Ejecutada</span>}
      </div>
    </article>
  );
}

const UsageChip = ({ usage, ai }) => {
  if (!usage) return null;
  const parts = [`${usage.signals} embudo`, `${usage.reviews} revisiones`];
  const title = `Llamadas a la IA de hoy (UTC) de este bot: ${parts.join(" · ")} · los tres bots: ${usage.total_all}`;
  return (
    <span data-testid="ai-usage-chip" title={title} className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider">
      <span className="rounded-sm border border-[#1E293B] bg-[#0D111A] px-1.5 py-0.5 text-slate-300">IA hoy <span className="num text-amber-300">{usage.total}</span>
        {usage.skipped_news ? <span className="text-emerald-400"> · {usage.skipped_news} ahorradas</span> : null}</span>
      {ai?.label && (ai.health?.ok === false
        ? <span data-testid="ai-model-badge" title={ai.health.error} className="rounded-sm border border-rose-500/50 bg-rose-500/15 px-1.5 py-0.5 text-rose-300">{ai.label} · sin servicio</span>
        : <span data-testid="ai-model-badge" className="rounded-sm border border-purple-500/30 bg-purple-500/10 px-1.5 py-0.5 text-purple-300">{ai.label}</span>)}
    </span>
  );
};

export default function AiSignals({ signals, ai, usage, minConfidence, rulesOnly = false, gateLabel = "Confianza IA", title = "Evaluación IA", emptyText = "Cuando el bot detecte una señal, la IA la evaluará aquí con su razonamiento.", className = "lg:col-span-4", wide = false }) {
  return (
    <Panel testId="ai-signals-panel" title={title} icon={Sparkles} className={className} bodyClass={`max-h-[480px] overflow-y-auto thin-scroll ${wide && signals.length ? "md:grid md:grid-cols-2 md:items-start 2xl:grid-cols-3" : ""}`} delay={260}
      actions={<UsageChip usage={usage} ai={ai} />}>
      {signals.length ? signals.map((s) => <SignalCard key={s.id} s={s} minConfidence={minConfidence} rulesOnly={rulesOnly} gateLabel={gateLabel} />) : (
        <Empty testId="ai-signals-empty" text={emptyText} />
      )}
    </Panel>
  );
}
