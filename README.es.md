# multi-exchange-spread

**La misma moneda en siete exchanges, ordenada por lo que la diferencia vale de
verdad después de las dos comisiones — y con los libros de órdenes recorridos, así
que el número que recibes es un número que podrías haber operado.**

Todos los exchanges cotizan BTC/USDT. No lo cotizan al mismo precio. Entre ellos
hay un diferencial que puedes cruzar: compra donde está barato, vende donde está
caro, y si la brecha supera dos comisiones de taker, la diferencia es tuya. El
problema es que la brecha que ves en un ticker no es la que consigues en el libro:
un ticker es un precio sin volumen detrás, y para cuando has sumado siete venues,
dos formas de escribir el símbolo y una tabla de comisiones, la brecha ya cerró.

Este servidor responde la pregunta directamente:

- **¿Qué par de venues me paga ahora mismo?** Una llamada, siete exchanges.
- **¿Esa brecha es real o una cotización vieja?** Todo spread por encima de 200
  bps se marca `suspect`, y `estimate_trade` es el árbitro: recorre los libros
  nivel por nivel y cobra ambas comisiones.
- **¿De qué tamaño puedo ir?** `max_profitable_notional_usd` es el mayor importe
  cuyo ida y vuelta todavía cubre las comisiones sobre la liquidez que realmente
  está ahí.
- **¿Y el resto del mercado?** Un escaneo ordena 60 pares por spread neto — más
  de 2.400 si se lo pides.

```text
get_spread("BTC/USDT")                        → 7 venues + el mejor par
scan_spreads(limit=10, min_turnover_24h=1e6)  → el mercado, ordenado por bps netos
estimate_trade("BTC/USDT", notional_usd=10000) → libros recorridos, comisiones cobradas
list_venues(probe=True)                       → quién responde y con qué latencia
```

- **Sin clave de API.** Todos los endpoints son públicos. Nada que registrar,
  nada que filtrar.
- **Los exchanges son un parámetro, nunca un repositorio.** Siete venues, un
  servidor, una respuesta.
- **Falla suave.** Un venue caído aparece en `unavailable` junto a los datos de
  los que sí respondieron. Un resultado parcial vale más que ninguno.
- **Honesto por construcción.** Las comisiones se cobran dos veces, una por lado.
  Una operación que pierde dinero lo dice, en dólares.
- **Inglés, español y ruso** — incluidas las descripciones de herramientas que lee
  el modelo. Configura `MCP_LOCALE`.

[English](README.md) · [Русский](README.ru.md)

---

## La única aritmética que importa

Los precios se cotizan en la moneda de cotización por unidad de la moneda base.
Cada pata paga comisión, así que un ida y vuelta cuesta `2 × fee_bps`. Ese único
hecho decide todo:

| Paso | Fórmula | Ejemplo |
| --- | --- | --- |
| Spread bruto | `(bid_venta − ask_compra) / ask_compra × 10000` | 60.700,70 → 60.715,30 = **2,405 bps** |
| Comisión ida y vuelta | `2 × fee_bps` | 10 bps por lado = **20 bps** |
| Spread neto | `bruto − ida y vuelta` | 2,405 − 20 = **−17,595 bps** |
| Ganancia sobre el importe | `net_bps / 10000 × importe` | −17,595 bps sobre 10.000 USD = **−17,60 USD** |

En un par con libros profundos la respuesta honesta suele ser negativa: BTC/USDT
en siete exchanges vive dentro de uno o dos puntos básicos, y dos comisiones de
taker son veinte. No es pesimismo del programa: es la razón por la que el
arbitraje entre exchanges es un negocio profesional con niveles de comisión y
rebajas de maker, y es lo más útil que este servidor puede decirte antes de
transferir dinero a un exchange.

Las filas interesantes están en otra parte: pares finos, listados nuevos, venues
cuya cotización todavía no se ha ajustado.

## Qué significa cada número

| Campo | Significado |
| --- | --- |
| `gross_bps` | La brecha antes de comisiones, en puntos básicos del precio de compra. |
| `fee_bps_round_trip` | `2 × fee_bps`. El listón que un spread debe superar. |
| `net_bps` | `gross_bps − fee_bps_round_trip`. El único número que paga. |
| `capacity_usd` | Cuánto absorbe el lado más fino de los dos precios. |
| `profit_usd_at_capacity` | Beneficio neto si operaras exactamente eso. |
| `suspect` | `true` cuando `gross_bps > 200`. Casi siempre un ticker viejo o otro token, no dinero gratis. |
| `buy_size` / `sell_size` | Unidades base disponibles en el mejor precio. `null` si el venue no publica tamaños (Gate). |

