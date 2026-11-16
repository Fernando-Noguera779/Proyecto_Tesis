\# Documento de diseño — Tres vistas por rol (Administrador · Operador · Usuario/Investigador)



\*\*Alcance:\*\* diseño únicamente. No se modifica `app.py`, no se crean plantillas, no se toca ningún archivo. Todo lo citado proviene del repositorio actual.



\*\*Regla transversal aplicada:\*\* cada capacidad se marca como existe hoy con ruta+línea, o como `❌ no existe hoy`. Lo que no está en el inventario del PASO 0 no se cita como existente.



\*\*Nota sobre el rol "Desarrollador":\*\* el desarrollador \*\*no es un rol de la aplicación\*\*. Es la persona que mantiene el sistema y opera el servidor vía SSH/systemd/psql. Cuando usa la app, lo hace con una cuenta `es\_administrador=True` existente. No se propone flag `es\_desarrollador` ni migración. Esta vista describe las capacidades que el operador necesita \*\*desde fuera de la app\*\* y que hoy no existen como endpoints.



\---



\## 1. Riesgo



| # | Riesgo | Evidencia | Severidad | Decisión de diseño (sin código) |

|---|--------|-----------|-----------|----------------------------------|

| R1 | No hay capa RBAC: el control es `if 'user\_id' not in session` + `session.get('is\_admin')` repetido en cada endpoint | `app.py:1342`, `app.py:3861`, `app.py:4352`, `app.py:5063`, `app.py:5330` | Alta | Cualquier vista nueva DEBE declarar su control con los mismos criterios; en Fase 2 se nombra un decorador único (sin duplicar lógica) |

| R2 | El modelo de roles es binario (admin / usuario) | `Usuario.es\_administrador` → `app.py:407`; no hay columna `es\_desarrollador` (modelo `app.py:401-415`) | Baja | \*\*No es un riesgo: es una decisión de diseño.\*\* El desarrollador no es un rol de app; opera vía SSH/systemd/psql. Si en el futuro se quiere separar, evaluar entonces |

| R3 | Todos los usuarios con `acceso\_nodos` ejecutan SSH con \*\*una única identidad de operador\*\*, no con su usuario Unix | `get\_user\_ssh\_config()` ignora el correo y devuelve `SSH\_USER` → `app.py:348-362`; uso en `/terminal/exec` → `app.py:4250` | Crítica | La "vista Usuario" no debe presentarse como aislamiento por usuario; documentar que el aislamiento real es el contenedor (`app.py:4258-4260`) |

| R4 | Control inconsistente de terminal: WebSocket exige admin, HTTP exec admite no-admin con solicitud aprobada | `ws\_connect` admin-only → `app.py:4903-4906`; `/terminal/exec` permite no-admin → `app.py:4247` | Media | La vista Usuario se limita a `/terminal` + `/terminal/exec` (HTTP). El WS queda como capacidad admin (`administracion.html`) |

| R5 | Lista negra de comandos no es una frontera de seguridad (comentario explícito del código) | `app.py:4258-4274` | Alta | No vender "terminal segura"; el diseño no agrega comandos ni eleva privilegios |

| R6 | Enlaces/llamadas a endpoints inexistentes generan falsa confianza y ruido de errores | `/exportar-csv` → `templates/cargar\_csv.html:63`; `/analisis\_predictivo/historial` → `templates/analisis\_predictivo.html:1546` | Media | Se nombran como rutas faltantes reales, no como "ya existe" |

| R7 | El CSRF depende de cookie legible por JS + wrapper de `fetch`; CSP permite `unsafe-inline` | Cookie `csrf\_token` (`app.py:971-975`), wrapper (`static/js/sidebar.js:109-142`), CSP (`app.py:988`) | Media | Toda página nueva incluye `sidebar.js` antes de cualquier `fetch`; ningún formulario nuevo sin `\_csrf\_token` |

| R8 | Paneles de error muestran traceback y rutas internas | `templates/admin\_errores.html:177`, `templates/error.html:89` | Media | La vista del operador reutiliza esos datos \*\*enmascarados\*\*; no expone secretos ni `.env` |

| R9 | Secretos operativos viven en BD y en UI de configuración; rotarlos corta la ingesta del clúster | `Configuracion.slurm\_hmac\_secret` `app.py:651`, `arandu\_password` `app.py:654`; aviso `templates/configuracion.html:214-218` | Alta | La vista del operador solo consulta la \*\*máscara\*\* (`/api/configuracion/hmac-mask` → `app.py:4482-4493`), nunca el valor |

| R10 | Timeout de sesión distinto por rol, con extensión por POST | `SESSION\_ADMIN\_MIN=20` / `SESSION\_USER\_MIN=40` → `app.py:173-174`, `app.py:885-886`; UI `templates/dashboard.html:954-956`; `POST /extender-sesion` → `app.py:1407` | Baja | Se mantiene; no se agregan rutas que evadan la expiración |



\*\*Riesgos que este diseño evita explícitamente:\*\* agregar `os.getenv()` en plantillas, rutas absolutas, `render\_template\_string`, `eval/exec/pickle`, `shell=True`, `random` para tokens, `AutoAddPolicy` (B507 documentado en `app.py:369-371`) o duplicar rutas ya existentes.



\---



\## 2. Archivos:líneas



\### 2.1 PASO 0 — Inventario verificado del repositorio



\#### 2.1.1 Rutas registradas (método · ruta → línea)



| Método | Ruta | Línea |

|---|---|---|

| GET | `/` | `app.py:1151` |

| GET, POST | `/login` | `app.py:1156` |

