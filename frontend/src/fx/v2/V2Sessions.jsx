import { Clock } from "lucide-react";
import { fmtTime } from "@/lib/api";

/** The three V2 sessions of today (or the next weekday): local hours, UTC open / last entry / flat-by and the currencies they trade. */
export default function V2Sessions({ sessions = [] }) {
  return (
    <div data-testid="v2-sessions" className="grid grid-cols-1 gap-3 md:grid-cols-3">
      {sessions.map((s, i) => (
        <div key={s.id} data-testid={`v2-session-${s.id}`} style={{ animationDelay: `${i * 70}ms` }}
          className={`rise rounded-md border p-4 transition-colors duration-300 ${s.active ? "border-fuchsia-500/50 bg-fuchsia-500/[0.06]" : "border-[#1E293B] bg-[#0B0F17]"}`}>
          <div className="flex items-center justify-between gap-2">
            <span className="font-display text-sm font-bold uppercase tracking-wider text-slate-100">{s.name}</span>
            <span data-testid={`v2-session-${s.id}-state`} className={`inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider ${s.active ? "text-fuchsia-300" : "text-slate-500"}`}>
              {s.active && <span className="pulse-dot bg-fuchsia-400" />}{s.active ? "Activa" : "Próxima"}
            </span>
          </div>
          <p className="mt-1 font-mono text-[10px] text-slate-500">{s.local} · {s.currencies.join(" · ")}</p>
          <div className="mt-3 grid grid-cols-3 gap-2 font-mono text-[10px]">
            {[["Apertura", s.open], ["Últ. entrada", s.until], ["Cierre total", s.flat]].map(([k, v]) => (
              <div key={k}>
                <p className="uppercase tracking-wider text-slate-500">{k}</p>
                <p className="num mt-0.5 flex items-center gap-1 text-slate-200"><Clock className="h-3 w-3 text-slate-500" />{fmtTime(v)}</p>
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