`suspect` es una advertencia, no un veredicto. Un spread real de 764 bps existe el
día que un token se lista en un segundo venue, y una cotización vieja se ve
exactamente igual desde el top of book. La forma de distinguirlos es
`estimate_trade`: lee la profundidad, así que un spread fantasma normalmente se
desvanece en cuanto se consultan los libros.

## Ticker y libro no son lo mismo

Los libros se refrescan en milisegundos; los tickers son agregados que se
refrescan cada pocos segundos. Medido en pares volátiles, un ticker se retrasa
habitualmente entre 10 y 60 bps respecto a su propio libro. Suficiente para
inventar un spread que no existe.

Por eso el diseño tiene dos etapas. Los tickers son un **generador de
candidatos** — dicen dónde mirar. `estimate_trade` es el **árbitro** — pide ambos
libros y responde con precios que podrías haber tocado, tamaños que realmente
estaban ahí y comisiones cobradas en las dos patas. Si un candidato está marcado
`suspect`, no actúes con `get_spread`: llama a `estimate_trade` y deja que decidan
los libros.

---

## Instalación

```bash
pip install mcp-multi-exchange-spread
```

O desde este repositorio:

```bash
git clone https://github.com/tordagaz-ops/multi-exchange-spread
cd multi-exchange-spread
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS / Linux
pip install -e ".[dev]"
```

Python 3.10+. Las únicas dependencias son `mcp` y `httpx`.

## Ejecución

```bash
python -m mcp_spread_scanner                      # stdio, para un cliente de escritorio
MCP_TRANSPORT=http python -m mcp_spread_scanner    # http en el puerto 8000
MCP_TRANSPORT=sse  python -m mcp_spread_scanner    # sse en el puerto 8000
```

Configuración del cliente:

```json
{
  "mcpServers": {
    "multi-exchange-spread": {
      "command": "python",
      "args": ["-m", "mcp_spread_scanner"],
      "env": { "MCP_LOCALE": "es" }
    }
  }
}
```


## Desplegar en Render (gratis)

El repositorio incluye un Blueprint `render.yaml`, así que el servidor funciona en
una URL HTTPS pública sin clave de API, sin tarjeta y sin Docker.

