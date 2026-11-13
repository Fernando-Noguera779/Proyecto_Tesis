# Auditoría de Pruebas — Software de Gestión de Clúster

## Pruebas de Ingeniería de Software

| Área | Prueba | Estado | Observación |
| --- | --- | --- | --- |
| Pruebas Unitarias | Verificación de funciones y módulos de forma aislada | PENDIENTE |  |
| Pruebas de Integración | Interacción entre módulos, base de datos y servicios | PENDIENTE |  |
| Pruebas de Carga/Estrés | Comportamiento bajo concurrencia y volúmenes altos | PENDIENTE |  |
| Pruebas de Regresión | Ausencia de fallos tras cambios o actualizaciones | PENDIENTE |  |
| Pruebas de Failover | Recuperación y continuidad ante caída de componentes | PENDIENTE |  |

## Pruebas de Seguridad

| Área | Prueba | Estado | Observación |
| --- | --- | --- | --- |
| RBAC/Autenticación | Control de acceso por roles y validación de credenciales | PENDIENTE |  |
| Cifrado TLS | Cifrado del tráfico en tránsito y configuración del certificado | PENDIENTE |  |
| Escaneo de Puertos | Exposición de servicios y puertos abiertos | PENDIENTE |  |
| Auditoría de Logs | Registro, integridad y trazabilidad de eventos | PENDIENTE |  |
| Versiones de Runtime (CVEs) | Detección de vulnerabilidades en dependencias y runtimes | PENDIENTE |  |

## Notas de Corrección

### Correcciones implementadas (2026-11-13)

| # | Hallazgo | Corrección aplicada |
| --- | --- | --- |
| C1 | `SECRET_KEY` hardcodeada: permitía forjar sesiones y tokens de recuperación | Se lee de `SECRET_KEY` (`.env`); si falta se genera y persiste en `.secret_key` (ignorado por git) |
| C2 | Depurador de Werkzeug expuesto en `/console` | Bloqueado con 404; `debug` desactivado por defecto (`FLASK_DEBUG=1` para activarlo) y aborta si se expone en red |
| C3 | Credenciales Gmail, PostgreSQL y SSH hardcodeadas | Movidas a `.env` (no versionado); `.env.example` documenta las claves. Sin valores por defecto en el código |
| C4 | Fallback SSH universal `root/root` | La terminal usa `SSH_USER`/`SSH_PASSWORD`/`SSH_KEY_PATH`; sin configurar, la terminal queda deshabilitada |
| C5 | Clave HMAC de la API visible en la cookie de sesión | Ya no se guarda en la sesión; se muestra una sola vez en la respuesta de rotación |
| A1 | Sin protección CSRF | Token por sesión (campo `_csrf_token` / cabecera `X-CSRF-Token`) en todos los POST; `/api/slurm/push` exento por firmar con HMAC |
| A2 | Captcha legible en la cookie firmada | Respuesta guardada en el servidor con nonce y TTL; la cookie solo lleva el nonce |
| A3 | Acciones destructivas por GET | `promover`, `degradar`, `rechazar`, `enviar-bienvenida-todos`, `noticias/eliminar`, `test-correo`, `notificaciones/limpiar` y `logout` ahora son POST |
| A4 | Sin límite de intentos | Rate limit de login (5 por cuenta / 20 por IP cada 15 min, incluye fallos de captcha) y de recuperación de contraseña |
| A5 | Contraseñas débiles | Mínimo 10 caracteres con letra y número (`PASSWORD_MIN_LEN`) en registro y reset |
| A6 | Uploads sin validación real | Imágenes validadas y re-codificadas con Pillow; límite de 5 MB (`MAX_CONTENT_LENGTH`) |
| A7 | Errores con traza y detalles internos al cliente | Respuestas genéricas; la traza queda solo en el log/panel de administración |
| A8 | Cabeceras de seguridad ausentes | CSP, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`; cookies `HttpOnly`/`SameSite` (y `Secure` con HTTPS) |
| A9 | CORS de Socket.IO abierto (`*`) | Mismo origen por defecto; configurable con `SOCKETIO_ALLOWED_ORIGINS` |
| A10 | Ruta `/solicitudes/borrar-todas` inexistente (404) | Implementada, solo admin y por POST con CSRF |
| A11 | Un formulario viejo (pestaña abierta antes de reiniciar) dejaba un 400 de CSRF sin salida | Los navegadores vuelven al formulario con un aviso y un token nuevo (303); las páginas HTML se sirven con `Cache-Control: no-store` |
| C6 | La `SECRET_KEY` de ejemplo de `.env.example` pasaba la validación de longitud | Se rechazan los valores de ejemplo y se genera/persiste una clave real |

### Credenciales a rotar (urgente)

Las credenciales anteriores quedaron expuestas en el código y en el historial de
git (`app.py.bak`, `app.py.bak_20261028_150905`). Cambiarlas en los servicios
correspondientes y actualizar `.env`:

1. Contraseña de aplicación de Gmail (`SMTP_PASSWORD`).
2. Contraseña del usuario PostgreSQL (`DB_PASSWORD`).
3. Contraseña SSH del clúster/ARANDU (`SSH_PASSWORD`, `ARANDU_PASSWORD`).
4. Purga del historial de git (los backups ya se destrackearon del índice, pero
   siguen en los commits anteriores). Herramienta sugerida: `git filter-repo`
   y luego rotar las claves igualmente.

### Entornos

- **Linux (producción, `fnoguera@kepri`)**: PostgreSQL obligatorio, `.env` con
  `SSH_STRICT_HOST_KEY=1` y credenciales reales. Servir detrás de HTTPS y poner
  `SESSION_COOKIE_SECURE=1`.
- **Windows (desarrollo / clúster virtual)**: puede usar SQLite de respaldo si
  no hay PostgreSQL; `SSH_STRICT_HOST_KEY=0` solo para el contenedor local sin
  `known_hosts`.

#### Puesta en marcha en Linux (kepri)

```bash
cd ~/cluster-nidtec
cp .env.example .env
nano .env                      # completar DB_PASSWORD, SMTP_*, SSH_*, SECRET_KEY
chmod 600 .env
./venv/bin/python scripts/verificar_entorno.py
sudo systemctl restart cluster-nidtec.service
journalctl -u cluster-nidtec -n 40 --no-pager
```

El arranque debe mostrar `[BD] Base de datos en uso: localhost:5432/CLUSTER_NIDTEC`
sin el bloque `[BD] ERROR: no se pudo conectar o migrar PostgreSQL`. Si aparece,
la contraseña de PostgreSQL del `.env` no es correcta o el servicio no está activo.

Para generar la clave:

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```


### Verificación

```bash
python -m py_compile app.py virtual_cluster.py
python scripts/security_smoke.py --base http://127.0.0.1:5000
```

El script comprueba cabeceras, flags de cookies, `/console` 404, rutas
protegidas, rechazo de POST sin CSRF, métodos GET ya no permitidos, cookie
forjada con la clave antigua y (con `--rate-limit`) el bloqueo por intentos.

Durante la verificación se corrigieron dos defectos visibles en la interfaz:
`app.py` tenía texto con mojibake (`Ã³` en lugar de `ó`, heredado de ediciones
con PowerShell) y `templates/recursos.html` cargaba una hoja de jQuery UI desde
`ajax.googleapis.com` que la CSP bloqueaba (error en la consola del navegador).
Ambos quedaron corregidos; el código y las plantillas se guardan en UTF-8.

