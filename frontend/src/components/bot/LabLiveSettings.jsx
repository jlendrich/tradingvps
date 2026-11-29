import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { http, errMsg, fmtUsd, fmtDateTime } from "@/lib/api";
import BybitSection from "@/components/bot/admin/BybitSection";
import LiveModeSection from "@/components/bot/admin/LiveModeSection";

const LAB_LIVE_LABELS = {
  exchange: "Bybit",
  liveDesc: (d) => <>El laboratorio opera con dinero real en su subcuenta de Bybit <span className="text-slate-200">{d.env}</span> desde {fmtDateTime(d.live_since)}. Cada orden lleva su SL de seguridad en el exchange; el cierre parcial, el trailing y el breakeven se ejecutan en Bybit.</>,
  paperDesc: () => <>Guarda las claves de la <span className="text-slate-200">subcuenta de Bybit del laboratorio</span> (distinta de la del Bybit principal), pruébalas y, con el laboratorio detenido y sin posiciones, pasa a real.</>,
  dialogDesc: (d) => <>El laboratorio enviará órdenes reales a su subcuenta de Bybit <b className="text-slate-200">{d.env}</b> con una equidad verificada de <b className="text-slate-200">{fmtUsd(d.verified_equity || 0)}</b>, con el riesgo, apalancamiento y salidas de sus ajustes actuales.</>,
  resetLabel: "Reiniciar estadísticas del laboratorio con la equidad real de la subcuenta",
};

/** Bybit Lab (1h): its own Bybit sub-account connection + paper ⇄ REAL switch (same sections as the main Bybit bot). */
export default function LabLiveSettings({ refresh }) {
  const [config, setConfig] = useState(null);
  const load = useCallback(() => http.get("/config").then((r) => setConfig(r.data)).catch((e) => toast.error(errMsg(e))), []);
  useEffect(() => { load(); }, [load]);
  const save = async (body, okMsg = "Ajustes guardados") => {
    try {
      const { data } = await http.put("/config", body);
      setConfig(data);
      if (Object.keys(body).length) toast.success(okMsg);
      refresh?.();
      return true;
    } catch (e) {
      toast.error(errMsg(e));
      return false;
    }
  };
  if (!config) return null;
  return (
    <div data-testid="lab-live-settings" className="grid grid-cols-1 items-start gap-4 xl:grid-cols-2">
      <BybitSection config={config} onSave={save} />
      <LiveModeSection config={config} refresh={() => { load(); refresh?.(); }} labels={LAB_LIVE_LABELS} />
    </div>
  );
}
