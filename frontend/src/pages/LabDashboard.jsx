import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { FlaskConical, Layers, Loader2, Sparkles } from "lucide-react";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { http, errMsg, setApiBase } from "@/lib/api";
import { usePolling } from "@/hooks/usePolling";
import Header from "@/components/bot/Header";
import KpiStrip from "@/components/bot/KpiStrip";
import Watchlist from "@/components/bot/Watchlist";
import PriceChart from "@/components/bot/PriceChart";
import PositionsTable from "@/components/bot/PositionsTable";
import TradeHistory from "@/components/bot/TradeHistory";
import Backtest from "@/components/bot/Backtest";
import Performance from "@/components/bot/Performance";
import AiSignals from "@/components/bot/AiSignals";
import SettingsPanel from "@/components/bot/SettingsPanel";
import Terminal from "@/components/bot/Terminal";
import { Panel } from "@/components/bot/Panel";
import LabLiveSettings from "@/components/bot/LabLiveSettings";
import LabExchangePanel from "@/components/bot/LabExchangePanel";

const MANUAL_BOTS = ["cripto2"];  // manual BUY / SELL from the chart, as in the main bots
const PRESET_BOTS = ["lab", "lab4h"];  // labs with a Walk-Forward 4Y preset
const TAB_CLS = "rounded-sm px-3 py-1.5 font-mono text-[11px] uppercase tracking-wider data-[state=active]:bg-fuchsia-500 data-[state=active]:text-[#07090E]";
const titleOf = (suffix, name) => (name ? <>{name.split(" ")[0]} <span className="text-fuchsia-400">{name.split(" ").slice(1).join(" ")}</span></> : <>Bybit <span className="text-fuchsia-400">Lab{suffix}</span></>);
const brandOf = (suffix, name) => ({
  title: titleOf(suffix, name),
  subtitle: (s) => `Investigación de estrategias · ${s.live_capable ? (s.mode === "REAL" ? "REAL · subcuenta propia" : "paper · puede pasar a REAL") : "solo paper"} · test cruce EMA 9/21`,
  icon: FlaskConical,
  liveLabel: (s) => `Modo REAL · Bybit ${s.env}`,
  dataLabel: (s) => (s.provider === "bitget" ? "Datos: Bitget (espejo)" : "Datos: Bybit"),
  dataTooltip: (s) => (s.live_capable ? "Comparte los precios y velas del bot de Bybit. En modo REAL envía las órdenes a su propia subcuenta de Bybit." : "Comparte los precios y velas del bot de Bybit. Este bot nunca envía órdenes reales."),
  resetHint: "Se borrarán posiciones, historial, cruces detectados y curva de equidad del laboratorio. En paper, elige abajo el capital ficticio con el que empieza la cuenta; en REAL las estadísticas empiezan desde la equidad de la subcuenta.",
});
const C2_INTRO = (s) => `Reglas de Cripto Bot 2 sobre los últimos 4 años de velas reales: entra en cada cruce nuevo EMA9/21 (sin color de vela, ADX ni confirmación), tamaño fijo de ${s.c2_size_usdt ?? 100} USDT, SL a ${s.c2_sl_r ?? 1}R (${s.risk_per_trade}% × ${s.c2_sl_r ?? 1} de la cuenta), ${s.leverage}x y comisiones 0.055%. Salidas: SL, cruce EMA9/21 en contra (tras ${s.c2_cross_delay_min ?? 0} min de espera) y EMA9 apuntando en contra (más de ${s.c2_slope_min_atr ?? 0.05}×ATR por vela). El backtest no ve dentro de la vela: entradas y salidas en vivo se aproximan al cierre de cada vela.`;
const INTRO = (s) => `Test cruce EMA 9/21 sobre los últimos 4 años de velas reales con los ajustes guardados del laboratorio (entrada confirmada, filtro ADX, cierre parcial, trailing y breakeven): ${s.risk_per_trade}% por operación, ${s.leverage}x y comisiones 0.055%.`;

