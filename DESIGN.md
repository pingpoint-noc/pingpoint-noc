# DESIGN.md

Sistema visual de la web (`web/`). Producto, no marketing: densidad útil, color con significado, sin recursos externos.
Contexto de producto en [`PRODUCT.md`](PRODUCT.md); arquitectura del sistema en [`docs/diseno.md`](docs/diseno.md).

## Principios

- **Restrained.** Neutros con tinte frío y un único acento; el resto del color solo significa estado.
- **Tema oscuro y claro con la misma jerarquía.** Escena oscura: operador en una sala con poca luz mirando alarmas. Escena
  clara: clase o despacho con mucha luz. Se sigue la preferencia del sistema (`prefers-color-scheme`) y el botón (tecla `T`).
- **Todo color sale de variables** en `web/static/styles.css` (`:root` y `:root[data-theme="light"]`); el canvas las lee con
  `themeColor()`. Nada de hexadecimales sueltos en `app.js`.
- **Contraste AA mínimo en ambos temas** (el par más ajustado es 4,69:1). Los tokens se generaron desde OKLCH y se
  comprobaron con WCAG antes de escribirlos.

## Paleta (OKLCH: L, C, h)

| Rol | Oscuro | Claro |
|---|---|---|
| Fondo (lienzo) | .165 .010 262 | .962 .007 262 |
| Superficie / tarjeta | .205 .011 262 / .220 .012 262 | .990 .004 262 / .995 .003 262 |
| Texto / atenuado | .945 / .770 | .225 / .450 |
| **Acento y RX (entrada)** | .745 .140 252 | .490 .180 252 |
| **TX (salida)** | .735 .160 328 | .470 .210 328 |
| OK | .775 .160 160 | .470 .120 160 |
| Aviso | .820 .150 78 | .490 .110 78 |
| Peligro | .710 .190 25 | .490 .200 25 |

Marca: **PingPoint NOC**, lema «No Ping, No Gain» (bajo el nombre desde 1101 px). Logo y favicon: degradado de `oklch(.52 .19 252)` a `oklch(.42 .18 292)` con dos anillos concéntricos (el segundo al 50 %) alrededor de un punto verde: el equipo que responde al ping. El favicon se enlaza con `?v=` para que no se quede el anterior en caché.
## Inicio (parte superior de Overview)

- Saludo según la hora de la zona configurada y, en la misma línea, **una frase con la última comprobación del motor de alertas** (o el aviso de que se ha parado). El recuento de alertas no se repite aquí: ya está en la insignia, el banner y el indicador Incident Alarms.
- Debajo, los indicadores de NOC y los del equipo elegido **comparten una fila** desde 1101 px (apilados por debajo), y la gráfica y los top talkers van justo después.
- Una **píldora por equipo** (punto verde, ámbar o rojo, más el estado dicho en texto para lectores de pantalla); pulsarla selecciona ese equipo.
- «¿Qué quieres revisar?» con atajos en forma de pregunta hacia cada vista. Se pueden ocultar (se recuerda) y el logo o `H` los vuelven a abrir.
- Sin animación de entrada ni ventana emergente: el panel carga ya dentro de la tarea.

## Barra superior

Las siete pestañas van en una fila desde 1101 px de ancho. Desde 1100 px hacia abajo se pliegan en un botón que muestra la vista
actual y abre la lista debajo (sin scroll lateral y sin ocultar ninguna vista; Escape o un clic fuera la cierran); nunca ensanchan la
página. El logo y el nombre son un enlace a inicio. Primer elemento enfocable: «Skip to content».

## Alertas: carril, franja y grupos (24-11)

