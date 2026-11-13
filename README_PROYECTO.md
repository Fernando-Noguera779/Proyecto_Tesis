# FNCLust System — Gestión del Cluster NIDTEC

Sistema web de gestión para el **Cluster de Computación Científica del NIDTEC**
(Núcleo de Investigación y Desarrollo Tecnológico — Facultad Politécnica, UNA).

Permite administrar el ciclo de vida completo de los recursos del clúster:
solicitud de acceso por parte de investigadores y estudiantes, aprobación
administrativa, creación de proyectos, contabilización de consumo estilo
**Slurm Accounting**, monitoreo de nodos y envío de trabajos (`sbatch`).

---

## Características

| Módulo | Descripción |
| --- | --- |
| **Autenticación** | Registro, login con captcha matemático, recuperación de contraseña por correo (token con expiración), sesiones con expiración automática (20 min admin / 40 min usuario). |
| **Solicitudes** | Formulario institucional de solicitud de recursos con autocompletado de Facultad/Carrera (permite agregar valores nuevos), exportación a PDF, edición/eliminación según permisos. |
| **Flujo de aprobación** | `solicitudes` → `solicitudes_aprobadas` (con número de resolución) → `proyectos`. Notificaciones in-app + correo al solicitante. |
| **Proyectos como Accounts** | Vista tipo *Slurm Accounting*: cada proyecto se presenta como un **Account** con su **Association**, límites **QOS** (`GrpTRES`, MaxWall) y **FairShare**, sobre las particiones del clúster. Incluye referencia de comandos `sacctmgr`. |
| **Recursos** | Monitoreo en tiempo real de nodos vía SSH (CPU/RAM/GPU), agrupados por **particiones** (`normal`, `gpu`). |
| **Panel de administración** | Envío de trabajos SBATCH con selección de **Partición**, **Account (proyecto)** y **QOS** (genera `#SBATCH --account=` / `--qos=`), vista previa del script y terminal interactiva (PTY + xterm.js). |
| **Terminal SSH** | Terminal remota por WebSocket para administradores; comandos peligrosos bloqueados por lista negra. |
| **Análisis predictivo** | Proyección de saturación GPU, cola de trabajos estilo `sacct`, fair-share por usuario y recomendaciones automáticas. |
| **Noticias y notificaciones** | Publicación de noticias (con envío masivo opcional por correo) y notificaciones internas. |
| **Importación CSV** | Carga masiva de solicitudes históricas y exportación completa a CSV. |
| **Configuración** | Nombre del producto e icono personalizables desde la interfaz (persistidos en BD). |

---

## Modelo de contabilización (Slurm Accounting)

El sistema adopta el modelo conceptual de Slurm para repartir el pool común
de recursos entre proyectos de investigación:

```text
CLUSTER NIDTEC  (particiones por tipo de recurso: normal · gpu)
 │
 ├── Account: proyecto_arasy          FairShare=50   QOS: cpu=64, gres/gpu=2
 │      └── Association: responsable → usuario1..n
 ├── Account: proyecto_websec         FairShare=30   QOS: cpu=48, gres/gpu=1
 └── Account: docencia                FairShare=20   QOS: cpu=32
```

- **Account = Proyecto**: identifica y contabiliza el consumo
  (`sacct -A proyecto_x`, `sreport cluster AccountUtilizationByUser`).
- **QOS = límite simultáneo**: tope de recursos en uso al mismo tiempo vía
  `GrpTRES`; los trabajos en exceso quedan en cola, no se rechazan.
- **FairShare = prioridad**: peso que reparte prioridad según participación y
  uso histórico, evitando monopolización sin dejar nodos ociosos.
- **Particiones = tipos de recurso**: separan CPU general de GPU; no se
  dedican nodos completos a proyectos.

Al aprobarse una solicitud se crea el proyecto formal; los jobs enviados desde
el panel quedan asociados a su Account/QOS mediante
`sbatch --account=proyecto_x --qos=qos_x`.

---

## Stack tecnológico

- **Backend:** Python 3.10+ / Flask 3.x, Flask-SQLAlchemy, Flask-Bcrypt,
  Flask-SocketIO (terminal PTY), fpdf2 (PDF), Paramiko (SSH).
