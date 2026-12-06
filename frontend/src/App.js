import { useEffect, useState } from "react";
import { BrowserRouter, Routes, Route, Navigate, useNavigate } from "react-router-dom";
import "@/App.css";
import { Toaster, toast } from "sonner";
import { Layers, Loader2 } from "lucide-react";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { http, errMsg, getToken, setToken, setApiBase, fmtTime } from "@/lib/api";
import BotSelector from "@/pages/BotSelector";
import OrderFlowPage from "@/pages/OrderFlowPage";
import FxDashboard from "@/fx/FxDashboard";
import { usePolling } from "@/hooks/usePolling";
import Header from "@/components/bot/Header";
import Login from "@/components/bot/Login";
import AdminSettings from "@/components/bot/AdminSettings";
import Documentation from "@/components/docs/Documentation";
import VpsInstall from "@/components/deploy/VpsInstall";
import KpiStrip from "@/components/bot/KpiStrip";
import Watchlist from "@/components/bot/Watchlist";
import PriceChart from "@/components/bot/PriceChart";
import BotPanel from "@/components/bot/BotPanel";
import PositionsTable from "@/components/bot/PositionsTable";
import TradeHistory from "@/components/bot/TradeHistory";
import Performance from "@/components/bot/Performance";
import PairRanking from "@/components/bot/performance/PairRanking";
import GrowthPlan from "@/components/bot/GrowthPlan";
import GuardStrip, { useGuard } from "@/components/bot/GuardStrip";
import RedCalendar from "@/components/bot/RedCalendar";
import AiSignals from "@/components/bot/AiSignals";
import EvolutionPanel from "@/components/bot/EvolutionPanel";
import { AiHealthBanner } from "@/components/bot/AiHealthBanner";
import SettingsPanel from "@/components/bot/SettingsPanel";
import Terminal from "@/components/bot/Terminal";
import { Panel } from "@/components/bot/Panel";

const TAB_CLS = "rounded-sm px-3 py-1.5 font-mono text-[11px] uppercase tracking-wider data-[state=active]:bg-amber-500 data-[state=active]:text-[#07090E]";

