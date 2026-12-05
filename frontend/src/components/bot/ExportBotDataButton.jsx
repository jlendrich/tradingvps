import { useState } from "react";
import { Download, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { http, errMsg } from "@/lib/api";

const FILE_KEY = { crypto: "bybit", fx: "hotforex", pepper: "pepperstone" };
const pad = (n) => String(n).padStart(2, "0");
const stamp = (d = new Date()) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}_${pad(d.getHours())}-${pad(d.getMinutes())}`;

/** Downloads every piece of data of the active bot (GET /export-all) as readable JSON. */
export function ExportBotDataButton({ bot = "crypto" }) {
  const [busy, setBusy] = useState(false);
  const run = async () => {
    setBusy(true);
    try {
      const { data } = await http.get("/export-all", { timeout: 120000 });
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json;charset=utf-8" }));
      const a = Object.assign(document.createElement("a"), { href: url, download: `datos_${FILE_KEY[bot] || bot}_${stamp()}.json` });
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast.success("Datos del bot descargados");
    } catch (e) {
      toast.error(errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Button data-testid="export-bot-data-button" variant="outline" size="sm" onClick={run} disabled={busy}
      className="h-8 border-[#1E293B] bg-transparent font-mono text-[11px] uppercase tracking-wider hover:bg-[#111827]">
      {busy ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <Download className="mr-1.5 h-3.5 w-3.5" />} Descargar datos
    </Button>
  );
}