| GET, POST | `/recuperar\_password` | `app.py:1218` |

| GET, POST | `/reset\_password/<token>` | `app.py:1250` |

| POST | `/test-correo` | `app.py:1278` |

| GET, POST | `/registro` | `app.py:1293` |

| GET | `/dashboard` | `app.py:1340` |

| POST | `/extender-sesion` | `app.py:1407` |

| GET | `/tiempo-sesion` | `app.py:1417` |

| GET, POST | `/solicitud` | `app.py:1428` |

| POST | `/solicitud/<int:id>/aceptar` | `app.py:2315` |

| POST | `/admin/slurm/borrar/<int:id\_solicitud>` | `app.py:2612` |

| POST | `/proyecto/<int:id\_proyecto>/agregar\_investigador` | `app.py:2678` |

| POST | `/solicitud/<int:id>/rechazar` | `app.py:2848` |

| POST | `/solicitud/<int:id>/borrar` | `app.py:2879` |

| POST | `/solicitudes/borrar-todas` | `app.py:2903` |

| POST | `/solicitud/<int:id>/editar` | `app.py:2929` |

| GET | `/analisis\_predictivo` | `app.py:3022` |

| GET | `/solicitud/<int:id>/pdf` | `app.py:3188` |

| GET | `/proyectos` | `app.py:3398` |

| GET | `/recursos` | `app.py:3656` |

| GET | `/terminal` | `app.py:3761` |

| GET | `/perfil` | `app.py:3780` |

| POST | `/actualizar\_perfil` | `app.py:3793` |

| POST | `/cambiar\_password` | `app.py:3815` |

| GET | `/usuarios` | `app.py:3859` |

| POST | `/enviar-bienvenida-todos` | `app.py:3879` |

| POST | `/promover/<int:id>` | `app.py:3914` |

| POST | `/degradar/<int:id>` | `app.py:3932` |

| GET | `/noticias` | `app.py:3954` |

| POST | `/noticias/crear` | `app.py:3969` |

| POST | `/noticias/eliminar/<int:id>` | `app.py:4042` |

| POST | `/notificaciones/limpiar` | `app.py:4061` |

| POST | `/terminal/exec` | `app.py:4237` |

| POST | `/actualizar\_foto` | `app.py:4325` |

| GET | `/configuracion` | `app.py:4350` |

| POST | `/configuracion/guardar` | `app.py:4371` |

| POST | `/configuracion/guardar-arandu` | `app.py:4403` |

| POST | `/configuracion/rotar-clave-slurm` | `app.py:4421` |

| POST | `/configuracion/descartar-clave-slurm` | `app.py:4437` |

| POST | `/configuracion/guardar-clave-hmac` | `app.py:4447` |

| GET | `/api/configuracion/hmac-mask` | `app.py:4482` |

| GET | `/api/slurm/push` (informativo) | `app.py:4496` |

| POST | `/api/slurm/push` (HMAC) | `app.py:4501` (decorador `@verify\_hmac` `app.py:4502`) |

| GET | `/api/slurm/status` | `app.py:4527` |

| POST | `/logout` | `app.py:4548` |

| POST | `/admin/regenerar-llaves/<int:id\_solicitud>` | `app.py:4606` |

| POST | `/admin/generar-llaves/<int:id\_solicitud>` | `app.py:4797` |

| GET | `/admin/errores` | `app.py:5028` |

| POST | `/admin/errores/limpiar` | `app.py:5049` |

| GET, POST | `/cargar-csv` | `app.py:5061` |

| GET | `/health` | `app.py:5308` |

| GET | `/admin/open-code` y `/administracion` (mismo endpoint) | `app.py:5327`, `app.py:5328` |

| POST | `/api/submit-job` | `app.py:5345` |



Handlers de error: `Exception` → `app.py:5002` (render `error.html` `app.py:5009`), `413` → `app.py:5015`, `404` → `app.py:5021` (render `app.py:5025`). No hay `Blueprint` ni `add\_url\_rule`.



\#### 2.1.2 Autenticación / RBAC (decoradores)



| Elemento | ¿Existe? | Evidencia |

|---|---|---|

| `login\_required` | ❌ no existe hoy | — |

| `admin\_required` | ❌ no existe hoy | — |

| `acceso\_nodos` (decorador) | ❌ no existe hoy; es una \*\*columna\*\* de `Solicitud` y se consulta en `usuario\_tiene\_acceso\_terminal()` `app.py:387-398` | `app.py:387` |

| `role\_required` / permisos por rol | ❌ no existe hoy | — |

| `@verify\_hmac` | ✅ único decorador de autenticación no-humana | `app.py:717` (definición), `app.py:4502` (uso) |

| `@socketio.on` | ✅ control inline `is\_admin` | `app.py:4903-4906` |



Controles reales, todos inline: sesión (`app.py:1342`, `app.py:3782`, `app.py:3960`), admin (`app.py:3861`, `app.py:4352`, `app.py:5063`, `app.py:5330`, `app.py:5347`), propiedad/estado (`app.py:2888`, `app.py:2938`, `app.py:3195`, `app.py:4621`).



\#### 2.1.3 Modelos solicitados



\*\*`Usuario`\*\* — clase `app.py:401`, `\_\_tablename\_\_='usuarios'` (`app.py:402`):



| Columna | Línea |

|---|---|

| `id\_usuario` | `app.py:403` |

| `nombre\_apellido` | `app.py:404` |

| `correo\_electronico` | `app.py:405` |

| `password\_hash` | `app.py:406` |

| `es\_administrador` (default `False`) | `app.py:407` |

