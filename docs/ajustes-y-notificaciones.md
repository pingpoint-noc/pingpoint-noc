# Notificaciones de alertas y panel de Ajustes

## Destinos

| Destino | Qué envía | Qué hace falta | ¿Sale de tu red? |
|---|---|---|---|
| **ntfy** | Aviso push con prioridad (crítica = 5) | URL del tema; token si tu ntfy pide login (ver [`ntfy-autenticacion.md`](ntfy-autenticacion.md)) | No, con ntfy propio |
| **Discord** | Un *embed* con color por severidad | URL del webhook del canal | Sí |
| **Slack** | Un mensaje con emoji | URL del webhook entrante | Sí |
| **Telegram** | Un mensaje de tu bot | Token del bot (BotFather) e id del chat | Sí |
| **Webhook genérico** | Un JSON con `rule_id`, `target`, `severity`, `message`, `timestamp_utc`… y `Authorization: Bearer` opcional | URL (y token opcional) | Según dónde apunte |
| **Correo** | Un mensaje por alerta (`[CRITICAL] regla on objetivo`) | Servidor SMTP, remitente y destinatarios | No, con relé local |

Se pueden activar varios a la vez: cada aviso va a todos los configurados y **uno que falle no impide los demás**.
Todos comparten dos reglas: **severidad mínima** (`warning` o solo `critical`) y **avisar o no al resolver**.

**Filtros por destino y avisos `pending` (K26).** Además de las dos reglas comunes, cada destino admite dos ajustes opcionales:
`<destino>_min_severity` (`warning` o `critical`; vacío = la común) y `<destino>_rules` (ids de regla separados por comas, por ejemplo
`interface_down,failed_logins`; vacío = todas). Ejemplo: Discord solo `critical` y solo `interface_down`, y el correo todo. Se editan en cada
sección de Settings («Severity for this destination» y «Only these rules», selección múltiple) y la API rechaza ids o severidades
desconocidos con 400. El resumen agrupado de K24 cuenta solo las reglas que acepta cada destino. Con la casilla «Also send a low-priority
notice when an alert becomes pending» (`notify_pending`, desactivada por defecto) se manda además un aviso de prioridad baja (ntfy = 2, sin
enlace) cuando una alerta nace en `pending`; si se cancela sin llegar a firing, no se envía nada más.

Solo se avisa **cuando una alerta pasa a firing y cuando se resuelve**, no uno por ciclo de 30 s. Un fallo del envío se
registra (sin la URL ni el token) y se ignora: las alertas no dependen del canal. El código está en `alerts/notify.py`.

Lo guardado en el panel manda sobre las variables de entorno, que solo existen para ntfy
(`MININOC_NTFY_URL`, `MININOC_NTFY_TOKEN` en `mini-noc.env`).

**Privacidad.** El texto de la alerta contiene nombres de interfaces y de equipos. Con Discord, Slack o Telegram ese texto
sale de tu red; con un ntfy propio o un relé de correo local, no. Un tema público de `ntfy.sh` lo puede leer cualquiera que
adivine el nombre. Discord no puede mencionar a `@everyone` ni a roles: el mensaje se envía sin menciones.

**Qué lleva un aviso (K11).** Cuando una alerta salta, el texto incluye «Why it matters» y «Check first» (los mismos que ve el panel) y,
si hay una *Web address for links* en Settings (o `MININOC_PUBLIC_URL`), una línea «Open» con un enlace a la línea de tiempo en el
momento en que saltó. En ntfy ese enlace también se abre al tocar el aviso. El webhook genérico recibe `message` sin tocar y los campos
`why`, `check` y `url`. Las resoluciones y las pruebas no llevan nada de esto. El enlace solo abre desde donde se llegue a esa dirección.

Ver los avisos de la demo de Docker: http://localhost:8081/mini-noc o `curl "http://localhost:8081/mini-noc/json?poll=1"`.

