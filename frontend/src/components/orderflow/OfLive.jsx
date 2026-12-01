import { useState } from "react";
import { toast } from "sonner";
import { CheckCircle2, Circle, PlugZap } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { api, fmtDateTime, fmtUsd } from "@/lib/api";

const ENVS = [{ id: "mainnet", label: "Real" }, { id: "demo", label: "Demo" }, { id: "testnet", label: "Testnet" }];
const chip = (on) => `rounded-sm border px-2.5 py-1 font-mono text-[11px] transition-colors duration-200 ${on ? "border-cyan-500/60 bg-cyan-500/15 text-cyan-200" : "border-[#1E293B] text-slate-400 hover:border-slate-600"}`;
const err = (e) => toast.error(e.response?.data?.detail || "Error");

function GoLiveDialog({ open, onOpenChange, onDone, paperReady }) {
  const [word, setWord] = useState("");
  const go = async () => {
    try { await api.post("/of/mode", { mode: "live", confirm: word }); toast.success("Modo REAL activado"); onOpenChange(false); onDone(); } catch (e) { err(e); }
  };
  return (
    <AlertDialog open={open} onOpenChange={(o) => { setWord(""); onOpenChange(o); }}>
      <AlertDialogContent data-testid="of-golive-dialog" className="border-[#1E293B] bg-[#0B0F17] text-slate-200">
        <AlertDialogHeader>
          <AlertDialogTitle>Pasar el bot a la subcuenta real de Bybit</AlertDialogTitle>
          <AlertDialogDescription className="text-slate-400">
            Las próximas señales aprobadas por la IA enviarán órdenes límite reales con stop y objetivo en Bybit. {!paperReady && <span data-testid="of-golive-paper-warning" className="text-amber-300">Aún no cumples todos los criterios de paper: hazlo solo si aceptas ese riesgo. </span>}Escribe REAL para confirmar.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <Input data-testid="of-golive-input" value={word} onChange={(e) => setWord(e.target.value)} placeholder="REAL" className="border-[#1E293B] bg-[#07090E] font-mono" />
        <AlertDialogFooter>
          <AlertDialogCancel data-testid="of-golive-cancel" className="border-[#1E293B] bg-transparent">Cancelar</AlertDialogCancel>
          <Button data-testid="of-golive-confirm" disabled={word.trim().toUpperCase() !== "REAL"} onClick={go} className="bg-rose-500 hover:bg-rose-400">Activar REAL</Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

function Check({ c }) {
  return (
    <div data-testid={`of-live-check-${c.id}`} className="flex items-center gap-2 text-[12px] text-slate-300">
      {c.ok ? <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" /> : <Circle className="h-3.5 w-3.5 text-slate-600" />}{c.label}
    </div>
  );
}

/** Bot's own Bybit sub-account: environment, connection test, hard gates and the paper ↔ REAL switch. */
export default function OfLive({ live, paperReady, onChange }) {
  const [env, setEnv] = useState(live.env);
  const [busy, setBusy] = useState(false);
  const [dlg, setDlg] = useState(false);
  const isLive = live.mode === "live";
  const test = async () => {
    setBusy(true);
    try { const { data } = await api.post("/of/live/test", { env }); toast.success(`Conexión correcta · equidad ${fmtUsd(data.wallet.equity)}`); onChange(); } catch (e) { err(e); onChange(); }
    setBusy(false);
  };
  const toPaper = async () => {
    try { await api.post("/of/mode", { mode: "paper" }); toast.success("De vuelta a paper"); onChange(); } catch (e) { err(e); }
  };
  return (
    <div data-testid="of-live" className="space-y-2.5 border-t border-[#1E293B] pt-3">
      <p className="font-mono text-[10px] uppercase tracking-wider text-slate-500">Subcuenta Bybit</p>
      <div className="flex flex-wrap gap-1.5">
        {ENVS.map((e) => <button key={e.id} data-testid={`of-live-env-${e.id}`} disabled={isLive} onClick={() => setEnv(e.id)} className={chip(env === e.id)}>{e.label}</button>)}
      </div>
      <Button data-testid="of-live-test-btn" size="sm" variant="outline" disabled={busy || isLive} onClick={test} className="h-7 rounded-sm border-[#1E293B] font-mono text-[10px] uppercase">
        <PlugZap className="mr-1 h-3 w-3" />{busy ? "Probando…" : "Probar conexión"}
      </Button>
      {live.verified_at && <p data-testid="of-live-verified" className="font-mono text-[10px] text-emerald-300">Verificada {fmtDateTime(live.verified_at)} · {fmtUsd(live.verified_equity)}</p>}
      {live.error && <p data-testid="of-live-error" className="font-mono text-[10px] text-rose-300">{live.error}</p>}
      <div className="space-y-1">{live.checks.map((c) => <Check key={c.id} c={c} />)}</div>
      {isLive ? (
        <Button data-testid="of-live-paper-btn" size="sm" disabled={!live.can_go_paper} onClick={toPaper} className="h-8 w-full rounded-sm bg-slate-700 font-mono text-[11px] uppercase hover:bg-slate-600">Volver a paper</Button>
      ) : (
        <Button data-testid="of-live-golive-btn" size="sm" disabled={!live.can_go_live} onClick={() => setDlg(true)} className="h-8 w-full rounded-sm bg-rose-500 font-mono text-[11px] font-bold uppercase hover:bg-rose-400">Pasar a modo REAL</Button>
      )}
      {!live.checks[0].ok && <p data-testid="of-live-keys-hint" className="text-[10px] text-slate-600">Crea en Bybit una subcuenta con una clave API solo de trading (sin retiros) y cárgala como {live.keys.join(" y ")}.</p>}
      <GoLiveDialog open={dlg} onOpenChange={setDlg} onDone={onChange} paperReady={paperReady} />
    </div>
  );
}
