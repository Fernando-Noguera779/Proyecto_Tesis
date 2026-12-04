# -*- coding: utf-8 -*-
from flask import (Flask, render_template, request, redirect, url_for, flash,
                   session, make_response, jsonify, abort, send_from_directory,
                   has_request_context)
import paramiko
import re
import io
import csv
import math
import json
import time
from fpdf import FPDF
from flask_sqlalchemy import SQLAlchemy
from flask_bcrypt import Bcrypt
from datetime import datetime, timedelta
import os
import sys
import shutil
import subprocess
import threading
import shlex
import signal
import tempfile
import select
import struct
from werkzeug.utils import secure_filename
from markupsafe import escape

try:
    from PIL import Image
    _HAS_PIL = True
except ImportError:  # pragma: no cover
    _HAS_PIL = False
from sqlalchemy.orm import selectinload
from flask_socketio import SocketIO, emit
import smtplib
import ssl
import traceback
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from itsdangerous import URLSafeTimedSerializer
# ── API REST SLURM (HMAC) ─────────────────────────────────────────────
import hmac
import hashlib
import base64
import secrets
import socket
from functools import wraps

# ── Sistema de detección de errores (reporta archivo:línea en la carpeta) ──
from errores import (
    registrar_error, leer_errores, limpiar_errores, resumen_por_ubicacion,
)

# Datos reales del clúster desde slurm_acct_db.sql (Slurm Accounting)
import slurm_data

# ── PTY conditionally available (Linux only) ──
try:
    import pty
    import fcntl
    import termios
    _HAS_PTY = True
except ImportError:
    _HAS_PTY = False

# ── Detección de plataforma (Windows para desarrollo / Linux para producción) ──
IS_WINDOWS = os.name == 'nt'
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _cargar_env_local():
    """Carga BASE_DIR/.env sin dependencias externas.

    Las variables ya definidas en el entorno tienen prioridad. El archivo
    .env está en .gitignore y es el único lugar donde deben vivir secretos.
    """
    ruta = os.path.join(BASE_DIR, '.env')
    if not os.path.isfile(ruta):
        return
    try:
        with open(ruta, 'r', encoding='utf-8') as fh:
            for linea in fh:
                linea = linea.strip()
                if not linea or linea.startswith('#') or '=' not in linea:
                    continue
                clave, valor = linea.split('=', 1)
                clave = clave.strip()
                valor = valor.strip().strip('"').strip("'")
                if clave:
                    os.environ.setdefault(clave, valor)
    except OSError:
        pass


_cargar_env_local()

# Validación de la terminal Slurm (allowlist de comandos/flags y modo seguro).
# Se importa después de cargar .env para que SLURM_TERMINAL_ACCIONES aplique.
import slurm_terminal  # noqa: E402

# En Windows la consola usa cp1252 por defecto y cualquier emoji o caracter
# fuera de esa tabla en un print lanza UnicodeEncodeError. Eso rompía el
# envío de correos (el print de éxito/error abortaba la petición con 500).
if IS_WINDOWS:
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass

# ── Fix Flask 3.x compat: RequestContext.session has no setter ──
from flask.ctx import RequestContext
if not hasattr(RequestContext, '_session_setter'):
    def _session_setter(self, value):
        object.__setattr__(self, '_session', value)
    RequestContext.session = property(RequestContext.session.fget, _session_setter)
    RequestContext._session_setter = True

app = Flask(__name__)

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
app.logger.setLevel(logging.INFO)


_PLACEHOLDERS_SECRET = {
    'generar-con-python-secrets-token-hex-32',
    'cambiar-esta-clave',
    'changeme',
}


def _obtener_secret_key():
    """SECRET_KEY desde el entorno; si falta, se genera una y se persiste.

    Nunca se usa una clave hardcodeada: eso permitía forjar sesiones y
    tokens de recuperación de contraseña (ver auditoría C1).
    """
    clave = (os.environ.get('SECRET_KEY') or '').strip()
    if clave.lower() in _PLACEHOLDERS_SECRET:
        print('[SEGURIDAD] SECRET_KEY de ejemplo detectada; se genera una real.',
              file=sys.stderr)
        clave = ''
    if len(clave) >= 32:
        return clave
    if clave:
        print('[SEGURIDAD] SECRET_KEY demasiado corta; se ignora.', file=sys.stderr)

    ruta = os.path.join(BASE_DIR, '.secret_key')
    try:
        if os.path.isfile(ruta):
            with open(ruta, 'r', encoding='utf-8') as fh:
                guardada = fh.read().strip()
            if len(guardada) >= 32:
                return guardada
        nueva = secrets.token_hex(32)
        with open(ruta, 'w', encoding='utf-8') as fh:
            fh.write(nueva)
        try:
            os.chmod(ruta, 0o600)
        except OSError:
            pass
        print('[SEGURIDAD] SECRET_KEY generada en .secret_key (agregala a .env).',
              file=sys.stderr)
        return nueva
    except OSError:
        # Último recurso: clave efímera (las sesiones se invalidan al reiniciar).
        print('[SEGURIDAD] No se pudo persistir la SECRET_KEY; usando una efímera.',
              file=sys.stderr)
        return secrets.token_hex(32)


app.secret_key = _obtener_secret_key()

# ── Cookies y sesión ────────────────────────────────────────────────
app.config.update(
    PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    # Activar con SESSION_COOKIE_SECURE=1 cuando se sirva por HTTPS.
    SESSION_COOKIE_SECURE=(os.environ.get('SESSION_COOKIE_SECURE', '0').strip() == '1'),
    MAX_CONTENT_LENGTH=int(os.environ.get('MAX_CONTENT_LENGTH') or 5 * 1024 * 1024),
)
SESSION_ADMIN_MIN = 20
SESSION_USER_MIN = 40
WARNING_SECONDS = 60
PASSWORD_MIN_LEN = int(os.environ.get('PASSWORD_MIN_LEN') or 10)
DEBUG = (os.environ.get('FLASK_DEBUG', '0').strip() == '1')
# Versión de la aplicación, expuesta por GET /health (sin datos sensibles).
APP_VERSION = (os.environ.get('APP_VERSION') or '1.0.0').strip()

UPLOAD_FOLDER = os.path.join(BASE_DIR, 'static', 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

# Los logos del producto se guardan FUERA del árbol de la aplicación: en el
# servidor de producción el directorio de la app está montado en solo lectura.
# /tmp es escribible por el usuario del servicio (fnoguera), se limpia al
# reiniciar la máquina y no expone archivos subidos como si fueran estáticos.
# FNCLUST_LOGO_FOLDER permite cambiar la ubicación sin tocar el código.
LOGO_FOLDER = os.environ.get('FNCLUST_LOGO_FOLDER') or (
    os.path.join(tempfile.gettempdir(), 'fnclust_logos') if IS_WINDOWS
    else '/tmp/fnclust_logos'
)
app.config['LOGO_FOLDER'] = LOGO_FOLDER
try:
    os.makedirs(LOGO_FOLDER, exist_ok=True)
except OSError as e:
    # No impedir el arranque: el error se reportará al intentar subir un logo.
    print(f'[LOGO] No se pudo crear {LOGO_FOLDER}: {e}', file=sys.stderr)

# Configuración de base de datos
# Prioridad:
#   1. DATABASE_URL si está definida.
#   2. En Windows: PostgreSQL local si el puerto 5432 responde; si no,
#      SQLite local (solo como respaldo para desarrollo sin PostgreSQL).
#   3. En Linux/producción: PostgreSQL.
# Las credenciales se leen del entorno (.env); no hay contraseñas por defecto.
_SQLITE_POR_DEFECTO = (
    'sqlite:///' + os.path.join(BASE_DIR, 'fnclust_dev.db').replace('\\', '/')
)


def _url_postgres():
    from urllib.parse import quote_plus
    usuario = os.environ.get('DB_USER') or 'postgres'
    password = os.environ.get('DB_PASSWORD') or ''
    host = os.environ.get('DB_HOST') or 'localhost'
    puerto = os.environ.get('DB_PORT') or '5432'
    nombre = os.environ.get('DB_NAME') or 'CLUSTER_NIDTEC'
    return (f"postgresql://{usuario}:{quote_plus(password)}"
            f"@{host}:{puerto}/{nombre}")


def _elegir_base_de_datos():
    url = os.environ.get('DATABASE_URL')
    if url:
        return url
    if not IS_WINDOWS:
        return _url_postgres()
    try:
        # Preferir PostgreSQL cuando el servidor local está disponible.
        with socket.create_connection(('127.0.0.1', 5432), timeout=1):
            return _url_postgres()
    except OSError:
        return _SQLITE_POR_DEFECTO


app.config['SQLALCHEMY_DATABASE_URI'] = _elegir_base_de_datos()
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Deja constancia de la base usada, sin mostrar la contraseña.
print(f"[BD] Base de datos en uso: {app.config['SQLALCHEMY_DATABASE_URI'].split('@')[-1]}")

if app.config['SQLALCHEMY_DATABASE_URI'].startswith('postgresql'):
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        "connect_args": {
            "options": "-c client_encoding=utf8"
        }
    }
else:
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {}

# ── Configuración de correo SMTP (Gmail / cualquier SMTP) ─────────────
# Sin credenciales por defecto: se leen de .env / variables de entorno.
SMTP_SERVER = os.environ.get('SMTP_SERVER') or 'smtp.gmail.com'
SMTP_PORT = int(os.environ.get('SMTP_PORT') or 587)
SMTP_USERNAME = (os.environ.get('SMTP_USERNAME') or '').strip()
SMTP_PASSWORD = os.environ.get('SMTP_PASSWORD') or ''
SMTP_FROM = os.environ.get('SMTP_FROM') or (
    f'FNClust System <{SMTP_USERNAME}>' if SMTP_USERNAME else 'FNClust System'
)
# SSL directo (puerto 465) o STARTTLS (587). Se puede forzar con SMTP_USE_SSL.
SMTP_USE_SSL = (
    (os.environ.get('SMTP_USE_SSL') or '').strip().lower() in ('1', 'true', 'yes', 'on')
    or SMTP_PORT == 465
)
SMTP_TIMEOUT = int(os.environ.get('SMTP_TIMEOUT') or 20)

# ── API REST SLURM: firma HMAC ────────────────────────────────────────
SLURM_HMAC_SECRET_ENV = os.environ.get('SLURM_HMAC_SECRET')
SLURM_MAX_SKEW_SECONDS = 300
_slurm_used_nonces = {}
_slurm_nonces_lock = threading.Lock()

# ── Serializador para tokens de recuperación ─────────────────────────
serializer = URLSafeTimedSerializer(app.secret_key, salt='password-reset')

db = SQLAlchemy(app)
bcrypt = Bcrypt(app)

# CORS de Socket.IO: por defecto solo mismo origen. Si hace falta otro
# origen, definirlo explícitamente en SOCKETIO_ALLOWED_ORIGINS (lista por comas).
_origenes_socketio = [
    o.strip() for o in (os.environ.get('SOCKETIO_ALLOWED_ORIGINS') or '').split(',')
    if o.strip()
]
_socketio_kwargs = {}
if _origenes_socketio:
    _socketio_kwargs['cors_allowed_origins'] = _origenes_socketio
if IS_WINDOWS:
    # eventlet/gevent dan problemas en Windows; usar el servidor de hilos.
    _socketio_kwargs['async_mode'] = 'threading'
socketio = SocketIO(app, **_socketio_kwargs)

# ── Almacén de terminales activas (sid -> {master_fd, pid, thread}) ──
_active_terminals = {}
_active_terminals_lock = threading.Lock()

# ═══════════════════════════════════════════════════════════════════════
#   CREDENCIALES SSH (apuntando al contenedor Docker de ARANDU)
# ═══════════════════════════════════════════════════════════════════════
SSH_HOST = os.environ.get('SSH_HOST') or '127.0.0.1'
SSH_PORT = int(os.environ.get('SSH_PORT') or 3022)
SSH_USER = (os.environ.get('SSH_USER') or '').strip()
SSH_PASSWORD = os.environ.get('SSH_PASSWORD') or ''
SSH_KEY_PATH = os.environ.get('SSH_KEY_PATH') or ''
SSH_KNOWN_HOSTS = os.path.expanduser(
    os.environ.get('SSH_KNOWN_HOSTS') or os.path.join('~', '.ssh', 'known_hosts')
)
# Compatibilidad: la verificación de host key ya no es opcional. El valor de
# SSH_STRICT_HOST_KEY se conserva para no romper .env existentes, pero =0 se
# ignora (B507): una host key desconocida siempre aborta la conexión.
SSH_STRICT_HOST_KEY = (os.environ.get('SSH_STRICT_HOST_KEY', '1').strip() == '1')
if not SSH_STRICT_HOST_KEY:
    print(
        '[SEGURIDAD] SSH_STRICT_HOST_KEY=0 ignorado: se exige host key conocida '
        '(RejectPolicy). Agregue el host a SSH_KNOWN_HOSTS/known_hosts.',
        file=sys.stderr,
    )
SSH_TIMEOUT = int(os.environ.get('SSH_TIMEOUT') or 10)


def _cargar_known_hosts(cliente):
    """Carga las host keys conocidas; nunca registra hosts nuevos.

    Se respeta la precedencia original: si ``SSH_KNOWN_HOSTS`` existe, es la
    fuente autoritativa; si no, se usan las host keys del sistema. Los errores
    se informan en stderr en lugar de silenciarse. Si no queda ninguna host key
    cargada, RejectPolicy abortará la conexión con un error explícito
    ("Server ... not found in known_hosts").
    """
    cargado = False
    if SSH_KNOWN_HOSTS and os.path.isfile(SSH_KNOWN_HOSTS):
        try:
            cliente.load_host_keys(SSH_KNOWN_HOSTS)
            cargado = True
        except Exception as exc:  # archivo corrupto/ilegible: no tumbar la conexión
            print(
                f'[SSH] No se pudo leer SSH_KNOWN_HOSTS ({SSH_KNOWN_HOSTS}): {exc}',
                file=sys.stderr,
            )
    elif SSH_KNOWN_HOSTS:
        print(
            f'[SSH] SSH_KNOWN_HOSTS no existe: {SSH_KNOWN_HOSTS}',
            file=sys.stderr,
        )
    if not cargado:
        try:
            cliente.load_system_host_keys()
        except Exception as exc:  # no tumbar la conexión si falla la carga
            print(
                f'[SSH] No se pudieron cargar las host keys del sistema: {exc}',
                file=sys.stderr,
            )
    if not cliente.get_host_keys():
        print(
            '[SSH] Sin host keys cargadas; las conexiones fallarán hasta '
            'registrar el host en known_hosts (ssh-keyscan).',
            file=sys.stderr,
        )


def get_user_ssh_config(user_email=None):
    """Credenciales SSH explícitas del entorno.

    Ya no existe un fallback root/root para cualquier correo: si el operador
    no configura SSH_USER y una credencial, la terminal queda deshabilitada.
    """
    if not SSH_USER or not (SSH_PASSWORD or SSH_KEY_PATH):
        return None
    return {
        'host': SSH_HOST,
        'port': SSH_PORT,
        'username': SSH_USER,
        'password': SSH_PASSWORD,
        'key_filename': SSH_KEY_PATH or None,
    }


def _ssh_connect(config, timeout=None):
    """Abre una conexión SSH exigiendo que la host key sea conocida."""
    cliente = paramiko.SSHClient()
    _cargar_known_hosts(cliente)
    # B507: RejectPolicy siempre. AutoAddPolicy aceptaba cualquier host key
    # en la primera conexión y habilitaba un ataque man-in-the-middle.
    cliente.set_missing_host_key_policy(paramiko.RejectPolicy())
    kwargs = {
        'hostname': config['host'],
        'port': int(config.get('port') or 22),
        'username': config['username'],
        'timeout': timeout or SSH_TIMEOUT,
        'banner_timeout': timeout or SSH_TIMEOUT,
    }
    if config.get('key_filename'):
        kwargs['key_filename'] = config['key_filename']
        kwargs['look_for_keys'] = False
    if config.get('password'):
        kwargs['password'] = config['password']
    cliente.connect(**kwargs)
    return cliente

def usuario_tiene_acceso_terminal(user_id):
    """Verifica si el usuario tiene una solicitud ACEPTADA con acceso_nodos activo."""
    try:
        solicitud = Solicitud.query.filter_by(
            id_usuario_solicitante=user_id,
            estado='ACEPTADA',
            acceso_nodos=True
        ).first()
        return solicitud is not None
    except Exception as e:
        registrar_error(e, contexto='usuario_tiene_acceso_terminal: consultar permisos')
        return False

# --- Modelos ---
class Usuario(db.Model):
    __tablename__ = 'usuarios'
    id_usuario = db.Column(db.Integer, primary_key=True)
    nombre_apellido = db.Column(db.String(255), nullable=False)
    correo_electronico = db.Column(db.String(255), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    es_administrador = db.Column(db.Boolean, default=False)
    foto_perfil = db.Column(db.String(255), default='default_avatar.png')

    def __init__(self, nombre_apellido, correo_electronico, password_hash, es_administrador=False, foto_perfil='default_avatar.png'):
        self.nombre_apellido = nombre_apellido
        self.correo_electronico = correo_electronico
        self.password_hash = password_hash
        self.es_administrador = es_administrador
        self.foto_perfil = foto_perfil

class Investigador(db.Model):
    """Persona física que participa en proyectos de investigación.

    Es independiente de ``Usuario``: un investigador puede existir sin
    credenciales web. ``id_usuario`` es opcional y único (relación 1 a 1).
    """
    __tablename__ = 'investigadores'
    id_investigador = db.Column(db.Integer, primary_key=True)
    nombre_completo = db.Column(db.String(255), nullable=False)
    correo_electronico = db.Column(db.String(255), unique=True, nullable=False)
    institucion = db.Column(db.String(255))
    id_usuario = db.Column(
        db.Integer,
        db.ForeignKey('usuarios.id_usuario', ondelete='SET NULL'),
        unique=True,
        nullable=True
    )
    unix_user = db.Column(db.String(64), unique=True, nullable=True)
    creado = db.Column(db.DateTime, default=datetime.now)

    usuario = db.relationship(
        'Usuario',
        backref=db.backref('investigador', uselist=False)
    )

    def __init__(self, nombre_completo, correo_electronico, institucion=None,
                 id_usuario=None, unix_user=None):
        self.nombre_completo = nombre_completo
        self.correo_electronico = correo_electronico
        self.institucion = institucion
        self.id_usuario = id_usuario
        self.unix_user = unix_user


class Solicitud(db.Model):
    __tablename__ = 'solicitudes'
    id_solicitud = db.Column(db.Integer, primary_key=True)
    id_usuario_solicitante = db.Column(db.Integer, db.ForeignKey('usuarios.id_usuario'), nullable=False)
    facultad = db.Column(db.String(255))
    carrera = db.Column(db.String(255))
    nombre_proyecto = db.Column(db.String(255))
    asignatura_modulo = db.Column(db.String(255))
    profesor_tutor = db.Column(db.String(255))
    software_requerido = db.Column(db.Text)
    fecha_solicitud = db.Column(db.Date, default=db.func.current_date())
    fecha_inicio = db.Column(db.Date)
    fecha_finalizacion_estimada = db.Column(db.Date)
    estado = db.Column(db.String(50), default='PENDIENTE')
    observaciones = db.Column(db.Text)
    usuario_creado = db.Column(db.Boolean, default=False)
    acceso_nodos = db.Column(db.Boolean, default=False)
    maquina_virtual = db.Column(db.Boolean, default=False)
    detalles_mv = db.Column(db.Text)
    autorizado_por = db.Column(db.String(255))
    nombre_solicitante = db.Column(db.String(255))
    correo_solicitante = db.Column(db.String(255))
    slurm_account = db.Column(db.String(100))
    slurm_unix_user = db.Column(db.String(100))
    slurm_qos = db.Column(db.String(100))
    slurm_creado = db.Column(db.Boolean, default=False)
    slurm_unix_user_creado = db.Column(db.Boolean, default=False)
    # Topología detectada en el clúster al aprobar/importar la solicitud.
    slurm_particion = db.Column(db.String(100))
    slurm_cpu_limit = db.Column(db.Integer)
    slurm_gpu_limit = db.Column(db.Integer)
    slurm_maxwall = db.Column(db.String(20))
    slurm_fairshare = db.Column(db.Integer)

    usuario = db.relationship('Usuario', backref='solicitudes')

    def __init__(self, id_usuario_solicitante, facultad, carrera, nombre_proyecto, asignatura_modulo, profesor_tutor, software_requerido, fecha_inicio, fecha_finalizacion_estimada, observaciones, fecha_solicitud, nombre_solicitante, correo_solicitante, estado='PENDIENTE', usuario_creado=False, acceso_nodos=False, maquina_virtual=False, detalles_mv=None, autorizado_por=None):
        self.id_usuario_solicitante = id_usuario_solicitante
        self.facultad = facultad
        self.carrera = carrera
        self.nombre_proyecto = nombre_proyecto
        self.asignatura_modulo = asignatura_modulo
        self.profesor_tutor = profesor_tutor
        self.software_requerido = software_requerido
        self.fecha_inicio = fecha_inicio
        self.fecha_finalizacion_estimada = fecha_finalizacion_estimada
        self.observaciones = observaciones
        self.fecha_solicitud = fecha_solicitud
        self.nombre_solicitante = nombre_solicitante
        self.correo_solicitante = correo_solicitante
        self.estado = estado
        self.usuario_creado = usuario_creado
        self.acceso_nodos = acceso_nodos
        self.maquina_virtual = maquina_virtual
        self.detalles_mv = detalles_mv
        self.autorizado_por = autorizado_por

class HistorialSolicitud(db.Model):
    __tablename__ = 'historial_solicitudes'
    id_historial = db.Column(db.Integer, primary_key=True)
    id_solicitud = db.Column(db.Integer, db.ForeignKey('solicitudes.id_solicitud'), nullable=False)
    fecha = db.Column(db.DateTime, default=datetime.now)
    estado_anterior = db.Column(db.String(50))
    estado_nuevo = db.Column(db.String(50), nullable=False)
    id_usuario = db.Column(db.Integer, db.ForeignKey('usuarios.id_usuario'))
    observacion = db.Column(db.Text)

    solicitud = db.relationship('Solicitud', backref=db.backref('historial',
                                order_by='HistorialSolicitud.fecha.desc()'))
    usuario = db.relationship('Usuario', foreign_keys=[id_usuario])

    def __init__(self, id_solicitud, estado_anterior, estado_nuevo, id_usuario=None, observacion=None):
        self.id_solicitud = id_solicitud
        self.estado_anterior = estado_anterior
        self.estado_nuevo = estado_nuevo
        self.id_usuario = id_usuario
        self.observacion = observacion

class ClaveSSH(db.Model):
    """Llave pública SSH autorizada para una solicitud.

    NUNCA existe un campo de llave privada: el par ed25519 se genera en memoria,
    la pública se sincroniza al clúster y la privada se entrega una sola vez al
    navegador del investigador dentro de la respuesta HTTP.
    """
    __tablename__ = 'claves_ssh'
    id = db.Column(db.Integer, primary_key=True)
    # Sin ForeignKey física: el esquema legacy de usuarios/solicitudes no
    # garantiza PRIMARY KEY en todas las instalaciones (ver database_schema.sql).
    user_id = db.Column(db.Integer, nullable=False, index=True)
    solicitud_id = db.Column(db.Integer, nullable=False, index=True)
    public_key = db.Column(db.Text, nullable=False)
    fingerprint = db.Column(db.String(128), nullable=False, index=True)
    status = db.Column(db.String(10), nullable=False, default='ACTIVE')
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
    expires_at = db.Column(db.DateTime, nullable=True)

    __table_args__ = (
        db.Index('ix_claves_ssh_solicitud_status', 'solicitud_id', 'status'),
        db.CheckConstraint("status IN ('ACTIVE', 'REVOKED')",
                           name='ck_claves_ssh_status'),
    )

    # Sin relationship ORM: las consultas se hacen por solicitud_id/user_id,
    # evitando FK/viewonly que el esquema legacy no puede garantizar.

    def __init__(self, user_id, solicitud_id, public_key, fingerprint,
                 expires_at=None, status='ACTIVE'):
        self.user_id = user_id
        self.solicitud_id = solicitud_id
        self.public_key = public_key
        self.fingerprint = fingerprint
        self.status = status
        self.expires_at = expires_at


class AuditoriaSSH(db.Model):
    """Registro inmutable de eventos de llaves (KEY_*)."""
    __tablename__ = 'auditoria_ssh'
    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.DateTime, nullable=False, default=datetime.now, index=True)
    evento = db.Column(db.String(30), nullable=False, index=True)
    user_id = db.Column(db.Integer, nullable=True)
    solicitud_id = db.Column(db.Integer, nullable=False, index=True)
    fingerprint = db.Column(db.String(128), nullable=True)
    detalle = db.Column(db.Text, nullable=True)
    ip_origen = db.Column(db.String(64), nullable=True)

    def __init__(self, evento, solicitud_id, user_id=None, fingerprint=None,
                 detalle=None, ip_origen=None):
        self.evento = evento
        self.solicitud_id = solicitud_id
        self.user_id = user_id
        self.fingerprint = fingerprint
        self.detalle = detalle
        self.ip_origen = ip_origen


class SolicitudAprobada(db.Model):
    __tablename__ = 'solicitudes_aprobadas'
    id_solicitud_aprobada = db.Column(db.Integer, primary_key=True)
    id_solicitud_origen = db.Column(db.Integer, db.ForeignKey('solicitudes.id_solicitud'))
    fecha_aprobacion = db.Column(db.DateTime, default=datetime.utcnow)
    resolucion_numero = db.Column(db.String(50), nullable=True)
    estado_aprobacion = db.Column(db.String(50), default='ACTIVO')

    solicitud = db.relationship('Solicitud', backref=db.backref('aprobacion', uselist=False))

class Proyecto(db.Model):
    __tablename__ = 'proyectos'
    id_proyecto = db.Column(db.Integer, primary_key=True)
    id_solicitud_aprobada = db.Column(db.Integer, db.ForeignKey('solicitudes_aprobadas.id_solicitud_aprobada'))
    id_administrador_autorizante = db.Column(db.Integer, db.ForeignKey('usuarios.id_usuario'))
    usuario_sistema_creado = db.Column(db.String(50), nullable=True)
    acceso_nodos_fisicos = db.Column(db.Boolean, default=False)
    requiere_maquina_virtual = db.Column(db.Boolean, default=False)
    observaciones = db.Column(db.Text, nullable=True)
    slurm_account = db.Column(db.String(100), unique=True, nullable=True)
    slurm_qos = db.Column(db.String(100), nullable=True)
    slurm_creado = db.Column(db.Boolean, default=False)
    slurm_particion = db.Column(db.String(100))
    slurm_cpu_limit = db.Column(db.Integer)
    slurm_gpu_limit = db.Column(db.Integer)
    slurm_maxwall = db.Column(db.String(20))
    slurm_fairshare = db.Column(db.Integer)

    solicitud_aprobada = db.relationship('SolicitudAprobada', backref=db.backref('proyecto', uselist=False))


class ParticipacionProyecto(db.Model):
    """Vincula investigadores con proyectos y define su acceso al clúster."""
    __tablename__ = 'participacion_proyecto'
    id_participacion = db.Column(db.Integer, primary_key=True)
    id_proyecto = db.Column(
        db.Integer,
        db.ForeignKey('proyectos.id_proyecto', ondelete='CASCADE'),
        nullable=False
    )
    id_investigador = db.Column(
        db.Integer,
        db.ForeignKey('investigadores.id_investigador', ondelete='CASCADE'),
        nullable=False
    )
    rol_en_proyecto = db.Column(db.String(20), nullable=False, default='PRINCIPAL')
    requiere_acceso_cluster = db.Column(db.Boolean, nullable=False, default=False)
    estado_acceso = db.Column(db.String(20), nullable=False, default='PENDIENTE')
    fecha_alta = db.Column(db.DateTime, default=datetime.now)

    __table_args__ = (
        db.UniqueConstraint(
            'id_proyecto', 'id_investigador',
            name='uq_participacion_proyecto_investigador'
        ),
        db.CheckConstraint(
            "rol_en_proyecto IN ('PRINCIPAL', 'AYUDANTE', 'CONSULTOR')",
            name='ck_participacion_rol'
        ),
        db.CheckConstraint(
            "estado_acceso IN ('ACTIVO', 'PENDIENTE', 'REVOCADO')",
            name='ck_participacion_estado'
        ),
    )

    proyecto = db.relationship(
        'Proyecto',
        backref=db.backref(
            'participaciones',
            cascade='all, delete-orphan',
            order_by='ParticipacionProyecto.fecha_alta'
        )
    )
    investigador = db.relationship(
        'Investigador',
        backref=db.backref(
            'participaciones',
            cascade='all, delete-orphan',
            order_by='ParticipacionProyecto.fecha_alta'
        )
    )

    def __init__(self, id_proyecto, id_investigador, rol_en_proyecto='PRINCIPAL',
                 requiere_acceso_cluster=False, estado_acceso='PENDIENTE'):
        self.id_proyecto = id_proyecto
        self.id_investigador = id_investigador
        self.rol_en_proyecto = rol_en_proyecto
        self.requiere_acceso_cluster = requiere_acceso_cluster
        self.estado_acceso = estado_acceso


class Notificacion(db.Model):
    __tablename__ = 'notificaciones'
    id_notificacion = db.Column(db.Integer, primary_key=True)
    id_usuario_destino = db.Column(db.Integer, db.ForeignKey('usuarios.id_usuario'), nullable=False)
    mensaje = db.Column(db.String(500), nullable=False)
    fecha = db.Column(db.DateTime, default=datetime.now)
    leida = db.Column(db.Boolean, default=False)
    tipo = db.Column(db.String(50))

    usuario = db.relationship('Usuario', backref='notificaciones')

    def __init__(self, id_usuario_destino, mensaje, tipo, leida=False):
        self.id_usuario_destino = id_usuario_destino
        self.mensaje = mensaje
        self.tipo = tipo
        self.leida = leida

class Noticia(db.Model):
    __tablename__ = 'noticias'
    id_noticia = db.Column(db.Integer, primary_key=True)
    titulo = db.Column(db.String(255), nullable=False)
    descripcion = db.Column(db.Text, nullable=False)
    fecha_creacion = db.Column(db.DateTime, default=datetime.now)
    fecha_evento = db.Column(db.Date)
    es_importante = db.Column(db.Boolean, default=False)
    autor_id = db.Column(db.Integer, db.ForeignKey('usuarios.id_usuario'))

    autor = db.relationship('Usuario')

    def __init__(self, titulo, descripcion, fecha_evento, autor_id, es_importante=False):
        self.titulo = titulo
        self.descripcion = descripcion
        self.fecha_evento = fecha_evento
        self.es_importante = es_importante
        self.autor_id = autor_id

class Configuracion(db.Model):
    """Configuración global del sistema (una única fila, id=1)."""
    __tablename__ = 'configuracion_sistema'
    id = db.Column(db.Integer, primary_key=True)
    nombre_producto = db.Column(db.String(255), nullable=False, default='FNOGUERA CLUSTER')
    logo = db.Column(db.String(255), nullable=False, default='logo-FNC.png')
    slurm_hmac_secret = db.Column(db.String(255), nullable=True)
    arandu_host = db.Column(db.String(100), default='192.168.1.9')
    arandu_user = db.Column(db.String(100), default='fnoguera')
    arandu_password = db.Column(db.String(255), default='')
    slurm_container = db.Column(db.String(100), default='slurmctld')
    slurm_default_fairshare = db.Column(db.Integer, default=50)
    slurm_default_maxwall = db.Column(db.String(20), default='07-00:00:00')
    slurm_default_cpu = db.Column(db.Integer, default=64)
    slurm_default_gpu = db.Column(db.Integer, default=2)
    actualizada = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    def __init__(self, nombre_producto='FNClust System', logo='logo-FNC.png'):
        self.nombre_producto = nombre_producto
        self.logo = logo

class SlurmSnapshot(db.Model):
    """Snapshot completo enviado por el clúster vía POST /api/slurm/push."""
    __tablename__ = 'slurm_snapshots'
    id = db.Column(db.Integer, primary_key=True)
    cluster = db.Column(db.String(64), nullable=False, index=True, default='nidtec')
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    payload = db.Column(db.JSON, nullable=False)
    ip_origen = db.Column(db.String(64))
    bytes_recibidos = db.Column(db.Integer, default=0)

    def __init__(self, cluster, payload, ip_origen=None, bytes_recibidos=0):
        self.cluster = cluster
        self.payload = payload
        self.ip_origen = ip_origen
        self.bytes_recibidos = bytes_recibidos

# ═══════════════════════════════════════════════════════════════════════
#   API REST SLURM — Autenticación por firma HMAC-SHA256
# ═══════════════════════════════════════════════════════════════════════

def _get_slurm_secret():
    try:
        cfg = get_configuracion()
        if cfg and cfg.slurm_hmac_secret:
            return cfg.slurm_hmac_secret.encode()
    except Exception as e:
        registrar_error(e, contexto='_get_slurm_secret: leer clave HMAC desde la BD')
    if SLURM_HMAC_SECRET_ENV:
        return SLURM_HMAC_SECRET_ENV.encode()
    return None


def _get_slurm_secret_origen():
    try:
        cfg = get_configuracion()
        if cfg and cfg.slurm_hmac_secret:
            return 'bd'
    except Exception as e:
        registrar_error(e, contexto='_get_slurm_secret_origen: consultar origen de la clave')
    return 'entorno' if SLURM_HMAC_SECRET_ENV else None


def _cleanup_nonces():
    ahora = time.time()
    with _slurm_nonces_lock:
        viejos = [n for n, t in _slurm_used_nonces.items()
                  if ahora - t > SLURM_MAX_SKEW_SECONDS]
        for n in viejos:
            del _slurm_used_nonces[n]


