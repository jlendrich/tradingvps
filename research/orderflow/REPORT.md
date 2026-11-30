# Order Flow · investigación y backtest (Bybit, 90 días, 2026-08-30 → 2026-11-27)

## Datos (gratis y públicos)
- **Operaciones reales de Bybit**: `https://public.bybit.com/trading/{SYMBOL}/{SYMBOL}{YYYY-MM-DD}.csv.gz` (cada operación con lado comprador/vendedor). BTCUSDT ≈ 3 M operaciones/día.
- Procesado con `research/orderflow/fetch.py` → velas de 1m con volumen comprador/vendedor, operaciones grandes (BTC ≥ 100k USD, ETH ≥ 50k, SOL ≥ 25k), footprint de 15m (desequilibrios diagonales ≥ 3:1 apilados) y perfil de volumen diario (POC, VAH y VAL al 70 %). Las características quedan en `/root/of_feat` (270 archivos, se regeneran con `python3 fetch.py 90`).
- **En vivo (siguiente fase)**: websocket público de Bybit (`publicTrade`, `orderbook.200`) → footprint, CVD, cinta y mapa de calor. **Gamma**: Deribit `public/get_book_summary_by_currency` + `get_instrument` (BTC/ETH). **Instituciones**: CFTC Socrata `publicreporting.cftc.gov/resource/gpe5-46if.json` (TFF: dealers, gestores de activos, fondos apalancados en futuros de BTC/ETH del CME). **Noticias**: calendario rojo de ForexFactory que ya usa la app (CPI, PMI, FOMC, empleo).
- Herramientas de referencia en GitHub: murtazayusuf/orderflowchart (footprint + CVD), tayor/orderflowkit (microestructura), zadescoxp/order-flow-screener (websockets normalizados, footprint, CVD, heatmap).

## Configuraciones probadas (`backtest.py`, señal al cierre de la vela, entrada en la apertura siguiente, stop 0,2 ATR más allá de la vela, objetivo en R, máximo 8–16 h)
vwap_reclaim (recupera / pierde el VWAP diario con delta y CVD a favor) · value_absorption (toque del VAL/VAH de ayer con delta contrario absorbido) · cvd_divergence (nuevo extremo de 8 h sin confirmación del CVD) · div_at_value (divergencia de CVD en el VAL/VAH de ayer) · stacked_imbalance (≥ 3 desequilibrios apilados) · big_trades (dominio de operaciones grandes) · failed_auction (rompe máximo/mínimo de ayer y vuelve dentro con delta contrario).
Costes: taker 0,055 % + 0,01 % de deslizamiento por lado (0,13 % ida y vuelta) o entrada maker (0,09 %). Muestra dentro (IS: 60 días) y fuera (OOS: últimos 30 días).

## Resultados
- **Sin costes casi todo tiene una ventaja bruta pequeña (+0,1 a +0,3 R); con stops ajustados (0,15 %), las comisiones se comen todo (todas negativas).** Para que funcione hacen falta stops ≥ 0,4–0,6 % y entrada con orden límite (maker).
- **BTCUSDT: ninguna configuración es positiva y estable.** No se opera.
- Ganadoras (positivas dentro Y fuera de muestra, ≥ 70 operaciones):

| Par | Setup | Velas | R | Stop mín. | Costes | n | R medio | PF | DD (R) | IS | OOS |
|---|---|---|---|---|---|---|---|---|---|---|---|
| ETHUSDT | vwap_reclaim | 15m | 3 | 0,6 % | maker | 73 | +0,25 | 1,39 | 7,3 | +0,17 | +0,34 |
| SOLUSDT | vwap_reclaim | 15m | 3 | 0,6 % | maker | 94 | +0,20 | 1,29 | 16,8 | +0,13 | +0,32 |
| SOLUSDT | div_at_value | 15m | 3 | 0,4 % | taker | 70 | +0,31 | 1,44 | 9,7 | +0,52 | +0,06 |
| SOLUSDT | cvd_divergence | 15m | 3 | 0,4 % | taker | 93 | +0,11 | 1,15 | 13,5 | +0,11 | +0,11 |

- Advertencias: 90 días son pocos; los resultados cambian de signo al mover el stop mínimo (0,3 % ↔ 0,5 %), así que la ventaja es frágil. Los cortos rindieron más que los largos (periodo bajista). Por eso el bot nuevo debe volver a validar cada configuración cada semana con los últimos 90 días (walk-forward) y operar solo las que sigan positivas.
