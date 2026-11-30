import { createContext, useContext } from "react";
import { Landmark, Flame, Crosshair } from "lucide-react";
import { dataLabel, dataTooltip } from "./feedLabels";

// Branding of the two MetaTrader bots that share the FX dashboard. `bot` = "fx" (HotForex) | "pepper" (Pepperstone).
const liveLabel = (bk) => (status) => `Modo REAL · ${bk}${/demo/i.test(status.env || "") ? "" : " Live"}`;
const resetHint = (bk) => `Se borrarán posiciones, historial, señales, operaciones de noticias y curva de equidad. En paper el balance vuelve al capital inicial configurado (por defecto $500); en REAL las estadísticas parten de la equidad actual de ${bk}.`;

export const BRANDS = {
  fx: {
    bot: "fx", path: "/hotforex", api: "/api/fx", name: "HotForex AI Trading", short: "HotForex", broker: "HFM", brokerLong: "HotForex", accent: "sky",
    accentText: "text-sky-400", chip: "border-sky-500/40 bg-sky-500/10 text-sky-300", spinner: "text-sky-400",
    costsNote: "spread HFM como único coste", icon: Landmark,
    header: { title: <>HotForex <span className="text-sky-400">AI</span> Trading</>, subtitle: (s) => `Forex · Metales · ${s.ai?.label || "IA"}`, icon: Landmark,
      liveLabel: liveLabel("HFM"), dataLabel: dataLabel("HFM"), dataTooltip: dataTooltip("HFM"), resetHint: resetHint("HFM") },
  },
  pepper: {
    bot: "pepper", path: "/pepperstone", api: "/api/pepper", name: "Pepperstone AI trading", short: "Pepperstone", broker: "Pepperstone", brokerLong: "Pepperstone", accent: "teal", lab: true,
    accentText: "text-teal-300", chip: "border-teal-500/40 bg-teal-500/10 text-teal-300", spinner: "text-teal-300",
    costsNote: "spread y comisión según tu tipo de cuenta Pepperstone (Razor o Standard)", icon: Flame,
    header: { title: <>Pepperstone <span className="text-teal-300">AI</span> trading</>, subtitle: (s) => `Forex · Metales · ${s.costs?.label || "Razor"} · ${s.ai?.label || "IA"}`, icon: Flame,
      liveLabel: liveLabel("Pepperstone"), dataLabel: dataLabel("Pepperstone"), dataTooltip: dataTooltip("Pepperstone"), resetHint: resetHint("Pepperstone") },
  },
  fx2: {
    bot: "fx2", path: "/hotforex-v2", api: "/api/fx2", name: "Hotforex V2", short: "Hotforex V2", broker: "HFM", brokerLong: "Hotforex V2", accent: "fuchsia", v2: true,
    accentText: "text-fuchsia-300", chip: "border-fuchsia-500/40 bg-fuchsia-500/10 text-fuchsia-300", spinner: "text-fuchsia-300",
    costsNote: "spread HFM como único coste", icon: Crosshair,
    header: { title: <>Hotforex <span className="text-fuchsia-300">V2</span></>, subtitle: () => "Rupturas de sesión · Máquina del tiempo · sin IA", icon: Crosshair,
      liveLabel: liveLabel("HFM"), dataLabel: dataLabel("HFM"), dataTooltip: dataTooltip("HFM"), resetHint: resetHint("HFM") },
  },
};

export const BrandContext = createContext(BRANDS.fx);
export const useBrand = () => useContext(BrandContext);
// Human names for every bot key used by shared components (chat, backups, docs).
export const BOT_NAMES = { crypto: "Bybit", fx: "HotForex", pepper: "Pepperstone", fx2: "Hotforex V2" };
export const BROKER_NAMES = { crypto: "Bybit", fx: "HFM", pepper: "Pepperstone", fx2: "HFM" };