**Resumen diario (K66).** Además de las alertas, el motor puede mandar una vez al día (08:00 en la zona `MININOC_TZ`, Europe/Madrid por defecto) un resumen de 24 h: disponibilidad por equipo, alertas disparadas/resueltas/activas, reglas más ruidosas y estado del motor y de la BD. Se activa en *Settings > Notification Channels > Daily summary* (interruptor, hora y qué destinos lo reciben; ntfy sí por defecto, los demás no) y tiene botón **Send a test summary now**. Los ajustes son `digest_enabled`, `digest_time` y `<destino>_digest`. Detalle, formato, idempotencia y cambio de hora: [`resumen-diario.md`](resumen-diario.md).

**Enlaces a la interfaz web de cada equipo.** En *Settings > Targets > Tuning*, el campo *Web interface links* guarda hasta cuatro enlaces por equipo (`etiqueta|https://dirección`, uno por línea; una dirección sola se llama «Web UI»). Solo se admiten `http` y `https`, sin usuario ni contraseña en la dirección. Salen como botones en el Overview del equipo y en el cajón de su tarjeta de Topología: la etiqueta abre la página en la misma pestaña y la flecha ↗ en una nueva. Si no hay enlaces guardados, el NOC enseña los que puede deducir solo: la web de Proxmox (`https://IP:8006`) en el hipervisor, la `api_url` de un servicio DNS como AdGuard y `http://IP` en un router o un switch (en la ficha del equipo salen igual, y el campo de Ajustes los ofrece para guardarlos). A cada **VM** se le añade además **VM in Proxmox**, que abre su página en la web de Proxmox (pide tu login de Proxmox; desde ahí, el botón Console abre la consola gráfica); a las máquinas *NEW* también. No se enlaza la consola suelta (`?console=kvm`) porque no pide login y da «Error 401» en un navegador sin sesión de Proxmox. Los enlaces que guardes sustituyen a los deducidos, salvo el de la VM. El botón Console abre la pantalla de la VM con noVNC y la sesión de administrador del NOC. No hay iframe ni proxy: muchas interfaces prohíben incrustarse y pasarlas por el NOC sería exponerlas con otra cara. Se guarda en los ajustes por equipo (clave `web_urls`, sin migración).

**Topología en el móvil.** En una pantalla táctil y estrecha, Topología arranca como **lista** (un mapa con zoom es incómodo con el pulgar): «Network and hosts», cada hipervisor con sus máquinas y las *NEW* en un bloque aparte; un toque abre el detalle como panel inferior, con el buscador y los filtros de siempre y el atajo `>_` en cada fila. El conmutador **Map / List** cambia de vista en cualquier pantalla y se recuerda. **Deslizar por la página en el móvil:** en pantallas táctiles o de menos de 700 px ninguna caja de la página tiene scroll propio (alertas activas, historial, tablas compactas, consola de syslog, listas del Timeline): crecen con su contenido y se desplaza la página entera, porque una caja con scroll propio se queda con el gesto del dedo y, en un móvil estrecho, no se puede seguir bajando. El mapa deja el deslizamiento vertical a la página (se arrastra de lado y se hace zoom con dos dedos). El scroll lateral de las tablas anchas no cambia.

**Máquinas nuevas en Proxmox.** El poller guarda todas las VMs y contenedores de cada hipervisor, pero solo los que casan con un equipo del inventario (por IP o por nombre) se vigilan. Los demás, vistos en los últimos 10 minutos y no descartados, salen (1) en *Topology*, bajo su hipervisor, con borde discontinuo y la etiqueta *NEW*, y (2) como paso *New machines on Proxmox* en *Getting started* (que vuelve a abrirse solo cuando aparece una). En cualquiera de los dos sitios un administrador puede **Add to monitoring** (nombre, dirección y qué es; un contenedor trae su IP, a una VM sin agente invitado hay que dársela) o **Ignore**. Añadir crea el equipo detrás del hipervisor, vigilado por ping y por la API de Proxmox, y lo ata al invitado con el ajuste `pve_guest` (`<hipervisor>:<vmid>`), que el poller respeta antes que sus reglas de nombre o IP: renombrar el equipo no rompe el enlace. Si ya existía un equipo con esa IP (por ejemplo descubierto por syslog) se enlaza en vez de duplicarlo. Después aparece un aviso fijo con el comando de `bootstrap.sh` para dar al equipo telemetría y logs; **el NOC no ejecuta nada en la máquina**, lo pega la persona. Endpoints: `GET /api/guests/new`, `POST /api/guests/{hipervisor}/{vmid}/adopt` y `/dismiss` (con `{"restore": true}` se recupera uno descartado); las acciones quedan en el registro de cambios (`guest.adopt`, `guest.dismiss`, `guest.restore`).