| `foto\_perfil` | `app.py:408` |



\*\*`Configuracion`\*\* — clase `app.py:645`, `\_\_tablename\_\_='configuracion\_sistema'` (`app.py:647`):



| Columna | Línea |

|---|---|

| `id` | `app.py:648` |

| `nombre\_producto` | `app.py:649` |

| `logo` | `app.py:650` |

| `slurm\_hmac\_secret` | `app.py:651` |

| `arandu\_host` | `app.py:652` |

| `arandu\_user` | `app.py:653` |

| `arandu\_password` | `app.py:654` |

| `slurm\_container` | `app.py:655` |

| `slurm\_default\_fairshare` | `app.py:656` |

| `slurm\_default\_maxwall` | `app.py:657` |

| `slurm\_default\_cpu` | `app.py:658` |

| `slurm\_default\_gpu` | `app.py:659` |

| `actualizada` | `app.py:660` |



No existe rol/flag "desarrollador" en ningún modelo, y no se propone.



\#### 2.1.4 Helpers relevantes (nombre → línea)



`\_cargar\_env\_local` `68` · `\_obtener\_secret\_key` `122` · `\_cargar\_known\_hosts` `308` · `get\_user\_ssh\_config` `348` · `\_ssh\_connect` `365` · `usuario\_tiene\_acceso\_terminal` `387` · `\_get\_slurm\_secret` `686` · `\_get\_slurm\_secret\_origen` `698` · `verify\_hmac` `717` · `get\_slurm\_status` `762` · `get\_latest\_slurm\_data` `783` · `registrar\_historial` `817` · `get\_configuracion` `826` · `get\_session\_timeout\_minutes` `885` · `\_csrf\_token` `899` · `\_recuperar\_csrf` `920` · `\_nueva\_captcha` `1011` · `\_captcha\_valido` `1026` · `\_login\_bloqueado` `1059` · `\_password\_valida` `1138` · `\_slurm\_sacctmgr` `1519` · `\_slurm\_comando\_remoto` `1613` · `\_slurm\_jobs\_en\_vivo` `1732` · `\_slurm\_jobs\_con\_fuente` `1820` · `\_slurm\_consumo\_en\_vivo` `1858` · `\_slurm\_consumo\_con\_fuente` `1936` · `\_slurm\_usuarios\_desde\_jobs` `1989` · `\_slurm\_crear\_usuario\_unix` `2018` · `\_slurm\_eliminar\_usuario\_unix` `2085` · `\_slurm\_crear\_account` `2117` · `\_slurm\_asociar\_usuario` `2154` · `\_slurm\_rollback` `2171` · `unix\_user\_desde\_nombre` `2225` · `\_unix\_user\_unico` `2273` · `\_log\_correo` `4071` · `\_crear\_mensaje` `4085` · `\_smtp\_conectar` `4094` · `enviar\_correo` `4111` · `enviar\_correo\_masivo` `4162` · `correo\_destinatario\_solicitud` `4221` · `get\_unread\_notifications` `4231` · `allowed\_file` `4293` · `\_guardar\_imagen` `4297` · `\_ssh\_config\_arandu` `4560` · `\_ssh\_conectar` `4573` · `\_ssh\_ejecutar` `4584` · `run\_migrations` `5078`.



Controles: CSRF campo/header `app.py:895-896`, exentos `app.py:894`, `\_preparar\_csrf` `app.py:912`, `\_validar\_csrf` `app.py:943`, cabeceras/CSP `app.py:967-1000`, store captcha `app.py:1006`, límites login `app.py:1046-1048`, reset `app.py:1111-1112`, `session.clear()` en login `app.py:1178`, `session\['is\_admin']` `app.py:1183`, `RejectPolicy` `app.py:371`, `SSH\_STRICT\_HOST\_KEY` forzado `app.py:298-304`, bloqueo debugger `app.py:4995-4999`.



\#### 2.1.5 Variables de entorno (solo nombres → línea)



`SECRET\_KEY` `128` · `SESSION\_COOKIE\_SECURE` `170` · `MAX\_CONTENT\_LENGTH` `171` · `PASSWORD\_MIN\_LEN` `176` · `FLASK\_DEBUG` `177` · `APP\_VERSION` `179` · `DB\_USER` `200` · `DB\_PASSWORD` `201` · `DB\_HOST` `202` · `DB\_PORT` `203` · `DB\_NAME` `204` · `DATABASE\_URL` `210` · `SMTP\_SERVER` `240` · `SMTP\_PORT` `241` · `SMTP\_USERNAME` `242` · `SMTP\_PASSWORD` `243` · `SMTP\_FROM` `244` · `SMTP\_USE\_SSL` `249` · `SMTP\_TIMEOUT` `252` · `SLURM\_HMAC\_SECRET` `255` · `SOCKETIO\_ALLOWED\_ORIGINS` `269` · `SSH\_HOST` `287` · `SSH\_PORT` `288` · `SSH\_USER` `289` · `SSH\_PASSWORD` `290` · `SSH\_KEY\_PATH` `291` · `SSH\_KNOWN\_HOSTS` `293` · `SSH\_STRICT\_HOST\_KEY` `298` · `SSH\_TIMEOUT` `305` · `CAPTCHA\_TTL` `1008` · `LOGIN\_MAX\_FALLOS` `1046` · `LOGIN\_MAX\_IP` `1047` · `LOGIN\_VENTANA` `1048` · `RESET\_MAX` `1111` · `ARANDU\_USER` `4564` · `ARANDU\_PASSWORD` `4565` · `ARANDU\_SSH\_PORT` `4567` · `HOME` `4938` · `HOST` `5475` · `PORT` `5476`.



