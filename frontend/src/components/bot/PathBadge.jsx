const PATHS = {
  2: ["Tendencia 2:1", "Vía de tendencia: objetivo 2:1", "border-sky-400/40 text-sky-300"],
  1: ["Rango 1:1", "Vía de rango (borde del rango): objetivo 1:1, sin cierre parcial", "border-violet-400/40 text-violet-300"],
  1.3: ["Contratendencia 1.3:1", "Contratendencia con giro confirmado: objetivo 1.3:1, sin cierre parcial", "border-amber-400/40 text-amber-300"],
};

export const pathLabel = (t) => PATHS[t?.rr_target]?.[0] || "";

/** Target path of an AI-funnel trade (trend / range / counter-trend with turn); nothing for manual or older trades. */
export default function PathBadge({ t, className = "" }) {
  const path = PATHS[t?.rr_target];
  if (!path) return null;
  return (
    <span data-testid={`trade-path-${t.id}`} title={path[1]} className={`inline-block whitespace-nowrap rounded-sm border px-1 font-mono text-[9px] uppercase tracking-wider ${path[2]} ${className}`}>
      {path[0]}
    </span>
  );
}