- **Dónde viven.** `partials/alerts_banner.html` va dentro de `.noc-shell`, junto a `<main>`. Desde **1520 px** es un **carril fijo a la derecha** (23 rem, con scroll propio) en todas las vistas: la vista conserva todo su alto y nunca es más estrecha de ~1100 px, el ancho para el que se diseñó el escritorio. Con el historial abierto, el aviso vuelve a ser una franja a todo el ancho (la tabla necesita sitio). Por debajo de 1520 px es la franja bajo la cabecera; **fuera de Overview está plegada a su titular** («Show alerts» la abre; el titular dice cuántas y cuán graves).
- **Grupos por equipo.** Con 4 o más alertas sin reconocer, las de un mismo equipo (2 o más) van en un `<details>` con «N alerts · M critical», las críticas primero. Un equipo con una sola alerta mantiene su tarjeta. Los grupos empiezan abiertos salvo en listas de más de 12 alertas sin críticas; la elección se recuerda.
- **Lectores de pantalla.** La sección ya no es `aria-live`: `#alerts-live` anuncia solo alertas nuevas o resueltas (la primera carga no dice nada).
- **Pestañas.** Un filete separa vigilar (Overview, Topology), investigar (Bandwidth … Incident Timeline) y gestionar (Health, Settings) en la barra de una fila; el orden y los atajos 1-8 no cambian. Refresh es un botón secundario: el acento no compite con el rojo de estado.
- **Píldoras de equipo.** Primero las que piden atención (down, stale, probing), con el estado también en texto.
- **Cambio de tema.** La clase temporal `theme-switching` anula las transiciones durante el cambio, para que fondo y texto no se crucen a medio fundido.
- **Saludo del Overview.** La frase de estado junto a «Good afternoon» usa el ancho libre de la fila (antes un tope de 70 caracteres la partía en dos con media fila vacía) y solo se parte cuando no cabe.
- **Dentro del carril** la tarjeta es vertical: insignia sobre el texto y los botones en una rejilla de dos columnas alineada con el texto (se anula el `margin-left: auto` del diseño horizontal).

## Pulso de máquinas (Overview, 24-11)

- **Qué es.** Panel «Machine Pulse» al final del Overview (con «All machines» queda justo bajo los indicadores): una fila por máquina y una celda por tramo de la ventana (15 m = 30 celdas, 1 h = 60, 24 h = 96). Lo sirve `GET /api/fleet/pulse` (`api/pulse.py`), sin tabla nueva: cada celda se reconstruye con las marcas de vida del equipo (mismos límites que `availability.py`: 300 s con SNMP, 600 s sin él) y con las alertas que estuvieron en marcha en ese tramo. Gana el peor estado: `d` caído, `c` alerta crítica, `w` aviso, `o` bien, `n` sin datos. Antes de que el equipo se viera por primera vez, o si solo responde al ping (que no deja historial), la celda es «sin datos», nunca «bien».
- **El estado no es solo color.** Bien es una barra baja, aviso una más alta, crítica y caído a todo el alto (caído con rayas), sin datos una línea discontinua; cada celda tiene `aria-label` con la hora y el estado.
- **Coste (medido en el servidor real).** La primera versión leía todas las métricas de cada equipo para reconstruir las marcas de vida y tardaba **4,3 s (1 h) y 2,5 s (24 h)**: demasiado para un Overview que se refresca cada 15 s. Ahora `get_liveness_timestamps(..., fast=True)` lee solo por los índices que existen (`interfaces` ⨝ `interface_samples`, un conjunto fijo de métricas de latido y syslog) y el endpoint guarda la respuesta 10 s (15 m), 20 s (1 h) o 120 s (24 h): **0,24 s y 0,63 s** en la primera llamada y casi nada en las siguientes. Si un equipo solo escribe métricas ajenas a esa lista, el pulso lo verá sin datos aunque `availability` lo cuente vivo: ampliar `HEARTBEAT_METRICS`.
- **Teclado.** Es una rejilla ARIA (`role="grid"`) con un único tope de tabulación (foco itinerante): flechas, Inicio/Fin, Intro abre la línea temporal en ese instante de esa máquina; el nombre selecciona la máquina. Mientras el foco está en la rejilla no se repinta.
- **Tamaños.** Las celdas nunca bajan de 10 px: en móvil (≤ 700 px) el tablero se desplaza de lado dentro de su caja (la página no), con el nombre fijo y empezando por lo más reciente. En la leyenda los cuadraditos van centrados con su texto; en las celdas la altura de la barra es el estado y va pegada al fondo.

## G21 as built: historial por máquina (24-11)