**Terminales en el navegador.** Un administrador puede abrir la consola de un contenedor Proxmox o el shell del propio hipervisor desde *Topology* (cajón de la tarjeta) y desde el *Overview* del equipo: el botón **Terminal** la abre a pantalla completa sobre el NOC y la flecha ↗ en una pestaña nueva (`/static/console.html`). Va por la API de Proxmox (`termproxy` + `vncwebsocket`), no por SSH: el NOC no guarda ninguna clave que abra todas las máquinas, la consola de un contenedor funciona sin red ni servidor SSH dentro, y lo único que el NOC tiene es un **token de API que solo puede abrir consolas**. Se crea en el hipervisor (rol con `VM.Console` y `Sys.Console`, usuario, token con separación de privilegios y el mismo rol para el token; las órdenes están en `mini-noc.env.example`) y va en `MININOC_PVE_CONSOLE_TOKEN_ID` y `MININOC_PVE_CONSOLE_SECRET` de `mini-noc.env`, nunca en la base de datos ni en la del poller (que sigue siendo de solo lectura). Sin esas dos variables los botones no aparecen. Comprobado en PVE 9.2: el token sirve para el contenedor, para el shell del nodo y para el `vncproxy` de una VM.
- **Cómo funciona.** La página pide `POST /api/console/session` (solo administradores, con la cabecera de la propia página) y recibe un ticket de un solo uso, de 30 s y ligado a quien lo pidió. Con él abre `WS /api/console/ws`, que comprueba el origen de la página. El NOC pide el proxy a Proxmox, abre su websocket y traduce: de la página `i<teclas>` y `r<columnas>,<filas>`; hacia Proxmox `0:<longitud>:<datos>`, `1:<cols>:<filas>:` y un `2` de latido cada 25 s. La página nunca ve credenciales de Proxmox.
- **Abrirla rápido.** Cuatro caminos: el botón **>_ Terminal** del cajón de Topología y del Overview; el atajo **>_** en la propia tarjeta del mapa (un clic, sin abrir el cajón); la paleta de comandos (`Ctrl+K`, escribe «term» y el nombre, Intro); y la flecha ↗ para una pestaña nueva. El clic central o Ctrl/Cmd+clic sobre el propio enlace abre otra pestaña desde la lista, el mapa, el cajón, Overview y la paleta. Cada pestaña solicita su propio ticket. La lista de consolas sale de `GET /api/console/targets`. El botón **Atrás** del navegador o del móvil cierra la terminal y te deja donde estabas (la capa ocupa un paso del historial); cerrarla con el botón no deja pasos de más.
- **Qué se pide al entrar.** Un contenedor y el shell del nodo piden usuario y contraseña de Linux de esa máquina (es el login de la consola, como en la web de Proxmox): el NOC no entra por ti.
- **Límites.** 4 consolas por persona y 16 en total; se cierran tras 30 min sin teclear y a las 8 h. Nada de lo que se teclea o se ve se guarda ni se registra; el registro de cambios anota `console.open` y `console.close` (quién, qué máquina, cuánto duró).
- **Móvil.** A pantalla completa, con la altura del área visible (el teclado no tapa el cursor), tamaño de letra legible, barra de teclas (Esc, Tab, Ctrl, flechas, `/ - | ~`, Pegar) y reajuste del tamaño al girar la pantalla. El tamaño se envía a Proxmox en cada cambio. El botón Keyboard enfoca el terminal. La fila de teclas se desplaza horizontalmente y deja espacio al teclado virtual tanto en la terminal como en la pantalla de VM.
- **Certificado.** Por defecto no se verifica el del hipervisor (lo firma la CA propia de Proxmox). Copia `/etc/pve/pve-root-ca.pem` del hipervisor (es pública) y ponla en `MININOC_PVE_CA_FILE` (o `MININOC_PVE_<ID>_CA_FILE` por hipervisor): el poller y las consolas se niegan a hablar con una máquina cuyo certificado no cuelgue de esa CA, antes de mandarle el token. `python -m tools.pve_ca --host <ip> --ca-file <fichero>` lo comprueba. La CA dura 10 años y renueva sola los certificados de los nodos, así que no hay que repetirlo.
- **Pantalla de las VMs (GUI).** Las VMs abren su pantalla (VNC con noVNC, MPL-2.0, en `web/static/vendor/novnc/`) directamente desde el NOC, sin login de Proxmox, con el mismo token de consola: botón **Console** en el cajón y el Overview, atajo **GUI** en la tarjeta o la fila y entradas «Console: …» en la paleta. Una VM con escritorio (Windows) lo enseña entero; una con consola de texto (TrueNAS, Home Assistant) muestra esa consola. El desplegable «Console controls» explica los botones y empieza plegado en móvil (también en la terminal) y, entre ellos, Ctrl+Alt+Supr (pide confirmación porque **reinicia** una VM Linux), ajustar a la ventana («Fit») y **Keyboard** para el teclado del móvil (más una barra de Esc, Tab, Enter, borrar y flechas). La VM debe estar encendida. El servidor solo traslada los bytes de VNC (la contraseña VNC es el ticket de ese único intento, que llega a la página en un mensaje de texto) y la página avisa con «go» cuando noVNC está enganchado antes de que fluya nada. Cuenta como uso pulsar una tecla, mover el puntero o pegar; los refrescos de pantalla del visor no (30 min sin usarla la cierran). La CSP permite imágenes `blob:` (noVNC decodifica así los trozos JPEG).
- **SSH para equipos fuera de Proxmox (un AP con OpenWrt, un switch, cualquier Linux).** Se activa por equipo en *Settings > Targets > Tuning*, bloque *Terminal over SSH*: el **puerto** (vacío = apagado), el **usuario** y el **acceso**. Con puerto puesto, el equipo muestra un botón **>_ SSH** en el Overview y en el cajón de Topología, el atajo `>_` en su tarjeta y una entrada en la paleta. Solo administradores, con los mismos tickets, límites (4 por persona, 16 en total, 30 min sin teclear, 8 h) y registro que las consolas de Proxmox; hace falta el paquete `asyncssh` (viene en `requirements.txt`) pero **no** el token de consola de Proxmox. Una consola de Proxmox del mismo equipo (un contenedor, el shell del nodo) tiene prioridad sobre el SSH.
  - **Primera vez: la clave del equipo.** El NOC lee la clave de host del equipo sin autenticarse, enseña su huella (`SHA256:…`) en una tarjeta y espera a que pulses **Trust and continue** (confiar en el primer uso). La clave pública queda guardada en los ajustes del equipo (`ssh_host_key`) y desde entonces se exige en cada conexión: una clave distinta se rechaza **antes** de enviar ninguna contraseña. Si reinstalas el equipo, **Forget the saved key** en el mismo bloque. Se puede comparar la huella en el equipo (`ssh-keygen -lf /etc/dropbear/dropbear_ed25519_host_key` en OpenWrt, la misma ruta bajo `/etc/ssh` en otros). La cookie y el token de la página no aparecen en nada de esto.
  - **Acceso con contraseña (por defecto).** La terminal pregunta el usuario (rellenado con el de los ajustes) y la contraseña en una tarjeta; hasta tres intentos. La contraseña va por el WebSocket directamente a la máquina: no se guarda, no se registra y no entra en el registro de cambios. Mientras la tarjeta está abierta, las teclas y los cambios de tamaño que envía el terminal se descartan (no llegan a la máquina). Úsalo con HTTPS (Nginx Proxy Manager o similar): por HTTP plano la contraseña viaja en claro por la red local, igual que el inicio de sesión del propio NOC.
  - **Acceso con la clave del NOC (sin contraseña).** El NOC tiene **una clave ed25519 propia**, creada la primera vez que hace falta, en `noc_ssh_key` junto a la base de datos (modo 600; cambia la ruta con `MININOC_SSH_KEY_FILE`; nunca va en la base de datos ni la devuelve ninguna API). Con *The NOC's own key* elegido, Settings enseña la mitad pública para pegarla en el `authorized_keys` del equipo (en OpenWrt, `/etc/dropbear/authorized_keys`) y desde entonces un administrador del NOC abre el terminal sin escribir nada. **Es una decisión por equipo y con consecuencias**: cualquier administrador del NOC pasa a tener shell en esa máquina con ese usuario, y quien robe la clave del NOC entra en todas las máquinas que la acepten. Si la copia de seguridad guarda el directorio de datos, guarda también esta clave: trátala como un secreto. Si el fichero lo puede leer otro usuario del sistema (permisos distintos de 600), el NOC se niega a usarlo y pide `chmod 600`. Para revocarla, bórrala del `authorized_keys` de cada equipo.
  - **Copiar y pegar.** En el terminal, Ctrl+C copia si hay texto seleccionado (sin selección sigue siendo la interrupción), Ctrl+Shift+C copia siempre, Ctrl+V y Ctrl+Shift+V pegan, y el clic derecho copia la selección o pega si no hay ninguna. Vale para todos los terminales (SSH, contenedores y shell del nodo); el botón *Paste* sigue ahí para el móvil.
  - **Qué no hace.** No reenvía agente, X11 ni puertos, no lee `~/.ssh/config` ni `known_hosts` de la máquina del NOC (solo la clave que confiaste), y solo se conecta a la dirección del equipo en el inventario, nunca a una que mande la página. El registro de cambios anota `console.ssh_trust` (quién confió en qué equipo) y `console.open`/`console.close` con el usuario con el que se entró; nunca contraseñas ni lo tecleado.
  - **Ajustes y API.** Claves por equipo `ssh_port`, `ssh_user`, `ssh_auth` (`password` o `key`) y `ssh_host_key` (solo se puede borrar desde la API; la guarda el paso de confiar); `GET /api/console/ssh-key` (admin) da la clave pública del NOC; `POST /api/console/session` acepta `{"kind": "ssh", "device_id": "..."}`.