\#### 2.1.6 Plantillas (22) con sitio de renderizado



| Plantilla | Render / inclusión | Línea |

|---|---|---|

| `index.html` | `GET /` | `app.py:1153` |

| `login.html` | `/login` GET y errores | `app.py:1165`, `1171`, `1212`, `1215` |

| `recuperar\_password.html` | `/recuperar\_password` GET | `app.py:1247` |

| `reset\_password.html` | `/reset\_password/<token>` | `app.py:1262`, `1266`, `1275` |

| `registro.html` | `/registro` GET | `app.py:1337` |

| `dashboard.html` | `/dashboard` | `app.py:1404` |

| `solicitud.html` | `/solicitud` GET | `app.py:1499` |

| `analisis\_predictivo.html` | `/analisis\_predictivo` | `app.py:3174` |

| `proyectos.html` | `/proyectos` | `app.py:3645` |

| `recursos.html` | `/recursos` | `app.py:3758` |

| `terminal.html` | `/terminal` | `app.py:3776` |

| `perfil.html` | `/perfil` | `app.py:3790` |

| `usuarios.html` | `/usuarios` | `app.py:3876` |

| `noticias.html` | `/noticias` | `app.py:3966` |

| `configuracion.html` | `/configuracion` | `app.py:4363` |

| `error.html` | handlers 500 y 404 | `app.py:5009`, `app.py:5025` |

| `admin\_errores.html` | `/admin/errores` | `app.py:5039` |

| `cargar\_csv.html` | `/cargar-csv` | `app.py:5074` |

| `administracion.html` | `/administracion` + `/admin/open-code` | `app.py:5337` |

| `\_sidebar.html` | incluida en 14 plantillas | `noticias:26`, `perfil:17`, `solicitud:231`, `proyectos:38`, `recursos:29`, `terminal:97`, `usuarios:76`, `cargar\_csv:53`, `dashboard:231`, `analisis\_predictivo:260`, `configuracion:29`, `admin\_errores:49`, `administracion:275` |

| `\_topbar.html` | incluidas en las mismas 13 páginas internas | `dashboard:236`, etc. |

| `\_notificaciones.html` | incluida dentro de `\_topbar.html` | `\_topbar.html:6` |



\*\*Layout:\*\* no existe `base.html`. Ninguna plantilla usa `{% extends %}` ni `{% block %}`; todas son HTML completo y repiten `<head>`/CDN/link CSS. `error.html` y las páginas públicas (`index`, `login`, `registro`, `recuperar\_password`, `reset\_password`) \*\*no\*\* incluyen sidebar/topbar.



\#### 2.1.7 Formularios POST (acción · método · CSRF)



| Plantilla:línea | Acción | Método | CSRF |

|---|---|---|---|

| `login.html:55` | `/login` | POST | ✅ `:56` |

| `registro.html:46` | `/registro` | POST | ✅ `:47` |

| `recuperar\_password.html:48` | `/recuperar\_password` | POST | ✅ `:49` |

| `reset\_password.html:46` | `url\_for('reset\_password')` | POST | ✅ `:47` |

| `solicitud.html:259` | `/solicitud` | POST | ✅ `:260` |

| `dashboard.html:319/326` | promover/degradar | POST | ✅ `:320/:327` |

| `dashboard.html:394` | rechazar | POST | ✅ `:395` |

| `dashboard.html:497` | aceptar | POST | ✅ `:498` |

| `dashboard.html:617/697` | editar/borrar | POST | ✅ `:618/:698` |

| `dashboard.html:962` | logout | POST | ✅ `:963` |

| `dashboard.html:1047` | `/solicitudes/borrar-todas` | POST | ✅ `:1048` |

| `noticias.html:104/137` | eliminar/crear | POST | ✅ `:106/:138` |

| `usuarios.html:86/254/280` | bienvenida/promover/degradar | POST | ✅ `:88/:255/:281` |

| `perfil.html:66/119/145` | perfil/foto/password | POST | ✅ `:67/:120/:146` |

| `configuracion.html:74/94/113` | `/configuracion/guardar` | POST | ✅ `:75/:95/:114` |

| `configuracion.html:217/239/285` | rotar/HMAC/descartar | POST | ✅ `:219/:240/:287` |

| `proyectos.html:416` | agregar investigador | POST | ✅ `:417` |

| `admin\_errores.html:59` | limpiar | POST | ✅ `:61` |

| `cargar\_csv.html:132` | `/cargar-csv` (misma URL) | POST | ✅ `:133` |

| `cargar\_csv.html:219` | `/solicitudes/borrar-todas` | POST | ✅ `:220` |

| `\_topbar.html:7` | logout | POST | ✅ `:8` |

| `\_notificaciones.html:11` | limpiar notificaciones | POST | ✅ `:12` |



Todos los formularios POST tienen token. POST por `fetch` sin header explícito: `terminal.html:209` (`/terminal/exec`), `administracion.html:585` (`/api/submit-job`), `dashboard.html:1161/1206` (llaves), `static/js/session.js:45` (`/extender-sesion`); todos dependen del wrapper que inyecta `X-CSRF-Token` en `static/js/sidebar.js:109-142`, por lo que `sidebar.js` debe cargarse antes de la acción.



\#### 2.1.8 Navegación