1. Abre el panel de Render y pulsa **New -> Blueprint**
   (<https://dashboard.render.com/blueprints>).
2. Conecta GitHub y da a Render acceso a este repositorio.
3. Selecciona el repositorio y pulsa **Apply**. Render lee `render.yaml`:
   compila con `pip install .`, arranca con `python -m mcp_spread_scanner` y comprueba
   `/health`.
4. Cuando termine la primera compilación (2-4 minutos), abre la URL que muestra
   Render: `https://multi-exchange-spread.onrender.com`.

Esa página es la vista humana del servidor: enumera todas las herramientas. El
punto de entrada MCP es `https://multi-exchange-spread.onrender.com/mcp` (Streamable HTTP), y una
entrada de cliente queda así:

```json
{"mcpServers": {"multi-exchange-spread": {"url": "https://multi-exchange-spread.onrender.com/mcp"}}}
```

`curl https://multi-exchange-spread.onrender.com/health` responde con el número de herramientas, la
forma más rápida de comprobar que el despliegue está vivo.

Notas del plan gratuito: la instancia se duerme tras 15 minutos sin tráfico, así que
la siguiente petición tarda unos 50 segundos; 512 MB son suficientes. Si cambias el
nombre del servicio o añades un dominio, actualiza también `MCP_PUBLIC_HOST` en
`render.yaml`, o la comprobación de Host responderá `421`.

## Docker

```bash
docker build -t multi-exchange-spread .
docker run --rm -i multi-exchange-spread
```

Consulta [`Dockerfile`](Dockerfile): transporte stdio, sin puertos, sin volúmenes.

---

## Las cuatro herramientas

### `get_spread` — un par, todos los venues

| Parámetro | Tipo | Por defecto | Notas |
| --- | --- | --- | --- |
| `symbol` | texto | — | `BTC/USDT`, `BTCUSDT` y `btc-usdt` funcionan igual. |
| `venues` | lista o texto | los siete | `["bybit","okx"]` o `"bybit, okx"`. |
| `fee_bps` | número | `10` | Comisión de taker por pata. Tu nivel cambia la respuesta. |

Salida real, BTC/USDT, una tarde cualquiera, siete venues respondiendo:

```json
{
  "symbol": "BTC/USDT",
  "fee_bps": 10.0,
  "fee_bps_round_trip": 20.0,
  "quoted": 7,
  "best": {
    "buy_venue": "mexc",  "buy_price": 60700.70, "buy_size": 0.0115,
    "sell_venue": "gate", "sell_price": 60715.30, "sell_size": null,
    "gross_bps": 2.405,
    "fee_bps_round_trip": 20.0,
    "net_bps": -17.595,
    "capacity_usd": 473.20,
    "profit_usd_at_capacity": -0.83,
    "suspect": false
  },
  "warnings": [],
  "fee_note": "Las comisiones son por lado y se cobran dos veces por ida y vuelta: 10 bps por lado significa que un spread debe superar 20 bps para valer algo."
}
```

`venues` trae cada cotización con su precio medio, su propio spread en bps, el
tamaño en el mejor precio, el volumen de 24 horas y una marca de tiempo, para que
veas el mercado como lo vio el servidor y no confíes en una sola línea de resumen.

### `scan_spreads` — todo el mercado, ordenado

| Parámetro | Tipo | Por defecto | Notas |
| --- | --- | --- | --- |
| `venues` | lista o texto | los siete | Restringe el campo. |
| `symbols` | lista o texto | automático | Fija los pares en vez de escanear. |
| `fee_bps` | número | `10` | Comisión por pata. |
| `min_net_bps` | número | `0` | Descarta filas por debajo del listón. |
| `min_turnover_24h` | número | `1000000` | Omite pares que nadie opera. |
| `limit` | entero | `10` | Filas devueltas, 1–50. |
| `shortlist` | entero | `60` | Pares examinados tras el ranking, 2–200. |
| `sort` | texto | `net_bps` | o `gross_bps`, o `turnover`. |

Ejecución medida con los valores por defecto: **60 pares escaneados, 52 con par
en dos venues, 5 filas por encima del mínimo de volumen** — el resto estaba dentro
de la comisión.

```text
INIT/USDT    gross= 764.27  net= 744.27  buy=kucoin  sell=binance  suspect=true
MANTRA/USDT  gross= 204.00  net= 184.00  buy=binance sell=mexc     suspect=true
MTX/USDT     gross=  95.67  net=  75.67  buy=kucoin  sell=bitget   suspect=false
EVAA/USDT    gross=  30.43  net=  10.43  buy=mexc    sell=kucoin   suspect=false
TAO/USDT     gross=  25.60  net=   5.60  buy=mexc    sell=kucoin   suspect=false
```

El escaneo tiene dos fases a propósito. La primera pide a cada venue su mercado
completo — una petición cada uno, entre 460 y 3.614 pares — ordena por volumen de
24 horas y conserva la lista corta. La segunda pide cotizaciones solo para esa
lista. Por eso escanear todo el mercado al contado cuesta alrededor de un segundo
en lugar de mil peticiones.

### `estimate_trade` — los libros, no los tickers

| Parámetro | Tipo | Por defecto | Notas |
| --- | --- | --- | --- |
| `symbol` | texto | — | El par a dimensionar. |
| `notional_usd` | número | `10000` | Dólares a mover, 10–5.000.000. |
| `buy_venue` | texto | automático | Fuerza la pata de compra. |
| `sell_venue` | texto | automático | Fuerza la pata de venta. |
| `venues` | lista o texto | los siete | Restringe los libros candidatos. |
| `fee_bps` | número | `10` | Comisión por pata, cobrada en ambas. |

Descarga hasta 50 niveles por venue, recorre ambas escalas para llenar el importe
pedido y devuelve la aritmética sobre lo que realmente había:

```json
{
  "symbol": "BTC/USDT",
  "notional_usd": 10000.0,
  "buy_venue": "mexc", "sell_venue": "bitget",
  "buy":  { "spent_usd": 10000.0, "quantity": 0.16475801, "vwap": 60695.08, "levels_used": 2, "complete": true },
  "sell": { "spent_usd": 10000.0, "quantity": 0.16474269, "vwap": 60700.72, "levels_used": 1, "complete": true },
  "gross_bps": 0.93,
  "gross_pnl_usd": 0.93,
  "fees_usd": 20.00,
  "net_pnl_usd": -19.07,
  "net_bps": -19.07,
  "profitable": false,
  "chosen_by": "best_net",
  "books_compared": 42,
  "max_profitable_notional_usd": 0.0,
  "warnings": ["Después de ambas comisiones esta operación pierde 19.0693 USD sobre 10000.0 USD negociados."]
}
```

Tres detalles honestos en esa respuesta:

1. `books_compared: 42` — se valoró cada combinación entre venues de los siete
   libros, no solo el par que le gustaba al ticker. `chosen_by` dice si la
   herramienta eligió el mejor (`best_net`) o si lo impusiste tú (`requested`).
2. `max_profitable_notional_usd: 0.0` — en este par, con esta comisión, ningún
   tamaño gana. La búsqueda se detiene en la liquidez que existe; un tamaño que
   los libros no pueden llenar se informa como `complete: false`, nunca como
   beneficio.
3. `fees_usd` se cobra en las dos patas a los precios realmente pagados, no sobre
   el importe solicitado.

### `list_venues` — quién responde

| Parámetro | Tipo | Por defecto | Notas |
| --- | --- | --- | --- |
| `probe` | booleano | `true` | Pide BTC/USDT a cada venue y lo cronometra. |

```text
bybit    whole_market=true   ok=true  latency=1051 ms  pairs=460
binance  whole_market=true   ok=true  latency=1388 ms  pairs=2472
okx      whole_market=true   ok=true  latency=351 ms   pairs=495
bitget   whole_market=true   ok=true  latency=428 ms   pairs=3614
kucoin   whole_market=true   ok=true  latency=377 ms   pairs=805
mexc     whole_market=true   ok=true  latency=121 ms   pairs=1574
gate     whole_market=false  ok=true  latency=261 ms   pairs=null
```

Con `probe=false` no se contacta ningún venue: la herramienta responde solo desde
el catálogo interno, que es lo que quieres cuando depuras tu propio cliente y no
quieres esperar a siete redes.

## Los venues

| Venue | Escaneo de mercado | Símbolo | Notas |
| --- | --- | --- | --- |
| Bybit | sí | `BTCUSDT` | Tickers públicos de spot y libros de 50 niveles. |
| Binance | sí | `BTCUSDT` | Tokens apalancados (`BTCUP`, `BTCDOWN`) filtrados. |
| OKX | sí | `BTC-USDT` | Solo pares USDT. |
| Bitget | sí | `BTCUSDT` | El mayor número de listados de los siete. |
| KuCoin | sí | `BTC-USDT` | Libros `level2_100`, solo USDT. |
| MEXC | sí | `BTCUSDT` | Book ticker más una pasada aparte de volumen 24h. |
| Gate | no | `BTC_USDT` | Su ticker no trae tamaños; los pone el libro. Se consulta par a par. |

Gate es la excepción al escaneo de mercado, y la razón es medible: su endpoint de
tickers de mercado no sirve los pares de spot como los otros seis. En lugar de
fingir, este servidor lo marca `whole_market=false`, le pasa la lista corta de los
demás y le pregunta par a par. Por eso una cotización de Gate puede llegar con
`bid_size: null`.

## Errores

Un fallo es un payload, nunca una excepción y nunca una caída:

| Código | Significado | Qué hacer |
| --- | --- | --- |
| `empty_symbol` | No se envió nada, o todo era basura. | Envía un par como `BTC/USDT`. |
| `invalid_symbol` | No se pudo leer la moneda de cotización. | `BTC`, `$`, `%%` no son pares. |
| `unknown_symbol` | Ningún venue lista ese par. | Revisa la ortografía; prueba con la base. |
| `unknown_venue` | Un nombre no está en el catálogo. | `list_venues` los enumera. |
| `too_few_venues` | Respondieron menos de dos venues. | Nada que emparejar; reintenta o amplía `venues`. |
| `no_pair` | Hay cotizaciones pero ningún par bid/ask usable. | Suele ser un libro de un solo lado. |
| `no_book` | No hay profundidad para ese par. | Algunos venues no publican todos los libros. |
| `no_data` | Todos los venues fallaron. | Red o caída general. |
| `invalid_number` / `invalid_limit` / `invalid_sort` | Un parámetro está fuera de rango. | El mensaje indica los límites. |
| `timeout` / `network_error` / `upstream_unavailable` / `upstream_rejected` / `bad_payload` | Un venue se portó mal. | Se muestra por venue en `unavailable`. |

Todos esos mensajes están traducidos, y cada payload es un diccionario plano que
puedes registrar, comparar y reproducir.

## Pruebas

**246 pruebas en cinco capas**, todas en este repositorio:

| Capa | Cantidad | Qué demuestra |
| --- | --- | --- |
| Unidad | 166 | La aritmética, los adaptadores contra payloads grabados, las traducciones, cada rechazo de entrada y las cuatro herramientas en proceso. |
| Extremo a extremo | 17 | El proceso real por stdin/stdout: handshake, esquema publicado, traducciones y cada ruta de rechazo que no debe tocar la red. |
| Alojamiento | 41 | El puerto que asigna la plataforma, `/health`, la página de inicio y MCP por HTTP. |
| En vivo | 21 | Los siete venues reales, ahora mismo: cotizaciones, libros, un escaneo completo, una operación dimensionada. |
| Docker | — | Construcción, handshake y `tools/list` dentro del contenedor. |

```bash
pytest                 # sin red: unidad + extremo a extremo
pytest -m live         # los venues reales
pytest -m "not live"   # rápido, determinista, sin red
```

Las pruebas de adaptadores no inventan JSON. `tests/fixtures/venues.json` es una
grabación de los siete exchanges, capturada por `_record.py` y recortada a los
pares que usan las pruebas, así que un venue que cambie un nombre de campo
aparece como una prueba fallida en lugar de un `null` silencioso en producción.
`_record.py` está incluido: cuando un venue cambie, ejecútalo, mira el diff,
arregla el adaptador y la grabación queda como evidencia.

## Notas de diseño

**¿Por qué no un servidor por exchange?** Porque el producto es la comparación.
Un servidor solo de Bybit no puede decirte que OKX paga más; solo puede hablarte
de Bybit. Los venues son un parámetro y la respuesta es un par de patas.

**¿Por qué una lista corta y no un abanico completo?** Preguntar a siete venues
por 400 pares cada uno son 2.800 peticiones. Ordenar por volumen y pedir 60 pares
cuesta unas 150 y encuentra las mismas oportunidades, porque un spread en un par
con 10.000 USD de volumen diario no es una operación que nadie pueda hacer a
tamaño.

**¿Por qué 3,5 segundos por venue?** Un venue lento no debe secuestrar la
respuesta. Si vence el plazo, se devuelve lo que llegó y el resto se nombra en
`unavailable`. Seis segundos es el presupuesto exterior de la llamada completa.

**¿Por qué caché?** Sesenta segundos para tickers de mercado y cinco para un
libro, así un modelo que pregunta dos veces seguidas cuesta una petición y no dos.
Cada cotización lleva `fetched_at`, así la respuesta nunca es más vieja de lo que
dice.

## Idiomas

`MCP_LOCALE=en|es|ru` elige el idioma de las instrucciones, de las cuatro
descripciones de herramientas, de cada parámetro y de cada mensaje de error. El
inglés es el idioma por defecto; un valor desconocido vuelve al inglés en lugar de
fallar. Las claves del payload nunca cambian, así que un cliente puede registrar
en un idioma y mostrar en otro.

## Gratis, y se agradecen las donaciones

Este servidor es gratuito: todas las herramientas se pueden llamar sin pago, sin
registro y sin clave de API. Si te ahorra tiempo o dinero, puedes enviar una
donación -- llega directamente al desarrollador, sin plataforma de por medio.

| Red | Activo | Dirección |
| --- | --- | --- |
| Base | USDC / ETH | `0x832e9e0FC60c35A07cf80846A9eD27aa7cb4F637` |
| Ethereum | ETH | `0x832e9e0FC60c35A07cf80846A9eD27aa7cb4F637` |

Nada en el código depende de las donaciones: sin telemetría, sin comprobación de
licencia, sin demo que caduque. Todo el código está bajo licencia MIT.

## Licencia

MIT. Los datos son de los exchanges; la aritmética es nuestra. Nada de esto es
asesoramiento de inversión, y un spread que sobrevive a las dos comisiones sigue
siendo una operación con riesgo de ejecución en dos venues a la vez.