## Panel de Ajustes (pestaña *Settings*, tecla `7`)

Una sección por destino, con su estado (*Configured*), un botón **Test** y un botón **Remove**; arriba, las reglas comunes; abajo, el token de administrador y **Save**. Los botones Test y Remove usan lo que ya está guardado. El motor aplica el cambio en su
siguiente ciclo (≤ 30 s), sin reiniciar.

**Seguridad.** Guardar exige el token de administrador del servidor:

```bash
# en mini-noc.env (servicio systemd) o al lanzar el compose
MININOC_ADMIN_TOKEN=<valor largo y aleatorio>
```

- Sin esa variable el panel es de solo lectura (la API responde 403 a los cambios).
- El token se escribe en la propia página, se guarda solo en `sessionStorage` (se pierde al cerrar la pestaña) y viaja en
  la cabecera `X-Admin-Token`. Si el acceso sale de la red local, el token viaja en claro salvo que haya HTTPS delante.
- **Nunca se devuelven por la API** las URLs de webhook (Discord, Slack, genérico), los tokens (ntfy, Telegram, webhook) ni la contraseña SMTP: solo un «guardado». Un campo vacío mantiene lo guardado; **Remove** (o `"clear": ["discord"]`) lo borra.
- Se valida cada campo: URLs `http`/`https`, id de chat numérico o `@canal`, puerto 1-65535, direcciones de correo bien formadas y sin saltos de línea.