\- Sidebar (`templates/\_sidebar.html`): macro `enlace` `:1-6`; usuario y badge ADMIN/USUARIO `:14-30`; enlaces comunes `/dashboard:33`, `/noticias:34`, `/proyectos:35`, `/recursos:36`, `/solicitud:37`, `/perfil:38`; `/terminal:39-41` solo si `sidebar\_terminal`; bloque admin `/usuarios:43`, `/cargar-csv:44`, `/analisis\_predictivo:45`, `/admin/errores:46`, `/configuracion:47` (`:42-48`).

\- Contexto del sidebar inyectado en `app.py:843-860` (`sidebar\_user`, `sidebar\_is\_admin`, `sidebar\_terminal`).

\- Topbar (`templates/\_topbar.html:7-12`): tema, notificaciones y logout POST.

\- Enlaces internos relevantes: dashboard a `/terminal` `:416`, `/proyectos` `:431`, `/recursos` `:434`, `/administracion` `:440` (solo admin `:439`), `/solicitud` `:472`; proyectos a `/solicitud` `:55`; solicitud a `/dashboard` `:418`; cargar\_csv a `/exportar-csv` `:63` (❌ no existe) y `/dashboard` `:124`.

\- `index.html` es landing pública: CTAs a `url\_for('login')` `:32`, `:62`, `:390`.



\#### 2.1.9 Huecos verificados (no inventar equivalentes)



1\. `GET /exportar-csv` — ❌ no existe; referenciado en `cargar\_csv.html:63`.

2\. `GET /analisis\_predictivo/historial` — ❌ no existe; `fetch` en `analisis\_predictivo.html:1546`.

3\. No hay visor de logs, diagnóstico SMTP/SSH/Slurm, ni auditoría (solo `/admin/errores`).

4\. No hay listado de jobs por usuario; `/api/submit-job` es solo admin (`app.py:5347`) y devuelve 503 en Windows (`app.py:5351`).

5\. No hay rol/flag Desarrollador (`Usuario` `app.py:401-415`), y no se propone.

6\. `/cargar-csv` POST solo informa "en desarrollo" (`app.py:5071`).



\---



\### 2.2 PASO 1 — Diseño de las tres vistas



\#### 2.2.1 Vista Administrador (`es\_administrador=True`)



\*\*Objetivo:\*\* operar el ciclo completo solicitud → aprobación → provisión Slurm → seguimiento, más configuración y diagnóstico del sistema.



| Capacidad | Estado | Evidencia |

|---|---|---|

| Ver todas las solicitudes | ✅ | `app.py:1348-1351`; `dashboard.html:244-298` |

| Aprobar (crea usuario Unix/Account/QOS) | ✅ | `POST /solicitud/<id>/aceptar` `app.py:2315`; UI `dashboard.html:497` |

| Rechazar | ✅ | `app.py:2848`; UI `dashboard.html:394` |

| Editar solicitud | ✅ | `app.py:2929` (control `app.py:2938`); UI `dashboard.html:617` |

| Borrar una / todas | ✅ | `app.py:2879`, `app.py:2903`; UI `dashboard.html:697/1047` |

| PDF de solicitud | ✅ | `app.py:3188` (chequeo `app.py:3195`); UI `dashboard.html:917` |

| Generar/regenerar llaves SSH | ✅ | `app.py:4797`, `app.py:4606`; UI `dashboard.html:1161/1206` |

| Borrar recursos Slurm de una solicitud | ✅ | `app.py:2612` |

| Gestionar usuarios y roles | ✅ | `/usuarios` `app.py:3859` (gate `:3861`); promover/degradar `app.py:3914/3932` |

| Correo masivo de bienvenida | ✅ | `app.py:3879`; UI `usuarios.html:86` |

| Publicar/eliminar noticias | ✅ | `app.py:3969`, `app.py:4042`; UI `noticias.html:137/104` |

| Configurar producto/logo | ✅ | `app.py:4371`; UI `configuracion.html:74/94/113` |

| Configurar ARANDU | ✅ | `app.py:4403` |

| Rotar/descartar/clave HMAC manual | ✅ | `app.py:4421/4437/4447`; UI `configuracion.html:217/239/285` |

| Ver máscara HMAC | ✅ | `app.py:4482-4493` |

| Estado de sincronización Slurm | ✅ | `app.py:4527` (gate `:4529`); banners `dashboard.html:256`, `proyectos.html:44`, `recursos.html:38/272` |

| Panel de errores | ✅ | `app.py:5028`; `admin\_errores.html` |

| Gestión CSV | 🟡 solo UI; import "en desarrollo" | `app.py:5061-5075`; `cargar\_csv.html` |

| Exportar CSV | ❌ no existe | enlace muerto `cargar\_csv.html:63` |

| Análisis predictivo | ✅ admin-only | `app.py:3022` (gate `:3028`); `analisis\_predictivo.html` |

| Histórico real del predictivo | ❌ endpoint ausente | `analisis\_predictivo.html:1546` |

| Consola web + envío de jobs | ✅ admin-only | `app.py:5327-5342`, `app.py:5345` (gate `:5347`); `administracion.html` |

| Terminal interactiva (WebSocket) | ✅ admin-only | `app.py:4903-4906`; `administracion.html:435-503` |

| Terminal HTTP | ✅ | `app.py:3761`, `app.py:4237` |

| Auditoría de acciones | ❌ no existe (solo historial por solicitud en `dashboard` `app.py:1384-1392`) | — |

| Diagnóstico SMTP/SSH/DB dedicado | ❌ no existe | — |

| Métricas | ✅ `/health` `app.py:5308` (versión `APP\_VERSION` `app.py:179`) | — |



\*\*Riesgos específicos:\*\* borrados masivos sin re-autenticación (`app.py:2903`, `2612`); rotación HMAC corta la ingesta hasta actualizar el clúster (`configuracion.html:214-218`); el panel de errores muestra tracebacks completos (`admin\_errores.html:177`).