- **Dónde.** Cada fila monitorizada de *Resources by Machine* (Health & Inventory > Capacity & Trends) tiene un botón «History» que abre, bajo la fila, CPU, memoria, uso de cada disco y temperatura de cada disco (esta solo si algún disco la informa: G20 es opt-in), con selector 1 h / 24 h / 7 d. Lo sirve `GET /api/devices/{id}/history?range=` (`api/history.py`), que adelgaza las series en SQLite (`get_device_metrics_buckets`, 120 puntos) y trae el umbral de cada regla (`host_cpu_pct`, `host_memory_pct`, `host_disk_pct`, `disk_temp_c`) para dibujar la línea que usa la alerta.
- **SVG en línea, no Chart.js.** La tabla se repinta comparando HTML (`commitRows`); un SVG estático sobrevive a cada refresco, tiene `aria-label` con el último, el mínimo y el máximo, y todos los colores son tokens (los dos temas). Se dibuja al ancho real de su tarjeta (1 unidad = 1 px, así la letra mantiene la escala tipográfica) y se repinta al cambiar el tamaño de la ventana.
- **Sin inventar.** Un hueco de más de 2,5 tramos (mínimo 300 s) corta la línea; una gráfica vacía dice por qué («no lo informa esta máquina» o «nada en este rango»). Las miniaturas de 48 puntos de la tabla siguen ocultas en media pantalla (U6).

## Resúmenes por hora de las métricas (24-11, migración 7)

- Tabla `device_metrics_hourly` (recuento, suma, mínimo y máximo por equipo, métrica, etiqueta y hora) y tabla de una fila `metrics_rollup_state` con hasta qué hora está resumido. La rellena el trabajo de retención (`rollup_metrics_hourly`, antes de la purga) equipo a equipo y métrica a métrica, cada una en su transacción, para no bloquear a los colectores; la primera vez resume todo lo que hay y después solo las horas nuevas (repite la última por si llegó una muestra tardía). Si falla, solo se registra un aviso: no falla la retención. Los resúmenes caducan con los datos crudos.
- `get_device_metrics_buckets` los usa solo cuando cada tramo dura una hora o más (7 d en 48 tramos): horas completas de los resúmenes más las muestras crudas de los extremos (media exacta: suma / recuento). Tramos más cortos, sin resúmenes, un rango que termina antes que ellos o menos muestras que tramos siguen leyendo las filas crudas.
- **Medido en el servidor real (24-11, desplegado):** `GET /api/resources/fleet?range=7d` pasó de **5,98 s en frío y 1,6 a 1,8 s en caliente a 0,04 a 0,07 s**; el trabajo de retención con la primera pasada de resúmenes tardó 38 s (todo incluido) y deja ~39 000 filas. En sintético (6,4 M de filas, caché caliente) fue 0,333 s a 0,022 s. Las vistas de 24 h no cambian (tramos de 30 min, vía cruda). La migración sube `user_version` a 7: el código anterior se niega a abrir esa base, así que hacer copia antes de desplegar.

## Pendiente de diseño: tercer tema «Console» (vintage sobrio)

Decidido el 24-11: va como **tercer tema** (la tecla `T` rotaría claro, oscuro, console), sin sustituir a los actuales. Tokens, contrastes (texto ≥ 7:1, componentes ≥ 3:1) y requisitos en `ROADMAP.md` («Tema vintage sobrio, oscuro»); los tokens se documentarán aquí para que cualquiera pueda reutilizarlos (se copian, no se importan). `theme-init.js` y el selector solo aceptan hoy `light` y `dark`.

## Tipografía

Fuentes del sistema (`-apple-system`, `Segoe UI`, `Roboto`…) y monoespaciada del sistema para datos. Sin fuentes remotas.
Escala fija en `rem`, pesos 400/600/700; los números y las IP en monoespaciada.

## Componentes y reglas

- Insignias de estado (`badge-ok`, `badge-down`), pastillas de ventana temporal, tarjetas KPI, paneles con cabecera y
  *freshness badge* (`freshness-ok|stale|down`): cada panel dice la edad de su dato.