| Endpoint | Auth | Qué hace |
|---|---|---|
| `GET /api/settings` | no | Ajustes efectivos, si el panel es editable, estado de toggles de reglas y umbrales numéricos |
| `PUT /api/settings` | `X-Admin-Token` | Guarda destinos, severidad mínima, avisar al resolver, conmutadores de reglas y umbrales numéricos; `clear` borra destinos o umbrales (`clear_rules: true`) |
| `POST /api/settings/test-notification[?destination=discord]` | `X-Admin-Token` | Envía una prueba a un destino o a todos; devuelve el resultado de cada uno |
| `POST /api/settings/test-digest[?destination=ntfy]` | admin | Envía ahora un resumen diario de prueba (un intento) a los destinos que lo tienen activado; devuelve `ok`, `results` y `verdict` |

**Aviso de máquinas nuevas.** Cuando Proxmox muestra una máquina que nada vigila (las tarjetas *NEW* de Topología), el motor de alertas manda un aviso, una vez por máquina, a los mismos destinos que tienen activado el resumen diario. La primera vez solo aprende las que ya hay (no manda nada); una máquina añadida o ignorada y que vuelve a aparecer se avisa otra vez. Se apaga con el interruptor de Settings (junto al resumen diario; ajuste `notify_new_guests`). Las máquinas ignoradas se recuperan en Settings > Targets, bloque *Ignored machines* (`GET /api/guests/ignored`).