\#### 2.2.2 Vista del Desarrollador/Operador (perspectiva externa, no rol de app)



\*\*Estado actual: no es un rol de la aplicación.\*\* El desarrollador no se autentica en la app con un flag distinto; accede al servidor (SSH, systemd, PostgreSQL) y, cuando usa la app, lo hace con una cuenta `es\_administrador=True`. Lo que esta vista describe son las capacidades que el desarrollador necesita \*\*desde fuera de la app\*\* (diagnóstico, logs, migraciones, configuración efectiva) y que hoy no existen como endpoints.



\*\*Objetivo:\*\* diagnóstico y observabilidad del sistema desplegado, sin crear un rol nuevo en la app.



| Capacidad | Estado hoy | Evidencia / decisión |

|---|---|---|

| Identificarse como desarrollador | ➖ no aplica | No es un rol de app; usa cuenta admin |

| Ver versión y salud | ✅ público | `/health` es público (`app.py:5308`, exento de sesión `app.py:866`) |

| Ver errores con archivo:línea | 🟡 requiere admin | `app.py:5028-5046` (si se expone como herramienta de operador, admin-only) |

| Ver estado Slurm | 🟡 requiere admin | `app.py:4527-4530` |

| Ver migraciones aplicadas | ❌ | `run\_migrations()` sin estado expuesto (`app.py:5078`) |

| Ver configuración efectiva enmascarada | 🟡 solo máscara HMAC | `app.py:4482-4493` |

| Ver logs de aplicación | ❌ | solo `logs/` y panel de errores |

| Ejecutar comandos / shell | ➖ no debe existir en la app | El operador ya tiene SSH |

| Escribir configuración o borrar datos | ➖ no debe existir en esta vista | El operador usa la cuenta admin |



\*\*Herramientas que el operador ya usa (vía SSH, no son rutas de app):\*\*

\- `journalctl -u cluster-nidtec.service` (logs)

\- `systemctl status cluster-nidtec.service` (estado)

\- `psql -d CLUSTER\_NIDTEC -c 'SELECT ...'` (BD)

\- `./venv/bin/bandit -r app.py` (seguridad)

\- `git log --oneline -10` (versión desplegada)



\*\*Si se quieren exponer como rutas admin-only (opcional, baja prioridad):\*\*

\- `GET /admin/diagnostico` (estado del servicio, versión, uptime)

\- `GET /admin/logs` (últimas N líneas de journalctl, con filtro)

\- `GET /admin/migraciones` (estado de run\_migrations)

\- `GET /admin/config-efectiva` (variables de entorno enmascaradas)

\- `GET /admin/auditoria` (historial de acciones admin)



Estas rutas, si se crean, son \*\*admin-only\*\* (`es\_administrador=True`), nunca de un rol "desarrollador" separado.



\*\*Plantillas existentes reutilizables:\*\* `admin\_errores.html` (con traceback enmascarado), `configuracion.html` (solo lectura de la máscara), `error.html`. \*\*Plantillas nuevas propuestas (opcionales, admin-only):\*\* `admin\_diagnostico.html`, `admin\_logs.html`, `admin\_migraciones.html`, `admin\_config\_efectiva.html`.



\*\*Permisos:\*\* no se propone flag `es\_desarrollador` ni migración. El desarrollador usa una cuenta admin existente. Si en el futuro se quiere separar responsabilidades, se puede evaluar, pero no es necesario para el objetivo actual (diagnóstico y observabilidad).



\*\*Riesgos específicos:\*\* confundir "diagnóstico" con "shell" (prohibido: no `subprocess`, no `eval`, no lectura de `.env`); exponer `Configuracion.arandu\_password` (`app.py:654`) o `slurm\_hmac\_secret` (`app.py:651`); tracebacks con rutas absolutas (`admin\_errores.html:177`).



\*\*Métricas/observabilidad:\*\* `/health` (`app.py:5308`), `APP\_VERSION` (`app.py:179`), `resumen\_por\_ubicacion` vía `errores.py`, frescura Slurm (`app.py:4527`). ❌ no hay métricas de latencia, colas ni jobs por usuario.



\#### 2.2.3 Vista Usuario / Investigador (`es\_administrador=False`)



\*\*Objetivo:\*\* solicitar acceso, seguir su estado, consultar uso de sus proyectos y operar dentro de lo aprobado.



| Capacidad | Estado | Evidencia |

|---|---|---|

| Ver sus propias solicitudes | ✅ | `app.py:1351`; `dashboard.html:299` |

| Crear solicitud | ✅ | `app.py:1428`; `solicitud.html:259` |

| Editar/borrar su solicitud PENDIENTE | ✅ | `app.py:2929`/`2879` (control `app.py:2938`/`2888`); UI `dashboard.html:483` |

| Descargar su PDF | ✅ | `app.py:3188` (control `app.py:3195`) |

| Ver proyectos propios y sus KPIs | ✅ | `proyectos.html:92-117` (`mis\_kpis` servido en `app.py:3645`) |

| Ver recursos del clúster | ✅ | `app.py:3656`; `recursos.html` |

| Terminal (si solicitud ACEPTADA con `acceso\_nodos`) | 🟡 página + HTTP exec | `app.py:3770`, `app.py:4237-4248`; `terminal.html:209` |

| Terminal interactiva WS | ❌ para no-admin | `app.py:4905` |

| Perfil, foto, contraseña | ✅ | `app.py:3780/3793/3815/4325`; `perfil.html` |