- Alertas activas siempre arriba; una gráfica vacía explica por qué.
- **Nombres:** cada vista tiene un solo nombre (el de la pestaña) y lo usan la paleta, los botones de salto («IPFIX & NAT →») y el inicio del título de su panel; «Stream» solo nombra la pestaña Syslog Stream.
- **Alerta a investigación:** el «Check first» de cada alerta trae botones con el nombre de la vista de destino; pulsarlos selecciona el equipo, abre la vista y el panel concreto. Incident Timeline, abierto desde una alerta, la nombra en una franja ámbar y marca su instante con una línea discontinua «Alert fired».
- **Móvil (≤ 700 px):** cabecera de tres filas (marca e iconos; ventana, Refresh en icono, pausa y reloj; menú de vistas y equipo); fuera de Overview la lista de alertas está plegada tras «Show alerts»; en Overview los indicadores van a dos columnas y tres bloques (interfaces, talkers, syslog) empiezan plegados.
- **Cabecera de panel:** título y subtítulo a la izquierda; a la derecha, siempre en este orden, filtros o controles de vista, acciones (exportar, descargar, ir a la vista completa, refrescar, guardar) y la frescura la última. Todo dentro de `.panel-actions`.
- Filas de interfaz clicables (`tr.if-row`, seleccionada `selected-row`); controles con foco visible.
- Movimiento solo para cambios de estado, 150-250 ms; sin animación decorativa. Con `prefers-reduced-motion` se desactiva todo.
- **Topología:** el estado de cada nodo va en un punto junto al tipo (no en una barra lateral); las subredes son estructura y nunca se atenúan con los filtros; el mapa se centra y se ajusta a la vista al abrirse.
- **Alertas activas:** críticas en rojo y avisos en ámbar; la lista tiene altura máxima y scroll propio (solo la barra, sin degradado sobre las tarjetas). En móvil, con la franja superior visible, la insignia de la cabecera se oculta para no repetir el aviso.
- **Prohibido:** bordes laterales de acento, texto con degradado, cristal esmerilado decorativo, tarjetas idénticas repetidas.

## Iconos y favicon

Todo SVG en línea o en `web/static/favicon.svg` (señal de tráfico de trazo grueso, legible a 16 px). Sin librerías de iconos.

## Selección de equipo: vista «Todos» (U1) y pulso en la topología (U2)

Estado (16-11): hechos U1 y U2. «All machines» (`STATE.allMachines`, `device=all`) es el valor por defecto de un navegador que no ha elegido
nada (o cuyo equipo recordado ya no existe) si hay más de un equipo; un equipo elegido a mano se recuerda y gana (convive con U3). Bandwidth, Flows y
Timeline muestran la tarjeta «Pick a machine»; Overview pierde los paneles del equipo; Syslog mezcla los últimos eventos de todos los equipos
(`GET /api/logs`, índice `idx_syslog_ts` de la migración 6) con una columna *Machine*, sin exportar ni *Configuration Changes*, e «Inspect ±» en una
línea elige su equipo antes de abrir Timeline. Los tests de navegador abren por defecto como si ya se hubiera elegido el primer equipo con datos
(`open_page(remember_machine=False)` da un navegador vacío). Medidas previas en `ROADMAP.md` («Interface audit»).

- **Qué depende del equipo.** Con un equipo elegido cambian Overview (panel del equipo), Bandwidth, Flows, Syslog, Timeline y *Resources*; el resto
  (banner de alertas, Topology, Health & Inventory, resumen de flota) es de toda la flota. El selector se lee en 56 sitios (`STATE.deviceId`).
- **Propuesta.** Una entrada «All machines» al principio del selector (`STATE.deviceId = "*"`, en el enlace `device=all`). Es el valor por defecto de
  las vistas de flota. Las vistas por equipo, si se abren con «All», muestran el aviso «Pick a machine» con la lista de equipos como botones (y
  recuerdan el último con U3); Syslog puede buscar en todos los equipos (cambio de API: `/api/logs` sin `device`). El panel «Resources by Machine» ya
  es la tabla de flota y pasa a ser el contenido de Overview con «All».
- **Cómo se hace sin romper nada.** (1) Encapsular la lectura en `currentDevice()` (devuelve `null` con «All») y migrar los 56 sitios; (2) los cargadores
  por equipo no piden nada con `null` (mismo camino que `refreshDevice()` de U5); (3) la entrada «All» y los avisos; (4) Syslog global. Cada paso
  con su test de navegador y sin cambiar el comportamiento mientras el selector no tenga «All».
- **Decisión (16-11).** «All» convive con el recuerdo de U3: es lo que se ve sin nada recordado, y un equipo elegido a mano se recuerda.
- **U2 (pulso en Topology).** Al pasar a Topology con un equipo elegido, su tarjeta hace un pulso de 1 s (contorno con el color de acento, sin mover
  nada) y se desplaza a la vista; con `prefers-reduced-motion` solo se resalta, sin animación. Con «All» no hay pulso.

