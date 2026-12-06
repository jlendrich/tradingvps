import axios from "axios";

export const BACKEND = process.env.REACT_APP_BACKEND_URL;
export const API = `${BACKEND}/api`;
const TOKEN_KEY = "bot_token";
export const getToken = () => localStorage.getItem(TOKEN_KEY);
export const setToken = (t) => (t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY));

const withAuth = (client) => {
  client.interceptors.request.use((cfg) => {
    const t = getToken();
    if (t) cfg.headers.Authorization = `Bearer ${t}`;
    return cfg;
  });
  client.interceptors.response.use(
    (r) => r,
    (err) => {
      if (err?.response?.status === 401 && !String(err.config?.url).includes("/auth/")) {
        setToken(null);
        window.dispatchEvent(new Event("auth:logout"));
      }
      return Promise.reject(err);
    },
  );
  return client;
};

// One shared client: the active bot (crypto → /api, HotForex → /api/fx, Pepperstone → /api/pepper) switches the base URL so every panel is reusable.
export const http = withAuth(axios.create({ baseURL: API, timeout: 90000 }));
export const BOT_API = { fx: "/api/fx", pepper: "/api/pepper", lab: "/api/lab", lab4h: "/api/lab4h", cripto2: "/api/cripto2" };
export const EMA_MAIN_NAME = "Cruce EMA 9 y 21 Personalizado";
let NO_TP = false;
export const noTp = () => NO_TP;  // Pepperstone and the Bybit Labs: no take profit (exit on the EMA rules), so nothing TP-related is shown
export const setApiBase = (bot) => {
  NO_TP = ["pepper", "lab", "lab4h", "cripto2"].includes(bot);
  http.defaults.baseURL = BOT_API[bot] ? `${BACKEND}${BOT_API[bot]}` : API;
  DISPLAY_TZ = null;
  MONEY = "$";
  STRATEGY_LABELS.ema_test = bot === "pepper" ? EMA_MAIN_NAME : "Test cruce EMA 9/21";  // Pepperstone: the EMA cross is the bot's only, main strategy
};
// Global features (chat, backups, VPS package) always talk to /api, whichever dashboard is open. Use relative paths ("/chat").
// (In the VPS build REACT_APP_BACKEND_URL is "" so API is relative and could not be used as an absolute URL with `http`.)
export const api = withAuth(axios.create({ baseURL: API, timeout: 90000 }));

const num = (v, d) =>
  Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });

