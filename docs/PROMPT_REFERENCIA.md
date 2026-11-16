# PROMPT_REFERENCIA.md

Documento de contexto para sesiones de ingeniería y seguridad del proyecto
`cluster-nidtec`. Uso: cuando el agente pierda el hilo, decirle
"lee docs/PROMPT_REFERENCIA.md y continúa". No se modifica salvo cambio real
de stack, entorno o estado de las herramientas.

---

## ENTORNO

- Desarrollo en **Windows** (editor, Git, pruebas rápidas). Servicio en
  **kepri** (Ubuntu), arrancado con `systemd` (`cluster-nidtec.service`).
- Flujo: editar en Windows → push → (en kepri) pull → `systemctl restart` →
  verificar.
- En sesiones sin acceso a kepri: **no hay SSH**, **no hay systemd**. **SÍ hay
  PostgreSQL 17 local** (servicio `postgresql-x64-17`, base `CLUSTER_NIDTEC`),
  así que se puede probar BD real en Windows con psycopg2. Herramientas
  locales: `bandit`, `pip-audit`, `grep`/`Select-String`,
  `python -m py_compile`, `pytest` si aplica, `flask run` solo si no
  requiere BD.
- **Distingue siempre** en las respuestas:
    - (a) pasos para Windows ejecutables ya;
    - (b) pasos "pendiente en kepri" (pull, pip install, daemon-reload/restart,
      curl, journalctl, systemd-analyze security, permisos POSIX, SELECT 1).

## STACK (resumen)

- Flask 3.x / Python 3.10, SQLAlchemy + psycopg2, PostgreSQL `CLUSTER_NIDTEC`
  en `localhost:5432` (kepri; en Windows hay PostgreSQL 17 local con la misma
  base, servicio `postgresql-x64-17`).
- `app.py` ~5400 líneas, templates Jinja2, service systemd
  `cluster-nidtec.service` con drop-in de hardening
  (`systemd-analyze security` = 2.7 OK).
- Auth bcrypt, CSRF por sesión (`_csrf_token` / `_CSRF_FIELD` /
  `_CSRF_HEADER`), CSP con nonce, `SECRET_KEY` desde entorno o `.secret_key`
  (permisos 600, en `.gitignore`).
- SSH con paramiko (helpers `_ssh_*`), Slurm HMAC (`POST /api/slurm/push`),
  SMTP con smtplib, terminal web con `subprocess.run` en listas (nunca
  `shell=True`).
- Migraciones idempotentes en `run_migrations()` dentro de `app.py`.
- `.env` y `.secret_key` en `.gitignore`, permisos 600 en kepri. En Windows
  pueden no existir; no crearlos con valores reales.

## REGLAS DURAS

1. **Secretos**: nunca escribir contraseñas, tokens ni claves en código ni
   ejemplos. Usar `os.getenv("NOMBRE")` y documentar en `.env.example` sin
   valor. Si falta una variable en kepri, indicar `read -s VAR` a ejecutar allí.
2. **Rutas y encoding**: no hardcodear rutas absolutas de Windows ni Linux.
   Usar `os.path` / `pathlib` / entorno. Archivos nuevos en UTF-8 y LF.
3. **Código peligroso**: nada de `eval`, `exec`, `pickle` con datos externos
   ni `subprocess` con `shell=True` y entrada de usuario. Para HTML dinámico
   usar templates Jinja2 (no `render_template_string` con input). Tokens y
   nonces con `secrets`, no `random`.
4. **SSH**: nunca `AutoAddPolicy()`. Usar `RejectPolicy()` o validación contra
   `known_hosts` (hay un B507 pendiente en `app.py:328`).
5. **CSRF**: mantener el patrón existente en cualquier formulario POST nuevo.
   No duplicar la lógica de URL de BD ni `_obtener_secret_key()`.
6. **Migraciones**: idempotentes (`IF NOT EXISTS` / `ADD COLUMN IF NOT EXISTS`)
   y dentro de `run_migrations()`.
7. **Escritura nueva en disco / red nueva / capacidades nuevas**: avisar y
   anotar "revisar drop-in en kepri" (`ReadWritePaths`, `RestrictAddressFamilies`,
   `CapabilityBoundingSet`).
8. **Dependencias**: si se añaden, actualizar `requirements.txt`, indicar
   `apt install` en Linux y equivalente en Windows, recordar re-ejecutar
   `pip-audit`.
9. **BD tocada en Windows**: probar contra el PostgreSQL 17 local
   (`postgresql-x64-17`, base `CLUSTER_NIDTEC`) con `SELECT 1` real. Solo usar
   mock / SQLite en memoria / revisión estática si el PostgreSQL local no está
   disponible, y en ese caso anotar las queries a verificar en kepri.
10. **No pedir** `.env`, `.secret_key` ni contraseñas al usuario.

## FORMATO DE RESPUESTA

1. **Riesgo** (1 línea si hay).
2. **Archivos:líneas** afectadas.
3. **Código / diff**.
4. **Windows (ahora)**: comandos ejecutables ya.
5. **Pendiente en kepri**: comandos para el retorno.
6. **Verificación**: herramienta a re-ejecutar en Windows + resultado esperado
   + qué queda pendiente en kepri.

