# Manual del Sistema — Clúster NIDTEC

Manual de instrucciones del estado **actual** del sistema de gestión del
**Cluster de Computación Científica del NIDTEC** (Facultad Politécnica, UNA).

---

## 1. Qué es el sistema

Aplicación web Flask que gestiona el ciclo de vida de los recursos del
clúster: solicitud de acceso, aprobación administrativa, creación de
proyectos, contabilización estilo **Slurm Accounting**, monitoreo de nodos
y envío de trabajos.

**Novedad reciente:** incorpora datos **reales** del clúster a partir del
volcado Slurm (`slurm_acct_db.sql`) mediante el módulo `slurm_data.py`, ya
integrado en la página de **Recursos** (particiones y nodos reales `c1–c4`,
carga CPU/GPU mensual, trabajos y usuarios).

---

## 2. Stack tecnológico

| Capa | Tecnología |
| --- | --- |
| Backend | Python 3.10+ / Flask 3.x, Flask-SQLAlchemy, Flask-Bcrypt, Flask-SocketIO, fpdf2, Paramiko, itsdangerous |
| Base de datos | PostgreSQL (`CLUSTER_NIDTEC`) · + volcado MariaDB Slurm `slurm_acct_db.sql` (fuente de datos reales) |
| Frontend | Bootstrap 5.3, Font Awesome, xterm.js, Jinja2, JavaScript vanilla (dark mode, sidebar, autocompletado) |
| Terminal | PTY + WebSocket (solo Linux) con lista negra de comandos peligrosos |

---

## 3. Estructura del proyecto

```text
.
├── app.py                  # Aplicación principal (rutas, modelos, SocketIO)  ~2494 líneas
├── database_schema.sql     # Esquema PostgreSQL del portal (9 tablas)
├── slurm_acct_db.sql       # Volcado Slurm Accounting (MariaDB) — datos reales del clúster
├── slurm_data.py           # Parseo del volcado Slurm → métricas reales (sin dependencias externas)
├── requirements.txt        # Dependencias Python
├── static/
│   ├── css/ js/            # Estilos y scripts propios
│   ├── uploads/            # Fotos de perfil y logos subidos
│   └── img/                # Logos (logo-FNC.png…) y esquemas de flujo
└── templates/              # 18 vistas Jinja2
```

### Templates principales

| Plantilla | Función |
| --- | --- |
| `index.html` | Landing institucional |
| `login.html` / `registro.html` | Acceso (captcha matemático) y registro |
| `dashboard.html` | Panel principal: solicitudes del usuario/admin |
| `solicitud.html` | Formulario de solicitud de recursos (+ autocompletado Facultad/Carrera) |
| `proyectos.html` | Proyectos vistos como Accounts de Slurm (QOS/FairShare) |
| `recursos.html` | **Datos reales**: particiones (`normal`, `gpu`) y nodos `c1–c4` |
| `analisis_predictivo.html` | Predicción de saturación y cola de trabajos (simulada) |
| `administracion.html` | Envío de trabajos SBATCH + terminal |
| `terminal.html` | Terminal SSH interactiva (xterm.js) |
| `usuarios.html`, `noticias.html`, `configuracion.html`, `perfil.html`, `cargar_csv.html`, `_notificaciones.html`, etc. | Administración y utilidades |

---

## 4. Base de datos (PostgreSQL)

La conexión se configura con variables de entorno (`.env`, no versionado). No
hay credenciales por defecto en el código:

```ini
DATABASE_URL=            # opcional; tiene prioridad si está definida
DB_USER=postgres
DB_PASSWORD=
DB_HOST=localhost
DB_PORT=5432
DB_NAME=CLUSTER_NIDTEC
```

En Windows sin PostgreSQL disponible, la app usa SQLite local
(`fnclust_dev.db`) solo como respaldo de desarrollo. En Linux/producción
siempre usa PostgreSQL y la verificación estricta de host key SSH
(`SSH_STRICT_HOST_KEY=1`).

Tablas (`database_schema.sql`):

| Tabla | Contenido |
| --- | --- |
| `administradores` | Administradores del sistema |
| `usuarios` | Usuarios (portal) — registro, rol, foto, contraseña hash |
| `solicitudes` | Solicitudes de acceso a recursos |
| `solicitudes_aprobadas` | Solicitudes aprobadas (con resolución/autorización) |
| `proyectos` | Proyectos creados tras la aprobación (Accounts) |
| `recursos` | Recursos asignados por proyecto |
| `notificaciones` | Notificaciones internas por usuario |
| `noticias` | Noticias publicadas |
| `configuracion_sistema` | Nombre del producto y logo personalizables |

La app ejecuta `db.create_all()` al iniciar; también puede aplicarse el
esquema manualmente:

```bash
psql -U postgres -d CLUSTER_NIDTEC -f database_schema.sql
```

---

## 5. Datos reales del clúster (`slurm_data.py`)

Nuevo módulo que lee `slurm_acct_db.sql` (Slurm Accounting / MariaDB) y
expone métricas reales **solo con la biblioteca estándar** (sin pandas):

| Función | Devuelve |
| --- | --- |
| `overview()` | Totales: jobs, jobs GPU, usuarios activos, CPU-h y GPU-h acumulados y del último mes |
| `monthly_usage()` | Serie mensual real de CPU-h y GPU-h (9 meses: Nov 25 → Jul 26) |
| `job_breakdown()` | Uso por usuario, por software y por nodo (`c1–c4`) |
| `recent_jobs(n)` | Últimos trabajos con estado real (COMPLETED / FAILED desde exit code) |
| `job_queue(n)` | Vista estilo `sacct` de los trabajos recientes |

