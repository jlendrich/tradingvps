import { useState } from "react";
import { toast } from "sonner";
import { FileDown, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { http } from "@/lib/api";

const WINDOWS = [{ v: "24", l: "24h" }, { v: "48", l: "48h" }, { v: "168", l: "7d" }];

const fileName = (cd, hours) => (/filename="([^"]+)"/.exec(cd || "") || [])[1] || `diagnostico-${hours}h.txt`;

/** Downloads the active bot's full diagnostic .txt (the shared client already points at /api, /api/fx or /api/pepper). */
export function DiagnosticButton() {
  const [hours, setHours] = useState("48");
  const [busy, setBusy] = useState(false);
  const download = async () => {
    setBusy(true);
    try {
      const res = await http.get("/diagnostic", { params: { hours }, responseType: "blob", timeout: 120000 });
      const url = URL.createObjectURL(res.data);
      const a = Object.assign(document.createElement("a"), { href: url, download: fileName(res.headers["content-disposition"], hours) });
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      toast.success("Diagnóstico descargado");
    } catch (e) {
      toast.error("No se pudo generar el diagnóstico");
    }
    setBusy(false);
  };
  return (
    <div data-testid="diagnostic-control" className="flex items-center">
      <Select value={hours} onValueChange={setHours}>
        <SelectTrigger data-testid="diagnostic-hours-select" className="h-8 w-[68px] rounded-r-none border-[#1E293B] bg-transparent font-mono text-[11px]"><SelectValue /></SelectTrigger>
        <SelectContent>
          {WINDOWS.map((w) => <SelectItem key={w.v} value={w.v} data-testid={`diagnostic-hours-${w.l}`}>{w.l}</SelectItem>)}
        </SelectContent>
      </Select>
      <Button data-testid="download-diagnostic-btn" variant="outline" size="sm" onClick={download} disabled={busy} title="Descarga un .txt con toda la telemetría del bot para auditoría"
        className="h-8 rounded-l-none border-l-0 border-[#1E293B] bg-transparent font-mono text-[11px] uppercase tracking-wider transition-colors hover:bg-[#111827]">
        {busy ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <FileDown className="mr-1.5 h-3.5 w-3.5" />}{busy ? "Generando…" : "Diagnóstico"}
      </Button>
    </div>
  );
}