Si hay alternativas: ordenar por riesgo (menor primero) y recomendar una.
No hacer preguntas de aclaración salvo ambigüedad bloqueante. Si falta un
dato, asumir la opción de menor riesgo, declararlo y seguir.

## HERRAMIENTAS DE VERIFICACIÓN

| ID | Herramienta / comando | Ámbito | Estado de referencia |
|----|-----------------------|--------|----------------------|
| A | `systemd-analyze security cluster-nidtec.service` | Linux-only (kepri) | 2.7 OK |
| B | `pip-audit` | Windows + kepri | 83 vulns en 9 paquetes (pillow, cryptography, werkzeug, python-socketio, fpdf2, eventlet, dnspython, setuptools, filelock) |
| C | `bandit -r app.py` | Windows + kepri | 36 hallazgos: 1 High B507 (`app.py:328`); 10 Medium B601 (`exec_command` líneas 3696,3698,4233,4550,4780,4784,4789,4792,4793,4795); Low B404/B110/B311 (`app.py:967-968`)/B603/B606 (`app.py:4901`) |
| D | `grep -n "render_template_string\|Markup\|safe" app.py` (PowerShell: `Select-String -Path app.py -Pattern "render_template_string|Markup|safe"`) | Windows + kepri | Sin uso peligroso; `from markupsafe import escape` (L25) y CSP nonce (L943-944, 969) |
| E | `git check-ignore .env .secret_key` + `git log --all --full-history -- .env .secret_key` | Windows | Ignorados y fuera del historial |
| F | `systemctl status` / `journalctl -u cluster-nidtec.service` / `curl 127.0.0.1:5000/login` | Linux-only (kepri) | Servicio active, responde 5000 |
| G | Lynis / Tiger / OpenSCAP | Linux-only, opcional | No instaladas |

## PLANTILLAS DE TAREA

- `Corrige B507 en app.py:328 (AutoAddPolicy→RejectPolicy con known_hosts) sin romper _ssh_* ni el flujo SSH actual.`
- `Añade endpoint GET /health que haga SELECT 1 y devuelva JSON {status,db,version}; sin tocar templates ni CSRF.`
- `Actualiza requirements.txt a las versiones sin CVE de pip-audit (pillow, cryptography, werkzeug, python-socketio, fpdf2, eventlet, dnspython, setuptools, filelock); indica impacto en Windows vs kepri.`
- `Revisa B601 en app.py:4780-4795: valida/escapa usuario_unix antes de exec_command; mantén compatibilidad con el flujo actual.`
- `Cambia random→secrets en _nueva_captcha (app.py:967-968); B311 debe desaparecer de bandit.`
- `Añade tests pytest para _password_valida y _csrf_token sin BD; indica cómo correrlos en Windows.`
- `Sustituye flask run por gunicorn en kepri: dame drop-in systemd + comandos de verificación; no toques la unit principal.`

## PROMPT CORTO PARA OPENCODE

Pegar al inicio de cada sesión de OpenCode (sustituyendo `<TAREA>`):

```
Contexto: Flask/Python3.10 en Windows (sin SSH a kepri, con PostgreSQL 17 local: `CLUSTER_NIDTEC`). Repo Git compartido con kepri. Distingue SIEMPRE "Windows ahora" vs "pendiente en kepri".

Reglas duras:
- No secretos en código. os.getenv(). Si falta var en kepri, da `read -s VAR`.
- No rutas absolutas Windows/Linux. os.path/pathlib/entorno. UTF-8, LF.
- No eval/exec/pickle externo/shell=True con input. Jinja2 templates, no render_template_string con input. secrets, no random.
- SSH: RejectPolicy/known_hosts, nunca AutoAddPolicy (B507 en app.py:328).
- CSRF: reusa _csrf_token/_CSRF_FIELD/_CSRF_HEADER en POST nuevos.
- Migraciones: idempotentes en run_migrations() de app.py.
- Escritura nueva en disco/red/caps → avisar y anotar "revisar drop-in en kepri".
- Deps nuevas: actualizar requirements.txt, indicar apt en Linux + equivalente Windows, recordar pip-audit.
- BD tocada en Windows: probar contra el PostgreSQL 17 local (`CLUSTER_NIDTEC`) con `SELECT 1` real; solo mock/SQLite si no está disponible, y anotar lo pendiente para kepri.
- No pidas .env ni .secret_key ni contraseñas.

Formato de salida (obligatorio, sin preguntas previas):
1. Riesgo (1 línea si hay).
2. Archivos:líneas afectadas.
3. Código/diff.
4. "Windows (ahora)": comandos ejecutables ya.
5. "Pendiente en kepri": comandos para el retorno.
6. "Verificación": herramienta a re-ejecutar en Windows + resultado esperado + qué queda en kepri.
Si hay alternativas: ordenar por riesgo, recomendar una.

No hagas preguntas de aclaración salvo ambigüedad bloqueante. Si falta un dato, asume la opción de menor riesgo, decláralo y sigue.

TAREA: <TAREA>
```