function Dashboard({ onLogout }) {
  setApiBase("");
  const nav = useNavigate();
  const [meta, setMeta] = useState(null);
  const [symbol, setSymbol] = useState("BTCUSDT");
  const [busy, setBusy] = useState(false);
  const [view, setView] = useState("panel");
  const { data, refresh } = usePolling(() => http.get("/dashboard").then((r) => r.data), 3000);
  const { data: guard, refresh: refreshGuard } = useGuard();

  useEffect(() => {
    document.title = "Bybit AI Trader · Panel de control";
    http.get("/meta").then((r) => setMeta(r.data)).catch(() => toast.error("No se pudo cargar la configuración"));
  }, []);

  const symbols = data?.settings.symbols;
  useEffect(() => {
    if (symbols?.length && !symbols.includes(symbol)) setSymbol(symbols[0]);
  }, [symbols, symbol]);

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
        <Loader2 className="h-4 w-4 animate-spin text-amber-400" /> Conectando con el motor de trading...
      </div>
    );
  }

  const toggleBot = async () => {
    setBusy(true);
    const running = data.status.running;
    await act(() => http.post(running ? "/bot/stop" : "/bot/start"), running ? "Bot detenido" : "Bot iniciado · operará dentro del horario operativo");
    setBusy(false);
  };

  return (
    <div data-testid="dashboard" className="app-bg grain min-h-screen">
      <Header status={data.status} busy={busy} onToggle={toggleBot} view={view} onLogout={onLogout} onSwitchBot={() => nav("/")} bot="crypto" onRefresh={refresh}
        onSettings={() => setView((v) => (v === "settings" ? "panel" : "settings"))}
        onDocs={() => setView((v) => (v === "docs" ? "panel" : "docs"))}
        onDeploy={() => setView((v) => (v === "deploy" ? "panel" : "deploy"))}
        onScan={() => act(() => http.post("/bot/scan"), "Ciclo del embudo solicitado")}
        onReset={() => act(() => http.post("/account/reset", {}), "Cuenta paper reiniciada")} />
      {view === "deploy" ? (
        <main className="mx-auto max-w-[1920px] p-4 md:p-6"><VpsInstall onBack={() => setView("panel")} /></main>
      ) : view === "docs" ? (
        <main className="mx-auto max-w-[1920px] p-4 md:p-6"><Documentation bot="crypto" onBack={() => setView("panel")} /></main>
      ) : view === "settings" ? (
        <main className="mx-auto max-w-[1920px] p-4 md:p-6"><AdminSettings account={data.account} refresh={refresh} /></main>
      ) : (
      <main className="mx-auto max-w-[1920px] space-y-4 p-4 md:p-6">
        <AiHealthBanner ai={data.status.ai} />
        {(data.status.exchange_error || data.status.broker_health?.ok === false) && (
          <div data-testid="exchange-error-banner" className="rounded-md border border-rose-500/40 bg-rose-500/10 px-4 py-2 font-mono text-[11px] text-rose-200">
            {data.status.broker_health?.down_since
              ? <>Bybit sin respuesta desde las {fmtTime(data.status.broker_health.down_since)} ({data.status.broker_health.down_sec < 60 ? `${data.status.broker_health.down_sec} s` : `${Math.round(data.status.broker_health.down_sec / 60)} min`}) · {data.status.broker_health.error} · el bot no abrirá nuevas operaciones hasta reconectar{data.status.broker_health.alerted ? " · aviso enviado por Telegram" : ""}</>
              : <>Bybit sin respuesta: {data.status.exchange_error} · mostrando los últimos datos locales</>}
          </div>
        )}
        <GuardStrip guard={guard} />
        <KpiStrip account={data.account} />
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <Watchlist items={data.watchlist} selected={symbol} onSelect={setSymbol} />
          <PriceChart symbol={symbol} defaultTf={data.settings.timeframe}
            trade={{ settings: data.settings, riskPct: data.settings.risk_per_trade, equity: data.account.equity, live: data.status.mode === "REAL", currency: "USDT", merge: true, onDone: refresh }} />
          <BotPanel mtf settings={data.settings} meta={meta} account={data.account} equity={data.equity} />
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 lg:items-start">
          <Panel testId="operations-panel" className="lg:col-span-12" delay={220}>
            <Tabs defaultValue="positions" className="flex h-full flex-col">
              <div className="flex items-center gap-3 border-b border-[#1E293B] px-4 py-2.5">
                <Layers className="h-4 w-4 shrink-0 text-amber-400" />
                <TabsList className="h-auto w-full justify-start gap-1 overflow-x-auto bg-transparent p-0 [scrollbar-width:none]">
                  <TabsTrigger data-testid="tab-positions" value="positions" className={TAB_CLS}>Posiciones ({data.positions.length})</TabsTrigger>
                  <TabsTrigger data-testid="tab-history" value="history" className={TAB_CLS}>Historial</TabsTrigger>
                  <TabsTrigger data-testid="tab-performance" value="performance" className={TAB_CLS}>Rendimiento</TabsTrigger>
                  <TabsTrigger data-testid="tab-pairs" value="pairs" className={TAB_CLS}>Pares 30d</TabsTrigger>
                  <TabsTrigger data-testid="tab-news" value="news" className={`${TAB_CLS} relative`}>
                    Eventos rojos
                    {Object.keys(guard?.blocked || {}).length > 0 && (
                      <span data-testid="tab-news-alert" className="pulse-dot absolute -right-1 -top-1 bg-rose-400" />
                    )}
                  </TabsTrigger>
                  <TabsTrigger data-testid="tab-plan" value="plan" className={`${TAB_CLS} relative`}>
                    Plan de crecimiento
                    {(data.checkin?.ready_to_advance || data.checkin?.warnings?.length > 0) && (
                      <span data-testid="tab-plan-alert" className={`pulse-dot absolute -right-1 -top-1 ${data.checkin.ready_to_advance ? "bg-emerald-400" : "bg-rose-400"}`} />
                    )}
                  </TabsTrigger>
                  <TabsTrigger data-testid="tab-evolution" value="evolution" className={TAB_CLS}>Evolución</TabsTrigger>
                </TabsList>
              </div>
              <TabsContent value="evolution" className="mt-0"><EvolutionPanel /></TabsContent>
              <TabsContent value="positions" className="mt-0">
                <PositionsTable chart={{ tf: data.settings.timeframe }} settings={data.settings} onChanged={refresh} positions={data.positions} onClose={(id) => act(() => http.post(`/positions/${id}/close`), "Posición cerrada")}
                  onCloseAll={() => act(() => http.post("/positions/close-all"), "Cierre de emergencia ejecutado")} />
              </TabsContent>
              <TabsContent value="history" className="mt-0"><TradeHistory trades={data.trades} chart={{ tf: data.settings.timeframe }} /></TabsContent>
              <TabsContent value="performance" className="mt-0">
                <Performance tradeCount={data.account.total_trades} settings={data.settings} onSave={(body) => act(() => http.put("/settings", body), "Configuración actualizada")} />
              </TabsContent>
              <TabsContent value="pairs" className="mt-0">
                <PairRanking tradeCount={data.account.total_trades} settings={data.settings} refresh={refresh} onSave={(body) => act(() => http.put("/settings", body), "Pares actualizados")} />
              </TabsContent>
              <TabsContent value="news" className="mt-0"><RedCalendar guard={guard} onRefresh={refreshGuard} /></TabsContent>
              <TabsContent value="plan" className="mt-0">
                <GrowthPlan account={data.account} settings={data.settings} checkin={data.checkin} refresh={refresh}
                  onSave={(body) => act(() => http.put("/settings", body), "Plan actualizado")} />
              </TabsContent>
            </Tabs>
          </Panel>
          <AiSignals signals={data.signals} ai={data.status.ai} usage={data.status.ai_usage} minConfidence={data.settings.ai_min_confidence} title="Decisiones del embudo IA" className="lg:col-span-12" wide
            emptyText="Aquí aparece cada análisis del modelo potente (BUY, SELL o PASS) con su porcentaje de confianza: las BUY / SELL que superan el umbral se ejecutan y el resto se sigue como sombra." />
        </div>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <SettingsPanel settings={data.settings} meta={meta}
            extraSelects={[{ k: "entry_order_type", label: "Tipo de orden de entrada", options: ["maker", "market"],
              render: (o) => (o === "maker" ? "Límite maker (comisión 0,02 %)" : "A mercado (comisión 0,055 %)"),
              hint: "Maker: orden límite post-only que espera las velas indicadas abajo; si no se llena, la entrada se descarta. Mercado: entra al instante al precio actual, con más comisión y deslizamiento." }]}
            extraNums={[{ k: "maker_wait_bars", label: "Espera orden maker (velas)", min: 1, max: 3, step: 1 },
              { k: "max_same_side_positions", label: "Máx. posiciones mismo lado", min: 1, max: 5, step: 1 },
              { k: "be_start_r", label: "Breakeven a (R)", min: 0.5, max: 3, step: 0.25 }, { k: "trail_start_r", label: "Trailing desde (R)", min: 0.5, max: 3, step: 0.25 },
              { k: "trail_atr_mult", label: "Distancia trailing (ATR)", min: 0.5, max: 3, step: 0.25 }, { k: "partial_tp_r", label: "Cierre parcial a (R)", min: 0.5, max: 3, step: 0.25 },
              { k: "partial_tp_pct", label: "Cierre parcial (%)", min: 25, max: 75, step: 5 }]}
            extraToggles={[{ k: "rules_auto_learn", label: "Aprendizaje automático", hint: "La IA analiza cada operación cerrada: de las pérdidas evitables guarda una regla nueva que el modelo potente aplicará, y apaga las reglas que habrían bloqueado 3 operaciones ganadoras. Gasta saldo de IA por operación cerrada" },
              { k: "partial_tp_enabled", label: "Cierre parcial de beneficios", hint: "Cierra una parte al alcanzar el nivel en R y deja correr el resto con trailing" }]}
            onSave={(body) => act(() => http.put("/settings", body), "Configuración guardada")} />
          <Terminal logs={data.logs} onClear={() => act(() => http.delete("/logs"))} />
        </div>
        <p className="pb-4 pt-2 font-mono text-[10px] uppercase tracking-wider text-slate-600">
          Simulación con precios reales · No es asesoría financiera · El trading con apalancamiento implica alto riesgo
        </p>
      </main>
      )}
    </div>
  );
}

