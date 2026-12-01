import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { Activity, ArrowLeft, BadgeCheck, Layers, ListChecks, Play, Radar, Settings2, Square, Wallet } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Panel } from "@/components/bot/Panel";
import { api, fmtUsd } from "@/lib/api";
import { usePolling } from "@/hooks/usePolling";
import OfSignals from "@/components/orderflow/OfSignals";
import OfContext from "@/components/orderflow/OfContext";
import OfTrades from "@/components/orderflow/OfTrades";
import OfSettings from "@/components/orderflow/OfSettings";
import OfResetButton from "@/components/orderflow/OfResetButton";
import { OfReadiness, OfRegistry } from "@/components/orderflow/OfStatus";
import OfLive from "@/components/orderflow/OfLive";

const load = async () => {
  const [s, sig, tr] = await Promise.all([api.get("/of/state"), api.get("/of/signals"), api.get("/of/trades")]);
  return { ...s.data, signals: sig.data, trades: tr.data };
};

function Header({ d, onToggle, onReset }) {
  const nav = useNavigate();
  const f = d.feed;
  const isLive = d.live.mode === "live";
  return (
    <header className="flex flex-wrap items-center justify-between gap-4">
      <div className="flex items-center gap-3">
        <Button data-testid="of-back-btn" variant="ghost" size="sm" onClick={() => nav("/")} className="h-8 px-2 text-slate-400"><ArrowLeft className="h-4 w-4" /></Button>
        <div>
          <h1 className="font-display text-2xl font-black tracking-tight text-slate-50 sm:text-3xl">Order Flow <span className="text-cyan-300">AI</span></h1>
          <p className="font-mono text-[11px] text-slate-500">ETH · SOL en Bybit · footprint, CVD, VWAP, perfil de volumen · la IA decide · {isLive ? "subcuenta REAL" : "paper"}</p>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-4">
        {isLive && <span data-testid="of-mode-badge" className="rounded-sm border border-rose-500/60 bg-rose-500/15 px-2 py-0.5 font-mono text-[10px] font-bold uppercase text-rose-300">Modo REAL · Bybit {d.live.env}</span>}
        <span data-testid="of-feed-status" className={`font-mono text-[10px] uppercase tracking-wider ${f.connected ? "text-emerald-300" : "text-rose-300"}`}>
          {f.connected ? `Flujo en vivo · ${f.source}` : `Sin conexión${f.error ? ` · ${f.error}` : ""}`}
        </span>
        <span data-testid="of-equity" className="flex items-center gap-1.5 font-mono text-sm text-slate-100"><Wallet className="h-4 w-4 text-slate-500" />{fmtUsd(d.account.equity)}</span>
        {!isLive && <OfResetButton current={d.account.initial} onReset={onReset} />}
        <Button data-testid="of-toggle-btn" onClick={onToggle} className={`h-9 rounded-sm font-mono text-[11px] font-bold uppercase tracking-wider ${d.settings.running ? "bg-rose-500 hover:bg-rose-400" : "bg-cyan-500 text-[#07090E] hover:bg-cyan-400"}`}>
          {d.settings.running ? <><Square className="mr-1.5 h-3.5 w-3.5" />Detener</> : <><Play className="mr-1.5 h-3.5 w-3.5" />{isLive ? "Iniciar REAL" : "Iniciar paper"}</>}
        </Button>
      </div>
    </header>
  );
}

function Warmup({ feed }) {
  const syms = Object.entries(feed.symbols);
  return (
    <div data-testid="of-warmup" className="flex flex-wrap gap-4 font-mono text-[10px] text-slate-500">
      {syms.map(([s, v]) => (
        <span key={s}>{s} {v.last ?? "—"} · order flow real en las últimas 8 h: <span className={v.exact_8h >= 0.9 ? "text-emerald-300" : "text-amber-300"}>{Math.round(v.exact_8h * 100)} %</span>{v.exact_8h < 0.9 && " (calentando, mínimo 90 %)"}</span>
      ))}
    </div>
  );
}