export default function LabDashboard({ onLogout, bot = "lab", suffix = "", name = "" }) {
  setApiBase(bot);
  const nav = useNavigate();
  const [meta, setMeta] = useState(null);
  const [symbol, setSymbol] = useState("BTCUSDT");
  const [busy, setBusy] = useState(false);
  const [presetArmed, setPresetArmed] = useState(false);
  const [presetBusy, setPresetBusy] = useState(false);
  const [settingsKey, setSettingsKey] = useState(0);  // remounts the settings form after a preset (drops unsaved edits)
  const { data, refresh } = usePolling(() => http.get("/dashboard").then((r) => r.data), 3000);

  useEffect(() => {
    document.title = name ? `${name} · Bybit` : `Bybit Lab${suffix} · Investigación`;
    let alive = true, tries = 0, timer;
    const load = () => http.get("/meta").then((r) => {
      if (!alive) return;
      setMeta(r.data);
      if (tries >= 3) toast.success("Configuración cargada");
    }).catch(() => {
      if (!alive) return;
      tries += 1;  // the backend may be restarting (update, deploy): keep retrying instead of leaving the panel without its lists
      if (tries === 3) toast.error("No se pudo cargar la configuración · reintentando cada 3 s");
      timer = setTimeout(load, 3000);
    });
    load();
    return () => { alive = false; clearTimeout(timer); };
  }, [suffix, name]);

  const pairs = data?.settings.ema_test_symbols;
  useEffect(() => {
    if (pairs?.length && !pairs.includes(symbol)) setSymbol(pairs[0]);
  }, [pairs, symbol]);

  const act = async (fn, okMsg) => {
    try {
      await fn();
      if (okMsg) toast.success(okMsg);
      await refresh();
      return true;
    } catch (e) {
      toast.error(errMsg(e));
      return false;
    }
  };

  if (!data) {
    return (
      <div data-testid="dashboard-loading" className="flex min-h-screen items-center justify-center gap-3 font-mono text-sm text-slate-400">
        <Loader2 className="h-4 w-4 animate-spin text-fuchsia-400" /> Conectando con el laboratorio...
      </div>
    );
  }

  const toggleBot = async () => {
    setBusy(true);
    const running = data.status.running;
    await act(() => http.post(running ? "/bot/stop" : "/bot/start"), running ? "Laboratorio detenido" : `Laboratorio iniciado · ${data.status.mode === "REAL" ? "REAL en Bybit" : "paper"} 24/7`);
    setBusy(false);
  };
  const applyPreset = async () => {
    if (!presetArmed) {  // two clicks: it overwrites the saved settings
      setPresetArmed(true);
      setTimeout(() => setPresetArmed(false), 5000);
      return;
    }
    setPresetArmed(false);
    setPresetBusy(true);
    if (await act(() => http.post("/preset/apply"), "Preset Walk-Forward 4Y aplicado")) setSettingsKey((k) => k + 1);
    setPresetBusy(false);
  };
  const btSettings = { ...data.settings, symbols: pairs?.length ? pairs : ["BTCUSDT"], strategy: "ema_test" };

  return (
    <div data-testid="lab-dashboard" className="app-bg grain min-h-screen">
      <Header status={data.status} busy={busy} onToggle={toggleBot} view="panel" onLogout={onLogout} onSwitchBot={() => nav("/")} bot={bot} brand={brandOf(suffix, name)} hideChat stickyMobile={false}
        onScan={() => act(() => http.post("/bot/scan"), "Escaneo solicitado")}
        resetCapital={data.account.initial_balance}
        onReset={(capital) => act(() => http.post("/account/reset", { initial_balance: capital }), `Cuenta del laboratorio reiniciada con $${capital} USDT`)} />
      <main className="mx-auto max-w-[1920px] space-y-4 p-4 md:p-6">
        <div data-testid="lab-banner" className="rounded-md border border-fuchsia-500/30 bg-fuchsia-500/[0.07] px-4 py-2 text-[12px] text-fuchsia-100">
          {data.status.live_capable
            ? <>Clon de Bybit para investigar: opera únicamente el <b>Test cruce EMA 9/21</b>, con su propia cuenta, historial y ajustes. No usa IA, noticias ni reglas aprendidas. Puede pasar a modo REAL con su <b>propia subcuenta de Bybit</b> (abajo, «Bybit · cuenta real»).{data.status.mode === "REAL" && <b className="text-rose-300"> Ahora mismo opera con dinero real.</b>}</>
            : <>Clon de Bybit solo para investigar: opera únicamente el <b>Test cruce EMA 9/21</b> en paper, con su propia cuenta, historial y ajustes. No usa IA, noticias ni reglas aprendidas y no puede pasar a modo REAL.</>}
        </div>
        <KpiStrip account={data.account} />
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <Watchlist items={data.watchlist} selected={symbol} onSelect={setSymbol} />
          <PriceChart symbol={symbol} defaultTf={data.settings.timeframe}
            trade={MANUAL_BOTS.includes(bot) ? { riskPct: data.settings.risk_per_trade, equity: data.account.balance, live: data.status.mode === "REAL", currency: "USDT", onDone: refresh, settings: data.settings, noAi: true } : undefined} />
          <AiSignals rulesOnly signals={data.signals} title="Cruces detectados" emptyText="Cuando el laboratorio detecte un cruce de EMAs válido aparecerá aquí." className="lg:col-span-3" />
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 lg:items-start">
          <Panel testId="operations-panel" className="lg:col-span-12" delay={220}>
            <Tabs defaultValue="positions" className="flex h-full flex-col">
              <div className="flex items-center gap-3 border-b border-[#1E293B] px-4 py-2.5">
                <Layers className="h-4 w-4 shrink-0 text-fuchsia-400" />
                <TabsList className="h-auto w-full flex-wrap justify-start gap-1 bg-transparent p-0">
                  <TabsTrigger data-testid="tab-positions" value="positions" className={TAB_CLS}>Posiciones ({data.positions.length})</TabsTrigger>
                  <TabsTrigger data-testid="tab-history" value="history" className={TAB_CLS}>Historial</TabsTrigger>
                  <TabsTrigger data-testid="tab-backtest" value="backtest" className={TAB_CLS}>Backtest</TabsTrigger>
                  <TabsTrigger data-testid="tab-performance" value="performance" className={TAB_CLS}>Rendimiento</TabsTrigger>
                </TabsList>
              </div>
              <TabsContent value="positions" className="mt-0">
                <PositionsTable aiReview={false} maxH="md:max-h-[840px]" positions={data.positions} onClose={(id) => act(() => http.post(`/positions/${id}/close`), "Posición cerrada")}
                  onCloseAll={() => act(() => http.post("/positions/close-all"), "Todas las posiciones cerradas")} />
              </TabsContent>
              <TabsContent value="history" className="mt-0"><TradeHistory trades={data.trades} maxH="max-h-none md:max-h-[840px]" /></TabsContent>
              <TabsContent value="backtest" className="mt-0"><Backtest meta={meta} settings={btSettings} intro={meta?.simple_cross ? C2_INTRO : INTRO} /></TabsContent>
              <TabsContent value="performance" className="mt-0">
                <Performance tradeCount={data.account.total_trades} settings={data.settings} strategyKeys={[]} onSave={() => {}} />
              </TabsContent>
            </Tabs>
          </Panel>
        </div>
        {PRESET_BOTS.includes(bot) && (
          <div data-testid="lab-wf-preset-bar" className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-emerald-500/30 bg-emerald-500/[0.06] px-4 py-2.5">
            <p className="min-w-[220px] flex-1 text-[12px] text-emerald-100">
              <b>Preset Walk-Forward 4Y</b> · {bot === "lab" ? "1H · lunes a viernes · Londres + Nueva York · 10 pares" : "4H · 7 días · Londres + Nueva York · 11 pares"} · 1% de riesgo · 5x, con parámetros propios por par.
              Al aplicarlo se sobrescriben los pares, las sesiones, el riesgo y los parámetros por par; el bot no se enciende ni se apaga y las posiciones abiertas no se tocan.
            </p>
            <button data-testid="lab-apply-wf-preset-button" disabled={presetBusy} onClick={applyPreset}
              className={`inline-flex items-center gap-2 rounded-sm border px-3 py-1.5 font-mono text-[11px] uppercase tracking-wider transition-colors disabled:opacity-50 ${presetArmed ? "border-amber-400 bg-amber-500/20 text-amber-100" : "border-emerald-400/60 bg-emerald-500/10 text-emerald-100 hover:bg-emerald-500/20"}`}>
              {presetBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
              {presetArmed ? "Pulsa otra vez para confirmar" : "Aplicar preset Walk-Forward 4Y"}
            </button>
          </div>
        )}
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 lg:items-start">
          <SettingsPanel key={settingsKey} testOnly settings={data.settings} meta={meta} extraToggles={[{ k: "weekdays_only", label: "Operar solo de Lunes a Viernes", hint: "No abre entradas nuevas en sábado ni domingo (UTC), además del filtro de sesiones. Las posiciones abiertas se siguen gestionando y cerrando 24/7." }]} extraChips={[{ k: "sessions_allowed", label: "Sesiones para abrir posiciones", emptyLabel: "ninguna", options: meta?.session_list || [], hint: "El laboratorio solo abre nuevas operaciones del cruce EMA mientras alguna de las sesiones marcadas está abierta (Sídney, Tokio, Londres, Nueva York; horario de cada ciudad). Todas activadas = opera las 24 h. Sin ninguna marcada no abre operaciones. Las posiciones abiertas se gestionan igual en cualquier momento." }]} hide={["scan_interval_sec", "followup_scans", "followup_every_min", "max_positions", "ai_min_confidence", "min_rr", "ai_enabled", "ai_funnel_enabled", "breakeven_enabled", "trailing_enabled", "htf_filter"]}
            onSave={(body) => act(() => http.put("/settings", body), "Ajustes del laboratorio guardados")} />
          <Terminal logs={data.logs} onClear={() => act(() => http.delete("/logs"))} />
        </div>
        {data.status.live_capable && <LabExchangePanel />}
        {data.status.live_capable && <LabLiveSettings refresh={refresh} />}
        <p className="pb-4 pt-2 font-mono text-[10px] uppercase tracking-wider text-slate-600">{data.status.mode === "REAL" ? "Operando con dinero real" : "Simulación con precios reales"} · No es asesoría financiera</p>
      </main>
    </div>
  );
}
