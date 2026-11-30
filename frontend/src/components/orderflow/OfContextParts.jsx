import { Bar, BarChart, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

const usdM = (v) => `${(v / 1e6).toFixed(2)} M`;
const Kv = ({ k, v, cls = "text-slate-200" }) => (
  <div><p className="font-mono text-[9px] uppercase tracking-wider text-slate-500">{k}</p><p className={`num font-mono text-[12px] ${cls}`}>{v ?? "—"}</p></div>
);

/** Deribit dealer gamma per strike (calls +, puts −) with spot, zero-gamma flip and the call / put walls. */
export function OfGamma({ g }) {
  if (!g || g.error) return <p data-testid="of-gamma-error" className="text-xs text-slate-500">Gamma: {g?.error || "sin datos"}</p>;
  return (
    <div data-testid="of-gamma">
      <div className="grid grid-cols-4 gap-2">
        <Kv k="Gamma neta / 1 %" v={usdM(g.net_gex)} cls={g.net_gex > 0 ? "text-emerald-300" : "text-rose-300"} />
        <Kv k="Flip (gamma 0)" v={g.flip} /><Kv k="Muro de calls" v={g.call_wall} /><Kv k="Muro de puts" v={g.put_wall} />
      </div>
      <p className="mt-1 text-[11px] text-slate-400">Régimen {g.regime} · spot {g.spot}</p>
      {g.strikes?.length > 0 && (
        <div className="mt-2 h-36">
          <ResponsiveContainer>
            <BarChart data={g.strikes} margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
              <XAxis dataKey="strike" tick={{ fill: "#64748B", fontSize: 9 }} tickLine={false} axisLine={{ stroke: "#1E293B" }} />
              <YAxis tickFormatter={usdM} tick={{ fill: "#64748B", fontSize: 9 }} width={48} tickLine={false} axisLine={false} />
              <Tooltip contentStyle={{ background: "#0D111A", border: "1px solid #1E293B", fontSize: 11 }} formatter={(v) => usdM(v)} />
              <ReferenceLine x={g.strikes.reduce((a, s) => (Math.abs(s.strike - g.spot) < Math.abs(a - g.spot) ? s.strike : a), g.strikes[0].strike)} stroke="#F8FAFC" strokeDasharray="3 3" />
              <Bar dataKey="gex" isAnimationActive={false}>{g.strikes.map((s) => <Cell key={s.strike} fill={s.gex >= 0 ? "#2dd4bf" : "#fb7185"} />)}</Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}

/** CFTC Traders in Financial Futures (CME): net contracts and weekly change per group. */
export function OfCot({ c }) {
  if (!c || c.error) return <p data-testid="of-cot-error" className="text-xs text-slate-500">COT: {c?.error || "sin datos"}</p>;
  const rows = [["Dealers", "dealers"], ["Gestores de activos", "asset_managers"], ["Fondos apalancados", "leveraged"]];
  return (
    <div data-testid="of-cot">
      <p className="mb-1.5 font-mono text-[10px] text-slate-500">{c.market} · informe {c.latest.date} · interés abierto {c.latest.oi.toLocaleString("es")}</p>
      {rows.map(([label, k]) => (
        <div key={k} className="flex items-center justify-between border-t border-[#1E293B]/60 py-1 font-mono text-[11px]">
          <span className="text-slate-400">{label}</span>
          <span><span className={`num ${c.latest[k] >= 0 ? "text-emerald-300" : "text-rose-300"}`}>{c.latest[k].toLocaleString("es")}</span>
            <span className="ml-2 text-slate-500">({c.change[k] >= 0 ? "+" : ""}{c.change[k].toLocaleString("es")} sem.)</span></span>
        </div>
      ))}
    </div>
  );
}

/** Red calendar (USD high-impact events, next 48 h) and whether it is blocking entries right now. */
export function OfCalendar({ cal }) {
  if (!cal) return null;
  return (
    <div data-testid="of-calendar" className="space-y-1">
      {cal.blocked && <p className="text-[11px] font-semibold text-amber-300">Bloqueando entradas: {cal.blocked}</p>}
      {cal.upcoming?.length ? cal.upcoming.map((e) => (
        <div key={e.time + e.title} className="flex justify-between font-mono text-[11px]"><span className="text-slate-300">{e.country} · {e.title}</span><span className="text-slate-500">{e.ny_time} NY</span></div>
      )) : <p className="text-[11px] text-slate-500">Sin eventos rojos de USD en las próximas 48 h.</p>}
      <p className="text-[10px] text-slate-600">Bloqueo de {cal.before_min} min antes a {cal.after_min} min después de cada evento.</p>
    </div>
  );
}

/** Biggest bid / ask walls (±3 %) and the bid share of the ±1 % book. */
export function OfWalls({ book }) {
  if (!book || book.error) return <p className="text-xs text-slate-500">Libro: {book?.error || "sin datos"}</p>;
  const row = (w, cls) => <span key={w.price} className={`num mr-3 font-mono text-[11px] ${cls}`}>{Number(w.price).toPrecision(6)} · {usdM(w.usd)}</span>;
  return (
    <div data-testid="of-walls" className="space-y-1">
      <div><span className="mr-2 font-mono text-[10px] uppercase text-slate-500">Muros compra</span>{book.bid_walls.map((w) => row(w, "text-teal-300"))}</div>
      <div><span className="mr-2 font-mono text-[10px] uppercase text-slate-500">Muros venta</span>{book.ask_walls.map((w) => row(w, "text-rose-300"))}</div>
      {book.balance_1pct != null && <p className="font-mono text-[10px] text-slate-500">Compras en ±1 %: {(book.balance_1pct * 100).toFixed(0)} %</p>}
    </div>
  );
}