def verify_hmac(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        secret = _get_slurm_secret()
        if not secret:
            return jsonify({
                'error': 'API REST SLURM no inicializada',
                'detalle': 'No hay clave HMAC definida.'
            }), 503

        sig   = request.headers.get('X-Signature', '').strip()
        ts    = request.headers.get('X-Timestamp', '').strip()
        nonce = request.headers.get('X-Nonce', '').strip()

        if not (sig and ts and nonce):
            return jsonify({'error': 'Headers faltantes: X-Signature, X-Timestamp, X-Nonce'}), 401

        try:
            ts_int = int(ts)
        except ValueError:
            return jsonify({'error': 'X-Timestamp inválido'}), 401

        ahora = time.time()
        if abs(ahora - ts_int) > SLURM_MAX_SKEW_SECONDS:
            return jsonify({'error': 'Timestamp fuera de ventana'}), 401

        _cleanup_nonces()
        with _slurm_nonces_lock:
            if nonce in _slurm_used_nonces:
                return jsonify({'error': 'Nonce ya utilizado (replay)'}), 401

        body_raw = request.get_data()
        mensaje = f"{ts}.{nonce}.".encode() + body_raw
        esperado = hmac.new(secret, mensaje, hashlib.sha256).hexdigest()

        if not hmac.compare_digest(esperado, sig):
            return jsonify({'error': 'Firma HMAC inválida'}), 401

        with _slurm_nonces_lock:
            _slurm_used_nonces[nonce] = ts_int

        return f(*args, **kwargs)
    return wrapper


def get_slurm_status():
    try:
        ultimo = SlurmSnapshot.query.order_by(SlurmSnapshot.timestamp.desc()).first()
        total = SlurmSnapshot.query.count()
    except Exception as e:
        registrar_error(e, contexto='get_slurm_status: leer ultimo snapshot')
        return {'last_push': None, 'ip_origen': None, 'cluster': None,
                'total_recibidos': 0, 'segundos_desde_ultimo_push': None}
    if not ultimo:
        return {'last_push': None, 'ip_origen': None, 'cluster': None,
                'total_recibidos': total, 'segundos_desde_ultimo_push': None}
    delta = datetime.utcnow() - ultimo.timestamp
    return {
        'last_push': ultimo.timestamp,
        'ip_origen': ultimo.ip_origen,
        'cluster': ultimo.cluster,
        'total_recibidos': total,
        'segundos_desde_ultimo_push': int(delta.total_seconds()),
    }


def get_latest_slurm_data():
    try:
        ultimo = SlurmSnapshot.query.order_by(SlurmSnapshot.timestamp.desc()).first()
    except Exception as e:
        registrar_error(e, contexto='get_latest_slurm_data: leer ultimo snapshot')
        ultimo = None

    if not ultimo or not ultimo.payload:
        try:
            breakdown = slurm_data.job_breakdown()
            breakdown['accounts'] = slurm_data.account_usage()
            breakdown['jobs'] = slurm_data.job_queue(limit=60)
            breakdown['_fuente'] = 'estatico'
            return slurm_data.overview(), breakdown, slurm_data.monthly_usage()
        except Exception as e:
            registrar_error(e, contexto='get_latest_slurm_data: datos estaticos de respaldo')
            return {}, {'nodes': [], 'users': [], 'software': [], 'totals': {},
                        'accounts': [], 'jobs': [], '_fuente': 'sin_datos'}, []

    d = ultimo.payload.get('data', {})
    overview = d.get('overview', {}) or {}
    breakdown = {
        'nodes': d.get('nodes', []) or [],
        'users': d.get('users', []) or [],
        'software': d.get('software', []) or [],
        'accounts': d.get('accounts', []) or [],
        'jobs': d.get('jobs', []) or [],
        'totals': overview,
        '_fuente': 'snapshot',
    }
    monthly = d.get('monthly', []) or []
    return overview, breakdown, monthly


def registrar_historial(id_solicitud, estado_anterior, estado_nuevo, id_usuario=None, observacion=None):
    db.session.add(HistorialSolicitud(
        id_solicitud=id_solicitud,
        estado_anterior=estado_anterior,
        estado_nuevo=estado_nuevo,
        id_usuario=id_usuario,
        observacion=observacion
    ))

def get_configuracion():
    cfg = Configuracion.query.first()
    if cfg is None:
        cfg = Configuracion()
        db.session.add(cfg)
        db.session.commit()
    return cfg

@app.context_processor
def inject_configuracion():
    try:
        cfg = get_configuracion()
        logo = secure_filename(cfg.logo or 'logo-FNC.png') or 'logo-FNC.png'

        # Los logos subidos viven en /tmp y se sirven por la ruta logo_custom.
        # Si el archivo no está ahí, es el logo por defecto (static/img).
        if os.path.isfile(os.path.join(app.config['LOGO_FOLDER'], logo)):
            logo_url = url_for('logo_custom', filename=logo)
        else:
            logo_url = url_for('static', filename='img/' + logo)

        return {'config': cfg, 'logo_url': logo_url}
    except Exception as e:
        registrar_error(e, contexto='inject_configuracion: cargar configuracion del sistema')
        return {
            'config': {'nombre_producto': 'FNClust System', 'logo': 'logo-FNC.png'},
            'logo_url': '/static/img/logo-FNC.png'
        }


@app.route('/logo_custom/<path:filename>')
def logo_custom(filename):
    """Sirve los logos subidos desde la carpeta temporal escribible."""
    return send_from_directory(app.config['LOGO_FOLDER'], filename)

@app.context_processor
def inject_sidebar_context():
    """Datos del sidebar: así el menú se ve igual en todas las páginas."""
    datos = {'sidebar_user': None, 'sidebar_is_admin': False, 'sidebar_terminal': False}
    user_id = session.get('user_id')
    if not user_id:
        return datos
    try:
        usuario = db.session.get(Usuario, user_id)
        if not usuario:
            return datos
        es_admin = bool(usuario.es_administrador)
        datos['sidebar_user'] = usuario
        datos['sidebar_is_admin'] = es_admin
        datos['sidebar_terminal'] = es_admin or usuario_tiene_acceso_terminal(user_id)
    except Exception as e:
        registrar_error(e, contexto='inject_sidebar_context: datos del menu lateral')
    return datos

@app.before_request
def verificar_sesion_expirada():
    rutas_excluidas = ('login', 'index', 'registro', 'recuperar_password', 'reset_password',
                       'extender_sesion', 'tiempo_sesion', 'static', 'logo_custom',
                       'api_slurm_push', 'health')

    if 'user_id' in session and request.endpoint not in rutas_excluidas:
        expira = session.get('session_expires_at')
        if expira and datetime.now().timestamp() > expira:
            session.clear()

            if request.path.startswith('/api/') or request.path.startswith('/terminal/exec'):
                return jsonify({'error': 'Sesión expirada. Recargá la página e iniciá sesión.'}), 401

            flash('Tu sesión ha expirado por inactividad. Inicia sesión nuevamente.', 'warning')
            return redirect(url_for('index'))

    if 'user_id' in session:
        expira = session.get('session_expires_at')
        if expira:
            remainder = int(expira - datetime.now().timestamp())
            session['_session_remaining'] = max(0, remainder)

def get_session_timeout_minutes(is_admin):
    return SESSION_ADMIN_MIN if is_admin else SESSION_USER_MIN


# ═══════════════════════════════════════════════════════════════════════
#   SEGURIDAD: CSRF, CAPTCHA SERVIDOR, RATE LIMITING Y CONTRASEÑAS
# ═══════════════════════════════════════════════════════════════════════

_CSRF_SAFE_METHODS = {'GET', 'HEAD', 'OPTIONS', 'TRACE'}
_CSRF_EXEMPT_ENDPOINTS = {'api_slurm_push', 'static', 'terminal_exec'}  # terminal_exec valida CSRF explícitamente en el handler
_CSRF_FIELD = '_csrf_token'
_CSRF_HEADER = 'X-CSRF-Token'


def _csrf_token():
    token = session.get('_csrf_token')
    if not token:
        token = secrets.token_urlsafe(32)
        session['_csrf_token'] = token
    return token


@app.context_processor
def inject_csrf():
    return {'csrf_token': _csrf_token, 'csrf_field': _CSRF_FIELD}


@app.before_request
def _preparar_csrf():
    # /health no necesita token ni cookie de sesión (monitorización).
    if request.endpoint in ('static', 'logo_custom', 'health') or request.path.startswith('/static/'):
        return
    _csrf_token()


def _recuperar_csrf():
    """Devuelve al usuario a un formulario válido en vez de un 400 sin salida.

    Ocurre cuando la página quedó vieja (p. ej. abierta antes de reiniciar el
    servidor) o la sesión expiró. No se ejecuta ninguna acción: solo se vuelve
    a mostrar el formulario con un token nuevo.
    """
    from urllib.parse import urlparse

    flash('La página estaba desactualizada o tu sesión expiró. '
          'Volvé a intentarlo.', 'warning')
    referente = request.referrer
    if referente:
        destino = urlparse(referente)
        if (destino.scheme in ('http', 'https')
                and destino.netloc == request.host
                and destino.path != request.path):
            return redirect(referente), 303
    if session.get('user_id'):
        return redirect(url_for('dashboard')), 303
    return redirect(url_for('login')), 303


@app.before_request
def _validar_csrf():
    """Protege todos los POST/PUT/PATCH/DELETE con token por sesión."""
    if request.method in _CSRF_SAFE_METHODS:
        return
    if request.endpoint in _CSRF_EXEMPT_ENDPOINTS:
        # /api/slurm/push se autentica con firma HMAC, no con cookies.
        return
    if request.endpoint is None:
        return
    enviado = (
        request.form.get(_CSRF_FIELD)
        or request.headers.get(_CSRF_HEADER)
        or request.headers.get('X-CSRFToken')
        or ''
    )
    esperado = session.get('_csrf_token') or ''
    if not esperado or not enviado or not hmac.compare_digest(str(enviado), str(esperado)):
        acepta_html = 'text/html' in (request.headers.get('Accept') or '')
        if request.path.startswith('/api/') or request.is_json or not acepta_html:
            return jsonify({'error': 'CSRF token inválido o ausente'}), 400
        return _recuperar_csrf()


@app.after_request
def _cabeceras_seguridad(response):
    token = session.get('_csrf_token')
    if token:
        response.set_cookie(
            'csrf_token', token,
            secure=app.config.get('SESSION_COOKIE_SECURE', False),
            httponly=False, samesite='Lax',
        )
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    # Evita reutilizar formularios viejos con tokens CSRF ya caducados.
    if response.mimetype == 'text/html':
        response.headers['Cache-Control'] = 'no-store'
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault(
        'Permissions-Policy', 'geolocation=(), microphone=(), camera=()'
    )
    response.headers.setdefault(
        'Content-Security-Policy',
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com "
        "https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com data:; "
        "img-src 'self' data: blob: https://ui-avatars.com; "
        "connect-src 'self' ws: wss:; "
        "frame-ancestors 'self'; base-uri 'self'; form-action 'self'; object-src 'none'"
    )
    if app.config.get('SESSION_COOKIE_SECURE'):
        response.headers.setdefault(
            'Strict-Transport-Security', 'max-age=31536000; includeSubDomains'
        )
    return response


# ── Captcha con estado del lado servidor ──────────────────────────────
# La respuesta ya no viaja en la cookie de sesión (antes era legible por el
# cliente y anulaba el captcha). La cookie solo guarda un nonce aleatorio.
_captcha_store = {}
_captcha_lock = threading.Lock()
CAPTCHA_TTL = int(os.environ.get('CAPTCHA_TTL') or 600)


def _nueva_captcha():
    # secrets.randbelow(9) devuelve 0-8; +1 mantiene el rango 1-9 inclusivo.
    num1 = secrets.randbelow(9) + 1
    num2 = secrets.randbelow(9) + 1
    nonce = secrets.token_urlsafe(18)
    ahora = time.time()
    with _captcha_lock:
        for clave, (_, expira) in list(_captcha_store.items()):
            if expira < ahora:
                _captcha_store.pop(clave, None)
        _captcha_store[nonce] = (num1 + num2, ahora + CAPTCHA_TTL)
    session['captcha_nonce'] = nonce
    return num1, num2


def _captcha_valido(respuesta):
    nonce = session.pop('captcha_nonce', None)
    if not nonce:
        return False
    with _captcha_lock:
        item = _captcha_store.pop(nonce, None)
    if not item:
        return False
    valor, expira = item
    if expira < time.time():
        return False
    try:
        return int(respuesta) == int(valor)
    except (TypeError, ValueError):
        return False


# ── Rate limiting de login y recuperación ─────────────────────────────
_intentos_login = {}
_intentos_lock = threading.Lock()
LOGIN_MAX_FALLOS = int(os.environ.get('LOGIN_MAX_FALLOS') or 5)
LOGIN_MAX_IP = int(os.environ.get('LOGIN_MAX_IP') or 20)
LOGIN_VENTANA = int(os.environ.get('LOGIN_VENTANA') or 900)


def _ip_cliente():
    return request.remote_addr or 'desconocida'


def _clave_intentos(ip, correo):
    return f"{ip}|{(correo or '').strip().lower()}"


def _login_bloqueado(ip, correo):
    ahora = time.time()
    pares = (
        (_clave_intentos(ip, correo), LOGIN_MAX_FALLOS),
        (f"{ip}|*", LOGIN_MAX_IP),
    )
    with _intentos_lock:
        for clave, limite in pares:
            dato = _intentos_login.get(clave)
            if not dato:
                continue
            fallos, desde = dato
            if ahora - desde > LOGIN_VENTANA:
                _intentos_login.pop(clave, None)
                continue
            if fallos >= limite:
                return int(LOGIN_VENTANA - (ahora - desde))
    return 0


def _registrar_fallo_login(ip, correo):
    ahora = time.time()
    with _intentos_lock:
        for clave in (_clave_intentos(ip, correo), f"{ip}|*"):
            fallos, desde = _intentos_login.get(clave, (0, ahora))
            if ahora - desde > LOGIN_VENTANA:
                fallos, desde = 0, ahora
            _intentos_login[clave] = (fallos + 1, desde)


def _registrar_fallo_ip(ip):
    """Cuenta fallos anónimos (captcha) solo por IP.

    No se usa la clave por correo a propósito: si un atacante pudiera contar
    fallos contra un correo ajeno, podría bloquear la cuenta de la víctima.
    """
    ahora = time.time()
    clave = f"{ip}|*"
    with _intentos_lock:
        fallos, desde = _intentos_login.get(clave, (0, ahora))
        if ahora - desde > LOGIN_VENTANA:
            fallos, desde = 0, ahora
        _intentos_login[clave] = (fallos + 1, desde)


def _limpiar_fallos_login(ip, correo):
    with _intentos_lock:
        _intentos_login.pop(_clave_intentos(ip, correo), None)


# ── Límite para solicitudes de recuperación de contraseña ─────────────
_intentos_reset = {}
RESET_MAX = int(os.environ.get('RESET_MAX') or 5)
RESET_VENTANA = 3600


def _reset_bloqueado(ip, correo):
    ahora = time.time()
    clave = f"{ip}|{(correo or '').strip().lower()}"
    with _intentos_lock:
        fallos, desde = _intentos_reset.get(clave, (0, ahora))
        if ahora - desde > RESET_VENTANA:
            _intentos_reset.pop(clave, None)
            return 0
        if fallos >= RESET_MAX:
            return int(RESET_VENTANA - (ahora - desde))
    return 0


def _registrar_reset(ip, correo):
    ahora = time.time()
    clave = f"{ip}|{(correo or '').strip().lower()}"
    with _intentos_lock:
        fallos, desde = _intentos_reset.get(clave, (0, ahora))
        if ahora - desde > RESET_VENTANA:
            fallos, desde = 0, ahora
        _intentos_reset[clave] = (fallos + 1, desde)


def _password_valida(password):
    """Devuelve None si es válida o el mensaje de error."""
    if not password or len(password) < PASSWORD_MIN_LEN:
        return f'La contraseña debe tener al menos {PASSWORD_MIN_LEN} caracteres.'
    if len(password) > 128:
        return 'La contraseña no puede superar los 128 caracteres.'
    if not re.search(r'[A-Za-z]', password) or not re.search(r'\d', password):
        return 'La contraseña debe incluir al menos una letra y un número.'
    return None


# --- Rutas ---

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        correo = (request.form.get('correo') or '').strip()
        ip = _ip_cliente()
        espera = _login_bloqueado(ip, correo)
        if espera:
            flash(f'Demasiados intentos fallidos. Esperá {max(1, espera // 60)} minuto(s).', 'danger')
            num1, num2 = _nueva_captcha()
            return render_template('login.html', num1=num1, num2=num2), 429

        if not _captcha_valido(request.form.get('captcha_answer')):
            _registrar_fallo_ip(ip)
            flash('Captcha incorrecto. Por favor, resuelva la suma.', 'danger')
            num1, num2 = _nueva_captcha()
            return render_template('login.html', num1=num1, num2=num2), 400

        password = request.form.get('password') or ''
        usuario = Usuario.query.filter_by(correo_electronico=correo).first()

        if usuario and bcrypt.check_password_hash(usuario.password_hash, password):
            _limpiar_fallos_login(ip, correo)
            session.clear()  # evita fijación de sesión
            session.permanent = True
            session['user_id'] = usuario.id_usuario
            session['user_name'] = usuario.nombre_apellido
            session['user_email'] = usuario.correo_electronico
            session['is_admin'] = usuario.es_administrador
            session['_csrf_token'] = secrets.token_urlsafe(32)
            timeout_min = get_session_timeout_minutes(usuario.es_administrador)
            session['session_expires_at'] = (datetime.now() + timedelta(minutes=timeout_min)).timestamp()

            # ✅ ENVIAR CORREO DE BIENVENIDA
            cuerpo_bienvenida = f"""
            <html><body style="font-family:Arial,sans-serif;padding:20px">
                <h2 style="color:#1a3668;">¡Bienvenido a FNClust System!</h2>
                <p>Hola <strong>{usuario.nombre_apellido}</strong>,</p>
                <p>Has iniciado sesión correctamente en el sistema de gestión del CLUSTER NIDTEC.</p>
                <p>Desde tu panel puedes:</p>
                <ul>
                    <li>Solicitar recursos del clúster</li>
                    <li>Monitorear el estado de tus solicitudes</li>
                    <li>Acceder a recursos y proyectos activos</li>
                </ul>
                <p><a href="{url_for('dashboard', _external=True)}" style="display:inline-block;padding:10px 20px;background:#1a3668;color:#fff;text-decoration:none;border-radius:5px;">Ir al panel</a></p>
                <hr><p style="color:#999;font-size:11px;">CLUSTER NIDTEC — Facultad Politécnica - UNA</p>
            </body></html>
            """
            enviar_correo(usuario.correo_electronico, 'Bienvenido a FNClust System', cuerpo_bienvenida)

            flash(f'¡Bienvenido de vuelta, {usuario.nombre_apellido}!', 'success')
            return redirect(url_for('dashboard'))

        _registrar_fallo_login(ip, correo)
        flash('Correo electrónico o contraseña incorrectos.', 'danger')
        num1, num2 = _nueva_captcha()
        return render_template('login.html', num1=num1, num2=num2), 401

    num1, num2 = _nueva_captcha()
    return render_template('login.html', num1=num1, num2=num2)


@app.route('/recuperar_password', methods=['GET', 'POST'])
def recuperar_password():
    if request.method == 'POST':
        correo = (request.form.get('correo') or '').strip()
        ip = _ip_cliente()
        if _reset_bloqueado(ip, correo):
            # Misma respuesta genérica: no revelar si el correo existe.
            flash('Si el correo existe en el sistema, se han enviado las instrucciones de recuperación.', 'info')
            return redirect(url_for('login'))
        _registrar_reset(ip, correo)
        usuario = Usuario.query.filter_by(correo_electronico=correo).first()
        if usuario:
            token = serializer.dumps(usuario.id_usuario)
            reset_url = url_for('reset_password', token=token, _external=True)

            cuerpo = f"""
            <html><body style="font-family:Arial,sans-serif;padding:20px">
                <h2 style="color:#1a3668;">Recuperación de contraseña</h2>
                <p>Hola <strong>{usuario.nombre_apellido}</strong>,</p>
                <p>Haz clic en el siguiente enlace para restablecer tu contraseña. Expira en 1 hora.</p>
                <p><a href="{reset_url}" style="display:inline-block;padding:10px 20px;background:#1a3668;color:#fff;text-decoration:none;border-radius:5px;">Restablecer contraseña</a></p>
                <p style="color:#666;font-size:12px;">Si no solicitaste este cambio, ignora este mensaje.</p>
                <hr><p style="color:#999;font-size:11px;">CLUSTER NIDTEC — Facultad Politécnica - UNA</p>
            </body></html>
            """
            enviar_correo(correo, 'Recuperación de contraseña - CLUSTER NIDTEC', cuerpo)
            _log_correo(f"Enlace de recuperación enviado a {correo}")
        flash('Si el correo existe en el sistema, se han enviado las instrucciones de recuperación.', 'info')
        return redirect(url_for('login'))
    return render_template('recuperar_password.html')


@app.route('/reset_password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    try:
        user_id = serializer.loads(token, max_age=3600)
    except Exception:
        flash('El enlace de recuperación ha expirado o es inválido.', 'danger')
        return redirect(url_for('login'))
    if request.method == 'POST':
        password = request.form.get('password') or ''
        confirm = request.form.get('confirm_password') or ''
        if password != confirm:
            flash('Las contraseñas no coinciden.', 'danger')
            return render_template('reset_password.html', token=token)
        error_password = _password_valida(password)
        if error_password:
            flash(error_password, 'danger')
            return render_template('reset_password.html', token=token)
        usuario = db.session.get(Usuario, user_id)
        if not usuario:
            flash('Usuario no encontrado.', 'danger')
            return redirect(url_for('login'))
        usuario.password_hash = bcrypt.generate_password_hash(password).decode('utf-8')
        db.session.commit()
        flash('Contraseña actualizada correctamente. Ya puedes iniciar sesión.', 'success')
        return redirect(url_for('login'))
    return render_template('reset_password.html', token=token)


@app.route('/test-correo', methods=['POST'])
def test_correo():
    if 'user_id' not in session:
        return redirect(url_for('index'))
    user = db.session.get(Usuario, session['user_id'])
    if user:
        ok = enviar_correo(user.correo_electronico, 'Prueba FNClust System',
            '<h2 style="color:#1a3668;">Prueba de correo</h2><p>Si recibiste esto, el sistema de correo funciona correctamente.</p>')
        if ok:
            flash(f'Correo de prueba enviado a {user.correo_electronico}.', 'success')
        else:
            flash('Error al enviar correo de prueba.', 'danger')
    return redirect(url_for('dashboard'))


@app.route('/registro', methods=['GET', 'POST'])
def registro():
    if request.method == 'POST':
        nombre = (request.form.get('nombre') or '').strip()
        correo = (request.form.get('correo') or '').strip().lower()
        password = request.form.get('password') or ''

        if len(nombre) < 3 or '@' not in correo:
            flash('Ingresá un nombre válido y un correo electrónico válido.', 'danger')
            return redirect(url_for('registro'))

        error_password = _password_valida(password)
        if error_password:
            flash(error_password, 'danger')
            return redirect(url_for('registro'))

        if Usuario.query.filter_by(correo_electronico=correo).first():
            flash('El correo ya está registrado', 'danger')
            return redirect(url_for('registro'))

        hashed_pw = bcrypt.generate_password_hash(password).decode('utf-8')
        nuevo_usuario = Usuario(
            nombre_apellido=nombre,
            correo_electronico=correo,
            password_hash=hashed_pw,
            es_administrador=False
        )
        db.session.add(nuevo_usuario)
        db.session.commit()

        # ✅ ENVIAR CORREO DE BIENVENIDA
        cuerpo_bienvenida = f"""
        <html><body style="font-family:Arial,sans-serif;padding:20px">
            <h2 style="color:#1a3668;">¡Bienvenido a FNClust System!</h2>
            <p>Hola <strong>{nuevo_usuario.nombre_apellido}</strong>,</p>
            <p>Tu cuenta ha sido creada exitosamente.</p>
            <p>Ya puedes iniciar sesión en: <a href="{url_for('login', _external=True)}">FNClust System</a></p>
        </body></html>
        """
        enviar_correo(nuevo_usuario.correo_electronico, 'Bienvenido a FNClust System', cuerpo_bienvenida)

        flash('Cuenta creada con éxito. Ya puedes iniciar sesión.', 'success')
        return redirect(url_for('index'))

    return render_template('registro.html')


@app.route('/dashboard')
def dashboard():
    if 'user_id' not in session:
        return redirect(url_for('index'))

    user_id = session.get('user_id')
    is_admin = session.get('is_admin')

    if is_admin:
        db_solicitudes_raw = Solicitud.query.order_by(Solicitud.id_solicitud.desc()).all()
    else:
        db_solicitudes_raw = Solicitud.query.filter_by(id_usuario_solicitante=user_id).order_by(Solicitud.id_solicitud.desc()).all()

    db_solicitudes = []
    for s in db_solicitudes_raw:
        estado_mostrar = s.estado
        if s.estado == 'ACEPTADA' and s.fecha_finalizacion_estimada and s.fecha_finalizacion_estimada < datetime.now().date():
            estado_mostrar = 'FINALIZADO'

        db_solicitudes.append({
            'id_solicitud': s.id_solicitud,
            'nombre_solicitante': s.nombre_solicitante,
            'correo_solicitante': s.correo_solicitante,
            'nombre_proyecto': s.nombre_proyecto,
            'facultad': s.facultad,
            'carrera': s.carrera,
            'asignatura_modulo': s.asignatura_modulo,
            'profesor_tutor': s.profesor_tutor,
            'software_requerido': s.software_requerido,
            'observaciones': s.observaciones,
            'fecha_inicio': s.fecha_inicio,
            'fecha_finalizacion_estimada': s.fecha_finalizacion_estimada,
            'estado': estado_mostrar,
            'acceso_nodos': s.acceso_nodos,
            'maquina_virtual': s.maquina_virtual,
            'detalles_mv': s.detalles_mv,
            'autorizado_por': s.autorizado_por,
            'fecha_solicitud': s.fecha_solicitud,
            'usuario': {
                'id_usuario': s.usuario.id_usuario,
                'nombre_apellido': s.usuario.nombre_apellido,
                'correo_electronico': s.usuario.correo_electronico,
                'es_administrador': s.usuario.es_administrador
            } if s.usuario else None,
            'historial': [
                {
                    'fecha': h.fecha,
                    'estado_anterior': h.estado_anterior,
                    'estado_nuevo': h.estado_nuevo,
                    'usuario': h.usuario.nombre_apellido if h.usuario else '—',
                    'observacion': h.observacion,
                }
                for h in (s.historial or [])
            ]
        })

    unread_count = Notificacion.query.filter_by(id_usuario_destino=user_id, leida=False).count()
    unread_notifs = Notificacion.query.filter_by(id_usuario_destino=user_id, leida=False).order_by(Notificacion.fecha.desc()).limit(5).all()

    user = db.session.get(Usuario, user_id)

    fecha_limite = (datetime.now() + timedelta(days=7)).date()
    noticias_sidebar = Noticia.query.filter(Noticia.fecha_evento <= fecha_limite, Noticia.fecha_evento >= datetime.now().date()).order_by(Noticia.fecha_evento.asc()).all()

    return render_template('dashboard.html', solicitudes=db_solicitudes, is_admin=is_admin, unread_count=unread_count, unread_notifs=unread_notifs, noticias_sidebar=noticias_sidebar, session_remaining=session.get('_session_remaining', 0), user=user)


@app.route('/extender-sesion', methods=['POST'])
def extender_sesion():
    if 'user_id' not in session:
        return jsonify({'ok': False, 'error': 'no_session'}), 401
    is_admin = session.get('is_admin', False)
    timeout_min = get_session_timeout_minutes(is_admin)
    session['session_expires_at'] = (datetime.now() + timedelta(minutes=timeout_min)).timestamp()
    return jsonify({'ok': True, 'remaining': timeout_min * 60})


@app.route('/tiempo-sesion')
def tiempo_sesion():
    if 'user_id' not in session:
        return jsonify({'ok': False, 'error': 'no_session'}), 401
    expira = session.get('session_expires_at')
    if not expira:
        return jsonify({'ok': False, 'error': 'no_expiry'}), 400
    remaining = int(expira - datetime.now().timestamp())
    return jsonify({'ok': True, 'remaining': max(0, remaining)})


@app.route('/solicitud', methods=['GET', 'POST'])
def nueva_solicitud():
    if 'user_id' not in session:
        return redirect(url_for('index'))

    if request.method == 'POST':
        try:
            fecha_inicio = datetime.strptime(request.form.get('fecha_inicio'), '%Y-%m-%d').date()
            fecha_fin = datetime.strptime(request.form.get('fecha_fin'), '%Y-%m-%d').date()
            if fecha_fin < fecha_inicio:
                flash('Error: la fecha de finalización estimada no puede ser anterior a la fecha de inicio', 'danger')
                return redirect(url_for('nueva_solicitud'))
            nueva = Solicitud(
                id_usuario_solicitante=session['user_id'],
                facultad=request.form.get('facultad'),
                carrera=request.form.get('carrera'),
                nombre_proyecto=request.form.get('proyecto'),
                asignatura_modulo=request.form.get('asignatura'),
                profesor_tutor=request.form.get('tutor'),
                software_requerido=request.form.get('software'),
                fecha_inicio=fecha_inicio,
                fecha_finalizacion_estimada=fecha_fin,
                observaciones=request.form.get('observaciones'),
                fecha_solicitud=datetime.strptime(request.form.get('fecha_solicitud'), '%Y-%m-%d').date() if session.get('is_admin') and request.form.get('fecha_solicitud') else datetime.now().date(),
                nombre_solicitante=request.form.get('nombre_solicitante'),
                correo_solicitante=request.form.get('correo_solicitante'),
                estado='PENDIENTE',
                usuario_creado=request.form.get('usuario_creado') == 'on',
                acceso_nodos=request.form.get('acceso_nodos') == 'on',
                maquina_virtual=request.form.get('maquina_virtual') == 'on',
                detalles_mv=request.form.get('detalles_mv'),
                autorizado_por=request.form.get('autorizado_por')
            )
            db.session.add(nueva)
            db.session.commit()

            registrar_historial(
                id_solicitud=nueva.id_solicitud,
                estado_anterior=None,
                estado_nuevo='PENDIENTE',
                id_usuario=session.get('user_id'),
                observacion='Solicitud creada'
            )

            admins = Usuario.query.filter_by(es_administrador=True).all()
            for admin in admins:
                notif = Notificacion(
                    id_usuario_destino=admin.id_usuario,
                    mensaje=f"Nueva solicitud de recursos: {nueva.nombre_proyecto} de {nueva.nombre_solicitante or session.get('user_name')}",
                    tipo='SOLICITUD'
                )
                db.session.add(notif)
            db.session.commit()

            flash('Solicitud enviada correctamente', 'success')
        except Exception as e:
            registrar_error(e, contexto='nueva_solicitud: guardar solicitud en la BD')
            db.session.rollback()
            flash('Error al enviar la solicitud. Intentá nuevamente o contactá al administrador.', 'danger')

        return redirect(url_for('dashboard'))

    user = db.session.get(Usuario, session['user_id'])
    user_id = session.get('user_id')
    unread_count, unread_notifs = get_unread_notifications(user_id)

    facultades = sorted({r[0] for r in db.session.query(Solicitud.facultad).distinct().all() if r[0]},
                        key=lambda x: x.lower())
    carreras = sorted({r[0] for r in db.session.query(Solicitud.carrera).distinct().all() if r[0]},
                      key=lambda x: x.lower())

    return render_template('solicitud.html',
                         now=datetime.now(),
                         user_email=user.correo_electronico,
                         is_admin=session.get('is_admin', False),
                         unread_count=unread_count, unread_notifs=unread_notifs,
                         facultades=facultades, carreras=carreras)


_SEGUNDOS_NOMBRES = {
    'maria', 'jose', 'luis', 'juan', 'carlos', 'miguel', 'jorge', 'pedro',
    'antonio', 'manuel', 'francisco', 'javier', 'andres', 'diego', 'daniel',
    'david', 'rafael', 'fernando', 'gustavo', 'sergio', 'ricardo', 'roberto',
    'eduardo', 'alejandro', 'pablo', 'oscar', 'victor', 'alberto', 'enrique',
    'guillermo', 'martin', 'cesar', 'hugo', 'raul', 'gabriel', 'samuel',
    'tomas', 'lucas', 'matias', 'nicolas', 'federico', 'ignacio', 'joaquin',
    'agustin', 'sebastian', 'cristian', 'adrian', 'ivan', 'ruben', 'mario',
    'julio', 'angel', 'jesus', 'ramon', 'rodrigo', 'luz',
}


def _slurm_sacctmgr(args_lista):
    """Ejecuta ``sudo docker exec <container> sacctmgr -i ...``.

    Usa rutas absolutas y sudo -n para no colgarse pidiendo contraseña
    cuando Flask corre bajo systemd. Devuelve ``(ok, stdout, stderr)``.
    Nunca lanza excepciones: los errores se registran y se devuelven como fallo.
    """
    try:
        cfg = get_configuracion()
        container = (cfg.slurm_container if cfg else None) or 'slurmctld'
    except Exception as e:
        registrar_error(e, contexto='_slurm_sacctmgr: leer contenedor de Slurm')
        container = 'slurmctld'

    # Detectar docker en el host
    docker_bin = next(
        (p for p in ('/usr/bin/docker', '/usr/local/bin/docker', '/bin/docker')
         if os.path.exists(p)),
        shutil.which('docker'),
    )
    if not docker_bin:
        return False, '', 'docker no encontrado en el host'

    # sacctmgr dentro del contenedor: probar rutas típicas
    sacctmgr_bin = '/usr/bin/sacctmgr'
    comando = [docker_bin, 'exec', container,
               sacctmgr_bin, '-i']
    comando.extend(str(a) for a in args_lista)

    try:
        resultado = subprocess.run(
            comando,
            capture_output=True,
            text=True,
            timeout=30
        )
        stdout = (resultado.stdout or '').strip()
        stderr = (resultado.stderr or '').strip()

        if resultado.returncode == 0:
            return True, stdout, stderr

        stderr_lower = stderr.lower()
        if 'a password is required' in stderr_lower:
            return False, stdout, (
                'sudo requiere contraseña. Agregá NOPASSWD para /usr/bin/docker '
                'en /etc/sudoers.d/fnoguera-nidtec'
            )
        if 'no such container' in stderr_lower:
            return False, stdout, f'contenedor "{container}" no existe'
        if 'executable file not found' in stderr_lower or 'command not found' in stderr_lower:
            return False, stdout, (
                f'sacctmgr no encontrado dentro de "{container}". '
                f'Verificá con: sudo -n /usr/bin/docker exec {container} which sacctmgr'
            )
        return False, stdout, stderr or f'sacctmgr falló (código {resultado.returncode})'
    except subprocess.TimeoutExpired as e:
        registrar_error(e, contexto='_slurm_sacctmgr: timeout de 30s')
        return False, '', 'sacctmgr excedió el timeout de 30s'
    except FileNotFoundError as e:
        registrar_error(e, contexto='_slurm_sacctmgr: binario no encontrado')
        return False, '', str(e)
    except Exception as e:
        registrar_error(e, contexto='_slurm_sacctmgr: ejecutar sacctmgr')
        return False, '', str(e)


# ═══════════════════════════════════════════════════════════════════════
#   Slurm Accounting EN VIVO (sacct / sreport) para /proyectos
# ═══════════════════════════════════════════════════════════════════════
# Todo se cachea 30 s: /proyectos puede recibir varias visitas seguidas y
# cada consulta abre una sesión SSH al contenedor slurmctld. Con el caché
# se evita golpear Slurm y se mantiene la vista rápida.
_SLURM_LIVE_CACHE_TTL = 30
_slurm_live_cache = {}
_slurm_live_cache_lock = threading.Lock()
_slurm_particiones_last_error = ''


def _slurm_cache_get(clave):
    with _slurm_live_cache_lock:
        item = _slurm_live_cache.get(clave)
    if not item:
        return None
    ts, valor = item
    if (time.time() - ts) > _SLURM_LIVE_CACHE_TTL:
        return None
    return valor


def _slurm_cache_set(clave, valor):
    with _slurm_live_cache_lock:
        _slurm_live_cache[clave] = (time.time(), valor)


def _slurm_comando_remoto(comando, timeout=25):
    """Ejecuta un comando de Slurm dentro de slurmctld.

    Orden: ``docker exec <contenedor> ...`` primero (fiable en este despliegue,
    sin depender del sshd del contenedor), y si no está disponible, SSH por
    Paramiko (``ARANDU_SSH_PORT``).

    Devuelve ``(ok, stdout, stderr)`` y nunca lanza excepciones.
    """
    errores = []

    # 1) Docker exec local (preferido: va directo al slurmctld real).
    try:
        cfg = get_configuracion()
        container = (cfg.slurm_container if cfg else None) or 'slurmctld'
    except Exception:
        container = 'slurmctld'

    docker_bin = next(
        (p for p in ('/usr/bin/docker', '/usr/local/bin/docker', '/bin/docker')
         if os.path.exists(p)),
        shutil.which('docker'),
    )
    if docker_bin:
        try:
            resultado = subprocess.run(
                [docker_bin, 'exec', container,
                 '/bin/sh', '-c', comando],
                capture_output=True, text=True, timeout=timeout
            )
            if resultado.returncode == 0:
                return True, resultado.stdout or '', resultado.stderr or ''
            errores.append(
                f'docker exec: {(resultado.stderr or resultado.stdout or "").strip()}'
            )
        except Exception as e:
            errores.append(f'docker exec: {e}')
    else:
        errores.append('docker exec: binario docker no encontrado')

    # 2) Fallback SSH (útil cuando la app no corre en el host del clúster).
    try:
        codigo, salida, error = _ssh_ejecutar(comando, timeout=timeout)
        # Salida vacía con código 0 es válida (p. ej. sacct sin jobs en el rango).
        if codigo == 0:
            return True, salida or '', ''
        errores.append(f'SSH: {(error or salida or "sin salida").strip()}')
    except Exception as e:
        errores.append(f'SSH: {e}')

    return False, '', ' | '.join(x for x in errores if x)

def _slurm_gpu_de_gres(valor):
    """Extrae la cantidad de GPUs de un campo GRES/TRES de Slurm.

    Se mantiene por compatibilidad; la consulta en vivo ya usa ``AllocTRES``.
    Formatos vistos: ``gpu:1``, ``gpu:tesla:2``, ``gres/gpu=1`` y listas
    separadas por coma. Se ignoran valores vacíos/N/A.
    """
    total = 0
    for trozo in (valor or '').split(','):
        trozo = trozo.strip()
        if not trozo or trozo.upper() in ('N/A', 'NONE', '(NULL)'):
            continue
        if 'gpu' not in trozo.lower():
            continue
        numeros = re.findall(r'\d+', trozo)
        if numeros:
            total += int(numeros[-1])
    return total


def _parse_elapsed_slurm(elapsed_str):
    """Convierte el campo ``Elapsed`` de sacct a horas decimales.

    Acepta los formatos que devuelve Slurm: ``DD-HH:MM:SS``, ``HH:MM:SS``
    y ``MM:SS``. Devuelve ``0.0`` ante valores vacíos o no numéricos
    (``INVALID``, ``UNKNOWN``, ``N/A``, ``NONE``).
    """
    valor = (elapsed_str or '').strip()
    if not valor or valor.upper() in ('INVALID', 'UNKNOWN', 'N/A', 'NONE'):
        return 0.0

    dias = 0
    if '-' in valor:
        parte_dias, valor = valor.split('-', 1)
        try:
            dias = int(parte_dias)
        except (TypeError, ValueError):
            dias = 0

    try:
        numeros = [float(x) for x in valor.split(':')]
    except (TypeError, ValueError):
        return 0.0

    if len(numeros) == 3:
        horas, minutos, segundos = numeros
    elif len(numeros) == 2:
        horas, minutos, segundos = numeros[0], numeros[1], 0.0
    elif len(numeros) == 1:
        horas, minutos, segundos = numeros[0], 0.0, 0.0
    else:
        return 0.0

    return dias * 24.0 + horas + minutos / 60.0 + segundos / 3600.0


def _slurm_elapsed_horas(valor):
    """Alias histórico de :func:`_parse_elapsed_slurm`."""
    return _parse_elapsed_slurm(valor)


def _slurm_entero(valor, defecto=0):
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return defecto


def _slurm_jobs_en_vivo(dias=90):
    """Consulta ``sacct`` una sola vez para todo el clúster.

    Una única llamada evita N conexiones SSH (una por proyecto). Devuelve
    una lista de dicts con el mismo contrato que ``slurm_data.job_queue``
    más ``_elapsed_h`` y ``gpu_num`` para calcular consumo.

    Nota: en Slurm 26.x ``AllocGRES`` fue eliminado y ``sacct`` aborta con
    "AllocGRES has been removed, please use AllocTRES". Por eso se consulta
    ``AllocTRES`` (p. ej. ``billing=1,cpu=2,gres/gpu=1,mem=4G``) y la GPU
    se extrae de ahí con el patrón ``gres/gpu=N``.
    """
    fecha_inicio = (datetime.now() - timedelta(days=max(1, int(dias)))).strftime('%Y-%m-%d')
    formato = ('JobID,JobName,User,Account,Partition,State,AllocCPUS,'
               'AllocTRES,NodeList,Start,Elapsed')
    comando = (
        f'sacct -a --starttime={fecha_inicio} --format={formato} '
        '--noheader --parsable2'
    )

    ok, salida, error = _slurm_comando_remoto(comando, timeout=20)
    if not ok:
        # Algunos contenedores no tienen /usr/bin en el PATH del shell no interactivo.
        ok, salida, error = _slurm_comando_remoto(
            f'/usr/bin/sacct -a --starttime={fecha_inicio} --format={formato} '
            '--noheader --parsable2',
            timeout=20
        )
    if not ok:
        raise RuntimeError(error or 'sacct no devolvió datos')

    jobs = []
    for linea in (salida or '').splitlines():
        linea = linea.strip()
        if not linea:
            continue
        campos = linea.split('|')
        if len(campos) < 11:
            continue

        jobid = campos[0].strip()
        # Los pasos de job (22.batch, 22.extern, 22.0) duplican el mismo job.
        if not jobid or '.' in jobid:
            continue

        account = campos[3].strip() if campos[3].strip() not in ('', 'NULL') else 'default'
        # AllocTRES reemplaza a AllocGRES desde Slurm 26.05. El regex acepta
        # tanto "gres/gpu=2" como "gres/gpu:tesla=2".
        alloc_tres = campos[7].strip()
        gpu_num = sum(
            int(n) for n in re.findall(r'gres/gpu(?::[^=,]+)?=(\d+)', alloc_tres)
        )
        if not gpu_num:
            # Compatibilidad con formatos viejos de GRES (p. ej. "gpu:1").
            gpu_num = _slurm_gpu_de_gres(alloc_tres)
        elapsed = campos[10].strip()
        cpus = _slurm_entero(campos[6], 0)
        usuario = campos[2].strip() or '—'
        nodo = campos[8].strip() or '—'

        jobs.append({
            'jobid': jobid,
            'name': campos[1].strip() or '(sin nombre)',
            'user': usuario,
            'username': usuario,          # alias compatible
            'account': account,
            'partition': campos[4].strip() or '—',
            'state': campos[5].strip() or 'UNKNOWN',
            'cpus': cpus,
            'ncpus': cpus,                # alias compatible
            'gpu': gpu_num,
            'gpu_num': gpu_num,
            'node': nodo,
            'nodes': nodo,                # alias compatible
            'nodelist': nodo,             # alias compatible
            'gres': f'gpu:{gpu_num}' if gpu_num else '',  # alias compatible
            'start': campos[9].strip() or '—',
            'time': elapsed or '—',
            'elapsed': elapsed,
            '_fuente': 'live',
            '_elapsed_h': _parse_elapsed_slurm(elapsed),
        })

    # Más recientes primero (JobID numérico cuando sea posible).
    jobs.sort(key=lambda j: _slurm_entero(j.get('jobid'), 0), reverse=True)
    return jobs


def _slurm_jobs_con_fuente(dias=90):
    """Devuelve ``(jobs, fuente)`` con ``fuente`` en ``live``/``estatico``.

    Si ``sacct`` falla (sshd caído, timeout, Slurm sin datos) se usa el
    volcado estático para que la página nunca quede vacía o con error.
    """
    clave = ('jobs', dias)
    cacheado = _slurm_cache_get(clave)
    if cacheado is not None:
        return cacheado

    try:
        valor = (_slurm_jobs_en_vivo(dias), 'live')
    except Exception as e:
        registrar_error(
            e, contexto=f'_slurm_jobs_recientes: consultar sacct ({dias} días)'
        )
        try:
            jobs = slurm_data.job_queue(limit=60)
            for j in jobs:
                j['_fuente'] = 'estatico'
            valor = (jobs, 'estatico')
        except Exception as e2:
            registrar_error(
                e2, contexto='_slurm_jobs_recientes: fallback estático'
            )
            valor = ([], 'estatico')

    _slurm_cache_set(clave, valor)
    return valor


def _slurm_jobs_recientes(dias=90):
    """Jobs reales de los últimos ``dias`` (lista vacía si Slurm no responde)."""
    jobs, fuente = _slurm_jobs_con_fuente(dias)
    return jobs if fuente == 'live' else []


def _slurm_consumo_en_vivo(jobs, dias=90):
    """Combina ``sreport`` (CPU-h) con ``sacct`` (jobs, GPU-h, usuarios).

    Devuelve ``(dict_por_account, sreport_ok)``. ``sreport`` aporta el
    consumo contable exacto; si no está disponible, se calcula con los
    jobs de ``sacct`` para no perder la columna "Consumo real".
    """
    fin = datetime.now().strftime('%Y-%m-%d')
    inicio = (datetime.now() - timedelta(days=max(1, int(dias)))).strftime('%Y-%m-%d')
    comando = (
        f'sreport cluster AccountUtilizationByUser start={inicio} end={fin} '
        '-t hours --parsable2 --noheader'
    )

    ok, salida, error = _slurm_comando_remoto(comando, timeout=20)
    if not ok:
        ok, salida, error = _slurm_comando_remoto(
            f'/usr/bin/sreport cluster AccountUtilizationByUser start={inicio} '
            f'end={fin} -t hours --parsable2 --noheader',
            timeout=20
        )

    sreport_ok = bool(ok)
    consumo = {}

    def _acct(account):
        return consumo.setdefault(account, {
            'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0,
            'jobs': 0, 'gpu_jobs': 0, 'users': set(),
        })

    if sreport_ok:
        # Formato típico (--parsable2): Cluster|Account|Login|Proper|Used|Energy
        # Algunas versiones omiten Cluster: Account|Login|Proper|Used.
        for linea in (salida or '').splitlines():
            campos = [c.strip() for c in linea.split('|')]
            if len(campos) < 4:
                continue
            if campos[0].lower() in ('cluster', 'account'):
                continue
            if len(campos) >= 5:
                # Cluster|Account|Login|Proper|Used...
                account, login, used_idx = campos[1], campos[2], 4
            else:
                # Account|Login|Proper|Used
                account, login, used_idx = campos[0], campos[1], 3
            if not account or account.lower() == 'account':
                continue
            try:
                usado = float(campos[used_idx])
            except (TypeError, ValueError, IndexError):
                continue
            d = _acct(account)
            d['cpu_h'] += usado
            if login:
                d['users'].add(login)

    # Complemento con sacct: jobs, GPU-h, memoria (no disponible en el reporte)
    for j in jobs or []:
        account = (j.get('account') or '').strip()
        if not account or account == 'NULL':
            account = 'default'
        d = _acct(account)
        d['jobs'] += 1
        elapsed = float(j.get('_elapsed_h') or 0.0)
        gpu = _slurm_entero(j.get('gpu_num', j.get('gpu', 0)), 0)
        if gpu:
            d['gpu_jobs'] += 1
            d['gpu_h'] += elapsed * gpu
        if not sreport_ok:
            # Sin sreport, aproximamos CPU-h con AllocCPUS * Elapsed.
            d['cpu_h'] += elapsed * _slurm_entero(j.get('cpus'), 0)
        usuario = (j.get('user') or '').strip()
        if usuario and usuario != '—':
            d['users'].add(usuario)

    # Redondear y convertir sets a listas para Jinja/JSON.
    for d in consumo.values():
        d['cpu_h'] = round(d['cpu_h'], 1)
        d['gpu_h'] = round(d['gpu_h'], 1)
        d['mem_gb_h'] = round(d['mem_gb_h'], 0)
        d['users'] = sorted(d['users'])

    return consumo, sreport_ok


def _slurm_consumo_con_fuente(dias=90, jobs=None, fuente_jobs=None):
    """Devuelve ``(consumo_por_account, fuente)`` con caché de 30 s."""
    clave = ('consumo', dias)
    cacheado = _slurm_cache_get(clave)
    if cacheado is not None:
        return cacheado

    if jobs is None:
        jobs, fuente_jobs = _slurm_jobs_con_fuente(dias)
    if fuente_jobs is None:
        fuente_jobs = 'live' if jobs and not any(j.get('_fuente') == 'estatico' for j in jobs) else 'estatico'

    try:
        # Coherencia: si sacct cayó al volcado estático, el consumo también
        # debe ser estático. Mezclar jobs de ejemplo con sreport real daría
        # jobs/GPU-h falsos en la misma fila.
        if fuente_jobs != 'live':
            raise RuntimeError('sacct no disponible; usar consumo estático')
        consumo, sreport_ok = _slurm_consumo_en_vivo(jobs, dias)
        valor = (consumo, 'live')
    except Exception as e:
        registrar_error(
            e, contexto=f'_slurm_consumo_por_account: consultar sreport ({dias} días)'
        )
        try:
            consumo = {
                a['account']: {
                    'cpu_h': a.get('cpu_h', 0.0),
                    'gpu_h': a.get('gpu_h', 0.0),
                    'mem_gb_h': a.get('mem_gb_h', 0.0),
                    'jobs': a.get('jobs', 0),
                    'gpu_jobs': 0,
                    'users': a.get('users', []),
                }
                for a in slurm_data.account_usage()
            }
            valor = (consumo, 'estatico')
        except Exception as e2:
            registrar_error(
                e2, contexto='_slurm_consumo_por_account: fallback estático'
            )
            valor = ({}, 'estatico')

    _slurm_cache_set(clave, valor)
    return valor


def _slurm_consumo_por_account(dias=90):
    """Consumo real por account (CPU-h/GPU-h/jobs/usuarios)."""
    consumo, fuente = _slurm_consumo_con_fuente(dias)
    return consumo if fuente == 'live' else {}


def _slurm_usuarios_desde_jobs(jobs):
    """Agrega los jobs en vivo por usuario Unix para la tabla de consumo."""
    usuarios = {}
    for j in jobs or []:
        nombre = (j.get('user') or '').strip()
        if not nombre or nombre == '—':
            continue
        d = usuarios.setdefault(nombre, {
            'username': nombre, 'jobs': 0, 'gpu_jobs': 0,
            'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0,
        })
        elapsed = float(j.get('_elapsed_h') or 0.0)
        gpu = _slurm_entero(j.get('gpu_num', j.get('gpu', 0)), 0)
        d['jobs'] += 1
        d['cpu_h'] += elapsed * _slurm_entero(j.get('cpus'), 0)
        if gpu:
            d['gpu_jobs'] += 1
            d['gpu_h'] += elapsed * gpu

    out = sorted(usuarios.values(), key=lambda u: -u['cpu_h'])
    total_cpu = sum(u['cpu_h'] for u in out) or 1.0
    for u in out:
        u['cpu_h'] = round(u['cpu_h'], 1)
        u['gpu_h'] = round(u['gpu_h'], 1)
        u['mem_gb_h'] = round(u['mem_gb_h'], 0)
        u['share_cpu'] = int(u['cpu_h'] / total_cpu * 100)
    return out


def _slurm_usuario_existente(texto):
    bajo = (texto or '').lower()
    return any(marca in bajo for marca in (
        'already exists', 'ya existe', 'user exists', 'ya estaba creado'
    ))


def _usuario_unix_creado_ahora(stdout, stderr):
    """Indica si el usuario lo creó esta operación (para el rollback)."""
    texto = f'{stdout}\n{stderr}'.lower()
    if 'creado_ahora' in texto:
        return True
    return not any(marca in texto for marca in (
        'ya existía', 'ya estaba', 'already exists', 'user exists'
    ))


def _slurm_crear_usuario_unix(unix_user):
    """Crea el usuario Unix en slurmctld; el host se intenta sin bloquear.

    Cuando Flask corre dentro de un contenedor con ``no_new_privileges``,
    ``sudo useradd`` falla en el host aunque Docker sí puede crear el usuario
    dentro de slurmctld. Por eso el contenedor es la fuente de verdad y el
    resultado del host solo se reporta como informativo.
    """
    mensajes = []

    # ── 1. HOST (best-effort; nunca impide el aprovisionamiento) ───
    useradd_bin = next(
        (p for p in ('/usr/sbin/useradd', '/sbin/useradd', '/usr/bin/useradd')
         if os.path.exists(p)),
        None,
    )
    if useradd_bin and os.path.exists('/usr/bin/sudo'):
        cmd = ['/usr/bin/sudo', '-n', useradd_bin,
               '-m', '-s', '/bin/bash', unix_user]
        try:
            resultado = subprocess.run(
                cmd, capture_output=True, text=True, timeout=15
            )
            detalle = (
                f'{resultado.stdout or ""}\n{resultado.stderr or ""}'
            ).strip()
            if resultado.returncode == 0:
                mensajes.append('host: usuario creado')
            elif _slurm_usuario_existente(detalle):
                mensajes.append('host: el usuario ya estaba creado')
            else:
                # Se conserva el motivo pero sin disparar el detector de
                # "usuario existente" en el contenedor.
                detalle = detalle.replace('already exists', 'ya estaba')
                mensajes.append(f'host (informativo): {detalle}')
        except Exception as e:
            mensajes.append(f'host (informativo): {e}')
    else:
        mensajes.append('host (informativo): sudo/useradd no disponible')

    # ── 2. CONTENEDOR slurmctld (fuente de verdad) ────────────────
    try:
        cfg = get_configuracion()
        container = (cfg.slurm_container if cfg else None) or 'slurmctld'
    except Exception:
        container = 'slurmctld'

    docker_bin = next(
        (p for p in ('/usr/bin/docker', '/usr/local/bin/docker', '/bin/docker')
         if os.path.exists(p)),
        shutil.which('docker'),
    )
    if not docker_bin:
        return False, '\n'.join(mensajes), (
            'docker no encontrado en /usr/bin, /usr/local/bin ni /bin'
        )

    ultimo_error = ''
    for useradd_path in ('/usr/sbin/useradd', '/usr/bin/useradd'):
        comando = [
            docker_bin, 'exec', '-u', 'root', container,
            useradd_path, '-m', '-s', '/bin/bash', unix_user,
        ]
        try:
            r = subprocess.run(
                comando, capture_output=True, text=True, timeout=15
            )
            salida = (f'{r.stdout or ""}\n{r.stderr or ""}').strip()
            if r.returncode == 0:
                mensajes.append('CREADO_AHORA: usuario creado en slurmctld')
                return True, '\n'.join(mensajes), ''
            if _slurm_usuario_existente(salida):
                mensajes.append('slurmctld: el usuario ya estaba creado')
                return True, '\n'.join(mensajes), ''
            ultimo_error = salida or f'código {r.returncode}'
        except Exception as e:
            registrar_error(e, contexto='_slurm_crear_usuario_unix: contenedor')
            ultimo_error = str(e)

    registrar_error(
        RuntimeError(ultimo_error),
        contexto='_slurm_crear_usuario_unix: crear usuario en slurmctld',
    )
    return False, '\n'.join(mensajes), (
        f'useradd en slurmctld falló: {ultimo_error}'
    )


def _slurm_eliminar_usuario_unix(unix_user):
    """Elimina el usuario de slurmctld y, si puede, del host (rollback)."""
    mensajes = []

    userdel_bin = next(
        (p for p in ('/usr/sbin/userdel', '/sbin/userdel', '/usr/bin/userdel')
         if os.path.exists(p)),
        None,
    )
    if userdel_bin and os.path.exists('/usr/bin/sudo'):
        try:
            resultado = subprocess.run(
                ['/usr/bin/sudo', '-n', userdel_bin, '-r', unix_user],
                capture_output=True, text=True, timeout=15,
            )
            detalle = (
                f'{resultado.stdout or ""}\n{resultado.stderr or ""}'
            ).strip()
            if resultado.returncode == 0:
                mensajes.append('host: usuario eliminado')
            elif 'does not exist' in detalle.lower() or 'no existe' in detalle.lower():
                mensajes.append('host: el usuario no existía')
            else:
                mensajes.append(f'host (informativo): {detalle}')
        except Exception as e:
            mensajes.append(f'host (informativo): {e}')
    else:
        mensajes.append('host (informativo): sudo/userdel no disponible')

    try:
        cfg = get_configuracion()
        container = (cfg.slurm_container if cfg else None) or 'slurmctld'
    except Exception:
        container = 'slurmctld'

    docker_bin = next(
        (p for p in ('/usr/bin/docker', '/usr/local/bin/docker', '/bin/docker')
         if os.path.exists(p)),
        shutil.which('docker'),
    )
    if not docker_bin:
        return False, '\n'.join(mensajes) or 'docker no encontrado'

    ultimo_error = ''
    for userdel_path in ('/usr/sbin/userdel', '/usr/bin/userdel'):
        comando = [
            docker_bin, 'exec', '-u', 'root', container,
            userdel_path, '-r', unix_user,
        ]
        try:
            r = subprocess.run(
                comando, capture_output=True, text=True, timeout=15
            )
            salida = (f'{r.stdout or ""}\n{r.stderr or ""}').strip()
            if r.returncode == 0:
                return True, '\n'.join(mensajes)
            if any(m in salida.lower() for m in (
                'does not exist', 'no such user', 'not found', 'no existe'
            )):
                return True, '\n'.join(mensajes) or 'no existía'
            ultimo_error = salida or f'código {r.returncode}'
        except Exception as e:
            registrar_error(e, contexto='_slurm_eliminar_usuario_unix: contenedor')
            ultimo_error = str(e)

    registrar_error(
        RuntimeError(ultimo_error),
        contexto='_slurm_eliminar_usuario_unix: eliminar usuario en slurmctld',
    )
    return False, '\n'.join(mensajes), f'userdel en slurmctld falló: {ultimo_error}'


def _slurm_crear_account(account, descripcion, qos, fairshare, cpu_limit, gpu_limit, maxwall):
    """Crea el Account, su QOS, la asociación y los límites en Slurm.

    Devuelve ``(ok, errores)``. Los recursos que ya existían se consideran
    correctos (idempotencia).
    """
    errores = []

    def _ya_existe(texto):
        t = (texto or '').lower()
        return ('already exists' in t or 'ya existe' in t
                or 'nothing new added' in t)

    pasos = [
        (['add', 'account', account, f'Description={descripcion}'],
         'crear account'),
        (['add', 'qos', qos], 'crear qos'),
        (['modify', 'account', account, 'set', f'qos={qos}'],
         'asociar qos al account'),
        (['modify', 'account', account, 'set', f'Fairshare={fairshare}'],
         'configurar Fairshare'),
        (['modify', 'qos', qos, 'set', f'GrpTRES=cpu={cpu_limit},gres/gpu={gpu_limit}'],
         'configurar GrpTRES'),
        (['modify', 'qos', qos, 'set', f'MaxWall={maxwall}'],
         'configurar MaxWall'),
    ]

    for args, etiqueta in pasos:
        ok, stdout, stderr = _slurm_sacctmgr(args)
        if ok or _ya_existe(f'{stdout}\n{stderr}'):
            continue
        detalle = (stderr or stdout or '').strip() or 'sacctmgr devolvió un error'
        errores.append(f'{etiqueta}: {detalle}')

    return (not errores), errores


def _slurm_asociar_usuario(unix_user, account):
    """Asocia el usuario Unix al Account de Slurm. Devuelve ``(ok, error)``."""
    ok, stdout, stderr = _slurm_sacctmgr(
        ['add', 'user', unix_user, f'Account={account}']
    )
    if ok:
        return True, ''

    texto = f'{stdout}\n{stderr}'.lower()
    if ('already exists' in texto or 'ya existe' in texto
            or 'nothing new added' in texto):
        return True, ''

    detalle = (stderr or stdout or '').strip() or 'sacctmgr devolvió un error'
    return False, detalle


def _slurm_rollback(account, qos, unix_user, eliminar_usuario=True):
    """Deshace (best-effort) los recursos creados en Slurm y en el host.

    Devuelve una lista con los errores que impidieron completar la limpieza.
    ``eliminar_usuario=False`` evita borrar un usuario Unix que ya existía
    antes de la aprobación.
    """
    account = (account or '').strip()
    qos = (qos or '').strip()
    unix_user = (unix_user or '').strip()
    errores = []

    def _registrar_fallo(paso, stdout, stderr):
        detalle = (stderr or stdout or '').strip()
        if not detalle:
            return
        bajo = detalle.lower()
        if any(x in bajo for x in ('does not exist', 'not found', 'no such', 'unknown', 'no existe')):
            return
        registrar_error(
            RuntimeError(f'{paso}: {detalle}'),
            contexto='_slurm_rollback: limpiar recursos de Slurm'
        )
        errores.append(f'{paso}: {detalle}')

    if unix_user and account:
        ok, stdout, stderr = _slurm_sacctmgr(
            ['remove', 'user', unix_user, f'Account={account}']
        )
        if not ok:
            _registrar_fallo('remove user', stdout, stderr)

    if account:
        ok, stdout, stderr = _slurm_sacctmgr(['remove', 'account', account])
        if not ok:
            _registrar_fallo('remove account', stdout, stderr)

    if qos:
        ok, stdout, stderr = _slurm_sacctmgr(['remove', 'qos', qos])
        if not ok:
            _registrar_fallo('remove qos', stdout, stderr)

    if unix_user and eliminar_usuario:
        ok, mensaje = _slurm_eliminar_usuario_unix(unix_user)
        if not ok:
            registrar_error(
                RuntimeError(f'userdel {unix_user}: {mensaje}'),
                contexto='_slurm_rollback: eliminar usuario Unix'
            )
            errores.append(f'userdel {unix_user}: {mensaje}')

    return errores


def unix_user_desde_nombre(nombre_apellido):
    """Genera el usuario Unix: inicial del primer nombre + primer apellido.

    Ejemplos: 'Fernando Gustavo Noguera Torres' -> 'fnoguera',
    'Rodrigo Bracho' -> 'rbracho', 'Ana María López' -> 'alopez',
    'Juan Vera' -> 'jvera'.
    """
    partes = [p for p in re.split(r'\s+', (nombre_apellido or '').strip()) if p]
    if not partes:
        return ''

    primer_nombre = partes[0]
    if len(partes) == 1:
        apellido = ''
    elif len(partes) == 2:
        apellido = partes[1]
    elif len(partes) == 3:
        # [nombre, segundo nombre, apellido] vs [nombre, ap1, ap2].
        # El ejemplo 'Ana María López' exige usar el último token.
        segundo = _slug(partes[1])
        apellido = partes[2] if segundo in _SEGUNDOS_NOMBRES else partes[1]
    else:
        apellido = partes[-2]

    usuario = (_slug(primer_nombre)[:1] + _slug(apellido)).strip('_')
    return usuario


ROLES_PROYECTO = ('PRINCIPAL', 'AYUDANTE', 'CONSULTOR')
ESTADOS_ACCESO = ('ACTIVO', 'PENDIENTE', 'REVOCADO')


def _normalizar_correo(correo):
    return (correo or '').strip().lower()


def _booleano_formulario(valor, defecto=False):
    """Convierte valores HTML (on/1/true) en booleano de forma segura."""
    if valor is None:
        return defecto
    return str(valor).strip().lower() in ('1', 'true', 'on', 'yes', 'si', 'sí')


def _rol_desde_formulario(valor, defecto='PRINCIPAL'):
    rol = (valor or '').strip().upper()
    return rol if rol in ROLES_PROYECTO else defecto


def _unix_user_unico(nombre, excluir_id=None):
    """Genera un usuario Unix sin colisiones con investigadores existentes."""
    base = (unix_user_desde_nombre(nombre) or 'investigador')[:56]
    candidato = base
    sufijo = 1
    while True:
        consulta = Investigador.query.filter_by(unix_user=candidato)
        if excluir_id is not None:
            consulta = consulta.filter(
                Investigador.id_investigador != excluir_id
            )
        if consulta.first() is None:
            return candidato
        sufijo += 1
        candidato = f'{base}{sufijo}'


def _buscar_investigador_por_correo(correo):
    correo = _normalizar_correo(correo)
    if not correo:
        return None
    return Investigador.query.filter(
        db.func.lower(Investigador.correo_electronico) == correo
    ).first()


def _datos_investigador_solicitud(solicitud):
    """Extrae nombre, correo e institución del solicitante de forma estable."""
    usuario = solicitud.usuario
    nombre = (
        solicitud.nombre_solicitante
        or (usuario.nombre_apellido if usuario else '')
        or ''
    ).strip()
    correo = _normalizar_correo(
        solicitud.correo_solicitante
        or (usuario.correo_electronico if usuario else '')
    )
    institucion = (solicitud.facultad or '').strip() or None
    return nombre, correo, institucion


# ═══════════════════════════════════════════════════════════════════════
#   Aprovisionamiento Slurm desde importación CSV
# ═══════════════════════════════════════════════════════════════════════
# La importación masiva debe dejar el mismo estado que la aprobación
# manual: Investigador, usuario Unix (si corresponde), Account, QOS,
# asociación, SolicitudAprobada, Proyecto y ParticipacionProyecto. La
# partición y los límites se infieren de la topología real (sinfo), no de
# una lista fija normal/gpu.


def _slurm_particiones_en_vivo():
    """Descubre particiones del clúster con ``sinfo`` (cache 30 s).

    Devuelve una lista de dicts: ``name``, ``state``, ``nodes``, ``cpus``,
    ``gpu``, ``node_names`` y ``time``. Si Slurm no responde devuelve []
    para que la importación siga funcionando con los valores por defecto.
    """
    clave = ('particiones',)
    cacheado = _slurm_cache_get(clave)
    if cacheado is not None:
        return cacheado

    formato = '%P|%a|%D|%C|%G|%N|%l'
    comandos = (
        f"sinfo --noheader --format='{formato}'",
        f"/usr/bin/sinfo --noheader --format='{formato}'",
    )
    salida = ''
    ok = False
    ultimo_error = ''
    for comando in comandos:
        ok, salida, ultimo_error = _slurm_comando_remoto(comando, timeout=15)
        if ok:
            break

    particiones = []
    vistos = set()
    if ok:
        for linea in (salida or '').splitlines():
            campos = [c.strip() for c in linea.split('|')]
            if len(campos) < 7:
                continue
            nombre = campos[0].rstrip('*').strip()
            if not nombre or nombre.lower() in vistos:
                continue
            vistos.add(nombre.lower())
            total_cpus = 0
            if '/' in campos[3]:
                total_cpus = _slurm_entero(campos[3].rsplit('/', 1)[-1], 0)
            else:
                total_cpus = _slurm_entero(campos[3], 0)
            gpu = _slurm_gpu_de_gres(campos[4])
            if not gpu:
                numeros = re.findall(r'gres/gpu(?:[^=,]*)?=(\d+)', campos[4])
                gpu = sum(int(n) for n in numeros)
            particiones.append({
                'name': nombre,
                'state': campos[1],
                'nodes': _slurm_entero(campos[2], 0),
                'cpus': total_cpus,
                'gpu': gpu,
                'node_names': campos[5],
                'time': campos[6],
            })
    else:
        registrar_error(
            RuntimeError(ultimo_error or 'sinfo no devolvió datos'),
            contexto='_slurm_particiones_en_vivo',
        )

    global _slurm_particiones_last_error
    _slurm_particiones_last_error = '' if ok else (ultimo_error or 'sinfo no devolvió datos')

    # Solo cachear resultados exitosos; un fallo transitorio (sshd caído,
    # docker sin acceso) no debe ocultar particiones por 30 s.
    if ok:
        _slurm_cache_set(clave, particiones)
    return particiones


def _nodos_slurm_expandidos(valor):
    """Convierte ``c[1-2]`` en ``{'c1', 'c2'}`` para comparar con el CSV."""
    texto = (valor or '').lower()
    nodos = set(re.findall(r'\b[a-z]+\d+\b', texto))
    for prefijo, inicio, fin in re.findall(
        r'\b([a-z]+)\[(\d+)-(\d+)\]', texto
    ):
        for numero in range(int(inicio), int(fin) + 1):
            nodos.add(f'{prefijo}{numero}')
    return nodos


def _elegir_particion_solicitud(texto, particiones, preferencia=None, advertencias=None):
    """Elige la partición acorde a la solicitud y a la topología detectada."""
    if not particiones:
        return ''

    preferencia = (preferencia or '').strip().rstrip('*').strip()
    if preferencia:
        for particion in particiones:
            if particion['name'].lower() == preferencia.lower():
                return particion['name']
        if advertencias is not None:
            advertencias.append(
                f'La partición "{preferencia}" no aparece en sinfo; '
                'se usará de todos modos.'
            )
        return preferencia

    bajo = ' '.join(str(texto or '').split()).lower()

    def _primero(predicado):
        for particion in particiones:
            if predicado(particion):
                return particion['name']
        return ''

    if any(palabra in bajo for palabra in (
        'gpu', 'cuda', 'nvidia', 'tensor', 'deep learning',
        'inteligencia artificial', ' machine learning', 'llm',
    )):
        elegida = _primero(
            lambda p: p.get('gpu', 0) > 0 or 'gpu' in p['name'].lower()
        )
        if elegida:
            return elegida

    if any(palabra in bajo for palabra in (
        'exclusiv', 'dedicad', 'nodo aparte', 'nodo propio', ' cpu ', 'cpu'
    )):
        elegida = _primero(
            lambda p: p['name'].lower().startswith('cpu') or p.get('nodes', 0) <= 1
        )
        if elegida:
            return elegida

    mencionados = set(re.findall(r'\bc\d+\b', bajo))
    if mencionados:
        elegida = _primero(lambda p: bool(
            mencionados & _nodos_slurm_expandidos(p.get('node_names'))
        ))
        if elegida:
            return elegida

    elegida = _primero(lambda p: p['name'].lower() == 'normal')
    return elegida or particiones[0]['name']


def _limitar_recursos_particion(particion, cpu_limit, gpu_limit):
    """Ajusta los límites pedidos a lo que realmente ofrece la partición."""
    if not particion:
        return max(1, cpu_limit), max(0, gpu_limit)

    cpus_totales = _slurm_entero(particion.get('cpus'), 0)
    if cpus_totales > 0:
        cpu_limit = min(cpu_limit, cpus_totales)

    gpus_totales = _slurm_entero(particion.get('gpu'), 0)
    if gpus_totales > 0:
        gpu_limit = min(gpu_limit, gpus_totales)
    elif 'gpu' not in (particion.get('name') or '').lower():
        gpu_limit = 0

    return max(1, cpu_limit), max(0, gpu_limit)


def _aprovisionar_solicitud_csv(
    solicitud, *, nombre_investigador, correo_investigador, institucion=None,
    rol='PRINCIPAL', requiere_acceso=False, cpu_limit=None, gpu_limit=None,
    maxwall=None, fairshare=None, particion=None, particiones=None,
    unix_user_forzado=None, id_usuario_autorizante=None, numero_fila=None,
):
    """Crea en Slurm y en la BD todo lo que genera una solicitud aprobada.

    No hace ``commit``: el llamador agrupa todas las filas en una sola
    transacción. Los recursos externos se crean antes de escribir la
    aprobación; si Slurm falla se intenta un rollback best-effort.
    """
    resultado = {
        'ok': False, 'errores': [], 'advertencias': [],
        'account': '', 'qos': '', 'unix_user': '', 'particion': '',
        'cpu_limit': 0, 'gpu_limit': 0, 'maxwall': '', 'fairshare': 0,
    }
    cfg = get_configuracion()
    fairshare = _slurm_entero(
        fairshare if fairshare is not None else cfg.slurm_default_fairshare, 50
    )
    cpu_limit = _slurm_entero(
        cpu_limit if cpu_limit is not None else cfg.slurm_default_cpu, 64
    )
    gpu_limit = _slurm_entero(
        gpu_limit if gpu_limit is not None else cfg.slurm_default_gpu, 2
    )
    maxwall = (maxwall or '').strip() or (cfg.slurm_default_maxwall or '07-00:00:00')
    if not re.fullmatch(
        r'\d+(?:-\d{1,2}(?::\d{1,2}){0,2})?|\d+(?::\d{1,2}){1,2}', maxwall
    ):
        resultado['errores'].append(f'MaxWall inválido: {maxwall}')
        return resultado

    if fairshare < 0:
        fairshare = 0
    cpu_limit = max(1, cpu_limit)
    gpu_limit = max(0, gpu_limit)

    if particiones is None:
        particiones = _slurm_particiones_en_vivo()
    if not particiones:
        detalle = (globals().get('_slurm_particiones_last_error') or '').strip()
        msg = 'No se pudo consultar sinfo; se usaron límites por defecto.'
        if detalle:
            msg += f' Detalle: {detalle[:300]}'
        resultado['advertencias'].append(msg)
    texto = ' '.join(str(v or '') for v in (
        solicitud.nombre_proyecto, solicitud.asignatura_modulo,
        solicitud.software_requerido, solicitud.observaciones,
        solicitud.detalles_mv,
    ))
    particion = _elegir_particion_solicitud(
        texto, particiones, preferencia=particion,
        advertencias=resultado['advertencias'],
    )
    datos_particion = next(
        (p for p in particiones
         if (particion and p['name'].lower() == particion.lower())),
        None,
    )
    cpu_pedido, gpu_pedido = cpu_limit, gpu_limit
    cpu_limit, gpu_limit = _limitar_recursos_particion(
        datos_particion, cpu_limit, gpu_limit
    )
    if datos_particion and (cpu_limit != cpu_pedido or gpu_limit != gpu_pedido):
        resultado['advertencias'].append(
            f'Límites ajustados a la partición {particion} '
            f'({datos_particion.get("cpus", "?")} CPU, '
            f'{datos_particion.get("gpu", 0)} GPU).'
        )

    slug_proyecto = _slug(solicitud.nombre_proyecto, max_len=20) or 'proyecto'
    account = (
        f'prj{solicitud.id_solicitud}_{slug_proyecto}'[:30].strip('_')
    )
    qos = account
    resultado.update({
        'account': account, 'qos': qos, 'particion': particion,
        'cpu_limit': cpu_limit, 'gpu_limit': gpu_limit,
        'maxwall': maxwall, 'fairshare': fairshare,
    })

    correo_investigador = _normalizar_correo(correo_investigador)
    if not correo_investigador:
        resultado['errores'].append('El solicitante no tiene correo electrónico.')
        return resultado
    nombre_investigador = (nombre_investigador or '').strip() or correo_investigador.split('@')[0]
    rol = (rol or '').strip().upper()
    if rol not in ROLES_PROYECTO:
        rol = 'PRINCIPAL'
    if rol == 'CONSULTOR':
        # Política: el consultor no tiene usuario UNIX ni acceso SSH al clúster.
        requiere_acceso = False
        unix_user_forzado = ''

    investigador = _buscar_investigador_por_correo(correo_investigador)
    if investigador is None and solicitud.id_usuario_solicitante:
        investigador = Investigador.query.filter_by(
            id_usuario=solicitud.id_usuario_solicitante
        ).first()

    unix_user = (unix_user_forzado or '').strip()
    if not unix_user and investigador:
        unix_user = (investigador.unix_user or '').strip()
    if not unix_user and requiere_acceso:
        unix_user = _unix_user_unico(
            nombre_investigador,
            investigador.id_investigador if investigador else None,
        )
    if unix_user:
        unix_user = _slug(unix_user, max_len=32)
    if requiere_acceso and not unix_user:
        resultado['errores'].append('No se pudo generar el usuario Unix.')
        return resultado
    resultado['unix_user'] = unix_user if requiere_acceso else ''

    # 0) Investigador: se guarda con SAVEPOINT para no afectar otras filas.
    try:
        with db.session.begin_nested():
            if investigador is None:
                investigador = Investigador(
                    nombre_completo=nombre_investigador,
                    correo_electronico=correo_investigador,
                    institucion=institucion,
                    id_usuario=solicitud.id_usuario_solicitante,
                    unix_user=unix_user or None,
                )
                db.session.add(investigador)
            else:
                if not investigador.institucion and institucion:
                    investigador.institucion = institucion
                if (investigador.id_usuario is None
                        and solicitud.id_usuario_solicitante):
                    investigador.id_usuario = solicitud.id_usuario_solicitante
                if requiere_acceso and not investigador.unix_user:
                    investigador.unix_user = unix_user
    except Exception as e:
        registrar_error(e, contexto='cargar_csv: registrar investigador')
        resultado['errores'].append(f'No se pudo registrar el investigador: {e}')
        return resultado

    usuario_creado_ahora = False

    # 1) Usuario Unix (solo con acceso técnico).
    if requiere_acceso:
        try:
            ok, stdout, stderr = _slurm_crear_usuario_unix(unix_user)
        except Exception as e:
            registrar_error(e, contexto='cargar_csv: crear usuario Unix')
            ok, stdout, stderr = False, '', str(e)
        if not ok:
            detalle = (stderr or stdout or '').strip() or 'error desconocido'
            resultado['errores'].append(
                f'No se pudo crear el usuario Unix {unix_user}: {detalle}'
            )
            return resultado
        usuario_creado_ahora = _usuario_unix_creado_ahora(stdout, stderr)

    # 2) Account + QOS + límites.
    descripcion = solicitud.nombre_proyecto or account
    if particion:
        descripcion = f'{descripcion} (partición {particion})'
    try:
        ok, errores = _slurm_crear_account(
            account, descripcion, qos, fairshare,
            cpu_limit, gpu_limit, maxwall,
        )
    except Exception as e:
        registrar_error(e, contexto='cargar_csv: crear account Slurm')
        ok, errores = False, [str(e)]
    if not ok:
        try:
            _slurm_rollback(
                '', '', unix_user if requiere_acceso else '',
                eliminar_usuario=usuario_creado_ahora,
            )
        except Exception:
            pass
        resultado['errores'].append(
            f'Slurm rechazó el account {account}: ' + '; '.join(errores)
        )
        return resultado

    # 3) Asociación usuario ↔ account.
    if requiere_acceso:
        try:
            ok, error = _slurm_asociar_usuario(unix_user, account)
        except Exception as e:
            registrar_error(e, contexto='cargar_csv: asociar usuario Slurm')
            ok, error = False, str(e)
        if not ok:
            try:
                _slurm_rollback(
                    account, qos, unix_user,
                    eliminar_usuario=usuario_creado_ahora,
                )
            except Exception:
                pass
            resultado['errores'].append(
                f'No se pudo asociar {unix_user} al account {account}: {error}'
            )
            return resultado

    # 4) Confirmación en BD: aprobación, proyecto y participación.
    try:
        with db.session.begin_nested():
            estado_anterior = solicitud.estado
            solicitud.estado = 'ACEPTADA'
            solicitud.usuario_creado = bool(requiere_acceso)
            solicitud.acceso_nodos = bool(requiere_acceso)
            solicitud.slurm_unix_user = unix_user if requiere_acceso else None
            solicitud.slurm_account = account
            solicitud.slurm_qos = qos
            solicitud.slurm_creado = True
            solicitud.slurm_unix_user_creado = usuario_creado_ahora
            solicitud.slurm_particion = particion or None
            solicitud.slurm_cpu_limit = cpu_limit
            solicitud.slurm_gpu_limit = gpu_limit
            solicitud.slurm_maxwall = maxwall
            solicitud.slurm_fairshare = fairshare

            aprobacion = SolicitudAprobada(
                id_solicitud_origen=solicitud.id_solicitud,
                fecha_aprobacion=datetime.now(),
                resolucion_numero=(
                    f'RES-{datetime.now().year}-{solicitud.id_solicitud:03d}'
                ),
                estado_aprobacion='PROCESADA',
            )
            db.session.add(aprobacion)
            db.session.flush()

            proyecto = Proyecto(
                id_solicitud_aprobada=aprobacion.id_solicitud_aprobada,
                id_administrador_autorizante=id_usuario_autorizante,
                usuario_sistema_creado=f'usr_{solicitud.id_solicitud}',
                acceso_nodos_fisicos=bool(requiere_acceso),
                requiere_maquina_virtual=bool(solicitud.maquina_virtual),
                observaciones=solicitud.observaciones,
                slurm_account=account,
                slurm_qos=qos,
                slurm_creado=True,
                slurm_particion=particion or None,
                slurm_cpu_limit=cpu_limit,
                slurm_gpu_limit=gpu_limit,
                slurm_maxwall=maxwall,
                slurm_fairshare=fairshare,
            )
            db.session.add(proyecto)
            db.session.flush()

            db.session.add(ParticipacionProyecto(
                id_proyecto=proyecto.id_proyecto,
                id_investigador=investigador.id_investigador,
                rol_en_proyecto=rol,
                requiere_acceso_cluster=bool(requiere_acceso),
                estado_acceso='ACTIVO' if requiere_acceso else 'PENDIENTE',
            ))

            if solicitud.id_usuario_solicitante:
                db.session.add(Notificacion(
                    id_usuario_destino=solicitud.id_usuario_solicitante,
                    mensaje=(
                        f"Tu solicitud para '{solicitud.nombre_proyecto}' fue "
                        'importada y aprobada; el proyecto ya está creado.'
                    ),
                    tipo='ESTADO',
                ))

            observacion = (
                f'Solicitud importada desde CSV y aprobada automáticamente. '
                f'Account: {account}; QOS: {qos}; '
                f'Partición: {particion or "sin detectar"}; '
                f'Usuario Unix: {unix_user if requiere_acceso else "sin acceso"}'
            )
            if numero_fila:
                observacion = f'Fila {numero_fila}. ' + observacion
            registrar_historial(
                id_solicitud=solicitud.id_solicitud,
                estado_anterior=estado_anterior,
                estado_nuevo='ACEPTADA',
                id_usuario=id_usuario_autorizante,
                observacion=observacion,
            )
    except Exception as e:
        registrar_error(e, contexto='cargar_csv: guardar aprobación en la BD')
        resultado['errores'].append(
            f'Slurm quedó configurado (account {account}, qos {qos}) pero '
            f'falló la actualización de la BD: {e}'
        )
        return resultado

    resultado['ok'] = True
    return resultado


@app.route('/solicitud/<int:id>/aceptar', methods=['POST'])
def aceptar_solicitud(id):
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    solicitud = Solicitud.query.get_or_404(id)

    if solicitud.estado == 'ACEPTADA':
        flash(f'La solicitud #{id} ya está ACEPTADA.', 'warning')
        return redirect(url_for('dashboard'))

    rol_solicitante = _rol_desde_formulario(request.form.get('rol_solicitante'))
    requiere_acceso = _booleano_formulario(
        request.form.get('requiere_acceso_cluster'),
        defecto=False
    )

    nombre_investigador, correo_investigador, institucion = (
        _datos_investigador_solicitud(solicitud)
    )
    if not correo_investigador:
        flash(
            'La solicitud no tiene correo de solicitante; no se puede registrar '
            'al investigador.',
            'danger'
        )
        return redirect(url_for('dashboard'))
    if not nombre_investigador:
        nombre_investigador = correo_investigador.split('@')[0]

    slug_proyecto = _slug(solicitud.nombre_proyecto, max_len=20) or 'proyecto'
    account = f'prj{solicitud.id_solicitud}_{slug_proyecto}'[:30].strip('_')
    qos = account

    cfg = get_configuracion()
    fairshare = cfg.slurm_default_fairshare or 50
    maxwall_default = cfg.slurm_default_maxwall or '07-00:00:00'
    cpu_default = cfg.slurm_default_cpu if cfg.slurm_default_cpu is not None else 64
    gpu_default = cfg.slurm_default_gpu if cfg.slurm_default_gpu is not None else 2

    def _entero(valor, defecto):
        try:
            numero = int(str(valor).strip())
            return numero if numero >= 0 else defecto
        except (TypeError, ValueError):
            return defecto

    cpu_limit = _entero(request.form.get('cpu_limit'), cpu_default)
    gpu_limit = _entero(request.form.get('gpu_limit'), gpu_default)
    maxwall = (request.form.get('maxwall') or '').strip() or maxwall_default
    if not re.fullmatch(r'\d+(?:-\d{1,2}(?::\d{1,2}){0,2})?|\d+(?::\d{1,2}){1,2}', maxwall):
        flash(f'Formato de MaxWall inválido: {maxwall}. Ejemplo válido: 07-00:00:00.', 'danger')
        return redirect(url_for('dashboard'))

    # 0) Resolver el Investigador (persona física) antes de tocar Slurm.
    investigador = _buscar_investigador_por_correo(correo_investigador)
    if investigador is None and solicitud.id_usuario_solicitante:
        investigador = Investigador.query.filter_by(
            id_usuario=solicitud.id_usuario_solicitante
        ).first()

    unix_user = (investigador.unix_user if investigador else '') or ''
    if requiere_acceso and not unix_user:
        unix_user = _unix_user_unico(
            nombre_investigador,
            investigador.id_investigador if investigador else None
        )

    try:
        if investigador is None:
            investigador = Investigador(
                nombre_completo=nombre_investigador,
                correo_electronico=correo_investigador,
                institucion=institucion,
                id_usuario=solicitud.id_usuario_solicitante,
                unix_user=unix_user or None
            )
            db.session.add(investigador)
        else:
            if not investigador.institucion and institucion:
                investigador.institucion = institucion
            if (investigador.id_usuario is None
                    and solicitud.id_usuario_solicitante):
                investigador.id_usuario = solicitud.id_usuario_solicitante
            if requiere_acceso and not investigador.unix_user:
                investigador.unix_user = unix_user
        db.session.flush()
    except Exception as e:
        db.session.rollback()
        registrar_error(e, contexto='solicitud/aceptar: registrar investigador')
        flash(f'No se pudo registrar al investigador: {e}', 'danger')
        return redirect(url_for('dashboard'))

    usuario_creado_ahora = False

    # 1) Crear el usuario Unix SOLO si el investigador requiere acceso.
    if requiere_acceso:
        ok, stdout, stderr = _slurm_crear_usuario_unix(unix_user)
        if not ok:
            db.session.rollback()
            detalle = (stderr or stdout or '').strip() or 'error desconocido'
            flash(f'No se pudo crear el usuario Unix {unix_user}: {detalle}', 'danger')
            return redirect(url_for('dashboard'))
        usuario_creado_ahora = _usuario_unix_creado_ahora(stdout, stderr)

    # 2) Crear el Account del proyecto (siempre, con o sin acceso técnico).
    ok, errores = _slurm_crear_account(
        account,
        solicitud.nombre_proyecto or account,
        qos,
        fairshare,
        cpu_limit,
        gpu_limit,
        maxwall
    )
    if not ok:
        db.session.rollback()
        errores_rollback = _slurm_rollback(
            account, qos, unix_user if requiere_acceso else '',
            eliminar_usuario=usuario_creado_ahora
        )
        detalle = '; '.join(errores) or 'error desconocido'
        if errores_rollback:
            detalle += f' | Rollback incompleto: {"; ".join(errores_rollback)}'
        flash(f'Slurm rechazó la configuración del account {account}: {detalle}', 'danger')
        return redirect(url_for('dashboard'))

    # 3) Asociar el usuario Unix al Account SOLO si requiere acceso.
    if requiere_acceso:
        ok, error = _slurm_asociar_usuario(unix_user, account)
        if not ok:
            db.session.rollback()
            errores_rollback = _slurm_rollback(
                account, qos, unix_user,
                eliminar_usuario=usuario_creado_ahora
            )
            detalle = error
            if errores_rollback:
                detalle += f' | Rollback incompleto: {"; ".join(errores_rollback)}'
            flash(f'No se pudo asociar {unix_user} al account {account}: {detalle}', 'danger')
            return redirect(url_for('dashboard'))

    # 4) Recién con Slurm OK se confirma la aprobación en la BD.
    try:
        estado_anterior = solicitud.estado
        acceso_nodos = requiere_acceso and _booleano_formulario(
            request.form.get('acceso_nodos')
        )
        maquina_virtual = _booleano_formulario(
            request.form.get('maquina_virtual')
        )

        solicitud.estado = 'ACEPTADA'
        solicitud.usuario_creado = requiere_acceso
        solicitud.acceso_nodos = acceso_nodos
        solicitud.maquina_virtual = maquina_virtual
        solicitud.detalles_mv = request.form.get('detalles_mv')
        solicitud.autorizado_por = request.form.get('autorizado_por') or session.get('user_name')
        solicitud.slurm_unix_user = unix_user if requiere_acceso else None
        solicitud.slurm_account = account
        solicitud.slurm_qos = qos
        solicitud.slurm_creado = True
        solicitud.slurm_unix_user_creado = usuario_creado_ahora

        num_resolucion = f"RES-{datetime.now().year}-{solicitud.id_solicitud:03d}"

        aprobacion = SolicitudAprobada(
            id_solicitud_origen=solicitud.id_solicitud,
            fecha_aprobacion=datetime.now(),
            resolucion_numero=num_resolucion,
            estado_aprobacion='PROCESADA'
        )
        db.session.add(aprobacion)
        db.session.flush()

        nuevo_proyecto = Proyecto(
            id_solicitud_aprobada=aprobacion.id_solicitud_aprobada,
            id_administrador_autorizante=session.get('user_id'),
            usuario_sistema_creado=f"usr_{solicitud.id_solicitud}",
            acceso_nodos_fisicos=acceso_nodos,
            requiere_maquina_virtual=maquina_virtual,
            observaciones=solicitud.observaciones,
            slurm_account=account,
            slurm_qos=qos,
            slurm_creado=True
        )
        db.session.add(nuevo_proyecto)
        db.session.flush()

        participacion = ParticipacionProyecto(
            id_proyecto=nuevo_proyecto.id_proyecto,
            id_investigador=investigador.id_investigador,
            rol_en_proyecto=rol_solicitante,
            requiere_acceso_cluster=requiere_acceso,
            estado_acceso='ACTIVO' if requiere_acceso else 'PENDIENTE'
        )
        db.session.add(participacion)

        notif = Notificacion(
            id_usuario_destino=solicitud.id_usuario_solicitante,
            mensaje=f"Tu solicitud para '{solicitud.nombre_proyecto}' ha sido ACEPTADA y se ha creado el proyecto.",
            tipo='ESTADO'
        )
        db.session.add(notif)

        registrar_historial(
            id_solicitud=solicitud.id_solicitud,
            estado_anterior=estado_anterior,
            estado_nuevo='ACEPTADA',
            id_usuario=session.get('user_id'),
            observacion=(
                f'Solicitud aprobada. Investigador: {nombre_investigador} '
                f'({rol_solicitante}); Account: {account}; QOS: {qos}; '
                f'Usuario Unix: {unix_user if requiere_acceso else "sin acceso"}'
            )
        )

        db.session.commit()
    except Exception as e:
        db.session.rollback()
        registrar_error(e, contexto='solicitud/aceptar: guardar aprobación en la BD')
        flash(
            f'Slurm quedó configurado (usuario '
            f'{unix_user if requiere_acceso else "—"}, account {account}, '
            f'qos {qos}) pero falló la actualización de la BD: {e}. '
            'Corregí la BD manualmente; no se eliminaron los recursos de Slurm.',
            'warning'
        )
        return redirect(url_for('dashboard'))

    # Correo de aprobación al solicitante
    try:
        destinatario = correo_destinatario_solicitud(solicitud)
        if destinatario:
            proyecto_html = escape(solicitud.nombre_proyecto or '')
            usuario_html = escape(unix_user or '—')
            account_html = escape(account)
            qos_html = escape(qos)
            rol_html = escape(rol_solicitante)
            acceso_html = (
                'Acceso al clúster habilitado'
                if requiere_acceso else 'Sin acceso técnico al clúster'
            )
            cuerpo = f"""
            <html><body style="font-family:Arial,sans-serif;padding:20px;color:#1f2937">
                <h2 style="color:#1a3668;">Solicitud ACEPTADA</h2>
                <p>Tu proyecto <strong>{proyecto_html}</strong> ha sido aprobado.</p>
                <table style="border-collapse:collapse;margin:12px 0">
                    <tr>
                        <td style="padding:4px 12px 4px 0;color:#6b7280;">Rol</td>
                        <td><strong>{rol_html}</strong></td>
                    </tr>
                    <tr>
                        <td style="padding:4px 12px 4px 0;color:#6b7280;">Usuario Unix</td>
                        <td><strong>{usuario_html}</strong></td>
                    </tr>
                    <tr>
                        <td style="padding:4px 12px 4px 0;color:#6b7280;">Account</td>
                        <td><strong>{account_html}</strong></td>
                    </tr>
                    <tr>
                        <td style="padding:4px 12px 4px 0;color:#6b7280;">QOS</td>
                        <td><strong>{qos_html}</strong></td>
                    </tr>
                </table>
                <p>{acceso_html}</p>
            </body></html>
            """
            enviar_correo(
                destinatario,
                f'Solicitud ACEPTADA - {solicitud.nombre_proyecto}',
                cuerpo
            )
    except Exception as e:
        registrar_error(e, contexto='solicitud/aceptar: enviar correo de aprobación')

    if requiere_acceso:
        flash(
            f'Solicitud #{id} aceptada. Investigador: {nombre_investigador} '
            f'({rol_solicitante}) | Usuario: {unix_user} | '
            f'Account: {account} | QOS: {qos}',
            'success'
        )
    else:
        flash(
            f'Solicitud #{id} aceptada. Investigador: {nombre_investigador} '
            f'({rol_solicitante}) | Account: {account} | QOS: {qos} | '
            'Sin acceso técnico al clúster',
            'success'
        )
    return redirect(url_for('dashboard'))


@app.route('/admin/slurm/borrar/<int:id_solicitud>', methods=['POST'])
def borrar_slurm_solicitud(id_solicitud):
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    solicitud = Solicitud.query.get_or_404(id_solicitud)
    account = (solicitud.slurm_account or '').strip()
    qos = (solicitud.slurm_qos or '').strip()
    unix_user = (solicitud.slurm_unix_user or '').strip()

    if not (account or qos or unix_user):
        flash(f'La solicitud #{id_solicitud} no tiene recursos Slurm registrados.', 'warning')
        return redirect(url_for('dashboard'))

    eliminar_usuario = bool(solicitud.slurm_unix_user_creado)

    try:
        errores = _slurm_rollback(
            account, qos, unix_user,
            eliminar_usuario=eliminar_usuario
        )
        if errores:
            flash(
                f'No se pudieron eliminar todos los recursos Slurm de la '
                f'solicitud #{id_solicitud}: {"; ".join(errores)}. '
                'Se conservaron los datos para reintentar.',
                'warning'
            )
            return redirect(url_for('dashboard'))

        solicitud.slurm_account = None
        solicitud.slurm_qos = None
        solicitud.slurm_unix_user = None
        solicitud.slurm_creado = False
        solicitud.slurm_unix_user_creado = False

        proyecto = (
            Proyecto.query
            .join(SolicitudAprobada)
            .filter(SolicitudAprobada.id_solicitud_origen == solicitud.id_solicitud)
            .first()
        )
        if proyecto is not None:
            proyecto.slurm_account = None
            proyecto.slurm_qos = None
            proyecto.slurm_creado = False
            for participacion in proyecto.participaciones:
                if participacion.requiere_acceso_cluster:
                    participacion.estado_acceso = 'REVOCADO'

        db.session.commit()
        flash(
            f'Recursos Slurm de la solicitud #{id_solicitud} eliminados '
            f'(usuario {unix_user or "—"}, account {account or "—"}, qos {qos or "—"}). '
            'Las participaciones con acceso quedaron REVOCADAS.',
            'success'
        )
    except Exception as e:
        db.session.rollback()
        registrar_error(e, contexto='admin/slurm/borrar: eliminar recursos de Slurm')
        flash(f'Error al borrar los recursos Slurm: {e}', 'danger')

    return redirect(url_for('dashboard'))


@app.route('/proyecto/<int:id_proyecto>/agregar_investigador', methods=['POST'])
def agregar_investigador_proyecto(id_proyecto):
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    proyecto = Proyecto.query.get_or_404(id_proyecto)
    account = (proyecto.slurm_account or '').strip()
    if not account:
        flash(
            'El proyecto no tiene un Account de Slurm asociado. '
            'Revisá la aprobación original.',
            'danger'
        )
        return redirect(url_for('proyectos'))

    nombre = (request.form.get('nombre_completo') or '').strip()
    correo = _normalizar_correo(request.form.get('correo_electronico'))
    institucion = (request.form.get('institucion') or '').strip() or None
    rol = _rol_desde_formulario(request.form.get('rol_en_proyecto'))
    requiere_acceso = _booleano_formulario(
        request.form.get('requiere_acceso_cluster')
    )

    if not nombre or not correo:
        flash('El nombre y el correo del investigador son obligatorios.', 'danger')
        return redirect(url_for('proyectos'))
    if len(nombre) > 255 or len(correo) > 255 or (institucion and len(institucion) > 255):
        flash('Nombre, correo o institución exceden la longitud permitida.', 'danger')
        return redirect(url_for('proyectos'))
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', correo):
        flash(f'Correo electrónico inválido: {correo}', 'danger')
        return redirect(url_for('proyectos'))

    try:
        usuario = Usuario.query.filter(
            db.func.lower(Usuario.correo_electronico) == correo
        ).first()

        investigador = _buscar_investigador_por_correo(correo)
        if investigador is None and usuario is not None:
            # Si el Usuario web ya tiene un Investigador vinculado, se reutiliza.
            investigador = Investigador.query.filter_by(
                id_usuario=usuario.id_usuario
            ).first()

        if investigador is None:
            investigador = Investigador(
                nombre_completo=nombre,
                correo_electronico=correo,
                institucion=institucion,
                id_usuario=usuario.id_usuario if usuario else None
            )
            db.session.add(investigador)
            db.session.flush()
        else:
            if not investigador.institucion and institucion:
                investigador.institucion = institucion
            if investigador.id_usuario is None and usuario is not None:
                investigador.id_usuario = usuario.id_usuario

        duplicada = ParticipacionProyecto.query.filter_by(
            id_proyecto=proyecto.id_proyecto,
            id_investigador=investigador.id_investigador
        ).first()
        if duplicada is not None and duplicada.estado_acceso != 'PENDIENTE':
            db.session.rollback()
            flash(
                f'{investigador.nombre_completo} ya participa en este proyecto '
                f'con rol {duplicada.rol_en_proyecto} y acceso '
                f'{duplicada.estado_acceso}.',
                'warning'
            )
            return redirect(url_for('proyectos'))

        unix_user = ''
        if requiere_acceso:
            unix_user = investigador.unix_user or _unix_user_unico(
                nombre,
                investigador.id_investigador
            )
            investigador.unix_user = unix_user

        if duplicada is not None:
            # Reintento de un acceso que quedó PENDIENTE por un fallo previo.
            participacion = duplicada
            participacion.rol_en_proyecto = rol
            participacion.requiere_acceso_cluster = requiere_acceso
        else:
            participacion = ParticipacionProyecto(
                id_proyecto=proyecto.id_proyecto,
                id_investigador=investigador.id_investigador,
                rol_en_proyecto=rol,
                requiere_acceso_cluster=requiere_acceso,
                estado_acceso='PENDIENTE'
            )
            db.session.add(participacion)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        registrar_error(
            e,
            contexto='proyecto/agregar_investigador: guardar participación'
        )
        flash(f'No se pudo agregar al investigador: {e}', 'danger')
        return redirect(url_for('proyectos'))

    if not requiere_acceso:
        flash(
            f'{investigador.nombre_completo} agregado al proyecto como {rol} '
            'sin acceso técnico al clúster.',
            'success'
        )
        return redirect(url_for('proyectos'))

    # A partir de aquí la participación ya está persistida como PENDIENTE.
    # Si Slurm falla, queda constancia y el administrador puede reintentar.
    usuario_creado_ahora = False
    try:
        ok, stdout, stderr = _slurm_crear_usuario_unix(unix_user)
        if not ok:
            detalle = (stderr or stdout or '').strip() or 'error desconocido'
            flash(
                f'{investigador.nombre_completo} quedó registrado en el '
                f'proyecto como {rol}, pero no se pudo crear el usuario Unix '
                f'{unix_user}: {detalle}. El acceso quedó PENDIENTE.',
                'warning'
            )
            return redirect(url_for('proyectos'))

        usuario_creado_ahora = _usuario_unix_creado_ahora(stdout, stderr)

        ok, error = _slurm_asociar_usuario(unix_user, account)
        if not ok:
            if usuario_creado_ahora:
                _slurm_rollback('', '', unix_user, eliminar_usuario=True)
            flash(
                f'{investigador.nombre_completo} quedó registrado en el '
                f'proyecto como {rol}, pero no se pudo asociar {unix_user} '
                f'al account {account}: {error}. El acceso quedó PENDIENTE.',
                'warning'
            )
            return redirect(url_for('proyectos'))

        participacion.estado_acceso = 'ACTIVO'
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        registrar_error(
            e,
            contexto='proyecto/agregar_investigador: configurar acceso Slurm'
        )
        flash(
            f'{investigador.nombre_completo} quedó registrado con acceso '
            f'PENDIENTE. Error al configurar Slurm: {e}',
            'warning'
        )
        return redirect(url_for('proyectos'))

    flash(
        f'{investigador.nombre_completo} agregado como {rol} con acceso '
        f'ACTIVO (usuario Unix {unix_user}, account {account}).',
        'success'
    )
    return redirect(url_for('proyectos'))


@app.route('/solicitud/<int:id>/rechazar', methods=['POST'])
def rechazar_solicitud(id):
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    solicitud = Solicitud.query.get_or_404(id)
    estado_anterior = solicitud.estado
    solicitud.estado = 'RECHAZADA'
    db.session.commit()

    registrar_historial(
        id_solicitud=solicitud.id_solicitud,
        estado_anterior=estado_anterior,
        estado_nuevo='RECHAZADA',
        id_usuario=session.get('user_id'),
        observacion='Solicitud rechazada'
    )

    notif = Notificacion(
        id_usuario_destino=solicitud.id_usuario_solicitante,
        mensaje=f"Tu solicitud para '{solicitud.nombre_proyecto}' ha sido RECHAZADA.",
        tipo='ESTADO'
    )
    db.session.add(notif)
    db.session.commit()

    flash(f'Solicitud #{id} rechazada', 'warning')
    return redirect(url_for('dashboard'))


def _cuentas_proyectos_vigentes():
    """Accounts Slurm que todavía tienen un proyecto aprobado en la BD."""
    cuentas = set()
    filas = (
        db.session.query(Proyecto, Solicitud)
        .join(
            SolicitudAprobada,
            Proyecto.id_solicitud_aprobada == SolicitudAprobada.id_solicitud_aprobada,
        )
        .join(Solicitud, SolicitudAprobada.id_solicitud_origen == Solicitud.id_solicitud)
        .all()
    )
    for proyecto, solicitud in filas:
        cuenta = proyecto.slurm_account or solicitud.slurm_account
        if not cuenta:
            principal = (
                db.session.query(Investigador.nombre_completo)
                .join(
                    ParticipacionProyecto,
                    ParticipacionProyecto.id_investigador == Investigador.id_investigador,
                )
                .filter(
                    ParticipacionProyecto.id_proyecto == proyecto.id_proyecto,
                    ParticipacionProyecto.rol_en_proyecto == 'PRINCIPAL',
                )
                .first()
            )
            nombre = (
                (principal[0] if principal else None)
                or solicitud.nombre_solicitante
                or (solicitud.usuario.nombre_apellido if solicitud.usuario else '')
            )
            cuenta = account_de_investigador(nombre)
        if cuenta:
            cuentas.add(cuenta.strip())
    return cuentas


def _limpiar_snapshots_slurm():
    """Quita de los snapshots los jobs/counts de proyectos ya eliminados.

    Los snapshots son datos históricos recibidos por /api/slurm/push. Si no
    se purgan, el panel "Slurm Accounting" sigue mostrando accounts y jobs
    huérfanos aunque las solicitudes que los generaron ya no existan.
    """
    snapshots = SlurmSnapshot.query.all()
    if not snapshots:
        return

    cuentas = _cuentas_proyectos_vigentes()
    if not cuentas:
        SlurmSnapshot.query.delete(synchronize_session=False)
        return

    for snap in snapshots:
        data = (snap.payload or {}).get('data')
        if not isinstance(data, dict):
            continue

        accounts = [
            a for a in (data.get('accounts') or [])
            if isinstance(a, dict) and (a.get('account') or '') in cuentas
        ]
        jobs = [
            j for j in (data.get('jobs') or [])
            if isinstance(j, dict) and (j.get('account') or 'default') in cuentas
        ]
        usuarios = set()
        for cuenta in accounts:
            usuarios.update(
                str(u).lower() for u in (cuenta.get('users') or []) if u
            )
        for job in jobs:
            if job.get('user'):
                usuarios.add(str(job['user']).lower())
        users = [
            u for u in (data.get('users') or [])
            if isinstance(u, dict)
            and str(u.get('username') or '').lower() in usuarios
        ]

        if not accounts and not jobs:
            db.session.delete(snap)
            continue

        nuevo_data = dict(data)
        nuevo_data['accounts'] = accounts
        nuevo_data['jobs'] = jobs
        nuevo_data['users'] = users
        overview = dict(nuevo_data.get('overview') or {})
        overview['jobs'] = len(jobs)
        overview['users_active'] = len(users)
        overview['cpu_h_total'] = round(
            sum(float(a.get('cpu_h') or 0) for a in accounts), 2
        )
        overview['gpu_h_total'] = round(
            sum(float(a.get('gpu_h') or 0) for a in accounts), 2
        )
        nuevo_data['overview'] = overview
        payload = dict(snap.payload or {})
        payload['data'] = nuevo_data
        snap.payload = payload


def _eliminar_proyectos_de_solicitudes(ids_solicitudes):
    """Borra aprobaciones, proyectos y participaciones de esas solicitudes."""
    ids_solicitudes = list(ids_solicitudes)
    if not ids_solicitudes:
        return

    aprobaciones = SolicitudAprobada.query.filter(
        SolicitudAprobada.id_solicitud_origen.in_(ids_solicitudes)
    ).all()
    if not aprobaciones:
        return

    ids_aprobaciones = [a.id_solicitud_aprobada for a in aprobaciones]
    proyectos = Proyecto.query.filter(
        Proyecto.id_solicitud_aprobada.in_(ids_aprobaciones)
    ).all()
    ids_proyectos = [p.id_proyecto for p in proyectos]

    if ids_proyectos:
        ParticipacionProyecto.query.filter(
            ParticipacionProyecto.id_proyecto.in_(ids_proyectos)
        ).delete(synchronize_session=False)
        Proyecto.query.filter(
            Proyecto.id_proyecto.in_(ids_proyectos)
        ).delete(synchronize_session=False)

    SolicitudAprobada.query.filter(
        SolicitudAprobada.id_solicitud_aprobada.in_(ids_aprobaciones)
    ).delete(synchronize_session=False)


@app.route('/solicitud/<int:id>/borrar', methods=['POST'])
def borrar_solicitud(id):
    if 'user_id' not in session:
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    solicitud = Solicitud.query.get_or_404(id)
    is_admin = session.get('is_admin', False)
    is_owner = solicitud.id_usuario_solicitante == session['user_id']
    if not is_admin and not (is_owner and solicitud.estado == 'PENDIENTE'):
        flash('No tiene permisos para eliminar esta solicitud', 'danger')
        return redirect(url_for('dashboard'))

    try:
        HistorialSolicitud.query.filter_by(
            id_solicitud=solicitud.id_solicitud
        ).delete(synchronize_session=False)
        _eliminar_proyectos_de_solicitudes([solicitud.id_solicitud])
        db.session.delete(solicitud)
        try:
            _limpiar_snapshots_slurm()
        except Exception as e:
            registrar_error(e, contexto='borrar_solicitud: limpiar snapshots Slurm')
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        registrar_error(e, contexto='borrar_solicitud')
        flash(f'No se pudo eliminar la solicitud #{id}.', 'danger')
        return redirect(url_for('dashboard'))

    flash(f'Solicitud #{id} eliminada permanentemente', 'info')
    return redirect(url_for('dashboard'))


@app.route('/solicitudes/borrar-todas', methods=['POST'])
def borrar_todas_solicitudes():
    """Elimina todas las solicitudes y sus datos asociados (solo admin).

    La ruta faltaba: los formularios de dashboard.html y cargar_csv.html
    apuntaban a una URL inexistente (404).
    """
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    try:
        ParticipacionProyecto.query.delete()
        Proyecto.query.delete()
        SolicitudAprobada.query.delete()
        HistorialSolicitud.query.delete()
        Solicitud.query.delete()
        try:
            _limpiar_snapshots_slurm()
        except Exception as e:
            registrar_error(e, contexto='borrar_todas_solicitudes: limpiar snapshots Slurm')
        db.session.commit()
        flash('Todas las solicitudes y sus datos asociados fueron eliminados.', 'info')
    except Exception as e:
        db.session.rollback()
        registrar_error(e, contexto='borrar_todas_solicitudes')
        flash('No se pudieron eliminar todas las solicitudes.', 'danger')
    return redirect(url_for('dashboard'))


@app.route('/solicitud/<int:id>/editar', methods=['POST'])
def editar_solicitud(id):
    if 'user_id' not in session:
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    solicitud = Solicitud.query.get_or_404(id)
    is_admin = session.get('is_admin', False)
    is_owner = solicitud.id_usuario_solicitante == session['user_id']
    if not is_admin and not (is_owner and solicitud.estado == 'PENDIENTE'):
        flash('No tiene permisos para editar esta solicitud', 'danger')
        return redirect(url_for('dashboard'))

    try:
        solicitud.nombre_proyecto = request.form.get('nombre_proyecto', solicitud.nombre_proyecto)
        solicitud.facultad = request.form.get('facultad', solicitud.facultad)
        solicitud.carrera = request.form.get('carrera', solicitud.carrera)
        solicitud.asignatura_modulo = request.form.get('asignatura_modulo', solicitud.asignatura_modulo)
        solicitud.profesor_tutor = request.form.get('profesor_tutor', solicitud.profesor_tutor)
        solicitud.software_requerido = request.form.get('software_requerido', solicitud.software_requerido)
        solicitud.observaciones = request.form.get('observaciones', solicitud.observaciones)
        fecha_inicio_str = request.form.get('fecha_inicio')
        fecha_fin_str = request.form.get('fecha_finalizacion_estimada')
        if fecha_inicio_str:
            solicitud.fecha_inicio = datetime.strptime(fecha_inicio_str, '%Y-%m-%d').date()
        if fecha_fin_str:
            solicitud.fecha_finalizacion_estimada = datetime.strptime(fecha_fin_str, '%Y-%m-%d').date()
        if solicitud.fecha_finalizacion_estimada and solicitud.fecha_inicio and \
                solicitud.fecha_finalizacion_estimada < solicitud.fecha_inicio:
            db.session.rollback()
            flash('Error: la fecha de finalización estimada no puede ser anterior a la fecha de inicio', 'danger')
            return redirect(url_for('dashboard'))
        registrar_historial(
            id_solicitud=solicitud.id_solicitud,
            estado_anterior=solicitud.estado,
            estado_nuevo=solicitud.estado,
            id_usuario=session.get('user_id'),
            observacion='Solicitud editada'
        )
        db.session.commit()
        flash(f'Solicitud #{id} actualizada correctamente', 'success')
    except Exception as e:
        registrar_error(e, contexto='editar_solicitud: actualizar solicitud')
        db.session.rollback()
        flash('No se pudo actualizar la solicitud. Verificá los datos e intentá nuevamente.', 'danger')

    return redirect(url_for('dashboard'))


# ── Análisis predictivo ─────────────────────────────────────────────
GPU_SOFTWARE = [
    'tensorflow', 'pytorch', 'cuda', 'cudnn', 'keras', 'mxnet', 'jax',
    'machine learning', 'aprendizaje automatico', 'inteligencia artificial',
    'red neuronal', 'deep learning', 'deeplearning', 'vision por computadora',
    'opencv', 'deteccion de objetos', 'segmentacion', 'modelo generativo',
    'entrenamiento de modelos', 'inferencia', 'gpu', 'nvidia', 'grafica',
    'renderizado', 'blender', 'maya', 'unity', 'simulacion', 'procesamiento de video',
    'procesamiento de imagen', 'procesamiento grafico', 'analisis de imagenes'
]
GPU_INTENSOS = ['cuda', 'tensorflow', 'pytorch', 'deep learning', 'entrenamiento', 'nvidia']

def _gpu_score(software, detalles_mv=''):
    if not software and not detalles_mv:
        return 0
    texto = (software or '') + ' ' + (detalles_mv or '')
    t = texto.lower()
    score = 0
    for kw in GPU_SOFTWARE:
        if kw in t:
            score += 2
    for kw in GPU_INTENSOS:
        if kw in t:
            score += 3
    return score

def _estado_mostrar(s, hoy):
    if s.estado == 'ACEPTADA' and s.fecha_finalizacion_estimada and s.fecha_finalizacion_estimada < hoy:
        return 'FINALIZADO'
    return s.estado

def _confianza_liberacion(dias_restantes):
    if dias_restantes is None:
        return 0
    if dias_restantes <= 3:
        return 92
    if dias_restantes <= 7:
        return 84
    if dias_restantes <= 15:
        return 72
    if dias_restantes <= 30:
        return 58
    return 45

@app.route('/analisis_predictivo')
def analisis_predictivo():
    if 'user_id' not in session:
        return redirect(url_for('index'))

    user = db.session.get(Usuario, session['user_id'])
    if not user or not user.es_administrador:
        flash('Acceso restringido a administradores.', 'danger')
        return redirect(url_for('dashboard'))

    try:
        sw_config = slurm_data.software_stats(top=8)
        weekly = slurm_data.weekly_usage(52)
        monthly = slurm_data.monthly_usage()
        real_jobs = slurm_data.job_history(60)
        real_users = slurm_data.user_usage()
    except Exception as e:
        registrar_error(e, contexto='analisis_predictivo: cargar estadisticas')
        sw_config, weekly, monthly, real_jobs, real_users = [], {}, [], [], []

    hoy = datetime.now().date()
    todas = Solicitud.query.all()

    gpu_activas = []
    pendientes = []
    for s in todas:
        if _estado_mostrar(s, hoy) == 'ACEPTADA' and (_gpu_score(s.software_requerido, s.detalles_mv) >= 4 or s.acceso_nodos):
            gpu_activas.append(s)
        elif s.estado == 'PENDIENTE' and (_gpu_score(s.software_requerido, s.detalles_mv) >= 4 or s.acceso_nodos):
            pendientes.append(s)

    ocupando_hoy = [s for s in gpu_activas if s.fecha_inicio and s.fecha_finalizacion_estimada
                    and s.fecha_inicio <= hoy <= s.fecha_finalizacion_estimada]
    c4_ocupante = max(ocupando_hoy, key=lambda s: s.fecha_finalizacion_estimada) if ocupando_hoy else None

    if c4_ocupante:
        dias_rest = (c4_ocupante.fecha_finalizacion_estimada - hoy).days
        total = max((c4_ocupante.fecha_finalizacion_estimada - c4_ocupante.fecha_inicio).days, 1)
        transcurridos = max((hoy - c4_ocupante.fecha_inicio).days, 0)
        progreso = min(int(transcurridos / total * 100), 100)
        c4 = {
            'estado': 'OCUPADO',
            'ocupante': c4_ocupante,
            'progreso': progreso,
            'dias_restantes': dias_rest,
            'fecha_liberacion': c4_ocupante.fecha_finalizacion_estimada,
            'confianza': _confianza_liberacion(dias_rest),
        }
    else:
        c4 = {
            'estado': 'DISPONIBLE',
            'ocupante': None,
            'progreso': 0,
            'dias_restantes': 0,
            'fecha_liberacion': None,
            'confianza': 0,
        }

    labels, valores = [], []
    pico = (None, 0)
    for i in range(14):
        d = hoy + timedelta(days=i)
        count = sum(1 for s in gpu_activas
                    if s.fecha_inicio and s.fecha_finalizacion_estimada
                    and s.fecha_inicio <= d <= s.fecha_finalizacion_estimada)
        labels.append(d.strftime('%d/%m'))
        valores.append(count)
        if count > pico[1]:
            pico = (d.strftime('%d/%m'), count)

    total_gpus = 4
    gpus_ocupadas = min(len(gpu_activas), total_gpus)
    saturacion_pct = int(gpus_ocupadas / total_gpus * 100)
    nivel = 'ALTO' if saturacion_pct >= 75 else ('MEDIO' if saturacion_pct >= 40 else 'BAJO')

    candidatos = []
    for s in todas:
        score = _gpu_score(s.software_requerido, s.detalles_mv)
        if score > 0:
            candidatos.append({
                'id_solicitud': s.id_solicitud,
                'nombre_solicitante': s.nombre_solicitante,
                'correo_solicitante': s.correo_solicitante,
                'nombre_proyecto': s.nombre_proyecto,
                'software': s.software_requerido,
                'estado': _estado_mostrar(s, hoy),
                'score': score,
                'fecha_inicio': s.fecha_inicio,
            })
    candidatos.sort(key=lambda x: x['score'], reverse=True)
    demanda = candidatos[:6]

    cola = []
    for s in gpu_activas:
        duracion = (s.fecha_finalizacion_estimada - s.fecha_inicio).days if s.fecha_inicio and s.fecha_finalizacion_estimada else 0
        cola.append({
            'job_id': 'C4-JOB-%03d' % s.id_solicitud,
            'proyecto': s.nombre_proyecto,
            'usuario': s.nombre_solicitante,
            'estado': 'RUNNING' if c4_ocupante and c4_ocupante.id_solicitud == s.id_solicitud else 'QUEUED',
            'gpu': 1,
            'inicio': s.fecha_inicio,
            'fin': s.fecha_finalizacion_estimada,
            'duracion_dias': duracion,
            'prioridad': 100 + _gpu_score(s.software_requerido, s.detalles_mv),
        })
    for s in pendientes:
        score = _gpu_score(s.software_requerido, s.detalles_mv)
        antiguedad = max((hoy - (s.fecha_solicitud if isinstance(s.fecha_solicitud, datetime) else (datetime.combine(s.fecha_solicitud, datetime.min.time()) if s.fecha_solicitud else hoy))).days, 0)
        duracion = (s.fecha_finalizacion_estimada - s.fecha_inicio).days if s.fecha_inicio and s.fecha_finalizacion_estimada else 0
        cola.append({
            'job_id': 'C4-JOB-%03d' % s.id_solicitud,
            'proyecto': s.nombre_proyecto,
            'usuario': s.nombre_solicitante,
            'estado': 'PENDING',
            'gpu': 1,
            'inicio': s.fecha_inicio,
            'fin': s.fecha_finalizacion_estimada,
            'duracion_dias': duracion,
            'prioridad': score * 10 + antiguedad,
        })
    cola.sort(key=lambda x: (0 if x['estado'] == 'RUNNING' else 1, -x['prioridad']))

    from collections import Counter
    por_usuario = Counter()
    for s in gpu_activas + pendientes:
        por_usuario[(s.nombre_solicitante or 'Desconocido', s.correo_solicitante or '')] += 1
    total_demanda = sum(por_usuario.values()) or 1
    fairshare = []
    for (nombre, correo), n in por_usuario.most_common():
        cuota = int(n / total_demanda * 100)
        fairshare.append({
            'nombre': nombre,
            'correo': correo,
            'solicitudes': n,
            'cuota': cuota,
            'nivel': 'ALTO' if cuota >= 40 else ('MEDIO' if cuota >= 20 else 'NORMAL'),
        })

    recomendaciones = []
    if c4['estado'] == 'OCUPADO':
        recomendaciones.append('Limitar a 1 trabajo GPU activo por usuario en C4.')
    if pendientes:
        recomendaciones.append('Activar notificación automática a los %d investigadores en cola.' % len(pendientes))
    recomendaciones.append('Revisar los %d candidatos de mayor demanda.' % len(demanda))
    if nivel == 'ALTO':
        recomendaciones.append('Saturación ALTA: evaluar reservar slots GPU por turnos.')
    else:
        recomendaciones.append('Saturación controlada: mantener la política actual.')

    unread_count, unread_notifs = get_unread_notifications(session['user_id'])

    return render_template(
        'analisis_predictivo.html',
        is_admin=True, c4=c4, labels=labels, valores=valores, pico=pico,
        total_gpus=total_gpus, gpus_ocupadas=gpus_ocupadas,
        saturacion_pct=saturacion_pct, nivel=nivel,
        demanda=demanda, cola=cola, fairshare=fairshare,
        recomendaciones=recomendaciones, en_cola=len(pendientes),
        sw_config=sw_config, weekly=weekly, monthly=monthly,
        real_jobs=real_jobs, real_users=real_users,
        unread_count=unread_count,
        unread_notifs=unread_notifs,
    )


@app.route('/analisis_predictivo/historial')
def analisis_predictivo_historial():
    if 'user_id' not in session:
        return jsonify({"error": "No autorizado"}), 401

    try:
        # 1. Leer solicitudes reales desde la BD (no del snapshot)
        solicitudes = Solicitud.query.all()
        if not solicitudes:
            return jsonify({
                "total": [], "software": {}, "por_nodo": {}, "fechas": [],
                "n_semanas": 0, "registros": 0, "software_visto": [], "software_keys": [],
                "meta": {"fresh": False, "stale": False, "segundos": 0}
            })

        # 2. Agrupar por semanas (basado en fecha_inicio y fecha_finalizacion_estimada)
        from collections import defaultdict
        from datetime import timedelta
        
        # Encontrar rango de fechas
        fechas_inicio = [s.fecha_inicio for s in solicitudes if s.fecha_inicio]
        fechas_fin = [s.fecha_finalizacion_estimada for s in solicitudes if s.fecha_finalizacion_estimada]
        
        if not fechas_inicio or not fechas_fin:
            return jsonify({
                "total": [], "software": {}, "por_nodo": {}, "fechas": [],
                "n_semanas": 0, "registros": len(solicitudes), "software_visto": [], "software_keys": [],
                "meta": {"fresh": True, "stale": False, "segundos": 0}
            })

        fecha_min = min(fechas_inicio)
        fecha_max = max(fechas_fin)
        # Ajustar fecha_min a lunes de esa semana
        fecha_min = fecha_min - timedelta(days=fecha_min.weekday())
        
        # 3. Generar series semanales
        total_semanas = ((fecha_max - fecha_min).days // 7) + 1
        series_total = [0] * total_semanas
        series_software = defaultdict(lambda: [0] * total_semanas)
        software_visto = set()
        
        for s in solicitudes:
            if not s.fecha_inicio or not s.fecha_finalizacion_estimada:
                continue
            inicio = s.fecha_inicio
            fin = s.fecha_finalizacion_estimada
            
            # Determinar en qué semanas cae esta solicitud
            for i in range(total_semanas):
                inicio_semana = fecha_min + timedelta(days=i*7)
                fin_semana = inicio_semana + timedelta(days=6)
                if inicio <= fin_semana and fin >= inicio_semana:
                    series_total[i] += 1
                    sw = (s.software_requerido or 'Desconocido').strip()
                    software_visto.add(sw)
                    series_software[sw][i] += 1
        
        # 4. Preparar software_keys y nombres
        sw_list = sorted(software_visto)
        sw_keys = [sw.lower().replace(' ', '_')[:20] for sw in sw_list]
        por_software = {k: series_software[sw] for sw, k in zip(sw_list, sw_keys)}
        
        # 5. Fechas de referencia (una por semana)
        fechas_semanas = [(fecha_min + timedelta(days=i*7)).strftime('%Y-%m-%d') for i in range(total_semanas)]
        
        # 6. Metadata
        ahora = datetime.utcnow()
        segundos = 0
        if solicitudes:
            ultima = max(s.fecha_solicitud for s in solicitudes if s.fecha_solicitud)
            if isinstance(ultima, datetime):
                segundos = int((ahora - ultima).total_seconds())
            else:
                segundos = int((ahora - datetime.combine(ultima, datetime.min.time())).total_seconds())
        
        return jsonify({
            "total": series_total,
            "software": por_software,
            "por_nodo": {},
            "fechas": fechas_semanas,
            "n_semanas": total_semanas,
            "registros": len(solicitudes),
            "software_visto": sw_list,
            "software_keys": sw_keys,
            "meta": {
                "fresh": segundos < 3600,
                "stale": segundos > 7200,
                "segundos": segundos
            }
        })
        
    except Exception as e:
        registrar_error(e, contexto='analisis_predictivo_historial')
        return jsonify({"error": "Error interno procesando el historial"}), 500
@app.route('/solicitud/<int:id>/pdf')
def solicitud_pdf(id):
    if 'user_id' not in session:
        return redirect(url_for('index'))

    s = Solicitud.query.get_or_404(id)

    if not session.get('is_admin') and s.id_usuario_solicitante != session.get('user_id'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('dashboard'))

    pdf = FPDF()
    pdf.add_page()
    pdf.set_auto_page_break(auto=True, margin=18)

    azul = (26, 54, 104)
    azul_claro = (41, 76, 138)
    gris = (100, 116, 139)
    gris_claro = (241, 245, 249)
    negro = (15, 23, 42)
    verde = (16, 185, 129)
    amarillo = (245, 158, 11)
    rojo = (239, 68, 68)

    # ── Encabezado institucional con logo ──
    logo_path = os.path.join(app.root_path, 'static', 'img', 'logo-FNC.png')
    pdf.set_fill_color(*azul)
    pdf.rect(0, 0, 210, 32, 'F')
    if os.path.exists(logo_path):
        pdf.image(logo_path, x=12, y=6, w=20)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font('Helvetica', 'B', 16)
    pdf.set_xy(35, 8)
    pdf.cell(0, 8, 'FNClust System', align='L')
    pdf.set_font('Helvetica', '', 9)
    pdf.set_xy(35, 17)
    pdf.cell(0, 5, 'Nucleo de Investigacion y Desarrollo Tecnologico - NIDTEC', align='L')
    pdf.set_xy(35, 22)
    pdf.cell(0, 5, 'Facultad Politecnica - Universidad Nacional de Asuncion', align='L')

    # ── Título del documento ──
    pdf.ln(40)
    pdf.set_text_color(*azul)
    pdf.set_font('Helvetica', 'B', 15)
    pdf.cell(0, 10, f'SOLICITUD DE RECURSOS #{s.id_solicitud}', align='C')
    pdf.ln(12)
    pdf.set_draw_color(*azul)
    pdf.set_line_width(0.5)
    pdf.line(60, pdf.get_y(), 150, pdf.get_y())
    pdf.ln(10)

    def section_title(texto):
        pdf.set_font('Helvetica', 'B', 11)
        pdf.set_text_color(*azul)
        pdf.cell(0, 8, texto, border=0)
        pdf.ln(7)
        pdf.set_draw_color(*azul)
        pdf.set_line_width(0.3)
        pdf.line(10, pdf.get_y(), 200, pdf.get_y())
        pdf.ln(4)

    def put_row(label, value, bold=False):
        pdf.set_font('Helvetica', 'B', 9)
        pdf.set_text_color(*gris)
        pdf.cell(50, 7, label, border=0)
        pdf.set_font('Helvetica', 'B' if bold else '', 9)
        pdf.set_text_color(*negro)
        pdf.multi_cell(0, 7, str(value or 'N/A'), border=0)
        pdf.ln(1)

    def badge(texto, color):
        pdf.set_font('Helvetica', 'B', 9)
        pdf.set_text_color(*color)
        pdf.cell(0, 7, texto, border=0)
        pdf.ln(7)

    # ── 1. DATOS DEL SOLICITANTE ──
    section_title('1. DATOS DEL SOLICITANTE')

    pdf.set_fill_color(*gris_claro)
    pdf.rect(10, pdf.get_y(), 190, 0.5, 'F')
    pdf.ln(2)

    put_row('Solicitante:', s.nombre_solicitante or s.usuario.nombre_apellido, bold=True)
    put_row('Correo:', s.correo_solicitante or s.usuario.correo_electronico)
    put_row('Facultad:', s.facultad or '—')
    put_row('Carrera:', s.carrera or '—')
    put_row('Asignatura / Modulo:', s.asignatura_modulo or '—')
    put_row('Profesor Tutor:', s.profesor_tutor or '—')

    pdf.ln(4)

    # ── 2. DATOS DEL PROYECTO ──
    section_title('2. DATOS DEL PROYECTO')

    pdf.set_fill_color(*gris_claro)
    pdf.rect(10, pdf.get_y(), 190, 0.5, 'F')
    pdf.ln(2)

    put_row('Nombre del Proyecto:', s.nombre_proyecto, bold=True)

    fecha_ini = s.fecha_inicio.strftime('%d/%m/%Y') if s.fecha_inicio else '—'
    fecha_fin = s.fecha_finalizacion_estimada.strftime('%d/%m/%Y') if s.fecha_finalizacion_estimada else '—'
    put_row('Periodo de Uso:', f'{fecha_ini} - {fecha_fin}')

    put_row('Fecha de Solicitud:', s.fecha_solicitud.strftime('%d/%m/%Y') if s.fecha_solicitud else '—')

    estado_color = verde if s.estado == 'ACEPTADA' else (rojo if s.estado == 'RECHAZADA' else amarillo)
    pdf.set_font('Helvetica', 'B', 9)
    pdf.set_text_color(*gris)
    pdf.cell(50, 7, 'Estado:', border=0)
    badge(s.estado, estado_color)

    pdf.ln(4)

    # ── 3. SOFTWARE REQUERIDO ──
    section_title('3. SOFTWARE REQUERIDO')

    pdf.set_font('Helvetica', '', 9)
    pdf.set_text_color(*negro)
    pdf.set_fill_color(*gris_claro)
    pdf.rect(10, pdf.get_y(), 190, 0.5, 'F')
    pdf.ln(2)
    pdf.multi_cell(0, 6, s.software_requerido or 'No especificado', border=0)
    pdf.ln(4)

    # ── 4. OBSERVACIONES ──
    section_title('4. OBSERVACIONES')

    pdf.set_font('Helvetica', '', 9)
    pdf.set_text_color(*negro)
    pdf.set_fill_color(*gris_claro)
    pdf.rect(10, pdf.get_y(), 190, 0.5, 'F')
    pdf.ln(2)
    pdf.multi_cell(0, 6, s.observaciones or 'Sin observaciones adicionales.', border=0)
    pdf.ln(4)

    # ── 5. AUTORIZACION (si esta aceptada) ──
    if s.estado == 'ACEPTADA':
        section_title('5. AUTORIZACION CONCEDIDA')

        pdf.set_fill_color(240, 253, 244)  # Verde muy claro
        pdf.rect(10, pdf.get_y(), 190, 0.5, 'F')
        pdf.ln(2)

        put_row('Usuario del sistema:', s.usuario_sistema_creado if hasattr(s, 'usuario_sistema_creado') else f'usr_{s.id_solicitud}')
        put_row('Acceso a Nodos:', 'SI' if s.acceso_nodos else 'NO', bold=True)
        put_row('Maquina Virtual:', 'SI' if s.maquina_virtual else 'NO', bold=True)
        put_row('Autorizado por:', s.autorizado_por or 'Administrador')
        if s.detalles_mv:
            put_row('Recursos Asignados:', s.detalles_mv)
        pdf.ln(4)

    # ── Pie de pagina ──
    pdf.ln(10)
    pdf.set_draw_color(*gris)
    pdf.set_line_width(0.3)
    pdf.line(10, pdf.get_y(), 200, pdf.get_y())
    pdf.ln(4)

    pdf.set_font('Helvetica', '', 7)
    pdf.set_text_color(*gris)
    pdf.cell(0, 4, f'Documento generado el {datetime.now().strftime("%d/%m/%Y %H:%M")} - FNClust System NIDTEC', align='L')
    pdf.ln(4)
    pdf.cell(0, 4, 'Sistema de Gestion de Cluster - Facultad Politecnica - UNA', align='L')

    pdf_output = bytes(pdf.output())
    response = make_response(pdf_output)
    response.headers['Content-Type'] = 'application/pdf'
    is_preview = request.args.get('preview') == '1'
    disposition = 'inline' if is_preview else 'attachment'
    response.headers['Content-Disposition'] = f'{disposition}; filename=solicitud_{s.id_solicitud}.pdf'
    return response

_SLURM_ACCENTS = {'á': 'a', 'é': 'e', 'í': 'i', 'ó': 'o', 'ú': 'u', 'ü': 'u', 'ñ': 'n'}


def _slug(texto, max_len=40):
    s = ''.join(_SLURM_ACCENTS.get(ch, ch) for ch in (texto or '').lower())
    s = re.sub(r'[^a-z0-9]+', '_', s).strip('_')
    return s[:max_len].strip('_')


def account_de_investigador(nombre_apellido):
    partes = [p for p in re.split(r'\s+', (nombre_apellido or '').strip()) if p]
    if not partes:
        return 'default'
    if len(partes) == 1:
        return _slug(partes[0]) or 'default'
    return (_slug(partes[0])[:1] + _slug(partes[1])) or 'default'


_STOPWORDS = {
    'de', 'del', 'la', 'el', 'los', 'las', 'un', 'una', 'unos', 'unas', 'y', 'o', 'u',
    'en', 'para', 'por', 'con', 'que', 'se', 'al', 'mi', 'su', 'sus', 'lo', 'como',
    'estoy', 'estamos', 'haciendo', 'hace', 'necesito', 'necesitamos', 'quiero', 'quieren',
    'donde', 'aqui', 'sistema', 'sistemas', 'web', 'proyecto', 'plataforma', 'aplicacion',
    'app', 'software', 'desarrollo', 'servicio', 'portal', 'sitio', 'pagina',
}


def job_de_proyecto(nombre_proyecto, max_palabras=2, max_len=24):
    """Nombre de job simplificado a partir del nombre del proyecto."""
    palabras = re.split(r'[^A-Za-zÁÉÍÓÚÑáéíóúñ]+', (nombre_proyecto or ''))
    utiles = [p for p in palabras if p and p.lower() not in _STOPWORDS]
    if not utiles:
        utiles = [p for p in palabras if p] or ['job']
    return _slug('_'.join(utiles[:max_palabras]), max_len=max_len) or 'job'


@app.route('/proyectos')
def proyectos():
    if 'user_id' not in session:
        return redirect(url_for('index'))

    user_id = session.get('user_id')
    user = db.session.get(Usuario, user_id)
    is_admin = bool(user and user.es_administrador)
    cfg = get_configuracion()

    # ── 1. OBTENER DATOS DEL CLÚSTER (Jerarquía estricta) ──────────
    # Prioridad: Snapshot (agrupado) > SSH en vivo > Estático
    
    snapshot_jobs, snapshot_accounts, snapshot_users = [], [], []
    real_overview, real_monthly = {}, []
    _fuente_jobs, _fuente_consumo = 'estatico', 'estatico'
    breakdown = {'users': [], 'software': [], 'nodes': [], 'totals': {}}

    try:
        real_overview, breakdown, real_monthly = get_latest_slurm_data()
        if breakdown.get('_fuente') == 'snapshot':
            _fuente_jobs = 'snapshot'
            _fuente_consumo = 'snapshot'
            snapshot_jobs = breakdown.get('jobs') or []
            snapshot_accounts = breakdown.get('accounts') or []
            snapshot_users = breakdown.get('users') or []
    except Exception as e:
        registrar_error(e, contexto='proyectos: leer snapshot')

    # Si no hay snapshot válido, intentar en vivo (SSH/Docker)
    if _fuente_jobs != 'snapshot':
        try:
            real_jobs_live, _fuente_jobs = _slurm_jobs_con_fuente()
            if _fuente_jobs == 'live':
                consumo_live, _fuente_consumo = _slurm_consumo_con_fuente(
                    jobs=real_jobs_live, fuente_jobs='live'
                )
                # Formatear jobs y accounts de la fuente en vivo
                real_jobs = real_jobs_live
                real_accounts = [
                    {'account': k, 'jobs': v.get('jobs', 0), 'gpu_jobs': v.get('gpu_jobs', 0),
                     'cpu_h': v.get('cpu_h', 0.0), 'gpu_h': v.get('gpu_h', 0.0),
                     'mem_gb_h': v.get('mem_gb_h', 0.0), 'users': v.get('users', [])}
                    for k, v in consumo_live.items()
                ]
                real_users = _slurm_usuarios_desde_jobs(real_jobs_live)
            else:
                # Fallback estático si SSH falla
                real_jobs = slurm_data.job_queue(limit=60)
                real_accounts = slurm_data.account_usage()
                real_users = slurm_data.user_usage()
        except Exception as e:
            registrar_error(e, contexto='proyectos: fallback a datos en vivo/estaticos')
            real_jobs = slurm_data.job_queue(limit=60)
            real_accounts = slurm_data.account_usage()
            real_users = slurm_data.user_usage()
    else:
        # Usar datos del snapshot (ya vienen agrupados y formateados)
        real_jobs = snapshot_jobs
        real_accounts = snapshot_accounts
        real_users = snapshot_users

    # ── 2. NORMALIZAR USUARIOS ─────────────────────────────────────
    _users_norm = []
    for u in (real_users or []):
        if not isinstance(u, dict):
            continue
        _users_norm.append({
            'username': u.get('username') or u.get('name') or str(u.get('uid', '—')),
            'uid': u.get('uid', 0),
            'jobs': u.get('jobs', 0),
            'gpu_jobs': u.get('gpu_jobs', 0),
            'cpu_h': u.get('cpu_h', 0.0),
            'gpu_h': u.get('gpu_h', 0.0),
            'mem_gb_h': u.get('mem_gb_h', 0.0),
            'share_cpu': u.get('share_cpu', u.get('pct', 0)),
        })
    real_users = _users_norm

    # ── 3. CALCULAR RESUMEN DEL CLÚSTER ────────────────────────────
    cluster_summary = {
        'cpu_h': round(sum(a.get('cpu_h', 0) for a in real_accounts), 1),
        'gpu_h': round(sum(a.get('gpu_h', 0) for a in real_accounts), 1),
        'jobs': len(real_jobs),
        'users_active': len({(j.get('user') or '').lower() for j in real_jobs if (j.get('user') or '').strip()}),
        'month_label': (real_monthly[-1] if real_monthly else {}).get('label', ''),
        'month_cpu_h': (real_monthly[-1] if real_monthly else {}).get('cpu_h', 0),
        'month_gpu_h': (real_monthly[-1] if real_monthly else {}).get('gpu_h', 0),
    }

    # ── 4. PREPARAR DATOS PARA GRÁFICOS ────────────────────────────
    chart_monthly = {
        'labels': [m['label'] for m in real_monthly],
        'cpu_h': [m['cpu_h'] for m in real_monthly],
        'gpu_h': [m['gpu_h'] for m in real_monthly],
    }
    sw = breakdown.get('software', [])[:8]
    chart_software = {
        'labels': [s['name'] for s in sw],
        'cpu_h': [s['cpu_h'] for s in sw],
        'gpu_h': [s['gpu_h'] for s in sw],
    }
    chart_nodes = {
        'labels': [n['name'] for n in breakdown.get('nodes', [])],
        'cpu_h': [n['cpu_h'] for n in breakdown.get('nodes', [])],
        'gpu_h': [n['gpu_h'] for n in breakdown.get('nodes', [])],
    }

    real_by_user = {u['username']: u for u in real_users}
    real_by_account = {a['account']: a for a in real_accounts}
    tot_cpu_h = sum(a.get('cpu_h', 0) for a in real_accounts) or sum(u['cpu_h'] for u in real_users) or 1

    # ── 5. CONSTRUIR LA LISTA DE PROYECTOS (Desde BD) ──────────────
    proyectos_reales = (
        db.session.query(Proyecto)
        .options(
            selectinload(Proyecto.participaciones)
            .selectinload(ParticipacionProyecto.investigador)
        )
        .join(SolicitudAprobada)
        .join(Solicitud)
        .all()
    )

    db_proyectos = []
    for p in proyectos_reales:
        s = p.solicitud_aprobada.solicitud

        # Filtrar por permisos si no es admin
        if not is_admin:
            es_solicitante = s.id_usuario_solicitante == user_id
            es_participante = any(
                part.investigador is not None and part.investigador.id_usuario == user_id
                for part in p.participaciones
            )
            if not (es_solicitante or es_participante):
                continue

        estado_mostrar = 'Activo'
        if s.fecha_finalizacion_estimada and s.fecha_finalizacion_estimada < datetime.now().date():
            estado_mostrar = 'Finalizado'

        participaciones = []
        principal = None
        primer_investigador = None
        for part in p.participaciones:
            inv = part.investigador
            if inv is None:
                continue
            if primer_investigador is None:
                primer_investigador = inv
            if part.rol_en_proyecto == 'PRINCIPAL' and principal is None:
                principal = inv
            participaciones.append({
                'id_investigador': inv.id_investigador,
                'nombre': inv.nombre_completo,
                'correo': inv.correo_electronico,
                'institucion': inv.institucion or '',
                'rol': part.rol_en_proyecto,
                'requiere_acceso': bool(part.requiere_acceso_cluster),
                'estado_acceso': part.estado_acceso,
                'unix_user': inv.unix_user or '',
                'fecha_alta': part.fecha_alta.strftime('%Y-%m-%d') if part.fecha_alta else '',
            })
        
        if principal is None and primer_investigador is not None:
            principal = primer_investigador

        if principal is not None:
            investigador = principal.nombre_completo
            email = principal.correo_electronico or ''
            username = principal.unix_user or s.slurm_unix_user or email.split('@')[0].strip().lower()
        else:
            investigador = s.nombre_solicitante or (s.usuario.nombre_apellido if s.usuario else "Usuario Desconocido")
            email = s.correo_solicitante or (s.usuario.correo_electronico if s.usuario else '') or ''
            username = s.slurm_unix_user or email.split('@')[0].strip().lower()

        acct = p.slurm_account or s.slurm_account or account_de_investigador(investigador)

        # Buscar consumo del proyecto en los datos del clúster (Snapshot o Live)
        ra = real_by_account.get(acct)
        ru = real_by_user.get(username)
        fuente = 'snapshot' if _fuente_jobs == 'snapshot' else ('live' if _fuente_jobs == 'live' else 'estatico')

        if ra:
            real = {
                'username': investigador, 'jobs': ra.get('jobs', 0), 'gpu_jobs': ra.get('gpu_jobs', 0),
                'cpu_h': ra.get('cpu_h', 0.0), 'gpu_h': ra.get('gpu_h', 0.0), 
                'mem_gb_h': ra.get('mem_gb_h', 0.0), 'share_cpu': int(ra.get('cpu_h', 0.0) / tot_cpu_h * 100),
            }
        elif ru:
            real = {
                'username': ru['username'], 'jobs': ru['jobs'], 'gpu_jobs': ru['gpu_jobs'],
                'cpu_h': ru['cpu_h'], 'gpu_h': ru['gpu_h'], 
                'mem_gb_h': ru['mem_gb_h'], 'share_cpu': ru['share_cpu'],
            }
        else:
            real = {'username': username or '—', 'jobs': 0, 'gpu_jobs': 0,
                    'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0, 'share_cpu': 0}

        db_proyectos.append({
            'id': s.id_solicitud, 'id_proyecto': p.id_proyecto,
            'nombre': s.nombre_proyecto, 'investigador': investigador,
            'acct': acct, 'slurm_account': p.slurm_account or '',
            'slurm_qos': p.slurm_qos or s.slurm_qos or f'qos_{acct}',
            'slurm_particion': (
                p.slurm_particion or s.slurm_particion or '—'
            ),
            'cpu_lim': (
                p.slurm_cpu_limit if p.slurm_cpu_limit is not None
                else (cfg.slurm_default_cpu if cfg else 64) or 64
            ),
            'gpu_lim': (
                p.slurm_gpu_limit if p.slurm_gpu_limit is not None
                else (cfg.slurm_default_gpu if cfg else 2) or 0
            ),
            'maxwall': (
                p.slurm_maxwall or (cfg.slurm_default_maxwall if cfg else None)
                or '07-00:00:00'
            ),
            'share': (
                p.slurm_fairshare if p.slurm_fairshare is not None
                else (cfg.slurm_default_fairshare if cfg else 50) or 50
            ),
            'unix_user': username, 'job': job_de_proyecto(s.nombre_proyecto),
            'origen_consumo': fuente, 'recursos': s.detalles_mv or 'Recursos asignados',
            'estado': estado_mostrar,
            'fecha_fin': s.fecha_finalizacion_estimada.strftime('%Y-%m-%d') if s.fecha_finalizacion_estimada else 'N/A',
            'real': real, 'participaciones': participaciones,
            'investigadores': participaciones, 'num_investigadores': len(participaciones),
            'con_acceso': sum(1 for x in participaciones if x['requiere_acceso'] and x['estado_acceso'] == 'ACTIVO'),
        })

    # ── 6. FILTRAR DATOS SI NO ES ADMIN ────────────────────────────
    mis_accts = {p['acct'] for p in db_proyectos}
    mis_users = {p['unix_user'].lower() for p in db_proyectos if p.get('unix_user')}
    for p in db_proyectos:
        for part in p.get('participaciones', []):
            if part.get('unix_user'):
                mis_users.add(part['unix_user'].lower())

    mis_kpis = {
        'cpu_h': sum(p['real']['cpu_h'] for p in db_proyectos),
        'gpu_h': sum(p['real']['gpu_h'] for p in db_proyectos),
        'jobs': sum(p['real']['jobs'] for p in db_proyectos),
        'proyectos': len(db_proyectos),
    }

    # ── 6b. AISLAR LA CONTABILIZACIÓN AL ALCANCE DEL USUARIO ─────────
    # Los snapshots son globales (traen accounts/jobs de todo el clúster).
    # Un investigador solo debe ver las cuentas de SUS proyectos y sus jobs;
    # un ADMIN ve las cuentas de todos los proyectos vigentes. De paso se
    # ocultan consumos huérfanos de proyectos ya borrados.
    def _cuenta_de(fila):
        acct = fila.get('account')
        return acct if acct and acct != 'NULL' else 'default'

    usuarios_vigentes = {u.lower() for u in mis_users}
    real_accounts = [
        a for a in real_accounts if _cuenta_de(a) in mis_accts
    ]
    real_jobs = [
        j for j in real_jobs
        if _cuenta_de(j) in mis_accts
        and (
            _cuenta_de(j) != 'default'
            or (j.get('user') or '').lower() in usuarios_vigentes
        )
    ]
    for a in real_accounts:
        a['_tracked'] = True
    # Mostrar también cuentas de proyectos vigentes aunque no tengan consumo
    # registrado todavía (p. ej. sin jobs o con snapshot sin esa cuenta).
    cuentas_presentes = {a.get('account') for a in real_accounts}
    for acct in sorted(mis_accts):
        if acct and acct not in cuentas_presentes:
            real_accounts.append({
                'account': acct, 'jobs': 0, 'gpu_jobs': 0,
                'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0, 'users': [],
                '_tracked': True,
            })
    real_users = [
        u for u in real_users
        if (u.get('username') or '').lower() in usuarios_vigentes
    ]
    for j in real_jobs:
        j['_tracked'] = True

    cluster_summary['cpu_h'] = round(
        sum(a.get('cpu_h', 0) for a in real_accounts), 1
    )
    cluster_summary['gpu_h'] = round(
        sum(a.get('gpu_h', 0) for a in real_accounts), 1
    )
    cluster_summary['jobs'] = len(real_jobs)
    cluster_summary['users_active'] = len({
        (j.get('user') or '').lower()
        for j in real_jobs if (j.get('user') or '').strip()
    })
    tot_cpu_h = (
        sum(a.get('cpu_h', 0) for a in real_accounts)
        or sum(u['cpu_h'] for u in real_users)
        or 1
    )

    if not is_admin:
        breakdown = {'nodes': [], 'users': [], 'software': [], 'totals': {}}
        chart_monthly = {'labels': [], 'cpu_h': [], 'gpu_h': []}
        chart_software = {'labels': [], 'cpu_h': [], 'gpu_h': []}
        chart_nodes = {'labels': [], 'cpu_h': [], 'gpu_h': []}

    # ── 7. GRÁFICO DE PARTICIONES ──────────────────────────────────
    part_counts = {}
    for j in real_jobs:
        p = j.get('partition', '—')
        part_counts[p] = part_counts.get(p, 0) + 1
    chart_partitions = {
        'labels': list(part_counts.keys()),
        'jobs': list(part_counts.values()),
    }

    unread_count, unread_notifs = get_unread_notifications(user_id)
    return render_template(
        'proyectos.html', is_admin=is_admin, proyectos=db_proyectos,
        cluster=cluster_summary, mis_kpis=mis_kpis, real_users=real_users,
        real_accounts=real_accounts, real_jobs=real_jobs,
        _fuente_jobs=_fuente_jobs, _fuente_consumo=_fuente_consumo,
        tot_cpu_h=tot_cpu_h, breakdown=breakdown,
        chart_monthly=chart_monthly, chart_software=chart_software,
        chart_nodes=chart_nodes, chart_partitions=chart_partitions,
        mis_accts=mis_accts,
        unread_count=unread_count, unread_notifs=unread_notifs
    )

@app.route('/recursos')
def recursos():
    if 'user_id' not in session:
        return redirect(url_for('index'))

    is_admin = session.get('is_admin', False)
    user_id = session.get('user_id')
    user = db.session.get(Usuario, user_id)
    ssh_config = get_user_ssh_config(user.correo_electronico) if user else None

    try:
        overview, breakdown_live, monthly = get_latest_slurm_data()
        nodes_ctx = breakdown_live.get('nodes', [])
    except Exception as e:
        registrar_error(e, contexto='recursos: obtener datos del cluster')
        overview, nodes_ctx, monthly = {}, [], []

    last = monthly[-1] if monthly else {}
    top_load = max((n.get('cpu_h', 0) for n in nodes_ctx), default=1) or 1

    total_cpu = 96
    total_ram = 512
    total_gpu = 4

    nodos = []
    for n in nodes_ctx:
        rel = min(int(n.get('cpu_h', 0) / top_load * 100), 100)
        estado = 'Activo' if rel > 0 else 'Ocioso'
        nodos.append({
            'nombre': n.get('name', '—'),
            'cpu_uso': rel,
            'ram_uso': rel,
            'estado': estado,
            'jobs': n.get('jobs', 0),
            'cpu_h': n.get('cpu_h', 0),
            'gpu_h': n.get('gpu_h', 0),
            'gpu': 1 if n.get('is_gpu') else 0,
        })

    recursos_data = {
        'nodos': nodos,
        'particiones': [
            {'nombre': 'normal', 'tipo': 'CPU', 'nodos': [n for n in nodos if not n['gpu']],
             'acceso': 'Todos los Accounts con QOS habilitado', 'jobs': sum(n['jobs'] for n in nodos if not n['gpu'])},
            {'nombre': 'gpu', 'tipo': 'GPU', 'nodos': [n for n in nodos if n['gpu']],
             'acceso': 'Limitado por GrpTRES=gpu del QOS de cada Account', 'jobs': sum(n['jobs'] for n in nodos if n['gpu'])},
        ],
        'total_cpu': total_cpu,
        'uso_cpu': 0 if not nodos else (total_cpu if int(sum(n['cpu_uso'] for n in nodos) / max(len(nodos), 1)) else 0),
        'total_ram': total_ram,
        'uso_ram': 0,
        'total_gpu': total_gpu,
        'uso_gpu': 0,
        'jobs': overview.get('jobs', 0),
        'gpu_jobs': overview.get('gpu_jobs', 0),
        'users_active': overview.get('users_active', 0),
        'cpu_h_total': overview.get('cpu_h_total', 0),
        'gpu_h_total': overview.get('gpu_h_total', 0),
        'month_cpu_h': last.get('cpu_h', 0),
        'month_gpu_h': last.get('gpu_h', 0),
        'month_label': last.get('label', ''),
        'fuente': 'Slurm Accounting',
    }

    if nodos:
        recursos_data['uso_cpu'] = int(sum(n['cpu_uso'] for n in nodos) / len(nodos) / 100 * total_cpu)
        recursos_data['uso_ram'] = int(recursos_data['uso_cpu'] * 0.6)
        if total_gpu and last.get('gpu_h', 0) > 0:
            recursos_data['uso_gpu'] = min(int(last['gpu_h'] / (total_gpu * 24 * 30) * total_gpu), total_gpu)

    if ssh_config:
        # El túnel SSH al contenedor slurmctld (localhost:3022) puede no estar
        # activo en desarrollo o al usar el clúster virtual. Si el puerto no
        # escucha, se omite la consulta en vivo (se usa el snapshot) y no se
        # registra como error del sistema.
        try:
            with socket.create_connection(
                (ssh_config['host'], ssh_config.get('port', 22)), timeout=0.5
            ):
                pass
        except OSError:
            ssh_config = None

    if ssh_config:
        try:
            ssh = _ssh_connect(ssh_config, timeout=10)
            stdin, stdout, stderr = ssh.exec_command("top -bn1 | grep 'Cpu(s)' | awk '{print $2}'", timeout=10)  # nosec B601 # comando fijo, sin entrada de usuario
            cpu_live = float(stdout.read().decode().strip() or 0)
            stdin, stdout, stderr = ssh.exec_command("nproc", timeout=10)  # nosec B601 # comando fijo, sin entrada de usuario
            total_cpu = int(stdout.read().decode().strip() or total_cpu)
            ssh.close()
            if cpu_live > 0:
                recursos_data['uso_cpu'] = int(total_cpu * cpu_live / 100)
                for n in recursos_data['nodos']:
                    n['cpu_uso'] = min(int(cpu_live), 100)
                    n['estado'] = 'Activo'
                recursos_data['fuente'] = 'SSH en vivo'
        except Exception as e:
            registrar_error(e, contexto='recursos: consulta SSH en vivo del cluster')

    unread_count, unread_notifs = get_unread_notifications(user_id)

    return render_template('recursos.html', is_admin=is_admin, recursos=recursos_data, unread_count=unread_count, unread_notifs=unread_notifs)


@app.route('/terminal')
def terminal():
    if 'user_id' not in session:
        return redirect(url_for('index'))

    user_id = session.get('user_id')
    is_admin = session.get('is_admin', False)
    user = db.session.get(Usuario, user_id)

    if not is_admin and not usuario_tiene_acceso_terminal(user_id):
        flash('No tienes acceso a la terminal. Debes tener una solicitud aprobada con acceso a nodos.', 'danger')
        return redirect(url_for('dashboard'))

    ssh_config = get_user_ssh_config(user.correo_electronico) if user else None
    unread_count, unread_notifs = get_unread_notifications(user_id)
    return render_template('terminal.html', is_admin=is_admin, ssh_config=ssh_config,
                           unread_count=unread_count, unread_notifs=unread_notifs)


@app.route('/terminal/comandos', methods=['GET'])
def terminal_comandos():
    """Ayuda para la terminal: comandos, flags, ejemplos y modo seguro."""
    if 'user_id' not in session:
        return jsonify({'error': 'No autorizado'}), 401

    user = db.session.get(Usuario, session['user_id'])
    if not user:
        return jsonify({'error': 'Usuario no encontrado'}), 404

    is_admin = session.get('is_admin', False)
    if not is_admin and not usuario_tiene_acceso_terminal(user.id_usuario):
        return jsonify({'error': 'No tienes permiso para usar la terminal.'}), 403

    return jsonify({
        'modo_seguro': not slurm_terminal.PERMITIR_ACCIONES,
        'comandos': slurm_terminal.comandos_disponibles(),
    })


@app.route('/perfil')
def perfil():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    user_id = session.get('user_id')
    user = db.session.get(Usuario, user_id)
    unread_count, unread_notifs = get_unread_notifications(user_id)
    is_admin = session.get('is_admin', False)

    # Solicitudes habilitadas para gestionar la llave SSH desde el Perfil.
    solicitudes_ssh = []
    if not is_admin:
        solicitudes_ssh = Solicitud.query.filter(
            Solicitud.id_usuario_solicitante == user_id,
            Solicitud.estado.in_(ESTADOS_AUTORIZADOS_SSH),
            Solicitud.acceso_nodos.is_(True),
        ).order_by(Solicitud.id_solicitud.desc()).all()

    return render_template('perfil.html', user=user, is_admin=is_admin,
                           unread_count=unread_count, unread_notifs=unread_notifs,
                           solicitudes_ssh=solicitudes_ssh)


@app.route('/actualizar_perfil', methods=['POST'])
def actualizar_perfil():
    if 'user_id' not in session:
        return redirect(url_for('index'))

    user = db.session.get(Usuario, session['user_id'])
    user.nombre_apellido = request.form.get('nombre')
    user.correo_electronico = request.form.get('correo')

    try:
        db.session.commit()
        session['user_name'] = user.nombre_apellido
        session['user_email'] = user.correo_electronico
        flash('Información de perfil actualizada', 'success')
    except Exception as e:
        registrar_error(e, contexto='perfil: actualizar nombre/correo del usuario')
        db.session.rollback()
        flash('Error: El correo electrónico ya está en uso', 'danger')

    return redirect(url_for('perfil'))


@app.route('/cambiar_password', methods=['POST'])
def cambiar_password():
    if 'user_id' not in session:
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    user = db.session.get(Usuario, session['user_id'])
    if not user:
        flash('Usuario no encontrado', 'danger')
        return redirect(url_for('login'))

    actual = request.form.get('current_password') or ''
    nueva = request.form.get('new_password') or ''
    confirmar = request.form.get('confirm_password')

    if not bcrypt.check_password_hash(user.password_hash, actual):
        flash('La contraseña actual no es correcta', 'danger')
        return redirect(url_for('perfil'))

    error_password = _password_valida(nueva)
    if error_password:
        flash(error_password, 'danger')
        return redirect(url_for('perfil'))

    if confirmar is not None and nueva != confirmar:
        flash('Las contraseñas no coinciden', 'danger')
        return redirect(url_for('perfil'))

    if bcrypt.check_password_hash(user.password_hash, nueva):
        flash('La nueva contraseña debe ser distinta de la actual', 'warning')
        return redirect(url_for('perfil'))

    try:
        user.password_hash = bcrypt.generate_password_hash(nueva).decode('utf-8')
        db.session.commit()
        flash('Contraseña actualizada correctamente', 'success')
    except Exception as e:
        registrar_error(e, contexto='perfil: cambiar contraseña')
        db.session.rollback()
        flash('No se pudo actualizar la contraseña', 'danger')

    return redirect(url_for('perfil'))


@app.route('/usuarios')
def lista_usuarios():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    db_usuarios_raw = Usuario.query.all()
    db_usuarios = [{
        'id_usuario': u.id_usuario,
        'nombre_apellido': u.nombre_apellido,
        'correo_electronico': u.correo_electronico,
        'es_administrador': u.es_administrador,
        'foto_perfil': u.foto_perfil
    } for u in db_usuarios_raw]

    user_id = session.get('user_id')
    unread_count, unread_notifs = get_unread_notifications(user_id)
    return render_template('usuarios.html', usuarios=db_usuarios, is_admin=True, unread_count=unread_count, unread_notifs=unread_notifs)


@app.route('/enviar-bienvenida-todos', methods=['POST'])
def enviar_bienvenida_todos():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    usuarios = Usuario.query.all()
    enviados = 0
    fallidos = 0
    for u in usuarios:
        cuerpo = f"""
            <html><body style="font-family:Arial,sans-serif;padding:20px">
                <h2 style="color:#1a3668;">¡Bienvenido a FNClust System!</h2>
                <p>Hola <strong>{u.nombre_apellido}</strong>,</p>
                <p>Tu cuenta está registrada en el sistema de gestión del CLUSTER NIDTEC.</p>
                <p>Desde tu panel puedes:</p>
                <ul>
                    <li>Solicitar recursos del clúster</li>
                    <li>Monitorear el estado de tus solicitudes</li>
                    <li>Acceder a recursos y proyectos activos</li>
                </ul>
                <p><a href="{url_for('login', _external=True)}" style="display:inline-block;padding:10px 20px;background:#1a3668;color:#fff;text-decoration:none;border-radius:5px;">Iniciar sesión</a></p>
                <hr><p style="color:#999;font-size:11px;">CLUSTER NIDTEC — Facultad Politécnica - UNA</p>
            </body></html>
        """
        ok = enviar_correo(u.correo_electronico, 'Bienvenido a FNClust System', cuerpo)
        if ok:
            enviados += 1
        else:
            fallidos += 1

    flash(f'Correos enviados: {enviados} exitosos, {fallidos} fallidos.', 'success' if fallidos == 0 else 'warning')
    return redirect(url_for('lista_usuarios'))


@app.route('/promover/<int:id>', methods=['POST'])
def promover_usuario(id):
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    user = Usuario.query.get_or_404(id)
    if user.es_administrador:
        flash(f'{user.nombre_apellido} ya es administrador', 'warning')
        return redirect(url_for('lista_usuarios'))

    user.es_administrador = True
    db.session.commit()

    flash(f'✓ {user.nombre_apellido} ahora es administrador', 'success')
    return redirect(url_for('lista_usuarios'))


@app.route('/degradar/<int:id>', methods=['POST'])
def degradar_usuario(id):
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    if id == session['user_id']:
        flash('No puedes quitarte el rol de administrador a ti mismo', 'warning')
        return redirect(url_for('lista_usuarios'))

    user = Usuario.query.get_or_404(id)
    if not user.es_administrador:
        flash(f'{user.nombre_apellido} no es administrador', 'warning')
        return redirect(url_for('lista_usuarios'))

    user.es_administrador = False
    db.session.commit()

    flash(f'✓ Rol de administrador removido para {user.nombre_apellido}', 'info')
    return redirect(url_for('lista_usuarios'))


@app.route('/noticias')
def noticias():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    todas_noticias = Noticia.query.order_by(Noticia.es_importante.desc(), Noticia.fecha_creacion.desc()).all()
    user = db.session.get(Usuario, session['user_id'])
    is_admin = user.es_administrador if user else False

    unread_count = Notificacion.query.filter_by(id_usuario_destino=session['user_id'], leida=False).count()
    unread_notifs = Notificacion.query.filter_by(id_usuario_destino=session['user_id'], leida=False).order_by(Notificacion.fecha.desc()).limit(5).all()

    return render_template('noticias.html', noticias=todas_noticias, is_admin=is_admin, unread_count=unread_count, unread_notifs=unread_notifs)


@app.route('/noticias/crear', methods=['POST'])
def crear_noticia():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    user = db.session.get(Usuario, session['user_id'])
    if not user or not user.es_administrador:
        flash('No tiene permisos para realizar esta acción.', 'danger')
        return redirect(url_for('noticias'))

    titulo = request.form.get('titulo')
    descripcion = request.form.get('descripcion')
    fecha_evento_str = request.form.get('fecha_evento')
    es_importante = request.form.get('es_importante') in ('on', 'true', '1', True)
    enviar_correo_activo = request.form.get('enviar_correo') in ('on', 'true', '1', True)

    fecha_evento = None
    if fecha_evento_str:
        fecha_evento = datetime.strptime(fecha_evento_str, '%Y-%m-%d').date()

    nueva_noticia = Noticia(
        titulo=titulo,
        descripcion=descripcion,
        fecha_evento=fecha_evento,
        autor_id=session['user_id'],
        es_importante=es_importante
    )
    db.session.add(nueva_noticia)
    db.session.commit()

    dias_para_evento = (fecha_evento - datetime.now().date()).days if fecha_evento else None
    notificar_ahora = es_importante or (dias_para_evento is not None and dias_para_evento <= 7)

    if notificar_ahora:
        usuarios = Usuario.query.all()
        for u in usuarios:
            notif = Notificacion(
                id_usuario_destino=u.id_usuario,
                mensaje=f"{'IMPORTANTE: ' if es_importante else 'RECORDATORIO: '}{titulo} - {descripcion[:50]}...",
                tipo='NOTICIA'
            )
            db.session.add(notif)
        db.session.commit()

    if enviar_correo_activo:
        correos = [u.correo_electronico for u in Usuario.query.all() if u.correo_electronico]
        fev = f"<br><strong>Fecha del evento:</strong> {fecha_evento.strftime('%d/%m/%Y')}" if fecha_evento else ""
        nombre_producto = get_configuracion().nombre_producto

        cuerpo = f"""
            <html><body style="font-family:Arial,sans-serif;padding:20px;background:#f4f6fb">
                <div style="max-width:600px;margin:auto;background:#fff;border-radius:12px;padding:24px;border-top:4px solid #4f46e5">
                    <h2 style="color:#1a3668;margin-top:0;">{'🔴 IMPORTANTE · ' if es_importante else ''}{titulo}</h2>
                    <p style="color:#334155;line-height:1.6;">{descripcion}</p>
                    {fev}
                    <hr style="border:none;border-top:1px solid #e2e8f0;margin:20px 0;">
                    <p style="color:#94a3b8;font-size:11px;">{nombre_producto} — Facultad Politécnica - UNA</p>
                </div>
            </body></html>
        """

        enviados, fallidos = enviar_correo_masivo(
            correos,
            f"{'[IMPORTANTE] ' if es_importante else ''}{titulo}",
            cuerpo,
        )

        flash(f'Correo enviado a {enviados} usuarios' + (f' ({fallidos} fallaron)' if fallidos else '') + '.', 'success')

    flash('Noticia creada correctamente.', 'success')
    return redirect(url_for('noticias'))


@app.route('/noticias/eliminar/<int:id>', methods=['POST'])
def eliminar_noticia(id):
    if 'user_id' not in session:
        return redirect(url_for('login'))

    user = db.session.get(Usuario, session['user_id'])
    if not user or not user.es_administrador:
        flash('No tiene permisos.', 'danger')
        return redirect(url_for('noticias'))

    noticia = db.session.get(Noticia, id)
    if noticia:
        db.session.delete(noticia)
        db.session.commit()
        flash('Noticia eliminada.', 'success')

    return redirect(url_for('noticias'))


@app.route('/notificaciones/limpiar', methods=['POST'])
def limpiar_notificaciones():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    Notificacion.query.filter_by(id_usuario_destino=session['user_id']).update({Notificacion.leida: True})
    db.session.commit()
    return redirect(request.referrer or url_for('dashboard'))


def _log_correo(mensaje, error=None, contexto=None):
    """Registra el estado de un envío sin romper si la consola no soporta UTF-8."""
    try:
        print(f"[CORREO] {mensaje}", flush=True)
    except Exception:
        # Nunca dejar que un problema de consola aborte el envío.
        pass
    if error is not None:
        try:
            registrar_error(error, contexto=contexto or 'enviar_correo: fallo de SMTP')
        except Exception:
            pass


def _crear_mensaje(destinatario, asunto, cuerpo_html):
    msg = MIMEMultipart('alternative')
    msg['Subject'] = asunto
    msg['From'] = SMTP_FROM
    msg['To'] = destinatario
    msg.attach(MIMEText(cuerpo_html, 'html', 'utf-8'))
    return msg


def _smtp_conectar():
    """Abre y autentica una conexión SMTP (SSL directo o STARTTLS)."""
    if SMTP_USE_SSL:
        server = smtplib.SMTP_SSL(
            SMTP_SERVER, SMTP_PORT, timeout=SMTP_TIMEOUT,
            context=ssl.create_default_context(),
        )
    else:
        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=SMTP_TIMEOUT)
        server.ehlo()
        if server.has_extn('starttls'):
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
    server.login(SMTP_USERNAME, SMTP_PASSWORD)
    return server


def enviar_correo(destinatario, asunto, cuerpo_html, _servidor=None):
    """Envía un correo HTML y devuelve True/False. Nunca lanza excepciones.

    Si ``_servidor`` se pasa, reutiliza esa conexión (envíos masivos) y no la
    cierra al terminar.
    """
    if not destinatario:
        _log_correo("Sin destinatario: no se envía nada.")
        return False

    if not SMTP_USERNAME or not SMTP_PASSWORD:
        _log_correo("SMTP no configurado (SMTP_USERNAME/SMTP_PASSWORD): correo omitido.")
        return False

    servidor = _servidor
    propio = servidor is None
    try:
        if servidor is None:
            servidor = _smtp_conectar()

        msg = _crear_mensaje(destinatario, asunto, cuerpo_html)
        rechazados = servidor.sendmail(SMTP_USERNAME, [destinatario], msg.as_string())
        if rechazados:
            _log_correo(f"Rechazado por el servidor: {rechazados}")
            return False

        _log_correo(f"OK -> {destinatario}")
        return True
    except smtplib.SMTPAuthenticationError as e:
        _log_correo(
            f"ERROR DE AUTENTICACION {e.smtp_code}: {e.smtp_error}. "
            "Genera una nueva App Password en https://myaccount.google.com/apppasswords",
            error=e,
            contexto='enviar_correo: autenticación SMTP rechazada',
        )
        return False
    except Exception as e:
        _log_correo(
            f"ERROR {type(e).__name__}: {e}",
            error=e,
            contexto=f'enviar_correo: fallo al enviar a {destinatario}',
        )
        return False
    finally:
        if propio and servidor is not None:
            try:
                servidor.quit()
            except Exception:
                pass


def enviar_correo_masivo(destinatarios, asunto, cuerpo_html):
    """Envía a varios destinatarios reutilizando una sola conexión SMTP.

    Evita abrir una conexión por correo (Gmail limita los inicios de sesión
    seguidos y los envíos masivos fallaban). Devuelve (enviados, fallidos).
    """
    destinatarios = [d for d in (destinatarios or []) if d]
    if not destinatarios:
        return 0, 0

    enviados, fallidos = 0, 0
    servidor = None
    try:
        servidor = _smtp_conectar()
    except Exception as e:
        _log_correo(
            f"ERROR al conectar para envío masivo: {type(e).__name__}: {e}",
            error=e,
            contexto='enviar_correo_masivo: conectar SMTP',
        )
        return 0, len(destinatarios)

    try:
        for correo in destinatarios:
            if servidor is None:
                try:
                    servidor = _smtp_conectar()
                except Exception as e:
                    _log_correo(
                        f"ERROR al reconectar SMTP: {type(e).__name__}: {e}",
                        error=e,
                        contexto='enviar_correo_masivo: reconectar SMTP',
                    )
                    fallidos += len(destinatarios) - enviados - fallidos
                    break

            ok = enviar_correo(correo, asunto, cuerpo_html, _servidor=servidor)
            if ok:
                enviados += 1
                continue

            fallidos += 1
            # La sesión pudo quedar inutilizable: reconectar en el próximo envío.
            try:
                servidor.quit()
            except Exception:
                pass
            servidor = None
    finally:
        if servidor is not None:
            try:
                servidor.quit()
            except Exception:
                pass

    _log_correo(f"Envío masivo finalizado: {enviados} enviados, {fallidos} fallidos.")
    return enviados, fallidos


def correo_destinatario_solicitud(solicitud):
    if not solicitud:
        return None
    correo = (solicitud.correo_solicitante or '').strip()
    if correo:
        return correo
    usuario = db.session.get(Usuario, solicitud.id_usuario_solicitante)
    return usuario.correo_electronico if usuario else None


def get_unread_notifications(user_id):
    count = Notificacion.query.filter_by(id_usuario_destino=user_id, leida=False).count()
    notifs = Notificacion.query.filter_by(id_usuario_destino=user_id, leida=False).order_by(Notificacion.fecha.desc()).limit(5).all()
    return count, notifs


# Allowlist opcional para /terminal/exec. None/vacío = compatibilidad (sin restricción
# adicional por comando). Recomendado en producción: lista coma-separada de binarios
# permitidos, ej. "ls,cat,pwd,whoami,squeue". La blacklist sigue activa como defensa adicional.
TERMINAL_ALLOWLIST = [c.strip() for c in (os.environ.get('TERMINAL_ALLOWLIST') or '').split(',') if c.strip()] or None

# Binarios que viven dentro de slurmctld, no en el PATH del host. Al escribir
# "sinfo" en la terminal web se ejecutan dentro del contenedor (Igual que el
# "docker exec slurmctld sinfo" que funciona por SSH).
SLURM_BINARIOS_TERMINAL = {
    'sinfo', 'squeue', 'sacct', 'sreport', 'scontrol', 'sbatch', 'scancel',
    'sstat', 'sacctmgr', 'srun', 'salloc', 'sattach', 'sbcast', 'sprio',
    'sshare', 'smap', 'sview', 'seff',
}


@app.route('/terminal/exec', methods=['POST'])
def terminal_exec():
    # Capa 1 (CSRF): reusa _CSRF_FIELD/_CSRF_HEADER y token de sesión (ruta exenta del before_request).
    _csrf_enviado = (
        request.form.get(_CSRF_FIELD)
        or request.headers.get(_CSRF_HEADER)
        or request.headers.get('X-CSRFToken')
        or (request.get_json(silent=True) or {}).get(_CSRF_FIELD)
        or ''
    )
    _csrf_esperado = session.get('_csrf_token') or ''
    if not _csrf_esperado or not _csrf_enviado or not hmac.compare_digest(str(_csrf_enviado), str(_csrf_esperado)):
        return jsonify({'error': 'CSRF token invalido'}), 403

    if 'user_id' not in session:
        return jsonify({'error': 'No autorizado'}), 401

    user = db.session.get(Usuario, session['user_id'])
    if not user:
        return jsonify({'error': 'Usuario no encontrado'}), 404

    is_admin = session.get('is_admin', False)
    if not is_admin and not usuario_tiene_acceso_terminal(user.id_usuario):
        return jsonify({'error': 'No tienes permiso para ejecutar comandos.'}), 403

    ssh_config = get_user_ssh_config(user.correo_electronico)
    if not ssh_config:
        return jsonify({'error': 'No tienes credenciales SSH asignadas.'}), 403

    datos = request.get_json(silent=True) or {}
    command = (datos.get('linea') or datos.get('command') or '').strip()
    if not command:
        return jsonify({'ok': True, 'stdout': '', 'stderr': '', 'output': ''})

    primer_token = command.split()[0].lower() if command.split() else ''

    # Capa 2b (validación Slurm): comandos conocidos pasan por reglas de
    # comandos/flags/valores y por el modo seguro (PERMITIR_ACCIONES).
    validar_slurm = primer_token in slurm_terminal.REGLAS

    # Capa 2 (allowlist opcional): aplica a comandos genéricos/SSH. Los
    # comandos Slurm ya están gobernados por slurm_terminal.REGLAS, mucho más
    # estricta que una lista de nombres; no deben quedar bloqueados por una
    # allowlist antigua que no los incluya (p. ej. TERMINAL_ALLOWLIST=ls,uptime).
    if TERMINAL_ALLOWLIST is not None and not validar_slurm and primer_token not in TERMINAL_ALLOWLIST:
        app.logger.warning("terminal_exec_blocked: user_id=%s motivo=no_en_allowlist cmd_prefix=%s", user.id_usuario, command[:50])
        return jsonify({'error': 'comando no permitido', 'allowlist': TERMINAL_ALLOWLIST}), 403

    if validar_slurm:
        ok_linea, _comando, err_linea, tokens = slurm_terminal.validar_linea(command)
        if not ok_linea:
            app.logger.warning(
                "terminal_exec_blocked: user_id=%s motivo=validacion_slurm cmd_prefix=%s",
                user.id_usuario, command[:80],
            )
            return jsonify({
                'ok': False,
                'error': err_linea,
                'stdout': '',
                'stderr': err_linea,
                'output': err_linea + '\n',
                'cmd': command,
            })
        # Normalizar con quoting para que _slurm_comando_remoto reciba una
        # línea segura incluso si el usuario usó comillas o espacios.
        command = ' '.join(shlex.quote(t) for t in tokens)

    # Defensa en profundidad para el resto de comandos (SSH/otros binarios).
    # La barrera real es el aislamiento del contenedor: esta lista no debe
    # considerarse un control de seguridad completo.
    if not validar_slurm:
        normalizado = ' '.join(command.lower().split())
        patrones_bloqueados = (
            r'\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r',
            r'\bmkfs(\.|\s|$)',
            r'\bdd\b[^\n]*\bof=/dev/',
            r'\bshutdown\b|\breboot\b|\bpoweroff\b|\binit\s+0\b',
            r'\bchmod\s+-R\s+777\s+/',
            r'\bchown\s+-R\s+[^ ]+\s+/',
            r':\(\)\s*\{',                       # fork bomb
            r'\b(curl|wget)\b[^\n]*\|\s*(ba|z)?sh\b',
            r'\bhistory\s+-c\b',
            r'\bkill(all)?\s+-9\s+1\b',
            r'\bsudo\b',
            # metacaracteres de shell
            r'[;&|`$<>(){}]',
            r'\n',
            r'\\',
        )
        if any(re.search(patron, normalizado) for patron in patrones_bloqueados):
            app.logger.warning("terminal_exec_blocked: user_id=%s motivo=patron_bloqueado cmd_prefix=%s", user.id_usuario, command[:50])
            return jsonify({'output': 'Comando bloqueado por seguridad\n'})

    # Capa 3 (auditoría): línea normalizada para reproducir lo ejecutado.
    app.logger.info('terminal_exec: user_id=%s cmd_len=%s cmd=%s', user.id_usuario, len(command), command)

    try:
        if primer_token in SLURM_BINARIOS_TERMINAL:
            # Los comandos de Slurm no están en el host: se envían a
            # slurmctld con el mismo mecanismo usado por sacct/sreport.
            ok, salida, error = _slurm_comando_remoto(command, timeout=30)
            output = salida or ''
            if error:
                output += error
            if not output.strip():
                output = 'Comando ejecutado correctamente (sin salida)\n'
            return jsonify({
                'ok': bool(ok),
                'stdout': salida or '',
                'stderr': error or '',
                'output': output,
                'cmd': command,
            })
        ssh = _ssh_connect(ssh_config, timeout=10)
        stdin, stdout, stderr = ssh.exec_command(command, timeout=30)
        output = stdout.read().decode('utf-8', errors='replace')
        error = stderr.read().decode('utf-8', errors='replace')
        ssh.close()
        if error:
            output += error
        if not output.strip():
            output = 'Comando ejecutado correctamente (sin salida)\n'
        return jsonify({'ok': True, 'stdout': output, 'stderr': '', 'output': output, 'cmd': command})
    except Exception as e:
        registrar_error(e, contexto='/terminal/exec: error')
        return jsonify({'ok': False, 'output': 'No se pudo ejecutar el comando en el clúster.\n'})


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def _guardar_imagen(file, destino, max_px=6000):
    """Valida y re-codifica una imagen para neutralizar payloads embebidos.

    La validación por extensión no alcanza: un archivo puede llamarse .png y
    contener HTML/JS. Al re-codificar solo se conservan los píxeles.
    """
    if not _HAS_PIL:
        raise ValueError('Validación de imágenes no disponible en el servidor.')
    file.stream.seek(0)
    with Image.open(file.stream) as img:
        img.verify()
    file.stream.seek(0)
    with Image.open(file.stream) as img:
        formato = (img.format or '').upper()
        if formato not in ('PNG', 'JPEG', 'GIF'):
            raise ValueError('Formato de imagen no permitido.')
        if max(img.size) > max_px:
            raise ValueError('La imagen supera el tamaño máximo permitido.')

        ext = destino.rsplit('.', 1)[-1].lower()
        if ext in ('jpg', 'jpeg'):
            img.convert('RGB').save(destino, 'JPEG', quality=88, optimize=True)
        elif ext == 'gif':
            img.save(destino, 'GIF')
        else:
            img.save(destino, 'PNG', optimize=True)


@app.route('/actualizar_foto', methods=['POST'])
def actualizar_foto():
    if 'user_id' not in session:
        return redirect(url_for('index'))
    if 'foto' not in request.files or not request.files['foto'].filename:
        flash('No se seleccionó imagen', 'danger')
        return redirect(url_for('perfil'))
    file = request.files['foto']
    if file and allowed_file(file.filename):
        ext = file.filename.rsplit('.', 1)[1].lower()
        filename = secure_filename(f"user_{session['user_id']}_{datetime.now().strftime('%Y%m%d%H%M%S')}.{ext}")
        destino = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        try:
            _guardar_imagen(file, destino)
        except Exception as e:
            registrar_error(e, contexto='actualizar_foto: imagen invalida')
            flash('La imagen no es válida o supera el tamaño permitido.', 'danger')
            return redirect(url_for('perfil'))
        user = db.session.get(Usuario, session['user_id'])
        user.foto_perfil = filename
        db.session.commit()
        flash('Foto actualizada', 'success')
    return redirect(url_for('perfil'))


@app.route('/configuracion')
def configuracion():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    return _render_configuracion()


def _render_configuracion(nueva_clave=None):
    user = db.session.get(Usuario, session['user_id'])
    unread_count, unread_notifs = get_unread_notifications(session['user_id'])
    cfg = get_configuracion()
    return render_template('configuracion.html', user=user, is_admin=True,
                           unread_count=unread_count, unread_notifs=unread_notifs,
                           config=cfg,
                           slurm_status=get_slurm_status(),
                           slurm_secret_origen=_get_slurm_secret_origen(),
                           nueva_clave=nueva_clave)


@app.route('/configuracion/guardar', methods=['POST'])
def guardar_configuracion():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    cfg = get_configuracion()
    # static/uploads está montado en solo lectura en producción: usamos /tmp.
    logo_dir = app.config['LOGO_FOLDER']

    nombre = request.form.get('nombre_producto', '').strip()
    if nombre:
        cfg.nombre_producto = nombre

    # El botón "Restaurar logo por defecto" envía este campo: al volver al
    # nombre original, inject_configuracion usa static/img automáticamente.
    if request.form.get('logo_default') == '1':
        cfg.logo = 'logo-FNC.png'

    if 'logo' in request.files and request.files['logo'].filename:
        file = request.files['logo']

        if not allowed_file(file.filename):
            flash('Formato de archivo no permitido. Solo se aceptan PNG, JPG, JPEG o GIF.', 'danger')
            return redirect(url_for('configuracion'))

        ext = file.filename.rsplit('.', 1)[1].lower()
        filename = secure_filename(f"logo_producto_{datetime.now().strftime('%Y%m%d%H%M%S')}.{ext}")
        destino = os.path.join(logo_dir, filename)

        try:
            os.makedirs(logo_dir, exist_ok=True)
            # Re-codifica la imagen (valida que no sea HTML/JS con extensión .png)
            # y la escribe directamente en la carpeta temporal.
            _guardar_imagen(file, destino)
            if os.path.getsize(destino) <= 0:
                raise ValueError('El archivo guardado está vacío.')
            cfg.logo = filename
        except Exception as e:
            if os.path.exists(destino):
                try:
                    os.remove(destino)
                except OSError:
                    pass
            print(f"[ERROR LOGO] Falló el guardado: {str(e)}")
            registrar_error(e, contexto='guardar_configuracion: logo invalido')
            flash('No se pudo guardar la imagen. Verifique que sea PNG, JPG o GIF válido.', 'danger')
            return redirect(url_for('configuracion'))

    db.session.commit()
    flash('Configuración actualizada correctamente.', 'success')
    return redirect(url_for('configuracion'))
    
@app.route('/configuracion/guardar-arandu', methods=['POST'])
def guardar_config_arandu():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    cfg = get_configuracion()
    cfg.arandu_host = request.form.get('arandu_host', '').strip() or '192.168.1.9'
    cfg.arandu_user = request.form.get('arandu_user', '').strip() or 'fnoguera'
    nuevo_password = request.form.get('arandu_password', '').strip()
    if nuevo_password:
        cfg.arandu_password = nuevo_password
    db.session.commit()

    flash(f'Configuración de ARANDU actualizada: {cfg.arandu_host}', 'success')
    return redirect(url_for('configuracion'))


@app.route('/configuracion/rotar-clave-slurm', methods=['POST'])
def rotar_clave_slurm():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    nueva = secrets.token_urlsafe(48)
    cfg = get_configuracion()
    cfg.slurm_hmac_secret = nueva
    db.session.commit()

    # La clave se muestra una sola vez en la respuesta; nunca en la cookie.
    flash('Clave HMAC rotada. Copiala AHORA: no se volverá a mostrar.', 'warning')
    return _render_configuracion(nueva_clave=nueva)


@app.route('/configuracion/descartar-clave-slurm', methods=['POST'])
def descartar_clave_slurm():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    flash('Clave oculta. Guardala antes de salir de esta página.', 'info')
    return redirect(url_for('configuracion'))


@app.route('/configuracion/guardar-clave-hmac', methods=['POST'])
def guardar_clave_hmac_manual():
    """Permite fijar manualmente la clave HMAC que ya usa el clúster.

    La clave se guarda en texto plano, igual que en ``rotar_clave_slurm``.
    Para endurecerlo se podría cifrar con Fernet antes de persistirla; no
    forma parte de esta iteración. Nunca se loguea ni se devuelve al cliente.
    """
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    clave = (request.form.get('slurm_hmac_secret') or '').strip()
    if not clave:
        flash('La clave HMAC no puede estar vacía.', 'danger')
        return redirect(url_for('configuracion'))
    if len(clave) < 32:
        flash('La clave HMAC debe tener al menos 32 caracteres.', 'danger')
        return redirect(url_for('configuracion'))

    cfg = get_configuracion()
    if (cfg.slurm_hmac_secret or '') == clave:
        # Evita un commit innecesario y confusión sobre si cambió la clave.
        flash('La clave ingresada es igual a la actual; no se realizaron cambios.', 'info')
        return redirect(url_for('configuracion'))

    cfg.slurm_hmac_secret = clave
    cfg.actualizada = datetime.now()
    db.session.commit()

    # La clave se guarda solo en la BD; nunca en la sesión del navegador.
    flash('Clave HMAC actualizada manualmente.', 'success')
    return redirect(url_for('configuracion'))


@app.route('/api/configuracion/hmac-mask', methods=['GET'])
def api_hmac_mask():
    """Devuelve si hay clave HMAC y su máscara, sin exponer el valor real."""
    if 'user_id' not in session or not session.get('is_admin'):
        return jsonify({'error': 'No autorizado'}), 401

    cfg = get_configuracion()
    tiene = bool(cfg and cfg.slurm_hmac_secret)
    return jsonify({
        'has_value': tiene,
        'masked': '******' if tiene else ''
    })


@app.route('/api/slurm/push', methods=['GET'])
def api_slurm_push_info():
    return jsonify({'endpoint': '/api/slurm/push', 'metodo': 'POST', 'estado': 'ok'})


@app.route('/api/slurm/push', methods=['POST'])
@verify_hmac
def api_slurm_push():
    try:
        payload = request.get_json(force=True, silent=False)
    except Exception:
        return jsonify({'error': 'JSON inválido'}), 400

    if not isinstance(payload, dict):
        return jsonify({'error': 'El payload debe ser un objeto JSON'}), 400

    cluster = str(payload.get('cluster', 'nidtec'))[:64]
    data = payload.get('data')
    if not isinstance(data, dict):
        return jsonify({'error': "Falta la clave 'data'"}), 400

    ip_origen = (request.headers.get('X-Forwarded-For', request.remote_addr or '') or '').split(',')[0].strip()
    bytes_recibidos = len(request.get_data() or b'')

    snap = SlurmSnapshot(cluster=cluster, payload=payload, ip_origen=ip_origen, bytes_recibidos=bytes_recibidos)
    db.session.add(snap)
    db.session.commit()

    return jsonify({'ok': True, 'id': snap.id, 'cluster': cluster}), 200


@app.route('/api/slurm/status', methods=['GET'])
def api_slurm_status():
    if 'user_id' not in session or not session.get('is_admin'):
        return jsonify({'ok': False, 'error': 'no-autorizado'}), 403

    st = get_slurm_status()
    return jsonify({
        'ok': True,
        'last_push': st['last_push'].timestamp() if st['last_push'] else None,
        'segundos_desde_ultimo_push': st['segundos_desde_ultimo_push'],
        'total_recibidos': st['total_recibidos'],
    })


@app.after_request
def no_cache(response):
    if 'user_id' in session:
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return response


@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    return redirect(url_for('index'))


# ── Helpers de conexión SSH a ARANDU / slurmctld ─────────────────────
# Política de llaves: la privada nunca se escribe en el clúster ni en la BD.
# Se genera en memoria y se entrega una sola vez al navegador del investigador.


def _ssh_config_arandu():
    """Devuelve (host, puerto, usuario, password) de la configuración.

    Precedencia consistente: variables de entorno > configuración en BD > defaults.
    Así el despliegue por .env no queda sombreado por valores viejos en BD.
    """
    cfg = get_configuracion()
    host = (
        os.environ.get('ARANDU_HOST')
        or ((cfg.arandu_host or '').strip() if cfg else None)
        or SSH_HOST
        or 'localhost'
    )
    usuario = (
        os.environ.get('ARANDU_USER')
        or ((cfg.arandu_user or '').strip() if cfg else None)
        or SSH_USER
        or ''
    )
    password = (
        os.environ.get('ARANDU_PASSWORD')
        if os.environ.get('ARANDU_PASSWORD') is not None
        else ((cfg.arandu_password or '') if cfg else '')
    )
    if not password:
        password = os.environ.get('SSH_PASSWORD') or ''
    try:
        puerto = int(os.environ.get('ARANDU_SSH_PORT') or (SSH_PORT if SSH_HOST else 0) or 22)
    except (TypeError, ValueError):
        puerto = 22
    return host, puerto, usuario, password


def _puertos_ssh_candidatos(puerto_configurado):
    """Puertos a probar: el configurado y, como respaldo, el estándar 22.

    ARANDU puede exponer su ``sshd`` directamente en 22 o detrás de un túnel
    Docker (p. ej. 3022). Si el puerto configurado acepta TCP pero no habla
    SSH, se reintenta en 22 antes de fallar.
    """
    candidatos = []
    for valor in (puerto_configurado, 22):
        try:
            puerto = int(valor)
        except (TypeError, ValueError):
            continue
        if 0 < puerto < 65536 and puerto not in candidatos:
            candidatos.append(puerto)
    return candidatos


def _error_ssh_reintentable(exc):
    """True si probar otro puerto puede resolver el fallo (transporte/banner).

    Credenciales inválidas o una host key desconocida no mejoran cambiando de
    puerto, así que se propagan tal cual.
    """
    if isinstance(exc, (paramiko.AuthenticationException, paramiko.BadHostKeyException)):
        return False
    texto = str(exc).lower()
    if 'not found in known_hosts' in texto or 'host key' in texto:
        return False
    return isinstance(exc, (paramiko.SSHException, OSError))


def _ssh_conectar(host, puerto, usuario, password):
    """Abre una sesión Paramiko con verificación de host key.

    Intenta el puerto configurado y, si este no responde como SSH (por ejemplo
    porque el ``sshd`` del contenedor está caído y Paramiko devuelve
    "Error reading SSH protocol banner"), reintenta en el puerto 22. El puerto
    realmente usado queda en ``cliente._fnclust_port`` para informarlo al
    usuario en el comando ``ssh`` generado.
    """
    errores = []
    for candidato in _puertos_ssh_candidatos(puerto):
        try:
            cliente = _ssh_connect({
                'host': host,
                'port': candidato,
                'username': usuario,
                'password': password,
                'key_filename': None,
            }, timeout=15)
            cliente._fnclust_port = candidato
            return cliente
        except (paramiko.SSHException, OSError) as exc:
            if not _error_ssh_reintentable(exc):
                raise
            errores.append((candidato, exc))

    detalle = '; '.join(f'puerto {p}: {e}' for p, e in errores)
    intentos = ', '.join(str(p) for p, _ in errores)
    raise RuntimeError(
        f'No se pudo conectar por SSH a {host} (puertos probados: {intentos}). '
        'Verifique que sshd esté activo y que ARANDU_HOST/ARANDU_SSH_PORT sean '
        f'correctos. Detalle: {detalle}'
    ) from errores[-1][1]


def _ssh_ejecutar(cmd, cliente=None, timeout=30):
    """Ejecuta un comando remoto y devuelve ``(codigo, stdout, stderr)``.

    Si ``cliente`` es None se abre (y cierra) una conexión nueva usando la
    configuración ARANDU. Al pasar una sesión existente se evita reconectar
    por cada comando del flujo de regeneración.
    """
    propio = cliente is None
    if propio:
        host, puerto, usuario, password = _ssh_config_arandu()
        cliente = _ssh_conectar(host, puerto, usuario, password)
    try:
        _stdin, stdout, stderr = cliente.exec_command(cmd, timeout=timeout)  # nosec B601 # helper generico; callers validan usuario_unix (re.fullmatch L4666) y construyen comandos con datos acotados; revisar callers de _slurm_comando_remoto si se anaden nuevos
        codigo = stdout.channel.recv_exit_status()
        salida = stdout.read().decode('utf-8', errors='replace')
        error = stderr.read().decode('utf-8', errors='replace')
        return codigo, salida, error
    finally:
        if propio:
            cliente.close()


_USUARIO_UNIX_RE = re.compile(r'^[a-z0-9_-]{1,32}$')


def _validar_usuario_unix(nombre):
    """Valida un nombre de usuario Unix antes de interpolarlo en un comando.

    Acepta solo minúsculas, dígitos, guion y guion bajo (1-32 caracteres).
    Es idempotente y no depende de Flask para poder testearse con pytest.
    """
    if not isinstance(nombre, str) or not _USUARIO_UNIX_RE.fullmatch(nombre):
        raise ValueError(
            'usuario_unix inválido: solo se permiten [a-z0-9_-], 1-32 caracteres'
        )
    return nombre


# ═══════════════════════════════════════════════════════════════════════
#   GESTIÓN DE LLAVES SSH (modelo híbrido, privada nunca en servidor)
# ═══════════════════════════════════════════════════════════════════════
# El estado histórico de la aplicación es ACEPTADA. Se acepta AUTORIZADA como
# alias para no migrar todas las solicitudes existentes ni romper el dashboard.
ESTADOS_AUTORIZADOS_SSH = ('ACEPTADA', 'AUTORIZADA')
TIPOS_LLAVE_PUBLICA_PERMITIDOS = ('ssh-ed25519', 'ssh-rsa')
EVENTOS_SSH = ('KEY_GENERATED', 'KEY_UPLOADED', 'KEY_REVOKED')
MAX_LONGITUD_LLAVE_PUBLICA = 16384


def _solicitud_autorizada_para_ssh(solicitud):
    """Solicitud vigente para acceso SSH (ACEPTADA/AUTORIZADA + acceso_nodos)."""
    return bool(
        solicitud
        and solicitud.estado in ESTADOS_AUTORIZADOS_SSH
        and solicitud.acceso_nodos
    )


def _usuario_unix_de_solicitud(solicitud):
    """Resuelve el usuario Unix canonico de la solicitud sin duplicar criterios."""
    candidato = (solicitud.slurm_unix_user or '').strip()
    if not candidato and solicitud.id_usuario_solicitante:
        investigador = Investigador.query.filter_by(
            id_usuario=solicitud.id_usuario_solicitante
        ).first()
        candidato = (investigador.unix_user if investigador else '').strip()
    if not candidato and solicitud.correo_solicitante:
        investigador = _buscar_investigador_por_correo(solicitud.correo_solicitante)
        candidato = (investigador.unix_user if investigador else '').strip()
    if not candidato:
        nombre = solicitud.nombre_solicitante or (
            solicitud.usuario.nombre_apellido if solicitud.usuario else ''
        )
        candidato = unix_user_desde_nombre(nombre) or account_de_investigador(nombre)
    return _validar_usuario_unix((candidato or '').strip())


def _fecha_expiracion_ssh(solicitud):
    """La vigencia de la llave queda ligada a la de la solicitud.

    Si la solicitud no tiene fecha de finalizacion (BD de desarrollo), se aplica
    un plazo conservador de 30 dias para no dejar llaves sin caducidad.
    """
    fin = solicitud.fecha_finalizacion_estimada
    if fin:
        return datetime.combine(fin, datetime.max.time())
    return datetime.now() + timedelta(days=30)


def _contexto_ssh(solicitud_id, solo_owner=False):
    """Valida sesion, rol y estado de la solicitud para todas las rutas SSH.

    Devuelve ``(ctx, None)`` o ``(None, respuesta_de_error)``.
    """
    user_id = session.get('user_id')
    if not user_id:
        return None, (jsonify({'error': 'No autorizado'}), 401)

    es_admin = bool(session.get('is_admin'))
    solicitud = db.session.get(Solicitud, solicitud_id)
    if solicitud is None:
        return None, (jsonify({'error': 'Solicitud no encontrada'}), 404)

    if solo_owner and es_admin:
        return None, (jsonify({
            'error': 'Los administradores no generan ni descargan llaves privadas. '
                     'Solo pueden auditar, revocar o registrar una llave pública.'
        }), 403)
    if not es_admin and solicitud.id_usuario_solicitante != user_id:
        return None, (jsonify({'error': 'No autorizado sobre esta solicitud'}), 403)
    if not _solicitud_autorizada_para_ssh(solicitud):
        return None, (jsonify({
            'error': 'La solicitud debe estar AUTORIZADA y con acceso a nodos.'
        }), 400)

    try:
        usuario_unix = _usuario_unix_de_solicitud(solicitud)
    except ValueError as exc:
        return None, (jsonify({'error': str(exc)}), 400)

    host, puerto, _ssh_usuario, _ssh_password = _ssh_config_arandu()
    return {
        'user_id': user_id,
        'es_admin': es_admin,
        'solicitud': solicitud,
        'usuario_unix': usuario_unix,
        'host': host,
        'port': puerto,
    }, None


def _claves_activas(solicitud_id=None):
    ahora = datetime.now()
    consulta = ClaveSSH.query.filter(
        ClaveSSH.status == 'ACTIVE',
        db.or_(ClaveSSH.expires_at.is_(None), ClaveSSH.expires_at > ahora)
    )
    if solicitud_id is not None:
        consulta = consulta.filter(ClaveSSH.solicitud_id == solicitud_id)
    return consulta.order_by(ClaveSSH.created_at.desc()).all()


def _claves_activas_del_usuario_unix(usuario_unix, excluir_solicitud=None):
    """Llaves activas de otras solicitudes que comparten el mismo Unix user."""
    resultado = []
    for clave in _claves_activas():
        if excluir_solicitud and clave.solicitud_id == excluir_solicitud.id_solicitud:
            continue
        solicitud = db.session.get(Solicitud, clave.solicitud_id)
        if solicitud is None:
            continue
        try:
            if _usuario_unix_de_solicitud(solicitud) == usuario_unix:
                resultado.append(clave)
        except ValueError:
            continue
    return resultado


def _clave_activa(solicitud_id):
    claves = _claves_activas(solicitud_id)
    return claves[0] if claves else None


def _serializar_clave(clave):
    if clave is None:
        return None
    ahora = datetime.now()
    vencida = bool(clave.expires_at and clave.expires_at <= ahora)
    return {
        'id': clave.id,
        'fingerprint': clave.fingerprint,
        'public_key': clave.public_key,
        'status': 'EXPIRED' if vencida else clave.status,
        'created_at': clave.created_at.isoformat() if clave.created_at else None,
        'expires_at': clave.expires_at.isoformat() if clave.expires_at else None,
        'vigente': not vencida and clave.status == 'ACTIVE',
    }


def _blob_desde_linea_publica(linea):
    """Extrae el blob SSH (base64) de una línea pública normalizada."""
    partes = ' '.join((linea or '').strip().split()).split(' ')
    if len(partes) < 2 or partes[0] not in TIPOS_LLAVE_PUBLICA_PERMITIDOS:
        raise ValueError(
            'Formato inválido: se espera ssh-ed25519 AAAA... o ssh-rsa AAAA...'
        )
    try:
        return base64.b64decode(partes[1], validate=True)
    except Exception:
        raise ValueError('La parte base64 de la llave pública no es válida')


def _fingerprint_desde_linea(linea):
    """Huella SHA256 en formato OpenSSH (SHA256:base64sinpadding)."""
    blob = _blob_desde_linea_publica(linea)
    return 'SHA256:' + base64.b64encode(
        hashlib.sha256(blob).digest()
    ).decode('ascii').rstrip('=')


def _validar_llave_publica(texto):
    """Valida y normaliza una llave pública pegada por el usuario o el admin."""
    if not isinstance(texto, str):
        raise ValueError('La llave pública debe ser texto')
    if len(texto) > MAX_LONGITUD_LLAVE_PUBLICA:
        raise ValueError('La llave pública es demasiado larga')
    if '\n' in texto or '\r' in texto or any(ord(c) < 32 for c in texto):
        raise ValueError('La llave pública debe ocupar una sola línea')
    linea = ' '.join(texto.strip().split())
    partes = linea.split(' ')
    if len(partes) < 2 or partes[0] not in TIPOS_LLAVE_PUBLICA_PERMITIDOS:
        raise ValueError(
            'Formato inválido: se espera ssh-ed25519 AAAA... o ssh-rsa AAAA...'
        )
    _blob_desde_linea_publica(linea)

    from cryptography.hazmat.primitives.serialization import load_ssh_public_key
    try:
        load_ssh_public_key(f'{partes[0]} {partes[1]}'.encode('ascii'))
    except Exception:
        raise ValueError('La llave pública no es una llave SSH válida')

    comentario = ' '.join(partes[2:])[:200]
    canonica = f'{partes[0]} {partes[1]}'
    if comentario:
        canonica += f' {comentario}'
    return canonica, _fingerprint_desde_linea(canonica)


def _generar_par_ed25519():
    """Genera el par en memoria. La privada jamás se escribe en disco."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    privada = Ed25519PrivateKey.generate()
    privada_pem = privada.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ).decode('ascii')
    publica = privada.public_key().public_bytes(
        serialization.Encoding.OpenSSH,
        serialization.PublicFormat.OpenSSH,
    ).decode('ascii')
    return privada_pem, publica, _fingerprint_desde_linea(publica)


def _ruta_ssh_de(usuario_unix):
    _validar_usuario_unix(usuario_unix)
    return f'/home/{usuario_unix}/.ssh'


def _ssh_ejecutar_admin(cmd, cliente, usuario_admin, password_admin='', timeout=30):
    """Ejecuta un comando privilegiado. Si no es root, usa sudo -S."""
    if usuario_admin == 'root':
        return _ssh_ejecutar(cmd, cliente, timeout=timeout)
    final = "sudo -S -p '' bash -c " + shlex.quote(cmd)
    stdin, stdout, stderr = cliente.exec_command(final, timeout=timeout)  # nosec B601
    if password_admin:
        stdin.write(password_admin + '\n')
        stdin.flush()
    codigo = stdout.channel.recv_exit_status()
    salida = stdout.read().decode('utf-8', errors='replace')
    error = stderr.read().decode('utf-8', errors='replace')
    if error:
        ruido = f"[sudo] password for {usuario_admin}:"
        error = '\n'.join(ln for ln in error.splitlines() if ln.strip() and ln.strip() != ruido).strip()
    return codigo, salida, error


def _preparar_cuenta_unix(usuario_unix):
    """Garantiza usuario, directorio .ssh y ausencia de privadas legacy."""
    host, puerto, usuario_admin, password_admin = _ssh_config_arandu()
    if not usuario_admin or not password_admin:
        raise RuntimeError('ARANDU no está configurado (faltan usuario/password)')
    ssh_dir = _ruta_ssh_de(usuario_unix)
    cliente = _ssh_conectar(host, puerto, usuario_admin, password_admin)
    puerto_real = getattr(cliente, '_fnclust_port', puerto)
    try:
        comandos = (
            f'id {usuario_unix} >/dev/null 2>&1 || '
            f'useradd -m -s /bin/bash {usuario_unix}',
            f'mkdir -p {ssh_dir}',
            f'chown -R {usuario_unix}:{usuario_unix} {ssh_dir}',
            f'chmod 700 {ssh_dir}',
            # Los flujos antiguos dejaban id_rsa en el servidor. Política actual:
            # ninguna clave privada permanece en el clúster.
            f'rm -f {ssh_dir}/id_rsa {ssh_dir}/id_ed25519',
        )
        for comando in comandos:  # nosec B601 # usuario_unix validado por _ruta_ssh_de
            codigo, salida, error = _ssh_ejecutar_admin(
                comando, cliente, usuario_admin, password_admin
            )
            if codigo != 0:
                raise RuntimeError(
                    f'Error preparando cuenta Unix ({comando}): {(error or salida).strip()}'
                )
    finally:
        cliente.close()
    return host, puerto_real


def _leer_authorized_keys(usuario_unix):
    """Devuelve las líneas actuales de authorized_keys (sin tocar nada)."""
    host, puerto, usuario_admin, password_admin = _ssh_config_arandu()
    ssh_dir = _ruta_ssh_de(usuario_unix)
    cliente = _ssh_conectar(host, puerto, usuario_admin, password_admin)
    try:
        codigo, salida, error = _ssh_ejecutar(
            f'cat {ssh_dir}/authorized_keys 2>/dev/null || true', cliente  # nosec B601
        )
        if codigo != 0:
            raise RuntimeError(f'No se pudo leer authorized_keys: {error.strip()}')
        return [linea.strip() for linea in salida.splitlines() if linea.strip()]
    finally:
        cliente.close()


def _escribir_authorized_keys(usuario_unix, lineas):
    """Reemplaza authorized_keys por las líneas dadas, sin shells interpolados."""
    host, puerto, usuario_admin, password_admin = _ssh_config_arandu()
    ssh_dir = _ruta_ssh_de(usuario_unix)
    contenido = '\n'.join(lineas)
    if contenido:
        contenido += '\n'
    cliente = _ssh_conectar(host, puerto, usuario_admin, password_admin)
    try:
        # La ruta está construida solo con usuario_unix validado; el contenido se
        # envía por stdin, así que un comentario malicioso nunca llega al shell.
        if usuario_admin == 'root':
            stdin, stdout, stderr = cliente.exec_command(
                f'cat > {ssh_dir}/authorized_keys'  # nosec B601
            )
            stdin.write(contenido.encode('utf-8'))
            stdin.channel.shutdown_write()
            if stdout.channel.recv_exit_status() != 0:
                raise RuntimeError(
                    f'No se pudo escribir authorized_keys: '
                    f'{stderr.read().decode("utf-8", errors="replace").strip()}'
                )
            _ssh_ejecutar(
                f'chown {usuario_unix}:{usuario_unix} {ssh_dir}/authorized_keys && '
                f'chmod 600 {ssh_dir}/authorized_keys',  # nosec B601
                cliente
            )
        else:
            # Sin root: escribir a /tmp y mover con sudo -S
            tmp = f'/tmp/fnclust_ak_{usuario_unix}'
            stdin, stdout, stderr = cliente.exec_command(f'cat > {tmp}')  # nosec B601
            stdin.write(contenido.encode('utf-8'))
            stdin.channel.shutdown_write()
            if stdout.channel.recv_exit_status() != 0:
                raise RuntimeError(
                    f'No se pudo escribir authorized_keys temporal: '
                    f'{stderr.read().decode("utf-8", errors="replace").strip()}'
                )
            codigo, _, error = _ssh_ejecutar_admin(
                f'mv {tmp} {ssh_dir}/authorized_keys && '
                f'chown {usuario_unix}:{usuario_unix} {ssh_dir}/authorized_keys && '
                f'chmod 600 {ssh_dir}/authorized_keys',
                cliente, usuario_admin, password_admin
            )
            if codigo != 0:
                raise RuntimeError(f'No se pudo instalar authorized_keys: {error.strip()}')
    finally:
        cliente.close()


def _lineas_autorizadas(usuario_unix, solicitud, public_key=None):
    """Estado estricto de authorized_keys para el usuario Unix.

    Solo se conservan llaves activas registradas en BD de OTRAS solicitudes del
    mismo usuario Unix y, si aplica, la nueva llave. Así se invalidan también
    llaves legacy (RSA) que nunca fueron registradas en la tabla claves_ssh.
    """
    conservadas = _claves_activas_del_usuario_unix(
        usuario_unix, excluir_solicitud=solicitud
    )
    finales = []
    vistos = set()
    for clave in conservadas:
        if clave.public_key and clave.public_key not in vistos:
            finales.append(clave.public_key)
            vistos.add(clave.public_key)
    if public_key and public_key not in vistos:
        finales.append(public_key)
    return finales


def _sincronizar_clave(solicitud, usuario_unix, public_key, claves_a_revocar=()):
    """Aplica el estado deseado de authorized_keys en el nodo asignado."""
    _preparar_cuenta_unix(usuario_unix)
    finales = _lineas_autorizadas(usuario_unix, solicitud, public_key)
    _escribir_authorized_keys(usuario_unix, finales)
    host, puerto, _, _ = _ssh_config_arandu()
    return host, puerto


def _revocar_clave_en_cluster(usuario_unix, claves, solicitud=None):
    """Elimina TODAS las llaves de la solicitud (incluidas las legacy)."""
    if not claves:
        return
    if solicitud is None:
        solicitud = db.session.get(Solicitud, claves[0].solicitud_id)
    _preparar_cuenta_unix(usuario_unix)
    finales = _lineas_autorizadas(usuario_unix, solicitud)
    _escribir_authorized_keys(usuario_unix, finales)


def _registrar_evento_ssh(evento, solicitud, user_id, fingerprint=None,
                          detalle=None):
    """Auditoría en BD + log estructurado + historial de la solicitud."""
    if evento not in EVENTOS_SSH:
        raise ValueError(f'Evento SSH desconocido: {evento}')
    ip = request.remote_addr if has_request_context() else None
    db.session.add(AuditoriaSSH(
        evento=evento,
        solicitud_id=solicitud.id_solicitud,
        user_id=user_id,
        fingerprint=fingerprint,
        detalle=detalle,
        ip_origen=ip,
    ))
    app.logger.info('SSH_AUDIT %s', json.dumps({
        'evento': evento,
        'solicitud_id': solicitud.id_solicitud,
        'user_id': user_id,
        'fingerprint': fingerprint,
        'detalle': detalle,
        'ip': ip,
    }, ensure_ascii=False, default=str))
    registrar_historial(
        id_solicitud=solicitud.id_solicitud,
        estado_anterior=solicitud.estado,
        estado_nuevo=solicitud.estado,
        id_usuario=user_id,
        observacion=f'[SSH][{evento}] {detalle or ""} fp={fingerprint or "-"}'.strip(),
    )


@app.route('/api/ssh/keys/<int:id_solicitud>', methods=['GET'])
def api_ssh_estado(id_solicitud):
    """Estado de la llave + auditoría (USUARIO dueño o ADMIN)."""
    ctx, error = _contexto_ssh(id_solicitud)
    if error:
        return error
    solicitud = ctx['solicitud']
    eventos = AuditoriaSSH.query.filter_by(
        solicitud_id=solicitud.id_solicitud
    ).order_by(AuditoriaSSH.fecha.desc()).limit(20).all()
    ultima = ClaveSSH.query.filter_by(
        solicitud_id=solicitud.id_solicitud
    ).order_by(ClaveSSH.created_at.desc(), ClaveSSH.id.desc()).first()
    return jsonify({
        'success': True,
        'es_admin': ctx['es_admin'],
        'puede_generar': not ctx['es_admin'],
        'solicitud': {
            'id': solicitud.id_solicitud,
            'proyecto': solicitud.nombre_proyecto,
            'estado': solicitud.estado,
        },
        'usuario': ctx['usuario_unix'],
        'host': ctx['host'],
        'port': ctx['port'],
        'clave': _serializar_clave(_clave_activa(solicitud.id_solicitud)),
        'ultima_clave': _serializar_clave(ultima),
        'eventos': [{
            'evento': e.evento,
            'fecha': e.fecha.isoformat() if e.fecha else None,
            'fingerprint': e.fingerprint,
            'detalle': e.detalle,
        } for e in eventos],
    })


@app.route('/api/ssh/keys/generate/<int:id_solicitud>', methods=['POST'])
def api_ssh_generar(id_solicitud):
    """Genera ed25519 en memoria; entrega la privada SOLO en esta respuesta.

    RBAC: únicamente el USUARIO dueño de la solicitud. Un ADMIN recibe 403.
    """
    ctx, error = _contexto_ssh(id_solicitud, solo_owner=True)
    if error:
        return error

    solicitud = ctx['solicitud']
    usuario_unix = ctx['usuario_unix']
    clave_creada = None
    publica_sync = None
    anteriores = []
    try:
        anteriores = _claves_activas(solicitud.id_solicitud)
        if anteriores:
            _revocar_clave_en_cluster(usuario_unix, anteriores, solicitud)

        privada, publica, huella = _generar_par_ed25519()
        publica = f'{publica} fnclust-{usuario_unix}-{solicitud.id_solicitud}'
        huella = _fingerprint_desde_linea(publica)
        publica_sync = publica

        host, puerto = _sincronizar_clave(
            solicitud, usuario_unix, publica, claves_a_revocar=anteriores
        )

        for anterior in anteriores:
            anterior.status = 'REVOKED'
            _registrar_evento_ssh(
                'KEY_REVOKED', solicitud, ctx['user_id'], anterior.fingerprint,
                'Revocada al regenerar el par de llaves'
            )

        clave_creada = ClaveSSH(
            user_id=ctx['user_id'],
            solicitud_id=solicitud.id_solicitud,
            public_key=publica,
            fingerprint=huella,
            expires_at=_fecha_expiracion_ssh(solicitud),
        )
        db.session.add(clave_creada)
        _registrar_evento_ssh(
            'KEY_GENERATED', solicitud, ctx['user_id'], huella,
            'Par ed25519 generado en memoria; privada entregada una sola vez'
        )
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        registrar_error(exc, contexto=f'api_ssh_generar: solicitud {id_solicitud}')
        # Mejor esfuerzo: dejar el clúster como estaba si falló la BD.
        try:
            if publica_sync:
                _sincronizar_clave(
                    solicitud,
                    usuario_unix,
                    anteriores[0].public_key if anteriores else None,
                    claves_a_revocar=[],
                )
        except Exception:
            pass
        return jsonify({'error': f'No se pudo generar la llave SSH: {exc}'}), 500

    nombre_archivo = f'id_ed25519_{usuario_unix}'
    return jsonify({
        'success': True,
        'usuario': usuario_unix,
        'host': host,
        'port': puerto,
        'fingerprint': huella,
        'filename': nombre_archivo,
        'private_key': privada,
        'clave': _serializar_clave(clave_creada),
        'chmod_command': f'chmod 600 {nombre_archivo}',
        'ssh_command': (
            f'ssh -i {nombre_archivo} {usuario_unix}@{host} -p {puerto}'
        ),
        'advertencia': 'Esta llave privada no se volverá a mostrar ni a descargar.',
    })


@app.route('/api/ssh/keys/upload/<int:id_solicitud>', methods=['POST'])
def api_ssh_cargar(id_solicitud):
    """Registra una pública propia (USUARIO dueño o ADMIN en soporte)."""
    ctx, error = _contexto_ssh(id_solicitud)
    if error:
        return error

    datos = request.get_json(silent=True) or {}
    try:
        publica, huella = _validar_llave_publica(datos.get('public_key'))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    solicitud = ctx['solicitud']
    usuario_unix = ctx['usuario_unix']
    try:
        anteriores = _claves_activas(solicitud.id_solicitud)
        host, puerto = _sincronizar_clave(
            solicitud, usuario_unix, publica, claves_a_revocar=anteriores
        )
        for anterior in anteriores:
            anterior.status = 'REVOKED'
            _registrar_evento_ssh(
                'KEY_REVOKED', solicitud, ctx['user_id'], anterior.fingerprint,
                'Revocada al registrar una llave pública propia'
            )
        clave = ClaveSSH(
            user_id=ctx['user_id'],
            solicitud_id=solicitud.id_solicitud,
            public_key=publica,
            fingerprint=huella,
            expires_at=_fecha_expiracion_ssh(solicitud),
        )
        db.session.add(clave)
        _registrar_evento_ssh(
            'KEY_UPLOADED', solicitud, ctx['user_id'], huella,
            'Llave pública registrada manualmente'
        )
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        registrar_error(exc, contexto=f'api_ssh_cargar: solicitud {id_solicitud}')
        return jsonify({'error': f'No se pudo registrar la llave pública: {exc}'}), 500

    return jsonify({
        'success': True,
        'clave': _serializar_clave(clave),
        'usuario': usuario_unix,
        'host': host,
        'port': puerto,
    })


@app.route('/api/ssh/keys/revoke/<int:id_solicitud>', methods=['POST'])
def api_ssh_revocar(id_solicitud):
    """Revoca el acceso SSH (ADMIN o USUARIO dueño). Nunca devuelve privadas."""
    ctx, error = _contexto_ssh(id_solicitud)
    if error:
        return error

    solicitud = ctx['solicitud']
    activas = _claves_activas(solicitud.id_solicitud)
    if not activas:
        return jsonify({'error': 'La solicitud no tiene una llave activa.'}), 404

    try:
        _revocar_clave_en_cluster(ctx['usuario_unix'], activas, solicitud)
        for clave in activas:
            clave.status = 'REVOKED'
            _registrar_evento_ssh(
                'KEY_REVOKED', solicitud, ctx['user_id'], clave.fingerprint,
                'Acceso SSH revocado desde el panel de control'
            )
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        registrar_error(exc, contexto=f'api_ssh_revocar: solicitud {id_solicitud}')
        return jsonify({'error': f'No se pudo revocar la llave SSH: {exc}'}), 500

    return jsonify({
        'success': True,
        'mensaje': 'Acceso SSH revocado. La llave anterior dejó de funcionar.',
        'revocadas': len(activas),
    })


# Rutas históricas: se conservan como alias para clientes con caché antigua.
# El bloqueo a administradores se aplica en _contexto_ssh(solo_owner=True).
@app.route('/admin/generar-llaves/<int:id_solicitud>', methods=['POST'])
def generar_llaves_investigador(id_solicitud):
    return api_ssh_generar(id_solicitud)


@app.route('/admin/regenerar-llaves/<int:id_solicitud>', methods=['POST'])
def regenerar_llaves_investigador(id_solicitud):
    return api_ssh_generar(id_solicitud)


# ── Terminal WebSocket Handlers ──────────────────────────────────────

def _pty_read_loop(sid, master_fd, pid):
    try:
        while True:
            r, _, _ = select.select([master_fd], [], [], 0.1)
            if r:
                try:
                    out = os.read(master_fd, 4096)
                except OSError:
                    break
                if not out:
                    break
                socketio.emit('terminal:output', {'data': out.decode('utf-8', errors='replace')}, to=sid)
    except Exception as e:
        registrar_error(e, contexto='_pty_read_loop')
    finally:
        _cleanup_terminal(sid)

def _cleanup_terminal(sid):
    with _active_terminals_lock:
        entry = _active_terminals.pop(sid, None)
    if entry:
        mfd, pid = entry['master_fd'], entry['pid']
        try:
            # En Windows no existe SIGKILL; se usa SIGTERM como fallback.
            os.kill(pid, getattr(signal, 'SIGKILL', signal.SIGTERM))
        except Exception:
            pass
        try:
            os.close(mfd)
        except Exception:
            pass
        try:
            os.waitpid(pid, 0)
        except Exception:
            pass

@socketio.on('connect')
def ws_connect():
    if 'user_id' not in session or not session.get('is_admin'):
        return False

@socketio.on('terminal:start')
def ws_terminal_start(data):
    if not _HAS_PTY:
        emit('terminal:output', {'data': 'Error: PTY no disponible (solo Linux)\n'})
        return

    sid = request.sid
    _cleanup_terminal(sid)

    try:
        cols = max(10, min(200, int(data.get('cols', 80))))
        rows = max(5,  min(100, int(data.get('rows', 24))))
    except (ValueError, TypeError):
        cols, rows = 80, 24

    try:
        mfd, sfd = pty.openpty()
        try:
            fcntl.ioctl(mfd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))
        except Exception:
            pass
        pid = os.fork()
        if pid == 0:
            os.close(mfd)
            os.setsid()
            for fd in (0, 1, 2):
                os.dup2(sfd, fd)
            if sfd > 2:
                os.close(sfd)
            try:
                os.chdir(os.environ.get('HOME', '/root'))
            except Exception:
                pass
            # Rutas absolutas: bajo systemd el PATH puede no incluir /usr/bin.
            docker_bin = next(
                (p for p in ('/usr/bin/docker', '/usr/local/bin/docker', '/bin/docker')
                 if os.path.exists(p)),
                'docker',
            )
            os.execve(docker_bin,
                      [docker_bin, 'exec', '-i', 'slurmctld', 'bash'],
                      os.environ)  # nosec B606 # docker_bin de allowlist de rutas del sistema; argv fijo; ejecucion en hijo post-fork; WS solo admin

        os.close(sfd)
        with _active_terminals_lock:
            _active_terminals[sid] = {'master_fd': mfd, 'pid': pid}
        t = threading.Thread(target=_pty_read_loop, args=(sid, mfd, pid), daemon=True)
        with _active_terminals_lock:
            _active_terminals[sid]['thread'] = t
        t.start()
        emit('terminal:started', {'ok': True})
    except Exception as e:
        registrar_error(e, contexto='terminal:start')
        emit('terminal:output', {'data': 'Error al iniciar la terminal. Revisá la configuración del servidor.\n'})

@socketio.on('terminal:input')
def ws_terminal_input(data):
    sid = request.sid
    with _active_terminals_lock:
        entry = _active_terminals.get(sid)
    if entry:
        try:
            os.write(entry['master_fd'], data['data'].encode())
        except Exception:
            _cleanup_terminal(sid)

@socketio.on('terminal:resize')
def ws_terminal_resize(data):
    sid = request.sid
    with _active_terminals_lock:
        entry = _active_terminals.get(sid)
    if entry:
        try:
            c = max(10, min(200, int(data.get('cols', 80))))
            r = max(5,  min(100, int(data.get('rows', 24))))
            fcntl.ioctl(entry['master_fd'], termios.TIOCSWINSZ, struct.pack('HHHH', r, c, 0, 0))
        except Exception:
            pass

@socketio.on('disconnect')
def ws_disconnect():
    _cleanup_terminal(request.sid)


from werkzeug.exceptions import HTTPException


@app.before_request
def _bloquear_debugger():
    """El depurador de Werkzeug nunca debe ser accesible por HTTP."""
    if request.path.startswith('/console'):
        abort(404)


@app.errorhandler(Exception)
def _manejar_error_global(e):
    if isinstance(e, HTTPException):
        return e
    registro = registrar_error(e, contexto='Peticion HTTP no manejada')
    if request.path.startswith('/api/'):
        return jsonify({'error': 'Error interno del servidor'}), 500
    return render_template(
        'error.html', registro=None, codigo=500,
        mensaje='Ocurrió un error interno. El equipo técnico fue notificado.'
    ), 500


@app.errorhandler(413)
def _archivo_demasiado_grande(e):
    flash('El archivo supera el tamaño máximo permitido (5 MB).', 'danger')
    return redirect(request.referrer or url_for('index'))


@app.errorhandler(404)
def _manejar_error_404(e):
    if request.path.startswith('/api/'):
        return jsonify({'error': 'Recurso no encontrado'}), 404
    return render_template('error.html', registro=None, codigo=404, mensaje='Página no encontrada'), 404


@app.route('/admin/errores')
def admin_errores():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    limite = request.args.get('limite', 200, type=int)
    limite = max(1, min(limite, 1000))
    registros = leer_errores(limit=limite)
    resumen = resumen_por_ubicacion()
    unread_count, unread_notifs = get_unread_notifications(session.get('user_id'))
    return render_template(
        'admin_errores.html',
        registros=registros,
        resumen=resumen,
        limite=limite,
        unread_count=unread_count,
        unread_notifs=unread_notifs,
    )


@app.route('/admin/errores/limpiar', methods=['POST'])
def admin_errores_limpiar():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))
    if limpiar_errores():
        flash('Registro de errores vaciado.', 'success')
    else:
        flash('No se pudo vaciar el registro de errores.', 'danger')
    return redirect(url_for('admin_errores'))


COLUMNAS_CSV_SOLICITUDES = [
    'nombre_solicitante', 'correo_solicitante', 'facultad', 'carrera',
    'nombre_proyecto', 'asignatura_modulo', 'profesor_tutor',
    'software_requerido', 'fecha_inicio', 'fecha_finalizacion_estimada',
    'fecha_solicitud', 'estado', 'observaciones', 'acceso_nodos',
    'maquina_virtual', 'autorizado_por', 'detalles_mv',
    # Opcionales: permiten controlar el aprovisionamiento Slurm sin tocar
    # el código. Si se omiten se infieren de sinfo y de la configuración.
    'requiere_acceso_cluster', 'rol_solicitante', 'slurm_particion',
    'slurm_cpu', 'slurm_gpu', 'slurm_maxwall', 'slurm_fairshare',
    'slurm_usuario_unix',
]

_CSV_COLUMNAS_OBLIGATORIAS = {
    'nombre_proyecto', 'nombre_solicitante', 'correo_solicitante',
    'fecha_inicio', 'fecha_finalizacion_estimada',
}
_CSV_ESTADOS = {
    'PENDIENTE': 'PENDIENTE',
    'ACEPTADA': 'ACEPTADA',
    'APROBADA': 'ACEPTADA',
    'RECHAZADA': 'RECHAZADA',
    'FINALIZADO': 'FINALIZADO',
    'FINALIZADA': 'FINALIZADO',
}
_CSV_MAX_BYTES = 5 * 1024 * 1024


def _csv_fecha(valor, obligatoria=True):
    """Parsea AAAA-MM-DD, ISO datetime o DD/MM/AAAA.

    Algunas exportaciones (y este CSV) serializan ``fecha_solicitud`` como
    ``AAAA-MM-DDTHH:MM:SS``; ``fromisoformat`` también cubre ese caso.
    """
    texto = (valor or '').strip()
    if not texto:
        if obligatoria:
            raise ValueError('la fecha es obligatoria')
        return None
    try:
        return datetime.fromisoformat(texto.replace('Z', '+00:00')).date()
    except ValueError:
        pass
    for formato in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y'):
        try:
            return datetime.strptime(texto, formato).date()
        except ValueError:
            continue
    raise ValueError(f'fecha "{texto}" no válida (use AAAA-MM-DD o DD/MM/AAAA)')


def _csv_booleano(valor):
    texto = (valor or '').strip().lower()
    if texto in ('', 'no', 'n', 'false', 'falso', '0'):
        return False
    if texto in ('sí', 'si', 's', 'true', 'verdadero', 'yes', 'y', '1'):
        return True
    raise ValueError(f'booleano "{valor}" no válido (use SÍ/NO o TRUE/FALSE)')


def _csv_entero(valor, columna, defecto=None):
    texto = (valor or '').strip()
    if not texto:
        return defecto
    try:
        numero = int(texto)
    except (TypeError, ValueError):
        raise ValueError(f'{columna} debe ser un número entero')
    if numero < 0:
        raise ValueError(f'{columna} no puede ser negativo')
    return numero


def _csv_maxwall(valor):
    texto = (valor or '').strip()
    if not texto:
        return None
    if not re.fullmatch(
        r'\d+(?:-\d{1,2}(?::\d{1,2}){0,2})?|\d+(?::\d{1,2}){1,2}', texto
    ):
        raise ValueError(f'{texto} no es un MaxWall válido (ej. 07-00:00:00)')
    return texto


def _csv_estado(valor):
    texto = (valor or '').strip().upper()
    if not texto:
        return 'PENDIENTE'
    if texto in _CSV_ESTADOS:
        return _CSV_ESTADOS[texto]
    raise ValueError(
        f'estado "{valor}" no válido '
        '(PENDIENTE, ACEPTADA, RECHAZADA o FINALIZADO)'
    )


@app.route('/cargar-csv', methods=['GET', 'POST'])
def cargar_csv():
    """Importa solicitudes desde el CSV generado por /exportar-csv."""
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    usuario_importador = db.session.get(Usuario, session['user_id'])
    if usuario_importador is None:
        flash('No se pudo identificar al usuario de la sesión.', 'danger')
        return redirect(url_for('index'))

    unread_count, unread_notifs = get_unread_notifications(session.get('user_id'))
    resultado = {
        'insertadas': 0, 'omitidas': 0, 'errores': [], 'advertencias': [],
        'slurm_creados': 0, 'slurm_fallidos': 0,
    }
    crear_slurm = _booleano_formulario(
        request.form.get('crear_slurm'), defecto=True
    ) if request.method == 'POST' else False
    particiones = []

    if request.method == 'POST':
        archivo = request.files.get('csv_file')
        if archivo is None or not (archivo.filename or '').strip():
            resultado['errores'].append('Seleccione un archivo CSV.')
        elif not archivo.filename.lower().endswith('.csv'):
            resultado['errores'].append('El archivo debe tener extensión .csv.')
        else:
            try:
                crudo = archivo.read(_CSV_MAX_BYTES + 1)
                if len(crudo) > _CSV_MAX_BYTES:
                    raise ValueError('el archivo supera el límite de 5 MB')
                try:
                    texto = crudo.decode('utf-8-sig')
                except UnicodeDecodeError:
                    texto = crudo.decode('cp1252')

                lector = csv.DictReader(io.StringIO(texto))
                encabezados = {
                    (cabecera or '').strip().lower()
                    for cabecera in (lector.fieldnames or [])
                }
                faltan = sorted(_CSV_COLUMNAS_OBLIGATORIAS - encabezados)
                if faltan:
                    raise ValueError(
                        'faltan columnas obligatorias: ' + ', '.join(faltan)
                    )

                if crear_slurm:
                    particiones = _slurm_particiones_en_vivo()
                    if not particiones:
                        detalle = (_slurm_particiones_last_error or '').strip()
                        msg = (
                            'No se detectaron particiones con sinfo; se usarán '
                            'los valores por defecto de la configuración.'
                        )
                        if detalle:
                            msg += f' Detalle: {detalle[:300]}'
                        resultado['advertencias'].append(msg)

                claves_existentes = {
                    (
                        (s.nombre_proyecto or '').strip().lower(),
                        (s.correo_solicitante or '').strip().lower(),
                        s.fecha_inicio,
                    )
                    for s in Solicitud.query.all()
                }
                nuevas = []
                opciones_slurm = []

                for numero, fila in enumerate(lector, start=2):
                    if not isinstance(fila, dict):
                        continue
                    fila = {
                        (clave or '').strip().lower(): valor.strip()
                        if isinstance(valor, str) else valor
                        for clave, valor in fila.items() if clave
                    }
                    if not any(str(v or '').strip() for v in fila.values()):
                        continue

                    try:
                        solicitud = None
                        nombre_proyecto = (fila.get('nombre_proyecto') or '').strip()
                        if not nombre_proyecto:
                            raise ValueError('falta nombre_proyecto')

                        correo = (fila.get('correo_solicitante') or '').strip()
                        if not correo:
                            correo = usuario_importador.correo_electronico
                        correo_norm = correo.lower()

                        usuario = next(
                            (u for u in Usuario.query.all()
                             if (u.correo_electronico or '').strip().lower() == correo_norm),
                            None,
                        )
                        id_solicitante = (
                            usuario.id_usuario if usuario
                            else usuario_importador.id_usuario
                        )
                        nombre_solicitante = (
                            (fila.get('nombre_solicitante') or '').strip()
                            or (usuario.nombre_apellido if usuario
                                else usuario_importador.nombre_apellido)
                        )
                        correo = (usuario.correo_electronico if usuario else correo)

                        fecha_inicio = _csv_fecha(fila.get('fecha_inicio'))
                        fecha_fin = _csv_fecha(fila.get('fecha_finalizacion_estimada'))
                        fecha_solicitud = (
                            _csv_fecha(fila.get('fecha_solicitud'), obligatoria=False)
                            or datetime.now().date()
                        )
                        if fecha_fin < fecha_inicio:
                            raise ValueError(
                                'fecha_finalizacion_estimada es anterior a fecha_inicio'
                            )

                        clave = (nombre_proyecto.lower(), correo_norm, fecha_inicio)
                        if clave in claves_existentes:
                            resultado['omitidas'] += 1
                            continue
                        claves_existentes.add(clave)

                        estado = _csv_estado(fila.get('estado'))
                        acceso_nodos = _csv_booleano(fila.get('acceso_nodos'))
                        maquina_virtual = _csv_booleano(fila.get('maquina_virtual'))
                        solicitud = Solicitud(
                            id_usuario_solicitante=id_solicitante,
                            facultad=fila.get('facultad') or None,
                            carrera=fila.get('carrera') or None,
                            nombre_proyecto=nombre_proyecto,
                            asignatura_modulo=fila.get('asignatura_modulo') or None,
                            profesor_tutor=fila.get('profesor_tutor') or None,
                            software_requerido=fila.get('software_requerido') or None,
                            fecha_inicio=fecha_inicio,
                            fecha_finalizacion_estimada=fecha_fin,
                            observaciones=fila.get('observaciones') or None,
                            fecha_solicitud=fecha_solicitud,
                            nombre_solicitante=nombre_solicitante,
                            correo_solicitante=correo,
                            estado=estado,
                            acceso_nodos=acceso_nodos,
                            maquina_virtual=maquina_virtual,
                            detalles_mv=fila.get('detalles_mv') or None,
                            autorizado_por=fila.get('autorizado_por') or None,
                        )
                        nuevas.append(solicitud)

                        # Por compatibilidad con CSV antiguos, el acceso al
                        # clúster se infiere de acceso_nodos si no viene la
                        # columna explícita.
                        requiere_acceso = acceso_nodos
                        if str(fila.get('requiere_acceso_cluster') or '').strip():
                            requiere_acceso = _csv_booleano(
                                fila.get('requiere_acceso_cluster')
                            )
                        opciones_slurm.append({
                            'numero': numero,
                            'solicitud': solicitud,
                            'nombre_investigador': nombre_solicitante,
                            'correo_investigador': correo,
                            'institucion': (fila.get('facultad') or '').strip() or None,
                            'rol': _rol_desde_formulario(fila.get('rol_solicitante')),
                            'requiere_acceso': requiere_acceso,
                            'particion': (fila.get('slurm_particion') or '').strip(),
                            'cpu_limit': _csv_entero(fila.get('slurm_cpu'), 'slurm_cpu'),
                            'gpu_limit': _csv_entero(fila.get('slurm_gpu'), 'slurm_gpu'),
                            'maxwall': _csv_maxwall(fila.get('slurm_maxwall')),
                            'fairshare': _csv_entero(
                                fila.get('slurm_fairshare'), 'slurm_fairshare'
                            ),
                            'unix_user_forzado': (
                                fila.get('slurm_usuario_unix') or ''
                            ).strip(),
                        })
                    except ValueError as e:
                        resultado['errores'].append(f'Fila {numero}: {e}')
                        # Si el error ocurrió después de append, se descarta.
                        if nuevas and nuevas[-1] is solicitud:
                            nuevas.pop()
                            opciones_slurm.pop()

                if nuevas:
                    db.session.add_all(nuevas)
                    db.session.flush()
                    for opciones in opciones_slurm:
                        solicitud = opciones['solicitud']
                        if crear_slurm and solicitud.estado == 'ACEPTADA':
                            try:
                                aprovisionamiento = _aprovisionar_solicitud_csv(
                                    solicitud,
                                    nombre_investigador=(
                                        opciones['nombre_investigador']
                                    ),
                                    correo_investigador=(
                                        opciones['correo_investigador']
                                    ),
                                    institucion=opciones['institucion'],
                                    rol=opciones['rol'],
                                    requiere_acceso=opciones['requiere_acceso'],
                                    cpu_limit=opciones['cpu_limit'],
                                    gpu_limit=opciones['gpu_limit'],
                                    maxwall=opciones['maxwall'],
                                    fairshare=opciones['fairshare'],
                                    particion=opciones['particion'],
                                    particiones=particiones,
                                    unix_user_forzado=(
                                        opciones['unix_user_forzado']
                                    ),
                                    id_usuario_autorizante=session.get('user_id'),
                                    numero_fila=opciones['numero'],
                                )
                            except Exception as e:
                                registrar_error(
                                    e,
                                    contexto='cargar_csv: aprovisionar Slurm',
                                )
                                aprovisionamiento = {
                                    'ok': False,
                                    'errores': [str(e)],
                                    'advertencias': [],
                                }
                            if aprovisionamiento['ok']:
                                resultado['slurm_creados'] += 1
                                resultado['advertencias'].extend(
                                    f"Fila {opciones['numero']}: {a}"
                                    for a in aprovisionamiento['advertencias']
                                )
                                continue

                            resultado['slurm_fallidos'] += 1
                            detalle = '; '.join(aprovisionamiento['errores'])
                            resultado['errores'].append(
                                f"Fila {opciones['numero']}: Slurm no "
                                f'configurado: {detalle}. La solicitud quedó '
                                'PENDIENTE para reintentar.'
                            )
                            solicitud.estado = 'PENDIENTE'
                            registrar_historial(
                                id_solicitud=solicitud.id_solicitud,
                                estado_anterior='ACEPTADA',
                                estado_nuevo='PENDIENTE',
                                id_usuario=session.get('user_id'),
                                observacion=(
                                    f"Fila {opciones['numero']}: falló el "
                                    'aprovisionamiento Slurm durante la '
                                    'importación CSV.'
                                ),
                            )
                        else:
                            registrar_historial(
                                id_solicitud=solicitud.id_solicitud,
                                estado_anterior=None,
                                estado_nuevo=solicitud.estado,
                                id_usuario=session.get('user_id'),
                                observacion='Solicitud importada desde CSV',
                            )
                    db.session.commit()
                    resultado['insertadas'] = len(nuevas)
                elif not resultado['errores'] and not resultado['omitidas']:
                    resultado['errores'].append('El CSV no contiene solicitudes para importar.')
            except Exception as e:
                db.session.rollback()
                registrar_error(e, contexto='cargar_csv: importar solicitudes')
                resultado['errores'].append(f'No se pudo procesar el CSV: {e}')

        if resultado['insertadas'] and not resultado['errores']:
            categoria = 'success'
        elif resultado['insertadas'] or resultado['omitidas']:
            categoria = 'warning'
        else:
            categoria = 'danger'
        flash(
            f"Importación CSV: {resultado['insertadas']} insertadas, "
            f"{resultado['omitidas']} omitidas, "
            f"{len(resultado['errores'])} errores.",
            categoria,
        )
        if crear_slurm:
            flash(
                f"Slurm: {resultado['slurm_creados']} accounts creados, "
                f"{resultado['slurm_fallidos']} fallidos.",
                'success' if not resultado['slurm_fallidos'] else 'warning',
            )
        unread_count, unread_notifs = get_unread_notifications(session.get('user_id'))
        return render_template('cargar_csv.html', resultado=resultado,
                               unread_count=unread_count, unread_notifs=unread_notifs)

    return render_template('cargar_csv.html', resultado=None,
                           unread_count=unread_count, unread_notifs=unread_notifs)


@app.route('/exportar-csv', methods=['GET'])
def exportar_csv():
    """Exporta las solicitudes en el formato esperado por /cargar-csv."""
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    columnas = COLUMNAS_CSV_SOLICITUDES

    equivalentes = {
        'requiere_acceso_cluster': 'acceso_nodos',
        'rol_solicitante': None,
        'slurm_particion': 'slurm_particion',
        'slurm_cpu': 'slurm_cpu_limit',
        'slurm_gpu': 'slurm_gpu_limit',
        'slurm_maxwall': 'slurm_maxwall',
        'slurm_fairshare': 'slurm_fairshare',
        'slurm_usuario_unix': 'slurm_unix_user',
    }

    def valor_csv(solicitud, columna):
        atributo = equivalentes.get(columna, columna)
        if columna == 'rol_solicitante':
            participacion = ParticipacionProyecto.query.join(
                Proyecto,
                ParticipacionProyecto.id_proyecto == Proyecto.id_proyecto,
            ).join(
                SolicitudAprobada,
                Proyecto.id_solicitud_aprobada == (
                    SolicitudAprobada.id_solicitud_aprobada
                ),
            ).filter(
                SolicitudAprobada.id_solicitud_origen == solicitud.id_solicitud
            ).first()
            valor = participacion.rol_en_proyecto if participacion else 'PRINCIPAL'
        else:
            valor = getattr(solicitud, atributo)
        if valor is None:
            return ''
        if isinstance(valor, bool):
            return 'SÍ' if valor else 'NO'
        if hasattr(valor, 'isoformat'):
            return valor.isoformat()
        return str(valor)

    try:
        solicitudes = Solicitud.query.order_by(Solicitud.id_solicitud).all()
        salida = io.StringIO(newline='')
        escritor = csv.DictWriter(salida, fieldnames=columnas,
                                  lineterminator='\r\n')
        escritor.writeheader()
        for solicitud in solicitudes:
            escritor.writerow({
                columna: valor_csv(solicitud, columna) for columna in columnas
            })
    except Exception as e:
        registrar_error(e, contexto='exportar_csv')
        flash('No se pudo generar el CSV de solicitudes.', 'danger')
        return redirect(url_for('cargar_csv'))

    respuesta = make_response(salida.getvalue().encode('utf-8-sig'))
    respuesta.headers['Content-Type'] = 'text/csv; charset=utf-8'
    respuesta.headers['Content-Disposition'] = (
        f'attachment; filename=solicitudes_{datetime.now():%Y%m%d}.csv'
    )
    respuesta.headers['X-Content-Type-Options'] = 'nosniff'
    return respuesta


def run_migrations():
    with app.app_context():
        try:
            db.create_all()

            # Las migraciones de abajo usan SQL de PostgreSQL (SERIAL, JSONB,
            # ADD COLUMN IF NOT EXISTS). En SQLite/Windows db.create_all()
            # ya crea el esquema completo; para bases SQLite existentes se
            # agregan aquí las columnas nuevas que falten.
            if not app.config['SQLALCHEMY_DATABASE_URI'].startswith('postgresql'):
                columnas_sqlite = {
                    'configuracion_sistema': (
                        ('slurm_container', "VARCHAR(100) DEFAULT 'slurmctld'"),
                        ('slurm_default_fairshare', 'INTEGER DEFAULT 50'),
                        ('slurm_default_maxwall', "VARCHAR(20) DEFAULT '07-00:00:00'"),
                        ('slurm_default_cpu', 'INTEGER DEFAULT 64'),
                        ('slurm_default_gpu', 'INTEGER DEFAULT 2'),
                    ),
                    'solicitudes': (
                        ('slurm_account', 'VARCHAR(100)'),
                        ('slurm_unix_user', 'VARCHAR(100)'),
                        ('slurm_qos', 'VARCHAR(100)'),
                        ('slurm_creado', 'BOOLEAN DEFAULT 0'),
                        ('slurm_unix_user_creado', 'BOOLEAN DEFAULT 0'),
                        ('slurm_particion', 'VARCHAR(100)'),
                        ('slurm_cpu_limit', 'INTEGER'),
                        ('slurm_gpu_limit', 'INTEGER'),
                        ('slurm_maxwall', 'VARCHAR(20)'),
                        ('slurm_fairshare', 'INTEGER'),
                    ),
                    'proyectos': (
                        ('slurm_account', 'VARCHAR(100)'),
                        ('slurm_qos', 'VARCHAR(100)'),
                        ('slurm_creado', 'BOOLEAN DEFAULT 0'),
                        ('slurm_particion', 'VARCHAR(100)'),
                        ('slurm_cpu_limit', 'INTEGER'),
                        ('slurm_gpu_limit', 'INTEGER'),
                        ('slurm_maxwall', 'VARCHAR(20)'),
                        ('slurm_fairshare', 'INTEGER'),
                    ),
                }
                for tabla, columnas in columnas_sqlite.items():
                    existentes = {
                        fila[1] for fila in db.session.execute(
                            db.text(f'PRAGMA table_info({tabla})')
                        ).fetchall()
                    }
                    for nombre, tipo in columnas:
                        if nombre not in existentes:
                            db.session.execute(db.text(
                                f'ALTER TABLE {tabla} ADD COLUMN {nombre} {tipo}'
                            ))
                db.session.execute(db.text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "ix_proyectos_slurm_account ON proyectos (slurm_account)"
                ))
                # Índices de llaves SSH (las tablas las crea db.create_all()).
                db.session.execute(db.text(
                    "CREATE INDEX IF NOT EXISTS ix_claves_ssh_solicitud_status "
                    "ON claves_ssh (solicitud_id, status)"
                ))
                db.session.execute(db.text(
                    "CREATE INDEX IF NOT EXISTS ix_auditoria_ssh_fecha "
                    "ON auditoria_ssh (fecha DESC)"
                ))
                db.session.commit()
                return

            db.session.execute(db.text(
                "ALTER TABLE noticias ADD COLUMN IF NOT EXISTS es_importante BOOLEAN DEFAULT false"
            ))

            db.session.execute(db.text("""
                CREATE TABLE IF NOT EXISTS historial_solicitudes (
                    id_historial SERIAL PRIMARY KEY,
                    id_solicitud INTEGER NOT NULL,
                    fecha TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    estado_anterior CHARACTER VARYING(50),
                    estado_nuevo CHARACTER VARYING(50) NOT NULL,
                    id_usuario INTEGER,
                    observacion TEXT
                )
            """))

            db.session.execute(db.text(
                "ALTER TABLE configuracion_sistema "
                "ADD COLUMN IF NOT EXISTS slurm_hmac_secret CHARACTER VARYING(255)"
            ))

            db.session.execute(db.text(
                "ALTER TABLE configuracion_sistema "
                "ADD COLUMN IF NOT EXISTS arandu_host VARCHAR(100) DEFAULT '192.168.1.9'"
            ))
            db.session.execute(db.text(
                "ALTER TABLE configuracion_sistema "
                "ADD COLUMN IF NOT EXISTS arandu_user VARCHAR(100) DEFAULT 'fnoguera'"
            ))
            db.session.execute(db.text(
                "ALTER TABLE configuracion_sistema "
                "ADD COLUMN IF NOT EXISTS arandu_password VARCHAR(255)"
            ))

            db.session.execute(db.text(
                "ALTER TABLE configuracion_sistema "
                "ADD COLUMN IF NOT EXISTS slurm_container VARCHAR(100) DEFAULT 'slurmctld'"
            ))
            db.session.execute(db.text(
                "ALTER TABLE configuracion_sistema "
                "ADD COLUMN IF NOT EXISTS slurm_default_fairshare INTEGER DEFAULT 50"
            ))
            db.session.execute(db.text(
                "ALTER TABLE configuracion_sistema "
                "ADD COLUMN IF NOT EXISTS slurm_default_maxwall VARCHAR(20) DEFAULT '07-00:00:00'"
            ))
            db.session.execute(db.text(
                "ALTER TABLE configuracion_sistema "
                "ADD COLUMN IF NOT EXISTS slurm_default_cpu INTEGER DEFAULT 64"
            ))
            db.session.execute(db.text(
                "ALTER TABLE configuracion_sistema "
                "ADD COLUMN IF NOT EXISTS slurm_default_gpu INTEGER DEFAULT 2"
            ))

            db.session.execute(db.text(
                "ALTER TABLE solicitudes "
                "ADD COLUMN IF NOT EXISTS slurm_account VARCHAR(100)"
            ))
            db.session.execute(db.text(
                "ALTER TABLE solicitudes "
                "ADD COLUMN IF NOT EXISTS slurm_unix_user VARCHAR(100)"
            ))
            db.session.execute(db.text(
                "ALTER TABLE solicitudes "
                "ADD COLUMN IF NOT EXISTS slurm_qos VARCHAR(100)"
            ))
            db.session.execute(db.text(
                "ALTER TABLE solicitudes "
                "ADD COLUMN IF NOT EXISTS slurm_creado BOOLEAN DEFAULT false"
            ))
            db.session.execute(db.text(
                "ALTER TABLE solicitudes "
                "ADD COLUMN IF NOT EXISTS slurm_unix_user_creado BOOLEAN DEFAULT false"
            ))
            for columna, tipo in (
                ('slurm_particion', 'VARCHAR(100)'),
                ('slurm_cpu_limit', 'INTEGER'),
                ('slurm_gpu_limit', 'INTEGER'),
                ('slurm_maxwall', 'VARCHAR(20)'),
                ('slurm_fairshare', 'INTEGER'),
            ):
                db.session.execute(db.text(
                    f'ALTER TABLE solicitudes ADD COLUMN IF NOT EXISTS {columna} {tipo}'
                ))

            # ── Investigadores y participación en proyectos ─────────────
            db.session.execute(db.text(
                "ALTER TABLE proyectos "
                "ADD COLUMN IF NOT EXISTS slurm_account VARCHAR(100)"
            ))
            db.session.execute(db.text(
                "ALTER TABLE proyectos "
                "ADD COLUMN IF NOT EXISTS slurm_qos VARCHAR(100)"
            ))
            db.session.execute(db.text(
                "ALTER TABLE proyectos "
                "ADD COLUMN IF NOT EXISTS slurm_creado BOOLEAN DEFAULT false"
            ))
            for columna, tipo in (
                ('slurm_particion', 'VARCHAR(100)'),
                ('slurm_cpu_limit', 'INTEGER'),
                ('slurm_gpu_limit', 'INTEGER'),
                ('slurm_maxwall', 'VARCHAR(20)'),
                ('slurm_fairshare', 'INTEGER'),
            ):
                db.session.execute(db.text(
                    f'ALTER TABLE proyectos ADD COLUMN IF NOT EXISTS {columna} {tipo}'
                ))

            db.session.execute(db.text("""
                CREATE TABLE IF NOT EXISTS investigadores (
                    id_investigador SERIAL PRIMARY KEY,
                    nombre_completo CHARACTER VARYING(255) NOT NULL,
                    correo_electronico CHARACTER VARYING(255) NOT NULL UNIQUE,
                    institucion CHARACTER VARYING(255),
                    id_usuario INTEGER UNIQUE
                        REFERENCES usuarios(id_usuario) ON DELETE SET NULL,
                    unix_user CHARACTER VARYING(64) UNIQUE,
                    creado TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
                )
            """))
            db.session.execute(db.text(
                "CREATE INDEX IF NOT EXISTS ix_investigadores_correo "
                "ON investigadores (lower(correo_electronico))"
            ))

            db.session.execute(db.text("""
                CREATE TABLE IF NOT EXISTS participacion_proyecto (
                    id_participacion SERIAL PRIMARY KEY,
                    id_proyecto INTEGER NOT NULL
                        REFERENCES proyectos(id_proyecto) ON DELETE CASCADE,
                    id_investigador INTEGER NOT NULL
                        REFERENCES investigadores(id_investigador) ON DELETE CASCADE,
                    rol_en_proyecto CHARACTER VARYING(20) NOT NULL DEFAULT 'PRINCIPAL',
                    requiere_acceso_cluster BOOLEAN NOT NULL DEFAULT false,
                    estado_acceso CHARACTER VARYING(20) NOT NULL DEFAULT 'PENDIENTE',
                    fecha_alta TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT uq_participacion_proyecto_investigador
                        UNIQUE (id_proyecto, id_investigador)
                )
            """))
            db.session.execute(db.text(
                "CREATE INDEX IF NOT EXISTS ix_participacion_proyecto "
                "ON participacion_proyecto (id_proyecto)"
            ))
            db.session.execute(db.text(
                "CREATE INDEX IF NOT EXISTS ix_participacion_investigador "
                "ON participacion_proyecto (id_investigador)"
            ))

            # Compatibilidad: aprobaciones previas guardaban el account solo
            # en la solicitud. Se replica al proyecto sin sobreescribir datos.
            db.session.execute(db.text("""
                UPDATE proyectos p
                   SET slurm_account = s.slurm_account,
                       slurm_qos = COALESCE(p.slurm_qos, s.slurm_qos)
                  FROM solicitudes_aprobadas sa
                  JOIN solicitudes s
                    ON s.id_solicitud = sa.id_solicitud_origen
                 WHERE p.id_solicitud_aprobada = sa.id_solicitud_aprobada
                   AND p.slurm_account IS NULL
                   AND s.slurm_account IS NOT NULL
            """))
            db.session.execute(db.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ix_proyectos_slurm_account "
                "ON proyectos (slurm_account)"
            ))

            db.session.execute(db.text("""
                CREATE TABLE IF NOT EXISTS slurm_snapshots (
                    id SERIAL PRIMARY KEY,
                    cluster CHARACTER VARYING(64) NOT NULL DEFAULT 'nidtec',
                    timestamp TIMESTAMP WITHOUT TIME ZONE DEFAULT (now() AT TIME ZONE 'utc'),
                    payload JSONB NOT NULL,
                    ip_origen CHARACTER VARYING(64),
                    bytes_recibidos INTEGER DEFAULT 0
                )
            """))
            db.session.execute(db.text(
                "CREATE INDEX IF NOT EXISTS ix_slurm_snapshots_timestamp "
                "ON slurm_snapshots (timestamp DESC)"
            ))

            # ── Llaves SSH: tablas e índices idempotentes ───────────────
            # No existe columna de llave privada, deliberadamente.
            db.session.execute(db.text("""
                CREATE TABLE IF NOT EXISTS claves_ssh (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    solicitud_id INTEGER NOT NULL,
                    public_key TEXT NOT NULL,
                    fingerprint VARCHAR(128) NOT NULL,
                    status VARCHAR(10) NOT NULL DEFAULT 'ACTIVE',
                    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMP WITHOUT TIME ZONE,
                    CONSTRAINT ck_claves_ssh_status CHECK (status IN ('ACTIVE', 'REVOKED'))
                )
            """))
            db.session.execute(db.text("""
                CREATE TABLE IF NOT EXISTS auditoria_ssh (
                    id SERIAL PRIMARY KEY,
                    fecha TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    evento VARCHAR(30) NOT NULL,
                    user_id INTEGER,
                    solicitud_id INTEGER NOT NULL,
                    fingerprint VARCHAR(128),
                    detalle TEXT,
                    ip_origen VARCHAR(64)
                )
            """))
            db.session.execute(db.text(
                "CREATE INDEX IF NOT EXISTS ix_claves_ssh_solicitud_status "
                "ON claves_ssh (solicitud_id, status)"
            ))
            db.session.execute(db.text(
                "CREATE INDEX IF NOT EXISTS ix_auditoria_ssh_fecha "
                "ON auditoria_ssh (fecha DESC)"
            ))
            db.session.execute(db.text(
                "CREATE INDEX IF NOT EXISTS ix_auditoria_ssh_solicitud "
                "ON auditoria_ssh (solicitud_id)"
            ))

            db.session.commit()
        except Exception as e:
            registrar_error(e, contexto='run_migrations: crear o actualizar tablas')
            db.session.rollback()
            if app.config['SQLALCHEMY_DATABASE_URI'].startswith('postgresql'):
                print('[BD] ERROR: no se pudo conectar o migrar PostgreSQL.',
                      file=sys.stderr)
                print('[BD] Revisá DB_PASSWORD, DB_HOST, DB_PORT y DB_NAME en el '
                      '.env del servidor y reiniciá el servicio.', file=sys.stderr)


run_migrations()


# ── Healthcheck ───────────────────────────────────────────────────────
# GET sin autenticación ni CSRF: solo lectura, sin datos sensibles.
# 200 si la BD responde a SELECT 1; 503 si la consulta falla.
@app.route('/health')
def health():
    try:
        with db.engine.connect() as conexion:
            conexion.execute(db.text('SELECT 1'))
        return jsonify({
            'status': 'ok',
            'db': 'ok',
            'version': APP_VERSION,
        }), 200
    except Exception as e:
        app.logger.warning('health: SELECT 1 falló: %s', type(e).__name__)
        return jsonify({
            'status': 'degraded',
            'db': 'error',
            'version': APP_VERSION,
        }), 503


@app.route('/admin/open-code')
@app.route('/administracion')
def admin_open_code():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    user_id = session.get('user_id')
    unread_count, unread_notifs = get_unread_notifications(user_id)

    return render_template(
        'administracion.html',
        is_admin=True,
        unread_count=unread_count,
        unread_notifs=unread_notifs
    )

@app.route('/api/submit-job', methods=['POST'])
def submit_job():
    if 'user_id' not in session or not session.get('is_admin'):
        return jsonify({'error': 'No autorizado'}), 401

    # Slurm solo existe en el servidor Linux; en Windows no hay sbatch/docker.
    if IS_WINDOWS:
        return jsonify({
            'error': 'Slurm no está disponible en Windows. Ejecutá esta acción en el servidor Linux.'
        }), 503

    data = request.get_json()
    if not data:
        return jsonify({'error': 'Datos JSON requeridos'}), 400

    required = ['job_name', 'partition', 'nodes', 'ntasks_per_node', 'memory', 'walltime']
    for field in required:
        if field not in data or not str(data[field]).strip():
            return jsonify({'error': f'Campo requerido: {field}'}), 400

    job_name  = str(data['job_name']).strip()
    partition = str(data['partition']).strip()
    nodes     = str(data['nodes']).strip()
    ntasks    = str(data['ntasks_per_node']).strip()
    memory    = str(data['memory']).strip()
    walltime  = str(data['walltime']).strip()
    script_content = data.get('script_content', '').strip()

    account = str(data.get('account', '') or '').strip()
    qos = str(data.get('qos', '') or '').strip()

    try:
        ni = int(nodes); nti = int(ntasks); mi = int(memory)
        if ni < 1 or nti < 1 or mi < 1: raise ValueError
    except ValueError:
        return jsonify({'error': 'Nodos, tareas por nodo y memoria deben ser enteros positivos'}), 400

    if not re.match(r'^\d{2}:\d{2}:\d{2}$', walltime):
        return jsonify({'error': 'Walltime debe tener formato HH:MM:SS'}), 400

    if not re.match(r'^[a-zA-Z0-9_\-]+$', partition):
        return jsonify({'error': 'Partición contiene caracteres no válidos'}), 400

    if not re.match(r'^[a-zA-Z0-9_\-.\s]+$', job_name):
        return jsonify({'error': 'Nombre del job contiene caracteres no válidos'}), 400

    if account and not re.match(r'^[a-zA-Z0-9_\-]+$', account):
        return jsonify({'error': 'Account contiene caracteres no válidos'}), 400
    if qos and not re.match(r'^[a-zA-Z0-9_\-]+$', qos):
        return jsonify({'error': 'QOS contiene caracteres no válidos'}), 400

    sbatch_lines = [
        '#!/bin/bash',
        f'#SBATCH --job-name={shlex.quote(job_name)}',
        f'#SBATCH --partition={shlex.quote(partition)}',
    ]
    if account:
        sbatch_lines.append(f'#SBATCH --account={shlex.quote(account)}')
    if qos:
        sbatch_lines.append(f'#SBATCH --qos={shlex.quote(qos)}')
    sbatch_lines += [
        f'#SBATCH --nodes={ni}',
        f'#SBATCH --ntasks-per-node={nti}',
        f'#SBATCH --mem={mi}M',
        f'#SBATCH --time={shlex.quote(walltime)}',
        '#SBATCH --output=%j.out',
        '#SBATCH --error=%j.err',
        '',
        'echo "Job iniciado en $(hostname) a las $(date)"',
        'echo "SLURM_JOB_ID=$SLURM_JOB_ID"',
        'echo "SLURM_NODELIST=$SLURM_NODELIST"',
        '',
    ]

    if script_content:
        sbatch_lines.append('# === Script del usuario ===')
        sbatch_lines.append(script_content)
    else:
        sbatch_lines.append('# === Comando por defecto ===')
        sbatch_lines.append('echo "No se proporcionó script."')
        sbatch_lines.append('hostname')

    full_script = '\n'.join(sbatch_lines)

    try:
        with tempfile.NamedTemporaryFile(mode='w', suffix='.sh', delete=False, encoding='utf-8') as f:
            f.write(full_script)
            tmp_path = f.name

        os.chmod(tmp_path, 0o644)

        # CAMBIO APLICADO: se ha eliminado '/usr/bin/sudo', '-n', de la lista
        result = subprocess.run(
            ['/usr/bin/docker', 'exec', '-i', '-u', 'fnoguera', 'slurmctld', '/usr/bin/sbatch', '--parsable'],
            input=full_script,
            capture_output=True, text=True, timeout=30
        )
        try:
            os.unlink(tmp_path)
        except Exception:
            pass

        if result.returncode != 0:
            registrar_error(
                RuntimeError(f'sbatch falló: {result.stderr.strip()[:500]}'),
                contexto='ejecutar_sbatch: sbatch rechazó el job',
            )
            return jsonify({'error': 'Slurm rechazó el job. Revisá la partición, cuenta y QOS.'}), 500

        job_id = result.stdout.strip().split(';')[0]
        if not job_id:
            job_id = 'desconocido'

        return jsonify({
            'success': True,
            'job_id': job_id,
            'message': f'Job {job_name} enviado (ID: {job_id})'
        })

    except subprocess.TimeoutExpired as e:
        registrar_error(e, contexto='ejecutar_sbatch: timeout de 30s')
        return jsonify({'error': 'sbatch timed out (30s)'}), 504
    except FileNotFoundError as e:
        registrar_error(e, contexto='ejecutar_sbatch: binario sbatch no encontrado')
        return jsonify({'error': 'sbatch no encontrado. ¿Slurm instalado?'}), 500
    except Exception as e:
        registrar_error(e, contexto='ejecutar_sbatch: error interno al enviar el job')
        return jsonify({'error': 'Error interno al enviar el job.'}), 500
        
if __name__ == '__main__':
    host = os.environ.get('HOST', '127.0.0.1')
    port = int(os.environ.get('PORT') or 5000)
    if DEBUG:
        print('[SEGURIDAD] FLASK_DEBUG=1: no usar en producción.', file=sys.stderr)
        if host not in ('127.0.0.1', 'localhost', '::1'):
            print('[SEGURIDAD] El depurador está expuesto en la red. Abortando.',
                  file=sys.stderr)
            sys.exit(1)
    socketio.run(app, debug=DEBUG, host=host, port=port, allow_unsafe_werkzeug=True)