export default function App() {
  const [authed, setAuthed] = useState(() => !!getToken());
  useEffect(() => {
    const onLogout = () => { setAuthed(false); toast.error("Sesión cerrada · vuelve a introducir la clave"); };
    window.addEventListener("auth:logout", onLogout);
    return () => window.removeEventListener("auth:logout", onLogout);
  }, []);
  const logout = () => { setToken(null); setAuthed(false); };
  return (
    <BrowserRouter>
      {authed ? (
        <Routes>
          <Route path="/" element={<BotSelector onLogout={logout} />} />
          <Route path="/bybit" element={<Dashboard onLogout={logout} />} />
          <Route path="/hotforex" element={<FxDashboard onLogout={logout} bot="fx" />} />
          <Route path="/pepperstone" element={<FxDashboard onLogout={logout} bot="pepper" />} />
          <Route path="/orderflow" element={<OrderFlowPage />} />
          <Route path="/hotforex-v2" element={<FxDashboard onLogout={logout} bot="fx2" />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      ) : <Login onLogin={() => setAuthed(true)} />}
      <Toaster theme="dark" position="bottom-right" toastOptions={{ style: { background: "#0D111A", border: "1px solid #1E293B", fontFamily: "Outfit" } }} />
    </BrowserRouter>
  );
}