// Money prefix of the open dashboard: "$" by default; the FX bots switch it to the real account's currency (GBP → £) once the terminal reports it.
const MONEY_SYMBOLS = { USD: "$", USDT: "$", GBP: "£", EUR: "€", JPY: "¥", AUD: "A$", CAD: "C$", NZD: "NZ$", CHF: "CHF " };
let MONEY = "$";
export const moneySymbol = (code) => (code ? MONEY_SYMBOLS[String(code).toUpperCase()] || `${String(code).toUpperCase()} ` : "$");
export const setMoney = (code) => { MONEY = moneySymbol(code); };
export const fmtUsd = (v, d = 2, code = null) => (v == null ? "—" : `${code ? moneySymbol(code) : MONEY}${num(v, d)}`);
export const fmtSignedUsd = (v, d = 2) =>
  v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "-" : ""}${MONEY}${num(Math.abs(v), d)}`;
export const fmtPct = (v, d = 2) => (v == null ? "—" : `${v > 0 ? "+" : ""}${Number(v).toFixed(d)}%`);
export const fmtPrice = (v, digits) => {
  if (v == null) return "—";
  const n = Number(v);
  const d = Number.isInteger(digits) ? digits : n >= 1000 ? 2 : n >= 10 ? 3 : n >= 1 ? 4 : 5;
  return num(n, d);
};
export const fmtQty = (v) => (v == null ? "—" : Number(v).toPrecision(4));
let DISPLAY_TZ = null;  // null = device timezone; Pepperstone sets "UTC" or "Europe/London" (BST/GMT switch automatically)
export const setDisplayTz = (tz) => { DISPLAY_TZ = tz || null; };
export const tzOpts = () => (DISPLAY_TZ ? { timeZone: DISPLAY_TZ } : {});
export const tzLabel = (date = new Date()) => (DISPLAY_TZ === "UTC" ? "UTC" : DISPLAY_TZ ? (tzOffsetSec(date.getTime() / 1000) ? "BST" : "GMT") : "");
export function tzOffsetSec(tsSec) {
  const d = new Date(tsSec * 1000);
  if (!DISPLAY_TZ) return -d.getTimezoneOffset() * 60;
  if (DISPLAY_TZ === "UTC") return 0;
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: DISPLAY_TZ, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric" })
    .formatToParts(d).map((x) => [x.type, Number(x.value)]));
  return Math.round((Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - d.getTime()) / 1000);
}
export const fmtTime = (iso) =>
  iso ? new Date(iso).toLocaleTimeString("es-ES", { hour12: false, ...tzOpts() }) : "—";
export const fmtDateTime = (iso) =>
  iso
    ? new Date(iso).toLocaleString("es-ES", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false, ...tzOpts() })
    : "—";
export const pnlClass = (v) => (v > 0 ? "text-emerald-400" : v < 0 ? "text-rose-400" : "text-slate-400");

export const fmtPips = (v) => (v == null ? "—" : `${v > 0 ? "+" : ""}${Number(v).toLocaleString("es-ES", { maximumFractionDigits: 1 })} pips`);
export const PIPS_HINT = "FX: pips reales del par · Cripto: 1 pip = 0,01 % del precio de entrada";

export const STRATEGY_LABELS = {
  all: "Multi-estrategia",
  trend_ema: "Tendencia EMA",
  mean_reversion: "Reversión a la media",
  breakout_turtle: "Ruptura Turtle",
  supertrend_momentum: "Supertrend + momentum",
  ema_pullback: "Pullback EMA21",
  ema_cross: "Cruce EMA 10/20",
  ema_test: "Test cruce EMA 9/21", manual: "Manual",
  multi_horizon: "Tendencia Multi-Horizonte",
  double_divergence: "Divergencia doble RSI+MACD",
  fix_reversion: "Reversión fin de mes (fix)",
  news_event: "Noticia macro",
};
export const STRATEGY_KEYS = ["trend_ema", "mean_reversion", "breakout_turtle", "supertrend_momentum", "ema_pullback", "ema_cross"];
export const LONG_HORIZON_KEYS = ["multi_horizon", "double_divergence", "fix_reversion"];
export const BLOCK_LABELS = { EXPOSICION: "Bloqueadas exposición", ROLLOVER: "Bloqueadas rollover", VOLATILIDAD: "Bloqueadas volatilidad", ESTACIONAL: "Bloqueadas estacionalidad", REGIMEN_USD: "Bloqueadas régimen USD", FOMC: "Bloqueadas FOMC", PRECIO_EXTENDIDO: "Bloqueadas precio extendido", SOBREEXTENSION: "Bloqueadas sobreextensión", SWING_CERCANO: "Bloqueadas swing contrario cercano", RR_BAJO: "Bloqueadas R:R bajo", SPREAD: "Bloqueadas spread", FILTRO_IA: "Filtro rápido IA" };
export const MODE_LABELS = { strict: "Estrictos", relaxed: "Relajados", minimal: "Mínimos" };
export const activeStrategies = (s, keys = STRATEGY_KEYS) => (s.strategy === "all" ? keys.filter((k) => !(s.disabled_strategies || []).includes(k)) : [s.strategy]);
export const HORIZON_LABELS = { short: "Corto plazo", long: "Largo plazo" };
export const ENTRY_LABELS = { market: "A mercado", maker: "Límite maker", market_fallback: "Mercado tras espera" };
export const REASON_LABELS = { TP: "Take Profit", SL: "Stop Loss", TRAILING: "Trailing", BREAKEVEN: "Breakeven", MANUAL: "Manual", TIEMPO: "Tiempo máx.", FIN_SEMANA: "Fin de semana", CRUCE: "Cruce EMA contrario", TOQUE_EMA: "Toque de EMA 21", CIERRE_EMA21: "Cierre de vela tras EMA 21", CIERRE_EMA27: "Cierre de vela tras EMA 27", PENDIENTE_EMA9: "EMA9 en contra", SEGURIDAD_EMA27: "Cierre de seguridad EMA27", TOQUE_EMA27: "Toque EMA 27 + N×ATR", FUERA_PLAN: "Par fuera del plan", IA_REVISION: "Revisión IA" };
export const SESSION_NAMES = { sydney: "Sídney", tokyo: "Tokio", london: "Londres", newyork: "Nueva York" };
export const errMsg = (e) => {
  const d = e?.response?.data?.detail;
  if (Array.isArray(d)) return `Valor inválido en: ${d.map((x) => x.loc?.slice(-1)[0]).join(", ")}`;
  return d || e?.message || "Error";
};