También define:
- `USER_NAMES`: mapa UID Unix → usuario (ccappo, jcolbes, jferreira, ajara,
  eyala, jperez, vmartinez, gespinola, proy_ia_marcas, mcastro, aroman…).
- `NODES` / `GPU_NODES`: nodos `c1…c4`; `c4` es el nodo GPU.

### Datos reales destacados (referencia)

- 235 trabajos en total (207 con tiempos válidos), 60 con GPU.
- 12 usuarios activos; CPU-h acumulados ≈ 2 597 h (cómputo de jobs).
- Carga mensual real (tabla de uso): Jul 26 → ~29 024 CPU-h y ~1 350 GPU-h.
- Cargas por nodo: `c4` el de mayor CPU-h (nodo exclusivo GPU, usuario mcastro).

### Página integrada hoy

- **`/recursos`** muestra: tarjetas de trabajos, carga CPU/GPU mensual,
  usuarios activos, tarjetas de uso (CPU/RAM/GPU), particiones reales
  (`normal`: c1–c3 · `gpu`: c4) y tarjetas por nodo con jobs y CPU-h/GPU-h
  reales. Conserva la sonda SSH (si hay credenciales) para carga en vivo;
  si no, usa los datos de Slurm Accounting.

Para usar el módulo fuera de la web:

```powershell
.\venv\Scripts\python.exe slurm_data.py
```

---

## 6. Rutas principales (`app.py`)

| Ruta | Módulo |
| --- | --- |
| `/` | Landing |
| `/login` `/registro` `/logout` | Autenticación (captcha, bcrypt, sesiones) |
| `/recuperar_password` `/reset_password/<token>` | Recuperación por correo (token 1 h) |
| `/dashboard` | Panel: solicitudes y notificaciones |
| `/solicitud` | Crear solicitud |
| `/solicitud/<id>/aceptar` `/rechazar` `/borrar` `/editar` | Flujo de aprobación |
| `/solicitud/<id>/pdf` | PDF de la solicitud (FPDF, colores institucionales) |
| `/proyectos` | Proyectos como Accounts |
| `/recursos` | **Recursos reales del clúster (Slurm Accounting + SSH)** |
| `/analisis_predictivo` (+`/historial`) | Predicción y bonus [solo admin] |
| `/administracion` `/admin/open-code` `/api/submit-job` | Panel de administración y envío SBATCH |
| `/terminal` `/terminal/exec` | Terminal SSH interactiva (WebSocket) |
| `/usuarios` `/promover/<id>` `/degradar/<id>` | Gestión de usuarios/roles |
| `/noticias` `/noticias/crear` `/noticias/eliminar/<id>` | Noticias |
| `/configuracion` `/configuracion/guardar` | Configuración (nombre/logo) |
| `/cargar-csv` `/exportar-csv` | Importación/exportación masiva |
| `/api/submit-job` | Envío de trabajos (sbatch) |
| `/_` extra | Extensión de sesión, tiempo de sesión, perfil, avatar, etc. |

---

## 7. Puesta en marcha

1. **Requisitos:** Python 3.10+, PostgreSQL en ejecución.
2. **Crear BD y esquema:**
   ```pwsh
   CREATE DATABASE "CLUSTER_NIDTEC" WITH ENCODING 'UTF8';
   psql -U postgres -d CLUSTER_NIDTEC -f database_schema.sql
   ```
3. **Entorno:**
   ```pwsh
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
4. **Configurar** credenciales SMTP/SSH y BD en `app.py` (o variables de
   entorno).
5. **Ejecutar:**
   ```pwsh
   python app.py
   ```
   → `http://localhost:5000`

> Verificación rápida de sintaxis: `python -m py_compile app.py`.

---

## 8. Uso básico

1. **Registrarse / iniciar sesión.** El primer usuario se registra marcando
   «administrador»; el resto son usuarios normales (promovibles desde
   **Usuarios**).
2. **Crear una solicitud** de uso con facultad, carrera, tutor, proyecto,
   fechas y software requerido.
3. Un **administrador** la acepta/rechaza desde el panel → al aceptarla se
   genera la aprobación y el **Proyecto** (Account).
4. Consultar **Recursos** (particiones y nodos reales), **Proyectos** y
   **Análisis predictivo** (admin).
5. En **Administración**, enviar trabajos eligiendo partición, account y QOS
   (genera `#SBATCH --account= --qos=`).
6. Informes estándar de Slurm:
   ```bash
   sacctmgr show assoc format=Cluster,Account,User,Partition,QOS
   sreport cluster AccountUtilizationByUser Start=2026-01-01 End=2026-12-31
   ```

---

## 9. Sesiones y seguridad

- Sesión: **20 min admin / 40 min usuario** (techo 2 h), con aviso de
  expiración y botón «Extender sesión».
- Captcha matemático en el login.
- Contraseñas con bcrypt; tokens de recuperación caducan en 1 h.
- Terminal PTY solo para administradores; `/terminal/exec` bloquea comandos
  destructivos por lista negra.
- ⚠️ Las credenciales SMTP/SSH y la BD están embebidas en `app.py`: **no
  publicar el repositorio** sin migrarlas a variables de entorno.

---

## 10. Pendiente / notas

- `analisis_predictivo.html` y `proyectos.html` aún muestran datos del
  portal (solicitudes) o proyecciones simuladas; la integración de datos
  reales de Slurm está completada **solo** en `recursos.html` + `/recursos`.
- QR de la imagen de flujo de templates en `static/img/flujo_templates.png`
  (referencia de rediseño).