| Noticias | ✅ | `app.py:3954`; `noticias.html` |

| Marcar notificaciones leídas | ✅ | `app.py:4061`; `\_notificaciones.html:11` |

| Extender sesión | ✅ | `app.py:1407`; `static/js/session.js:45` |

| Enviar jobs propios | ❌ | `/api/submit-job` admin-only `app.py:5347` |

| Ver jobs/cuotas propias | ❌ | no hay endpoint; solo agregados en `proyectos.html` |

| Autoservicio de llaves SSH | ❌ | `app.py:4797/4606` con control admin/owner `app.py:4621` |

| Exportar CSV | ❌ | enlace muerto `cargar\_csv.html:63` |



\*\*Permisos reales:\*\* el acceso a terminal depende de datos, no de un decorador: `usuario\_tiene\_acceso\_terminal` exige `Solicitud.estado='ACEPTADA'` y `acceso\_nodos=True` (`app.py:387-398`). La UI oculta el enlace con `sidebar\_terminal` (`app.py:843-860`, `\_sidebar.html:39-41`).



\*\*Riesgos específicos:\*\* ejecuta comandos con la identidad SSH del operador (`app.py:348-362`, `4250`), no con su usuario Unix; la lista negra no aísla (`app.py:4258-4274`); sesión más larga que la de admin (40 vs 20 min, `app.py:173-174`), lo que amplía la ventana de una sesión robada.



\*\*Métricas:\*\* no hay endpoint propio; ve `mis\_kpis` en `/proyectos` y el temporizador de sesión (`dashboard.html:954-956`).



\---



\### 2.3 Matriz comparativa



Leyenda: ✅ existe y es correcto · 🟡 existe con limitación · ❌ no existe hoy · ➖ no aplica.



| Capacidad | Administrador | Desarrollador/Operador | Usuario/Investigador |

|---|---|---|---|

| Ver solicitudes | ✅ todas `app.py:1348` | ➖ (acceso vía SSH, no rol de app) | ✅ propias `app.py:1351` |

| Crear solicitud | ✅ `app.py:1428` | ➖ | ✅ `app.py:1428` |

| Aprobar/Rechazar | ✅ `app.py:2315/2848` | ➖ (admin-only si se implementa) | ❌ |

| Editar/Borrar solicitud | ✅ `app.py:2929/2879` | ➖ | 🟡 solo propia PENDIENTE `app.py:2938/2888` |

| Borrar todas | ✅ `app.py:2903` | ➖ | ❌ |

| PDF | ✅ `app.py:3188` | ➖ | ✅ propio `app.py:3195` |

| Provisionar Slurm (user/account/QOS) | ✅ `app.py:2315`, helpers `2018-2168` | ➖ | ❌ |

| Borrar recursos Slurm | ✅ `app.py:2612` | ➖ | ❌ |

| Generar llaves SSH | ✅ `app.py:4797/4606` | ➖ | ❌ autoservicio |

| Gestión de usuarios/roles | ✅ `app.py:3859-3932` | ➖ | ❌ |

| Noticias (crear/borrar) | ✅ `app.py:3969/4042` | ➖ | ✅ solo lectura `app.py:3954` |

| Configuración producto/logo | ✅ `app.py:4371` | ➖ lectura enmascarada (admin-only si se implementa) | ❌ |

| Secretos HMAC/ARANDU | ✅ rotar/guardar `app.py:4421-4447` | ➖ solo máscara `app.py:4482` (admin-only) | ❌ |

| Estado Slurm | ✅ `app.py:4527` | ➖ lectura vía SSH o admin-only | ❌ |

| Panel de errores | ✅ `app.py:5028` | ➖ admin-only si se expone | ❌ |

| Logs/diagnóstico/migraciones | ❌ no existe | ➖ acceso vía SSH (journalctl, psql, git) | ❌ |

| Análisis predictivo | ✅ `app.py:3022` | ➖ | ❌ |

| Histórico predictivo | ❌ `analisis\_predictivo.html:1546` | ➖ | ❌ |

| CSV import | 🟡 "en desarrollo" `app.py:5071` | ➖ | ❌ |

| CSV export | ❌ `cargar\_csv.html:63` | ➖ | ❌ |

| Terminal HTTP | ✅ `app.py:4237` | ➖ | 🟡 con `acceso\_nodos` `app.py:4247` |

| Terminal WS interactiva | ✅ `app.py:4903-4906` | ➖ | ❌ |

| Enviar jobs | ✅ `app.py:5345` | ➖ | ❌ |

| Perfil/password/foto | ✅ `app.py:3780-3815` | ➖ | ✅ |

| Notificaciones | ✅ `app.py:4061` | ➖ | ✅ |

| `/health` | ✅ público `app.py:5308` | ✅ público | ✅ público |



\---



\### 2.4 Mapa de plantillas



| Vista | Plantillas existentes | Plantillas nuevas propuestas | Layout |

|---|---|---|---|

| Público | `index.html`, `login.html`, `registro.html`, `recuperar\_password.html`, `reset\_password.html`, `error.html` | — | ❌ sin `base.html` |

| Administrador | `dashboard.html`, `solicitud.html`, `proyectos.html`, `recursos.html`, `usuarios.html`, `noticias.html`, `configuracion.html`, `admin\_errores.html`, `cargar\_csv.html`, `analisis\_predictivo.html`, `administracion.html`, `terminal.html`, `perfil.html` | `admin\_auditoria.html` | ❌ sin `base.html`; incluye `\_sidebar` + `\_topbar` |