## Usuarios, sesión y registro de cambios (K27)

Además del token único, la pestaña *Settings* tiene un bloque **Account** con usuario y contraseña. Crear el primer usuario (en el servidor; no hay usuarios por defecto):

```bash
python -m tools.manage_users add admin --role admin   # pide la contraseña (o MININOC_USER_PASSWORD)
python -m tools.manage_users list | passwd NOMBRE | delete NOMBRE
```

- Roles: `admin` puede cambiar ajustes y silenciar; `viewer` solo inicia sesión y ve (las lecturas son abiertas). Con al menos un admin el panel es editable aunque no haya `MININOC_ADMIN_TOKEN`.
- La sesión es una cookie `mn_session` (`HttpOnly`, `SameSite=Strict`, `Secure` por HTTPS) con un token firmado: la comparten todas las pestañas y la app instalada, y la página no guarda ningún token. Mientras se usa se renueva sola (ventana de 12 h sin uso, tope de 7 días desde el inicio de sesión; `MININOC_SESSION_IDLE_HOURS` y `MININOC_SESSION_MAX_DAYS`). La casilla **Keep me signed in on this device** (marcada de entrada en la app instalada) la alarga a 90 días de ventana y 180 de tope (`MININOC_SESSION_REMEMBER_DAYS` y `MININOC_SESSION_REMEMBER_MAX_DAYS`): úsala solo en tu propio móvil u ordenador. La cookie abre también las escrituras, pero solo si la petición lleva la cabecera `X-PingPoint-Request: 1` que añade la propia página (con `SameSite=Strict` cierra el CSRF); los scripts siguen usando `Authorization: Bearer`.
- **Sign out** cierra la sesión en todos los dispositivos (sube la versión de token del usuario): es lo que hay que hacer si se pierde un móvil con la sesión recordada. Cambiar la contraseña o borrar al usuario también invalida sus sesiones; bajar el rol surte efecto en la siguiente petición. El registro de cambios anota `auth.login` (con `remember` si se marcó), `auth.logout` y `auth.login_locked` (cuando un usuario real se bloquea por intentos fallidos).
- `MININOC_ADMIN_TOKEN` sigue valiendo como acceso de emergencia (el registro lo anota como usuario `token`) y el campo de token de la web sigue funcionando.
- Tras 5 fallos en 5 min para una misma IP y usuario, el login responde 429 con `Retry-After`. Usuario inexistente y contraseña errónea dan el mismo mensaje.
- **Registro de cambios:** cada guardado, prueba de destino, silencio y retirada de silencio guarda fecha UTC, usuario, acción y los **nombres** de lo cambiado (nunca valores). Se ve al final del bloque Account (solo admin).