- **Base de datos:** PostgreSQL (`psycopg2-binary`).
- **Frontend:** Bootstrap 5.3, Font Awesome, xterm.js, Jinja2 templates,
  JavaScript vanilla (dark mode, sidebar, autocompletado).

## Estructura del proyecto

```text
├── app.py                  # Aplicación principal (rutas, modelos, SocketIO)
├── database_schema.sql     # Esquema completo de la base de datos
├── requirements.txt        # Dependencias Python
├── templates/              # Vistas Jinja2
│   ├── index.html          # Landing institucional
│   ├── dashboard.html      # Panel principal
│   ├── solicitud.html      # Formulario de solicitud (+ autocompletado)
│   ├── proyectos.html      # Proyectos como Accounts de Slurm
│   ├── recursos.html       # Particiones y nodos
│   ├── administracion.html # Envío de jobs + terminal
│   └── ...
└── static/
    ├── css/  js/           # Estilos y scripts propios
    └── uploads/            # Fotos de perfil y logos subidos
```

---

## Puesta en marcha

### 1. Requisitos previos

- Python 3.10 o superior
- PostgreSQL en ejecución
- (Opcional) Acceso SSH a un nodo Linux del clúster para monitoreo/terminal

### 2. Crear la base de datos

```sql
CREATE DATABASE "CLUSTER_NIDTEC" WITH ENCODING 'UTF8';
```

Luego aplicar el esquema:

```bash
psql -U postgres -d CLUSTER_NIDTEC -f database_schema.sql
```

> La aplicación también ejecuta `db.create_all()` al iniciarse, por lo que
> puede crear las tablas automáticamente si la conexión es correcta.

### 3. Instalar dependencias

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1          # Windows
pip install -r requirements.txt
```

### 4. Configurar credenciales

Los siguientes valores están definidos directamente en `app.py` y deben
ajustarse a tu entorno (**recomendado: migrarlos a variables de entorno**):

| Variable en código | Uso |
| --- | --- |
| `SQLALCHEMY_DATABASE_URI` | Conexión PostgreSQL (usuario, contraseña, host, BD). |
| `SMTP_SERVER` / `SMTP_PORT` / `SMTP_USERNAME` / `SMTP_PASSWORD` | Envío de correos (bienvenida, recuperación, notificaciones). |
| `SSH_CREDENTIALS` | Credenciales SSH por correo de usuario para monitoreo y terminal. |

### 5. Ejecutar

```powershell
python app.py
```

La aplicación queda disponible en `http://localhost:5000`.

> El primer usuario puede registrarse marcando la opción de administrador;
> los siguientes se crean como usuarios normales (promovibles desde
> **Usuarios**).

---

## Uso básico

1. **Registrarse / iniciar sesión** en el sistema.
2. Completar una **Solicitud de uso** indicando facultad, carrera, tutor,
   proyecto, fechas y software requerido.
3. Un **administrador** acepta o rechaza la solicitud desde el panel:
   al aceptarse se generan los registros de aprobación y el **Proyecto**
   (Account) correspondiente.
4. Consultar **Proyectos** (Accounts con QOS/FairShare), **Recursos**
   (particiones y nodos) y enviar trabajos desde el **Panel de
   Administración** eligiendo partición, account y QOS.
5. Generar informes de utilización desde Slurm:
   ```bash
   sacctmgr show assoc format=Cluster,Account,User,Partition,QOS
   sreport cluster AccountUtilizationByUser Start=2026-01-01 End=2026-12-31
   ```

---

## Notas de seguridad

- Las credenciales SMTP/SSH están embebidas en `app.py`: **no publicar el
  repositorio sin migrarlas** a variables de entorno o un gestor de secretos.
- La terminal PTY está restringida a sesiones de administrador; el endpoint
  `/terminal/exec` bloquea comandos destructivos (`rm -rf`, `mkfs`, etc.),
  pero no sustituye un control de acceso real en el clúster.
- Los tokens de recuperación de contraseña expiran en 1 hora.

---

## Licencia

Uso interno — Facultad Politécnica, Universidad Nacional de Asunción (UNA).
