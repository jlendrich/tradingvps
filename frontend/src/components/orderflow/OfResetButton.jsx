import { useState } from "react";
import { RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger,
} from "@/components/ui/alert-dialog";

const PRESETS = [1000, 5000, 10000, 50000];
const MIN = 100, MAX = 1000000;

/** «Reiniciar bot»: asks for the paper starting balance, then resets the account (history archived, open orders and positions cancelled). */
export default function OfResetButton({ current, onReset }) {
  const [amount, setAmount] = useState(String(current || 10000));
  const n = Number(amount);
  const ok = Number.isFinite(n) && n >= MIN && n <= MAX;
  return (
    <AlertDialog onOpenChange={(o) => o && setAmount(String(current || 10000))}>
      <AlertDialogTrigger asChild>
        <Button data-testid="of-reset-btn" variant="outline" className="h-9 rounded-sm border-[#1E293B] bg-transparent font-mono text-[11px] uppercase tracking-wider hover:bg-[#111827]">
          <RotateCcw className="mr-1.5 h-3.5 w-3.5" />Reiniciar bot
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent data-testid="of-reset-dialog" className="border-[#1E293B] bg-[#0D111A]">
        <AlertDialogHeader>
          <AlertDialogTitle className="font-display">¿Con cuánto dinero ficticio reinicias la cuenta paper?</AlertDialogTitle>
          <AlertDialogDescription>Se cancelan las órdenes y posiciones abiertas y el historial se archiva: el panel y el checklist de la subcuenta empiezan de cero. Los setups validados y los ajustes se mantienen.</AlertDialogDescription>
        </AlertDialogHeader>
        <div className="space-y-2">
          <div className="flex items-center gap-2">
            <Input data-testid="of-reset-amount" type="number" min={MIN} max={MAX} step="100" value={amount} onChange={(e) => setAmount(e.target.value)}
              className="h-9 border-[#1E293B] bg-[#07090E] font-mono" />
            <span className="font-mono text-xs text-slate-400">USDT</span>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {PRESETS.map((p) => (
              <button key={p} data-testid={`of-reset-preset-${p}`} onClick={() => setAmount(String(p))}
                className={`rounded-sm border px-2.5 py-1 font-mono text-[11px] transition-colors duration-200 ${n === p ? "border-cyan-500/60 bg-cyan-500/15 text-cyan-200" : "border-[#1E293B] text-slate-400 hover:border-slate-600"}`}>
                {p.toLocaleString("es")}
              </button>
            ))}
          </div>
          {!ok && <p data-testid="of-reset-error" className="text-[11px] text-rose-300">Entre {MIN.toLocaleString("es")} y {MAX.toLocaleString("es")} USDT.</p>}
        </div>
        <AlertDialogFooter>
          <AlertDialogCancel data-testid="of-reset-cancel">Cancelar</AlertDialogCancel>
          <AlertDialogAction data-testid="of-reset-confirm" disabled={!ok} onClick={() => onReset(n)} className="bg-rose-500 text-white hover:bg-rose-600">Reiniciar con {ok ? n.toLocaleString("es") : "—"} USDT</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