| Endpoint | Auth | Qué hace |
|---|---|---|
| `POST /api/login` | no | `{"username","password"}` devuelve `token`, `username`, `role`, `expires_utc` |
| `POST /api/logout` | no | Responde ok; con una sesión válida invalida en el servidor todos los tokens de ese usuario (cierra sesión en todas partes) |
| `GET /api/me` | sesión o token | Usuario y rol actuales |
| `GET /api/settings/audit[?limit=100]` | admin | Entradas del registro, las más nuevas primero |

## Control operativo de reglas y umbrales (K22)

En la sección **«Alert Rules & Operational Thresholds»** de la pestaña *Settings*:
- **Interruptores (toggles) por regla**: activación/desactivación individual para 24 de las 25 reglas (`high_bandwidth`, `interface_down`, `interface_speed_drop`, `failed_logins`, `stale_source`, `flow_port_scan`, `interface_flapping`, `interface_errors`, `flow_new_destination`, `dns_service_down`, `dns_blocklist_dropped`, `host_cpu_high`, `host_memory_high`, `host_disk_high`, `host_service_down`, `icmp_loss_high`, `icmp_latency_high`, `pve_storage_high`, `syslog_burst`, `disk_full_forecast`, `disk_health_failed`, `disk_temperature_high`, `disk_wear_high`, `disk_bad_blocks_increase`; `flow_rare_connection` no tiene interruptor porque cuelga de `flow_port_scan`). Si una regla se desactiva, deja de evaluar y cualquier alerta activa suya se resuelve limpiamente.
- **Umbrales numéricos**: tasas de ancho de banda (bps y ventana en segundos), accesos fallidos SSH, timeout de telemetría obsoleta, puertos y ventana de escaneo, cambios y ventana de flapping, e incremento y ventana de errores de interfaz, y el porcentaje de CPU (con su tiempo sostenido), memoria y disco del equipo (K78), y la pérdida de ping (40 %: dos de cinco) y el RTT medio (150 ms) de cada equipo (K80), además de la ráfaga de syslog (50 mensajes en 60 s) y el uso de almacenamiento Proxmox (85 %), y, para los equipos con la salud de discos activada (G20), la temperatura de un disco (60 °C) y el desgaste de un NVMe (90 %).
- **Recarga en caliente (hot-reload)**: `alerts/engine.py` re-lee la tabla `settings` al inicio de cada ciclo de evaluación (cada 30 s), aplicando los cambios sin requerir reinicios de servicios ni comandos en la consola.
- **Botón «Restore Default Thresholds»**: restablece todos los valores de las reglas a los predeterminados del sistema mediante `PUT /api/settings` (`clear_rules: true`).

Decisiones y límites: K2, K4 y K22. Lo que queda como mejora futura (usuarios individuales con RBAC): `../ROADMAP.md`.

## Dónde está el token en el laboratorio réplica

El token de administrador del CT 101 (la réplica de pruebas) **no está en el repositorio ni en ningún
documento**: vive solo en el servidor.

- **Fichero:** `/home/admin/mini-noc/mini-noc.env`, propietario `admin`, permisos `600`, variable `MININOC_ADMIN_TOKEN`.
- **Para consultarlo**, desde un equipo con acceso SSH al Proxmox (el valor no se guarda en el repo ni en la documentación):

  ```bash
  ssh root@<ip-del-proxmox> "pct exec 101 -- grep MININOC_ADMIN_TOKEN /home/admin/mini-noc/mini-noc.env"
  ```

- **Usarlo:** en la web, pestaña *Settings*, campo «Admin token». Se guarda solo en esa pestaña del navegador (se pierde al cerrarla).
- **Cambio de valor:** se edita ese fichero (por ejemplo con un valor de `openssl rand -hex 24`) y se reinicia
  `mini-noc-api`. El motor de alertas no lo necesita.
- **Sin token** el panel es de solo lectura; para quitar el acceso de escritura basta con borrar la línea y reiniciar la API.

En el lab de la entrega no hay token; el panel allí sería editable si se define en el `mini-noc.env` del laboratorio.
