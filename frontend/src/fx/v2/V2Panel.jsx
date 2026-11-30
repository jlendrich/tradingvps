import { Crosshair, History, SlidersHorizontal } from "lucide-react";
import { http } from "@/lib/api";
import { usePolling } from "@/hooks/usePolling";
import { Panel } from "@/components/bot/Panel";
import V2Sessions from "./V2Sessions";
import V2Pairs from "./V2Pairs";
import V2Runs from "./V2Runs";
import V2Settings from "./V2Settings";

/** Hotforex V2 cockpit: sessions, scanner/entry state per pair, Time Machine runs and strategy settings. */
export default function V2Panel({ onSave }) {
  const { data, refresh } = usePolling(() => http.get("/v2/state").then((r) => r.data), 10000);
  if (!data) return null;
  const save = async (body) => { if (await onSave(body)) refresh(); };
  return (
    <div data-testid="v2-panel" className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <Panel testId="v2-scanner-panel" title="Escáner de sesión" icon={Crosshair} className="lg:col-span-9" delay={120} bodyClass="space-y-4 p-4"
        actions={<span data-testid="v2-trades-today" className="font-mono text-[10px] uppercase tracking-wider text-slate-400">Hoy {data.trades_today}/{data.settings.v2_max_trades_day} operaciones</span>}>
        <V2Sessions sessions={data.sessions} />
        <V2Pairs pairs={data.pairs} setups={data.setups} />
      </Panel>
      <Panel testId="v2-settings-panel" title="Estrategia V2" icon={SlidersHorizontal} className="lg:col-span-3" delay={160} bodyClass="p-4">
        <V2Settings settings={data.settings} onSave={save} />
      </Panel>
      <Panel testId="v2-runs-panel" title="Máquina del tiempo" icon={History} className="lg:col-span-12" delay={200} bodyClass="p-4">
        <V2Runs runs={data.runs} />
      </Panel>
    </div>
  );
}