| Desarrollador/Operador | `admin\_errores.html`, `error.html` (reutilización parcial) | (opcional, admin-only) `admin\_diagnostico.html`, `admin\_logs.html`, `admin\_migraciones.html`, `admin\_config\_efectiva.html` | ❌ sin `base.html`; incluir `\_sidebar` + `\_topbar` |

| Usuario/Investigador | `dashboard.html`, `solicitud.html`, `proyectos.html`, `recursos.html`, `terminal.html`, `perfil.html`, `noticias.html` | `mis\_trabajos.html`, `mis\_cuotas.html` | ❌ sin `base.html`; incluir `\_sidebar` + `\_topbar` |



Toda plantilla nueva debe: incluir `\_sidebar.html` y `\_topbar.html`, cargar `sidebar.js` antes de cualquier `fetch`, y usar `csrf\_token()` en cada POST.



\---



\### 2.5 Plan priorizado de implementación (máximo 10 pasos, solo nombres)



1\. Congelar inventario y pruebas de humo.

2\. Decidir modelo del rol Desarrollador (fase 1 sin migración / fase 2 con migración). → \*\*Decisión: no es un rol de app. El operador usa cuenta admin.\*\*

3\. Introducir controles RBAC nombrados y reemplazar chequeos inline.

4\. Implementar `GET /exportar-csv`.

5\. Implementar `GET /analisis\_predictivo/historial`.

6\. (Opcional, baja prioridad) Exponer diagnóstico del sistema como `/admin/diagnostico` (admin-only), o dejar que el operador use SSH.

7\. (Opcional) Exponer logs enmascarados como `/admin/logs` (admin-only).

8\. Crear vista Usuario de trabajos y cuotas.

9\. Adaptar navegación por rol en `\_sidebar.html` y `\_topbar.html`.

10\. Documentar verificación Windows/kepri y auditoría de dependencias.



\---



\## 3. Código/diff



\*\*No aplica: este entregable no modifica código.\*\* No hay diff en `app.py`, `templates/`, `requirements.txt` ni en ningún otro archivo. Se dejan contratos verificables para la futura implementación:



| Elemento futuro | Contrato obligatorio | Referencia existente |

|---|---|---|

| Nuevas rutas | Control explícito de sesión/rol en la primera línea del handler | `app.py:1342`, `app.py:5330` |

| Nuevos POST | Reutilizar `\_csrf\_token`, `\_CSRF\_FIELD`, `\_CSRF\_HEADER`; nunca eximir sin HMAC | `app.py:894-896`, `app.py:943-964` |

| Nuevas plantillas | Jinja2 con `render\_template`; prohibido `render\_template\_string` | `app.py:1153` |

| Tokens/aleatoriedad | `secrets`, nunca `random` | `app.py:1006-1008` |

| SSH | `RejectPolicy`; prohibido `AutoAddPolicy` | `app.py:369-371` |

| Migraciones | Idempotentes dentro de `run\_migrations()` | `app.py:5078` |

| Secretos | `os.getenv()` + `.env` no versionado; nunca en plantilla ni en JS | `app.py:122-128` |

| Escrituras en disco/red | Advertir y anotar "revisar drop-in en kepri" | — |

| Dependencias nuevas | `requirements.txt` + equivalente apt/Windows + `pip-audit` | `requirements.txt` |



Nombres de rutas propuestas (sin duplicar existentes): `/exportar-csv`, `/analisis\_predictivo/historial`, `/mis-trabajos`, `/mis-cuotas`, y las admin-only opcionales `/admin/diagnostico`, `/admin/logs`, `/admin/migraciones`, `/admin/config-efectiva`, `/admin/auditoria`.



\---



\## 4. Windows (ahora)



\*\*Qué corre hoy en Windows (verificado por el código):\*\*



\- La app arranca con `python app.py`; host/puerto desde `HOST`/`PORT` (`app.py:5475-5476`), servidor SocketIO (`app.py:5483`).

\- `/health` responde 200/503 con `status`, `db`, `version` (`app.py:5308-5324`); versión en `app.py:179`.

\- Login, dashboard, solicitudes, perfil, noticias, usuarios, configuración, errores, proyectos, recursos y análisis predictivo renderizan; sin Slurm en vivo usan el fallback estático (`app.py:1838`, `app.py:1970`).

\- SQLite de desarrollo disponible (`DATABASE\_URL` `app.py:210`, `fnclust\_dev.db` presente); Postgres no requerido para revisar UI.



\*\*Qué NO funciona en Windows (por diseño actual):\*\*



| Función | Motivo | Evidencia |

|---|---|---|

| Enviar jobs | Bloqueo explícito `IS\_WINDOWS` → 503 | `app.py:5351-5354` |

| Terminal interactiva WS/PTY | Sin PTY | `\_HAS\_PTY=False` `app.py:61`, `app.py:4910` |

| Crear usuarios Unix / docker | Rutas Linux de `useradd`/`docker` | `app.py:2022-2029`, `app.py:2062-2071` |

| `sbatch` | Binario Linux | `app.py:5446-5468` |

| `sacct`/`sreport` en vivo | Comandos remotos Linux | `app.py:1747-1759`, `app.py:1867-1878` |



\*\*Comandos (PowerShell, rutas relativas, sin secretos en línea de comandos):\*\*



```powershell

python -m venv venv

.\\venv\\Scripts\\Activate.ps1

pip install -r requirements.txt

\# Definir variables solo en el entorno local o en .env no versionado; nunca pegar valores en el chat.

python app.py

Invoke-RestMethod http://127.0.0.1:5000/health

python scripts\\security\_smoke.py --base http://127.0.0.1:5000

