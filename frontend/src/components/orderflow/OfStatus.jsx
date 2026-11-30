import { CheckCircle2, Circle, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { fmtDateTime } from "@/lib/api";

const r = (v) => (v == null ? "—" : `${v >= 0 ? "+" : ""}${Number(v).toFixed(3)}`);

/** Validated combos (initial 90-day study or the latest weekly walk-forward): only enabled ones can trade. */
export function OfRegistry({ reg, revalidating, onRevalidate }) {
  return (
    <div data-testid="of-registry">
      <div className="mb-2 flex items-center justify-between gap-2">
        <p className="font-mono text-[10px] text-slate-500">{reg.source}{reg.validated_at ? ` · ${fmtDateTime(reg.validated_at)}` : ""} · se revalida cada lunes</p>
        <Button data-testid="of-revalidate-btn" size="sm" variant="outline" disabled={revalidating} onClick={onRevalidate} className="h-7 rounded-sm border-[#1E293B] font-mono text-[10px] uppercase">
          <RefreshCw className={`mr-1 h-3 w-3 ${revalidating ? "animate-spin" : ""}`} />{revalidating ? "Validando…" : "Revalidar ahora"}
        </Button>
      </div>
      <table className="w-full font-mono text-[11px]">
        <thead><tr className="text-left text-[10px] uppercase tracking-wider text-slate-500">{["Par", "Setup", "Ops", "R medio", "Últ. 30 d", "PF", "Estado"].map((h) => <th key={h} className="py-1 pr-2 font-medium">{h}</th>)}</tr></thead>
        <tbody>
          {reg.combos.map((c) => (
            <tr key={c.id} data-testid={`of-combo-${c.id}`} className="border-t border-[#1E293B]/60">
              <td className="py-1.5 pr-2 text-slate-100">{c.symbol.replace("USDT", "")}</td>
              <td className="pr-2 text-slate-300">{c.setup}</td>
              <td className="num pr-2">{c.all?.n ?? "—"}</td>
              <td className={`num pr-2 ${(c.all?.avg_r ?? 0) > 0 ? "text-emerald-300" : "text-rose-300"}`}>{r(c.all?.avg_r)}</td>
              <td className={`num pr-2 ${(c.oos?.avg_r ?? 0) > 0 ? "text-emerald-300" : "text-rose-300"}`}>{r(c.oos?.avg_r)}</td>
              <td className="num pr-2">{c.all?.pf ?? "—"}</td>
              <td title={c.reason || ""} className={c.enabled ? "text-emerald-300" : "text-slate-500"}>{c.enabled ? "Activa" : "Pausada"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Checklist to move from paper to the bot's own Bybit sub-account. */
export function OfReadiness({ rd }) {
  return (
    <div data-testid="of-readiness" className="space-y-1.5">
      {rd.checks.map((c) => (
        <div key={c.id} data-testid={`of-ready-${c.id}`} className="flex items-center justify-between gap-2 text-[12px]">
          <span className="flex items-center gap-2 text-slate-300">{c.ok ? <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" /> : <Circle className="h-3.5 w-3.5 text-slate-600" />}{c.label}</span>
          {c.value != null && <span className="num font-mono text-[11px] text-slate-400">{c.value}</span>}
        </div>
      ))}
      <p data-testid="of-ready-verdict" className={`pt-1 text-[12px] font-semibold ${rd.ready ? "text-emerald-300" : "text-slate-400"}`}>
        {rd.ready ? "Listo para pasar a la subcuenta real de Bybit." : "Sigue en paper hasta cumplir todo."}
      </p>
      <p className="text-[10px] text-slate-600">Cuando llegue el momento, crea una subcuenta en Bybit con una clave API solo de trading (sin retiros) y cárgala como {rd.keys.join(" y ")}.</p>
    </div>
  );
}