export default function OrderFlowPage() {
  const { data, refresh } = usePolling(load, 10000);
  const [sel, setSel] = useState(null);
  const [sym, setSym] = useState("ETHUSDT");
  if (!data) return <div className="grid min-h-screen place-items-center text-sm text-slate-500">Cargando Order Flow AI…</div>;
  const call = async (fn, ok) => {
    try { await fn(); toast.success(ok); refresh(); } catch (e) { toast.error(e.response?.data?.detail || "Error"); }
  };
  const pick = (s) => { setSel(s); setSym(s.symbol); };
  return (
    <div data-testid="orderflow-page" className="min-h-screen bg-[#07090E] px-4 py-6 text-slate-200 sm:px-8">
      <div className="mx-auto max-w-[1500px] space-y-5">
        <Header d={data} onToggle={() => call(() => api.put("/of/settings", { running: !data.settings.running }), data.settings.running ? "Bot detenido" : (data.live.mode === "live" ? "Bot iniciado en REAL" : "Bot iniciado en paper"))}
          onReset={(initial) => { setSel(null); call(() => api.post("/of/reset", { initial }), `Cuenta paper reiniciada con ${initial.toLocaleString("es")} USDT`); }} />
        <Warmup feed={data.feed} />
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <Panel testId="of-signals-panel" title="Señales y veredicto de la IA" icon={Radar} className="lg:col-span-5" bodyClass="p-3" delay={60}>
            <OfSignals signals={data.signals} selected={sel} onSelect={pick} />
          </Panel>
          <Panel testId="of-context-panel" title={sel ? `Contexto de la señal · ${sel.symbol}` : `Contexto en vivo · ${sym}`} icon={Layers} className="lg:col-span-7" bodyClass="p-3" delay={100}
            actions={<div className="flex gap-1">{["ETHUSDT", "SOLUSDT"].map((s) => (
              <button key={s} data-testid={`of-context-sym-${s}`} onClick={() => { setSel(null); setSym(s); }} className={`rounded-sm border px-2 py-0.5 font-mono text-[10px] ${sym === s && !sel ? "border-cyan-500/60 text-cyan-200" : "border-[#1E293B] text-slate-400"}`}>{s.replace("USDT", "")}</button>))}</div>}>
            <OfContext symbol={sym} signal={sel} />
          </Panel>
          <Panel testId="of-trades-panel" title={data.live.mode === "live" ? "Posiciones y operaciones (REAL · Bybit)" : "Posiciones y operaciones (paper)"} icon={Activity} className="lg:col-span-12" bodyClass="p-3" delay={140}>
            <OfTrades positions={data.positions} orders={data.orders} trades={data.trades} onClose={(id) => call(() => api.post(`/of/positions/${id}/close`), "Posición cerrada")} />
          </Panel>
          <Panel testId="of-registry-panel" title="Setups validados" icon={ListChecks} className="lg:col-span-5" bodyClass="p-3" delay={180}>
            <OfRegistry reg={data.registry} revalidating={data.revalidating} onRevalidate={() => call(() => api.post("/of/revalidate"), "Walk-forward en marcha (unos minutos)")} />
          </Panel>
          <Panel testId="of-readiness-panel" title="Paso a subcuenta Bybit" icon={BadgeCheck} className="lg:col-span-4" bodyClass="p-3" delay={220}>
            <OfReadiness rd={data.readiness} />
            <OfLive live={data.live} paperReady={data.readiness.ready} onChange={refresh} />
          </Panel>
          <Panel testId="of-settings-panel" title="Ajustes" icon={Settings2} className="lg:col-span-3" bodyClass="p-3" delay={260}>
            <OfSettings settings={data.settings} onSave={(b) => call(() => api.put("/of/settings", b), "Ajustes guardados")} />
          </Panel>
        </div>
      </div>
    </div>
  );
}
