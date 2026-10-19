# -*- coding: utf-8 -*-
import random
from flask import Flask, render_template, request, redirect, url_for, flash, session, make_response, jsonify, abort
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
import subprocess
import threading
import shlex
import signal
import tempfile
import select
import struct
from werkzeug.utils import secure_filename
from flask_socketio import SocketIO, emit
import smtplib
import traceback
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from itsdangerous import URLSafeTimedSerializer
# ── API REST SLURM (HMAC) ─────────────────────────────────────────────
import hmac
import hashlib
import secrets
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

# ── Fix Flask 3.x compat: RequestContext.session has no setter ──
from flask.ctx import RequestContext
if not hasattr(RequestContext, '_session_setter'):
    def _session_setter(self, value):
        object.__setattr__(self, '_session', value)
    RequestContext.session = property(RequestContext.session.fget, _session_setter)
    RequestContext._session_setter = True

app = Flask(__name__)
app.secret_key = 'cluster_nidtec_secret'

# ── Tiempo de sesión ────────────────────────────────────────────────
# Admin: 20 min | Usuario normal: 40 min
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=2)  # techo duro
SESSION_ADMIN_MIN = 20
SESSION_USER_MIN = 40
WARNING_SECONDS = 60  # mostrar advertencia 1 min antes

UPLOAD_FOLDER = 'static/uploads'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

# Configuración de base de datos (PostgreSQL)
app.config['SQLALCHEMY_DATABASE_URI'] = 'postgresql://postgres:123@localhost:5432/CLUSTER_NIDTEC'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# FUERZA LA CODIFICACIÓN A UTF8 PARA EVITAR EL UNICODEDECODEERROR
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    "connect_args": {
        "options": "-c client_encoding=utf8"
    }
}

# ── Configuración de correo SMTP (Gmail) ─────────────────────────────
SMTP_SERVER = 'smtp.gmail.com'
SMTP_PORT = 587
SMTP_USERNAME = 'fernandogustavonogueratorres@gmail.com'
SMTP_PASSWORD = 'cdlgegynulgbgitm'
SMTP_FROM = 'CLUSTER NIDTEC <fernandogustavonogueratorres@gmail.com>'

# ── API REST SLURM: firma HMAC ────────────────────────────────────────
# La clave se puede definir por variable de entorno (recomendado en
# producción) o bien rota desde /configuracion (se guarda en Configuracion).
SLURM_HMAC_SECRET_ENV = os.environ.get('SLURM_HMAC_SECRET')  # puede ser None
SLURM_MAX_SKEW_SECONDS = 300   # ventana anti-replay (5 min)
_slurm_used_nonces = {}        # nonce -> timestamp (limpieza perezosa)
_slurm_nonces_lock = threading.Lock()

# ── Serializador para tokens de recuperación ─────────────────────────
serializer = URLSafeTimedSerializer(app.secret_key, salt='password-reset')

db = SQLAlchemy(app)
bcrypt = Bcrypt(app)
socketio = SocketIO(app, cors_allowed_origins="*")

# ── Almacén de terminales activas (sid -> {master_fd, pid, thread}) ──
_active_terminals = {}
_active_terminals_lock = threading.Lock()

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

    solicitud_aprobada = db.relationship('SolicitudAprobada', backref=db.backref('proyecto', uselist=False))

class Notificacion(db.Model):
    __tablename__ = 'notificaciones'
    id_notificacion = db.Column(db.Integer, primary_key=True)
    id_usuario_destino = db.Column(db.Integer, db.ForeignKey('usuarios.id_usuario'), nullable=False)
    mensaje = db.Column(db.String(500), nullable=False)
    fecha = db.Column(db.DateTime, default=datetime.now)
    leida = db.Column(db.Boolean, default=False)
    tipo = db.Column(db.String(50)) # 'SOLICITUD', 'ESTADO'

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
    actualizada = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    def __init__(self, nombre_producto='FNOGUERA CLUSTER', logo='logo-FNC.png'):
        self.nombre_producto = nombre_producto
        self.logo = logo

class SlurmSnapshot(db.Model):
    """Snapshot completo enviado por el clúster vía POST /api/slurm/push.

    Cada fila guarda el payload JSON íntegro tal como llegó. La UI lee
    siempre el más reciente (ORDER BY timestamp DESC LIMIT 1). Si el
    clúster deja de reportar, la UI sigue mostrando el último conocido
    y el banner de frescura avisa que está desactualizado.
    """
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
#
# El clúster envía:  POST /api/slurm/push
#   Headers:
#     X-Signature : HMAC-SHA256(secret, f"{timestamp}.{nonce}." + body_raw)
#     X-Timestamp : epoch en segundos
#     X-Nonce     : 32+ chars hex, único por request
#   Body: JSON con el snapshot (ver push_to_web.py en el clúster)

def _get_slurm_secret():
    """Prioridad: BD (clave rotada desde la UI) > variable de entorno.

    La clave rotada desde /configuracion manda sobre SLURM_HMAC_SECRET para
    que rotar desde la interfaz surta efecto inmediato aunque el servidor
    tenga la variable exportada. exportá SLURM_HMAC_SECRET vacío ("") si
    querés que la clave de la BD sea la única fuente.
    """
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
    """Devuelve ('bd' | 'entorno' | None) según de dónde sale la clave activa."""
    try:
        cfg = get_configuracion()
        if cfg and cfg.slurm_hmac_secret:
            return 'bd'
    except Exception as e:
        registrar_error(e, contexto='_get_slurm_secret_origen: consultar origen de la clave')
    return 'entorno' if SLURM_HMAC_SECRET_ENV else None


def _cleanup_nonces():
    """Borra nonces con timestamp fuera de la ventana."""
    ahora = time.time()
    with _slurm_nonces_lock:
        viejos = [n for n, t in _slurm_used_nonces.items()
                  if ahora - t > SLURM_MAX_SKEW_SECONDS]
        for n in viejos:
            del _slurm_used_nonces[n]


def verify_hmac(f):
    """Decorador: valida firma HMAC-SHA256 de un request entrante."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        secret = _get_slurm_secret()
        if not secret:
            return jsonify({
                'error': 'API REST SLURM no inicializada',
                'detalle': 'No hay clave HMAC definida. Rotala desde /configuracion '
                           'o exportá SLURM_HMAC_SECRET en el servidor.'
            }), 503

        sig   = request.headers.get('X-Signature', '').strip()
        ts    = request.headers.get('X-Timestamp', '').strip()
        nonce = request.headers.get('X-Nonce', '').strip()

        if not (sig and ts and nonce):
            return jsonify({'error': 'Headers faltantes: X-Signature, X-Timestamp, X-Nonce'}), 401

        try:
            ts_int = int(ts)
        except ValueError:
            return jsonify({'error': 'X-Timestamp inválido (debe ser epoch)'}), 401

        ahora = time.time()
        if abs(ahora - ts_int) > SLURM_MAX_SKEW_SECONDS:
            return jsonify({
                'error': 'Timestamp fuera de ventana',
                'skew_segundos': int(abs(ahora - ts_int)),
                'max_permitido': SLURM_MAX_SKEW_SECONDS
            }), 401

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
    """Estado del último snapshot recibido."""
    try:
        ultimo = SlurmSnapshot.query.order_by(SlurmSnapshot.timestamp.desc()).first()
        total = SlurmSnapshot.query.count()
    except Exception as e:
        registrar_error(e, contexto='get_slurm_status: leer ultimo snapshot')
        return {
            'last_push': None, 'ip_origen': None, 'cluster': None,
            'total_recibidos': 0, 'segundos_desde_ultimo_push': None,
        }
    if not ultimo:
        return {
            'last_push': None, 'ip_origen': None, 'cluster': None,
            'total_recibidos': total, 'segundos_desde_ultimo_push': None,
        }
    delta = datetime.utcnow() - ultimo.timestamp
    return {
        'last_push': ultimo.timestamp,
        'ip_origen': ultimo.ip_origen,
        'cluster': ultimo.cluster,
        'total_recibidos': total,
        'segundos_desde_ultimo_push': int(delta.total_seconds()),
    }


def get_latest_slurm_data():
    """Devuelve (overview, breakdown, monthly) desde el snapshot más reciente.
    Si no hay, cae al módulo estático slurm_data.
    """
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
    """Agrega una entrada al historial de la solicitud (se guarda con el commit de la operación)."""
    db.session.add(HistorialSolicitud(
        id_solicitud=id_solicitud,
        estado_anterior=estado_anterior,
        estado_nuevo=estado_nuevo,
        id_usuario=id_usuario,
        observacion=observacion
    ))

def get_configuracion():
    """Devuelve la fila única de configuración, creándola con valores por defecto si no existe."""
    cfg = Configuracion.query.first()
    if cfg is None:
        cfg = Configuracion()
        db.session.add(cfg)
        db.session.commit()
    return cfg

# ── Inyectar la configuración del sistema en todas las plantillas ──
@app.context_processor
def inject_configuracion():
    try:
        cfg = get_configuracion()
        return {'config': cfg}
    except Exception as e:
        registrar_error(e, contexto='inject_configuracion: cargar configuracion del sistema')
        return {'config': {'nombre_producto': 'FNOGUERA CLUSTER', 'logo': 'logo-FNC.png'}}

# ── Before request: verificar expiración de sesión ──────────────────
@app.before_request
def verificar_sesion_expirada():
    if 'user_id' in session and request.endpoint not in ('login', 'index', 'registro', 'recuperar_password', 'reset_password', 'extender_sesion', 'tiempo_sesion', 'static', 'api_slurm_push'):
        expira = session.get('session_expires_at')
        if expira and datetime.now().timestamp() > expira:
            session.clear()
            flash('Tu sesión ha expirado por inactividad. Inicia sesión nuevamente.', 'warning')
            return redirect(url_for('index'))
    if 'user_id' in session:
        expira = session.get('session_expires_at')
        if expira:
            remainder = int(expira - datetime.now().timestamp())
            session['_session_remaining'] = max(0, remainder)

# ── Helper para tiempo de sesión ────────────────────────────────────
def get_session_timeout_minutes(is_admin):
    return SESSION_ADMIN_MIN if is_admin else SESSION_USER_MIN

# --- Rutas ---

# ==========================================
#          RUTAS DE ACCESO PRINCIPAL
# ==========================================

@app.route('/')
def index():
    """Renderiza la Landing Page institucional del Cluster NIDTEC."""
    return render_template('index.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        try:
            user_answer = int(request.form.get('captcha_answer', 0))
        except ValueError:
            user_answer = 0

        correct_answer = session.get('captcha_result')

        if correct_answer is None or user_answer != correct_answer:
            flash('Captcha incorrecto. Por favor, resuelva la suma.', 'danger')
            return redirect(url_for('login'))

        correo = request.form.get('correo')
        password = request.form.get('password')

        usuario = Usuario.query.filter_by(correo_electronico=correo).first()

        if usuario and bcrypt.check_password_hash(usuario.password_hash, password):
            session.permanent = True
            session['user_id'] = usuario.id_usuario
            session['user_name'] = usuario.nombre_apellido
            session['is_admin'] = usuario.es_administrador
            timeout_min = get_session_timeout_minutes(usuario.es_administrador)
            session['session_expires_at'] = (datetime.now() + timedelta(minutes=timeout_min)).timestamp()

            session.pop('captcha_result', None)

            cuerpo_bienvenida = f"""
            <html><body style="font-family:Arial,sans-serif;padding:20px">
                <h2 style="color:#1a3668;">¡Bienvenido a FNCLust System!</h2>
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
            </body></html>"""
            ok = enviar_correo(usuario.correo_electronico, 'Bienvenido a FNCLust System', cuerpo_bienvenida)
            if not ok:
                flash('El correo de bienvenida no pudo enviarse. Revisá la consola del servidor.', 'warning')

            flash(f'¡Bienvenido de vuelta, {usuario.nombre_apellido}!', 'success')
            return redirect(url_for('dashboard'))
        else:
            flash('Correo electrónico o contraseña incorrectos.', 'danger')

            num1 = random.randint(1, 9)
            num2 = random.randint(1, 9)
            session['captcha_result'] = num1 + num2
            return render_template('login.html', num1=num1, num2=num2)

    num1 = random.randint(1, 9)
    num2 = random.randint(1, 9)
    session['captcha_result'] = num1 + num2

    return render_template('login.html', num1=num1, num2=num2)

@app.route('/recuperar_password', methods=['GET', 'POST'])
def recuperar_password():
    if request.method == 'POST':
        correo = request.form.get('correo')
        usuario = Usuario.query.filter_by(correo_electronico=correo).first()
        if usuario:
            token = serializer.dumps(usuario.id_usuario)
            reset_url = url_for('reset_password', token=token, _external=True)
            cuerpo = f"""
            <html><body style="font-family:Arial,sans-serif;padding:20px">
                <h2 style="color:#1a3668;">Recuperación de contraseña</h2>
                <p>Haz clic en el siguiente enlace para restablecer tu contraseña. Expira en 1 hora.</p>
                <p><a href="{reset_url}" style="display:inline-block;padding:10px 20px;background:#1a3668;color:#fff;text-decoration:none;border-radius:5px;">Restablecer contraseña</a></p>
                <p style="color:#666;font-size:12px;">Si no solicitaste este cambio, ignora este mensaje.</p>
                <hr><p style="color:#999;font-size:11px;">CLUSTER NIDTEC — Facultad Politécnica - UNA</p>
            </body></html>"""
            enviar_correo(correo, 'Recuperación de contraseña - CLUSTER NIDTEC', cuerpo)
            print(f"[CORREO] Enlace de recuperación enviado a {correo}: {reset_url}")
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
        password = request.form.get('password')
        confirm = request.form.get('confirm_password')
        if password != confirm:
            flash('Las contraseñas no coinciden.', 'danger')
            return render_template('reset_password.html', token=token)
        if len(password) < 6:
            flash('La contraseña debe tener al menos 6 caracteres.', 'danger')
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


@app.route('/test-correo')
def test_correo():
    if 'user_id' not in session:
        return redirect(url_for('index'))
    user = db.session.get(Usuario, session['user_id'])
    if user:
        ok = enviar_correo(user.correo_electronico, 'Prueba CLUSTER NIDTEC',
            '<h2 style="color:#1a3668;">Prueba de correo</h2><p>Si recibiste esto, el sistema de correo funciona correctamente.</p>')
        if ok:
            flash(f'Correo de prueba enviado a {user.correo_electronico}. Revisá tu bandeja (y spam).', 'success')
        else:
            flash('Error al enviar correo de prueba. Revisá la consola del servidor.', 'danger')
    return redirect(url_for('dashboard'))


@app.route('/registro', methods=['GET', 'POST'])
def registro():
    if request.method == 'POST':
        nombre = request.form.get('nombre')
        correo = request.form.get('correo')
        password = request.form.get('password')
        es_admin = True if request.form.get('es_admin') else False
        
        if Usuario.query.filter_by(correo_electronico=correo).first():
            flash('El correo ya está registrado', 'danger')
            return redirect(url_for('registro'))
        
        hashed_pw = bcrypt.generate_password_hash(password).decode('utf-8')
        nuevo_usuario = Usuario(
            nombre_apellido=nombre,
            correo_electronico=correo,
            password_hash=hashed_pw,
            es_administrador=es_admin
        )
        db.session.add(nuevo_usuario)
        db.session.commit()
        
        cuerpo_bienvenida = f"""
            <html><body style="font-family:Arial,sans-serif;padding:20px">
                <h2 style="color:#1a3668;">¡Bienvenido a FNClust System!</h2>
                <p>Hola <strong>{nuevo_usuario.nombre_apellido}</strong>,</p>
                <p>Tu cuenta ha sido creada exitosamente en el sistema de gestión del CLUSTER NIDTEC.</p>
                <p>Ya puedes iniciar sesión y acceder a todas las funcionalidades:</p>
                <ul>
                    <li>Solicitar recursos del clúster</li>
                    <li>Monitorear el estado de tus solicitudes</li>
                    <li>Acceder a recursos y proyectos activos</li>
                </ul>
                <p><a href="{url_for('login', _external=True)}" style="display:inline-block;padding:10px 20px;background:#1a3668;color:#fff;text-decoration:none;border-radius:5px;">Iniciar sesión</a></p>
                <hr><p style="color:#999;font-size:11px;">CLUSTER NIDTEC — Facultad Politécnica - UNA</p>
            </body></html>"""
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

# ── Extender sesión ────────────────────────────────────────────────
@app.route('/extender-sesion', methods=['POST'])
def extender_sesion():
    if 'user_id' not in session:
        return jsonify({'ok': False, 'error': 'no_session'}), 401
    is_admin = session.get('is_admin', False)
    timeout_min = get_session_timeout_minutes(is_admin)
    session['session_expires_at'] = (datetime.now() + timedelta(minutes=timeout_min)).timestamp()
    return jsonify({'ok': True, 'remaining': timeout_min * 60})

# ── Consultar tiempo restante ──────────────────────────────────────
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
                return redirect(url_for('solicitud'))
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

            asunto = f"Solicitud #{nueva.id_solicitud} recibida: {nueva.nombre_proyecto}"
            cuerpo = f"""
            <html><body style="font-family:Arial,sans-serif;padding:20px">
                <h2 style="color:#1a3668;">Solicitud recibida correctamente</h2>
                <p>Hola <strong>{nueva.nombre_solicitante}</strong>,</p>
                <p>Tu solicitud de recursos ha sido recibida y está pendiente de revisión.</p>
                <hr>
                <p><strong>Proyecto:</strong> {nueva.nombre_proyecto}</p>
                <p><strong>Facultad:</strong> {nueva.facultad}</p>
                <p><strong>Carrera:</strong> {nueva.carrera}</p>
                <p><strong>Estado:</strong> PENDIENTE</p>
                <hr>
                <p style="color:#999;font-size:11px;">CLUSTER NIDTEC — Facultad Politécnica - UNA</p>
            </body></html>"""
            solicitante = db.session.get(Usuario, session['user_id'])
            destinatario = (nueva.correo_solicitante or '').strip() or (
                solicitante.correo_electronico if solicitante else None
            )
            if destinatario:
                enviar_correo(destinatario, asunto, cuerpo)
            db.session.commit()

            flash('Solicitud enviada correctamente', 'success')
        except Exception as e:
            registrar_error(e, contexto='enviar_solicitud: guardar solicitud en la BD')
            db.session.rollback()
            flash(f'Error al enviar solicitud: {str(e)}', 'danger')
            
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

@app.route('/solicitud/<int:id>/aceptar', methods=['POST'])
def aceptar_solicitud(id):
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    solicitud = Solicitud.query.get_or_404(id)
    
    try:
        estado_anterior = solicitud.estado
        solicitud.estado = 'ACEPTADA'
        solicitud.usuario_creado = True if request.form.get('usuario_creado') else False
        solicitud.acceso_nodos = True if request.form.get('acceso_nodos') else False
        solicitud.maquina_virtual = True if request.form.get('maquina_virtual') else False
        solicitud.detalles_mv = request.form.get('detalles_mv')
        solicitud.autorizado_por = request.form.get('autorizado_por') or session.get('user_name')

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
            acceso_nodos_fisicos=solicitud.acceso_nodos,
            requiere_maquina_virtual=solicitud.maquina_virtual,
            observaciones=solicitud.observaciones
        )
        db.session.add(nuevo_proyecto)

        notif = Notificacion(
            id_usuario_destino=solicitud.id_usuario_solicitante,
            mensaje=f"Tu solicitud para '{solicitud.nombre_proyecto}' ha sido ACEPTADA y se ha creado el proyecto.",
            tipo='ESTADO'
        )
        db.session.add(notif)
        destinatario = correo_destinatario_solicitud(solicitud)
        if destinatario:
            cuerpo = f"""
            <html><body style="font-family:Arial,sans-serif;padding:20px">
                <h2 style="color:#1a3668;">Solicitud ACEPTADA</h2>
                <p>Tu solicitud para el proyecto <strong>'{solicitud.nombre_proyecto}'</strong> ha sido <strong>ACEPTADA</strong>.</p>
                <p>Ya puedes acceder a los recursos asignados desde el panel del CLUSTER NIDTEC.</p>
                <p><a href="{url_for('dashboard', _external=True)}" style="display:inline-block;padding:10px 20px;background:#1a3668;color:#fff;text-decoration:none;border-radius:5px;">Ir al panel</a></p>
                <hr><p style="color:#999;font-size:11px;">CLUSTER NIDTEC — Facultad Politécnica - UNA</p>
            </body></html>"""
            enviar_correo(destinatario, f'Solicitud ACEPTADA - {solicitud.nombre_proyecto}', cuerpo)

        registrar_historial(
            id_solicitud=solicitud.id_solicitud,
            estado_anterior=estado_anterior,
            estado_nuevo='ACEPTADA',
            id_usuario=session.get('user_id'),
            observacion='Solicitud aprobada'
        )

        db.session.commit()
        flash(f'Solicitud #{id} aceptada. Registros creados en solicitudes_aprobadas y proyectos.', 'success')

    except Exception as e:
        registrar_error(e, contexto='solicitud/aceptar: aprobar solicitud')
        db.session.rollback()
        flash(f'Error en la base de datos al procesar la aprobación: {str(e)}', 'danger')

    return redirect(url_for('dashboard'))

@app.route('/solicitud/<int:id>/rechazar')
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
    destinatario = correo_destinatario_solicitud(solicitud)
    if destinatario:
        cuerpo = f"""
        <html><body style="font-family:Arial,sans-serif;padding:20px">
            <h2 style="color:#1a3668;">Solicitud RECHAZADA</h2>
            <p>Tu solicitud para el proyecto <strong>'{solicitud.nombre_proyecto}'</strong> ha sido <strong>RECHAZADA</strong>.</p>
            <p>Si necesitas más información, contacta con el administrador del sistema.</p>
            <hr><p style="color:#999;font-size:11px;">CLUSTER NIDTEC — Facultad Politécnica - UNA</p>
        </body></html>"""
        enviar_correo(destinatario, f'Solicitud RECHAZADA - {solicitud.nombre_proyecto}', cuerpo)

    flash(f'Solicitud #{id} rechazada', 'warning')
    return redirect(url_for('dashboard'))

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

    HistorialSolicitud.query.filter_by(id_solicitud=solicitud.id_solicitud).delete()
    aprobacion = SolicitudAprobada.query.filter_by(id_solicitud_origen=solicitud.id_solicitud).first()
    if aprobacion:
        Proyecto.query.filter_by(id_solicitud_aprobada=aprobacion.id_solicitud_aprobada).delete()
        db.session.delete(aprobacion)
    db.session.delete(solicitud)
    db.session.commit()
    flash(f'Solicitud #{id} eliminada permanentemente', 'info')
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
        flash(f'Error al editar solicitud: {str(e)}', 'danger')

    return redirect(url_for('dashboard'))

# ── Análisis predictivo: nodo exclusivo C4 (GPUs) ───────────────────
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
        registrar_error(e, contexto='analisis_predictivo: cargar estadisticas de software/uso')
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
        recomendaciones.append(
            'Limitar a 1 trabajo GPU activo por usuario en C4 y aplicar fair-share dinámico del 40% para evitar acaparamiento.')
    if pendientes:
        recomendaciones.append(
            'Activar notificación automática a los %d investigadores en cola cuando C4 esté próximo a liberarse.' % len(pendientes))
    recomendaciones.append(
        'Revisar los %d candidatos de mayor demanda y validar que sus cargas sean realmente incompatibles con CPU.' % len(demanda))
    if nivel == 'ALTO':
        recomendaciones.append(
            'Saturación prevista ALTA: evaluar reservar slots GPU por turnos o priorizar proyectos docentes urgentes.')
    else:
        recomendaciones.append(
            'Saturación controlada: mantener la política actual y monitorear semanalmente el historial sacct.')

    return render_template(
        'analisis_predictivo.html',
        is_admin=True,
        c4=c4,
        labels=labels,
        valores=valores,
        pico=pico,
        total_gpus=total_gpus,
        gpus_ocupadas=gpus_ocupadas,
        saturacion_pct=saturacion_pct,
        nivel=nivel,
        demanda=demanda,
        cola=cola,
        fairshare=fairshare,
        recomendaciones=recomendaciones,
        en_cola=len(pendientes),
        sw_config=sw_config,
        weekly=weekly,
        monthly=monthly,
        real_jobs=real_jobs,
        real_users=real_users,
    )

@app.route('/analisis_predictivo/historial')
def analisis_predictivo_historial():
    """Devuelve la serie histórica para el backtesting.
    Preferimos snapshot REST; si no, fallback a slurm_data estático.
    """
    if 'user_id' not in session:
        return jsonify({'error': 'no-autenticado'}), 401
    user = db.session.get(Usuario, session['user_id'])
    if not user or not user.es_administrador:
        return jsonify({'error': 'no-autorizado'}), 403

    try:
        ultimo = SlurmSnapshot.query.order_by(SlurmSnapshot.timestamp.desc()).first()
        if ultimo and ultimo.payload:
            wu = ultimo.payload.get('data', {}).get('weekly_usage')
            if isinstance(wu, dict) and 'total' in wu:
                resultado = wu
                delta = int((datetime.utcnow() - ultimo.timestamp).total_seconds())
                resultado['meta'] = {
                    'segundos': delta,
                    'stale': delta > 3600,
                    'fresh': delta < 600,
                    'ip_origen': ultimo.ip_origen,
                }
                return jsonify(resultado)
        resultado = slurm_data.weekly_usage(52)
        resultado['meta'] = {'segundos': None, 'stale': False, 'fresh': False}
    except Exception as e:
        registrar_error(e, contexto='uso_semanal: armar respuesta de uso semanal')
        resultado = {'fechas': [], 'n_semanas': 0, 'por_nodo': {},
                     'total': [], 'software': {}, 'software_visto': [],
                     'software_keys': [], 'registros': 0,
                     'meta': {'segundos': None, 'stale': False, 'fresh': False}}
    return jsonify(resultado)


@app.route('/analisis_predictivo/notificar-c4', methods=['POST'])
def notificar_liberacion_c4():
    if 'user_id' not in session:
        return redirect(url_for('index'))
    user = db.session.get(Usuario, session['user_id'])
    if not user or not user.es_administrador:
        flash('Acceso restringido a administradores.', 'danger')
        return redirect(url_for('dashboard'))

    hoy = datetime.now().date()
    todas = Solicitud.query.all()
    notificados = 0
    for s in todas:
        es_gpu = _gpu_score(s.software_requerido, s.detalles_mv) >= 4 or s.acceso_nodos
        en_cola_o_activo = _estado_mostrar(s, hoy) == 'ACEPTADA' or s.estado == 'PENDIENTE'
        if es_gpu and en_cola_o_activo:
            mensaje = ('Nodo C4 (GPU exclusivo) próximo a liberarse. Su solicitud "%s" podrá ejecutarse pronto.'
                       % (s.nombre_proyecto or 'sin título'))
            n = Notificacion(id_usuario_destino=s.id_usuario_solicitante, mensaje=mensaje, tipo='ESTADO')
            db.session.add(n)
            notificados += 1
    db.session.commit()
    flash('Notificación de liberación de C4 enviada a %d investigadores.' % notificados, 'success')
    return redirect(url_for('analisis_predictivo'))

@app.route('/arquitectura')
def arquitectura():
    if 'user_id' not in session:
        return redirect(url_for('index'))
    
    is_admin = session.get('is_admin', False)
    return render_template('arquitectura.html', is_admin=is_admin)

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
    gris = (120, 130, 150)
    gris_claro = (235, 238, 242)
    negro = (30, 41, 59)
    
    logo_path = os.path.join(app.root_path, 'static', 'img', 'logo-FNC.png')
    pdf.set_fill_color(*azul)
    pdf.rect(0, 0, 210, 28, 'F')
    if os.path.exists(logo_path):
        pdf.image(logo_path, x=12, y=4, w=18)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font('Helvetica', 'B', 16)
    pdf.set_xy(10, 5)
    pdf.cell(0, 9, 'FNOGUERA CLUSTER', align='C')
    pdf.set_font('Helvetica', '', 8)
    pdf.set_xy(10, 15)
    pdf.cell(0, 5, 'Nucleo de Investigacion y Desarrollo Tecnologico - NIDTEC', align='C')
    pdf.set_xy(10, 21)
    pdf.cell(0, 5, 'Facultad Politecnica - Universidad Nacional de Asuncion', align='C')
    
    pdf.ln(32)
    pdf.set_text_color(*azul)
    pdf.set_font('Helvetica', 'B', 13)
    pdf.cell(0, 8, f'SOLICITUD DE RECURSOS #{s.id_solicitud}', align='C')
    pdf.ln(10)
    pdf.set_draw_color(*azul)
    pdf.set_line_width(0.4)
    pdf.line(50, pdf.get_y(), 160, pdf.get_y())
    pdf.ln(8)
    
    def put_row(label, value, bold=True):
        pdf.set_font('Helvetica', 'B', 9)
        pdf.set_text_color(*gris)
        pdf.cell(45, 6, label, border=0)
        pdf.set_font('Helvetica', '', 9)
        pdf.set_text_color(*negro)
        pdf.cell(0, 6, str(value or 'N/A'), border=0)
        pdf.ln(6)
    
    pdf.set_font('Helvetica', 'B', 9)
    pdf.set_text_color(*azul)
    pdf.cell(0, 6, 'DATOS DEL SOLICITANTE', border=0)
    pdf.ln(7)
    pdf.set_fill_color(*gris_claro)
    pdf.rect(10, pdf.get_y(), 190, 0.5, 'F')
    pdf.ln(3)
    
    put_row('Solicitante:', s.nombre_solicitante or s.usuario.nombre_apellido)
    put_row('Correo:', s.correo_solicitante or s.usuario.correo_electronico)
    put_row('Facultad:', s.facultad)
    put_row('Carrera:', s.carrera)
    
    pdf.ln(2)
    pdf.set_font('Helvetica', 'B', 9)
    pdf.set_text_color(*azul)
    pdf.cell(0, 6, 'DATOS DEL PROYECTO', border=0)
    pdf.ln(7)
    pdf.set_fill_color(*gris_claro)
    pdf.rect(10, pdf.get_y(), 190, 0.5, 'F')
    pdf.ln(3)
    
    put_row('Nombre:', s.nombre_proyecto)
    put_row('Asignatura:', s.asignatura_modulo)
    put_row('Tutor:', s.profesor_tutor)
    put_row('Periodo:', f"{s.fecha_inicio.strftime('%d/%m/%Y')} - {s.fecha_finalizacion_estimada.strftime('%d/%m/%Y')}")
    put_row('Fecha Solicitud:', s.fecha_solicitud.strftime('%d/%m/%Y') if s.fecha_solicitud else 'N/A')
    put_row('Estado:', s.estado)
    
    pdf.ln(2)
    pdf.set_font('Helvetica', 'B', 9)
    pdf.set_text_color(*azul)
    pdf.cell(0, 6, 'RECURSOS SOLICITADOS', border=0)
    pdf.ln(7)
    pdf.set_fill_color(*gris_claro)
    pdf.rect(10, pdf.get_y(), 190, 0.5, 'F')
    pdf.ln(3)
    
    pdf.set_font('Helvetica', 'B', 9)
    pdf.set_text_color(*gris)
    pdf.cell(0, 5, 'Software:')
    pdf.ln(5)
    pdf.set_font('Helvetica', '', 9)
    pdf.set_text_color(*negro)
    pdf.multi_cell(0, 4.5, s.software_requerido or 'N/A')
    pdf.ln(2)
    
    pdf.set_font('Helvetica', 'B', 9)
    pdf.set_text_color(*gris)
    pdf.cell(0, 5, 'Observaciones:')
    pdf.ln(5)
    pdf.set_font('Helvetica', '', 9)
    pdf.set_text_color(*negro)
    pdf.multi_cell(0, 4.5, s.observaciones or 'Sin observaciones')
    
    if s.estado == 'ACEPTADA':
        pdf.ln(3)
        pdf.set_font('Helvetica', 'B', 9)
        pdf.set_text_color(*azul)
        pdf.cell(0, 6, 'AUTORIZACION', border=0)
        pdf.ln(7)
        pdf.set_fill_color(*gris_claro)
        pdf.rect(10, pdf.get_y(), 190, 0.5, 'F')
        pdf.ln(3)
        
        put_row('Usuario Creado:', 'SI' if s.usuario_creado else 'NO')
        put_row('Acceso a Nodos:', 'SI' if s.acceso_nodos else 'NO')
        put_row('Maquina Virtual:', 'SI' if s.maquina_virtual else 'NO')
        put_row('Autorizado por:', s.autorizado_por or 'Admin')
        if s.detalles_mv:
            pdf.set_font('Helvetica', 'B', 9)
            pdf.set_text_color(*gris)
            pdf.cell(0, 5, 'Detalles de Recursos:')
            pdf.ln(5)
            pdf.set_font('Helvetica', '', 9)
            pdf.set_text_color(*negro)
            pdf.multi_cell(0, 4.5, s.detalles_mv)
    
    pdf.ln(5)
    pdf.set_draw_color(*gris)
    pdf.set_line_width(0.2)
    pdf.line(10, pdf.get_y(), 200, pdf.get_y())
    pdf.ln(2)
    pdf.set_font('Helvetica', '', 6.5)
    pdf.set_text_color(*gris)
    pdf.cell(0, 4, f'Documento generado el {datetime.now().strftime("%d/%m/%Y %H:%M")} - FNOGUERA CLUSTER NIDTEC', align='C')
    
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
    """Account de Slurm a partir del nombre: inicial + primer apellido.

    'Rodrigo Bracho'                  -> 'rbracho'
    'Fernando Gustavo Noguera Torres' -> 'fnoguera'
    'Maria Lopez'                     -> 'mlopez'
    """
    partes = [p for p in re.split(r'\s+', (nombre_apellido or '').strip()) if p]
    if not partes:
        return 'default'
    if len(partes) == 1:
        return _slug(partes[0]) or 'default'
    return (_slug(partes[0])[:1] + _slug(partes[1])) or 'default'


# Palabras vacías que no aportan significado al nombre de un job.
_STOPWORDS = {
    'de', 'del', 'la', 'el', 'los', 'las', 'un', 'una', 'unos', 'unas', 'y', 'o', 'u',
    'en', 'para', 'por', 'con', 'que', 'se', 'al', 'mi', 'su', 'sus', 'lo', 'como',
    'estoy', 'estamos', 'haciendo', 'hace', 'necesito', 'necesitamos', 'quiero', 'quieren',
    'donde', 'aqui', 'sistema', 'sistemas', 'web', 'proyecto', 'plataforma', 'aplicacion',
    'app', 'software', 'desarrollo', 'servicio', 'portal', 'sitio', 'pagina',
}


def job_de_proyecto(nombre_proyecto, max_palabras=2, max_len=24):
    """Nombre de job simplificado a partir del nombre del proyecto.

    'estoy haciendo un sistema web de carga de barcazas y necesito donde
     deployar mi sistema' -> 'carga_barcazas'
    """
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
    # El rol se toma de la BD (fuente autoritativa) para el control de acceso.
    is_admin = bool(user and user.es_administrador)

    try:
        real_overview, breakdown, real_monthly = get_latest_slurm_data()
        # Los accounts y jobs se toman del snapshot del clúster cuando está
        # conectado (clúster virtual o real); si no hay snapshot, se cae al
        # volcado estático slurm_acct_db.sql.
        if breakdown.get('_fuente') == 'snapshot':
            real_accounts = breakdown.get('accounts') or []
            real_jobs = breakdown.get('jobs') or []
        else:
            real_accounts = []
            real_jobs = []
            try:
                real_accounts = slurm_data.account_usage()
                real_jobs = slurm_data.job_queue(limit=60)
            except Exception as e:
                registrar_error(e, contexto='dashboard: respaldo estatico slurm_data (accounts/jobs)')
    except Exception as e:
        registrar_error(e, contexto='dashboard: obtener datos del cluster')
        real_users, real_accounts, real_monthly, real_jobs = [], [], [], []
        real_overview = {}
        breakdown = {'users': [], 'software': [], 'nodes': [], 'totals': {}}

    # Normaliza los usuarios del snapshot/breakdown (claves 'name'/'pct') a la
    # estructura de user_usage() ('username'/'share_cpu') que espera el template.
    _users_norm = []
    for u in (breakdown.get('users') or []):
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

    cluster_summary = {
        'cpu_h': real_overview.get('cpu_h_total', 0),
        'gpu_h': real_overview.get('gpu_h_total', 0),
        'jobs': real_overview.get('jobs', 0),
        'users_active': real_overview.get('users_active', 0),
        'month_label': (real_monthly[-1] if real_monthly else {}).get('label', ''),
        'month_cpu_h': (real_monthly[-1] if real_monthly else {}).get('cpu_h', 0),
        'month_gpu_h': (real_monthly[-1] if real_monthly else {}).get('gpu_h', 0),
    }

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
    tot_cpu_h = sum(u['cpu_h'] for u in real_users) or 1

    proyectos_reales = db.session.query(Proyecto).join(SolicitudAprobada).join(Solicitud).all()

    db_proyectos = []
    for p in proyectos_reales:
        s = p.solicitud_aprobada.solicitud 

        # Control de acceso: sin rol de administrador solo se muestran
        # los proyectos propios (los del usuario en sesión).
        if not is_admin and s.id_usuario_solicitante != user_id:
            continue

        estado_mostrar = 'Activo'
        if s.fecha_finalizacion_estimada and s.fecha_finalizacion_estimada < datetime.now().date():
            estado_mostrar = 'Finalizado'

        investigador = s.nombre_solicitante or (s.usuario.nombre_apellido if s.usuario else "Usuario Desconocido")
        email = s.correo_solicitante or (s.usuario.correo_electronico if s.usuario else '') or ''
        username = email.split('@')[0].strip().lower()

        acct = account_de_investigador(investigador)

        # El consumo se busca por Account (modelo Slurm) y, si el volcado no
        # tiene esa cuenta, se cae al usuario Unix como antes.
        ra = real_by_account.get(acct)
        ru = real_by_user.get(username)
        fuente = None

        if ra and ra.get('jobs'):
            fuente = 'account'
            real = {
                'username': investigador,
                'jobs': ra['jobs'],
                'gpu_jobs': 0,
                'cpu_h': ra['cpu_h'],
                'gpu_h': ra['gpu_h'],
                'mem_gb_h': ra['mem_gb_h'],
                'share_cpu': int(ra['cpu_h'] / tot_cpu_h * 100),
            }
        elif ru:
            fuente = 'usuario'
            real = {
                'username': ru['username'],
                'jobs': ru['jobs'],
                'gpu_jobs': ru['gpu_jobs'],
                'cpu_h': ru['cpu_h'],
                'gpu_h': ru['gpu_h'],
                'mem_gb_h': ru['mem_gb_h'],
                'share_cpu': ru['share_cpu'],
            }
        else:
            real = {'username': username or '—', 'jobs': 0, 'gpu_jobs': 0,
                    'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0, 'share_cpu': 0}

        db_proyectos.append({
            'id': s.id_solicitud,
            'nombre': s.nombre_proyecto,
            'investigador': investigador,
            'acct': acct,
            'unix_user': username,
            'job': job_de_proyecto(s.nombre_proyecto),
            'origen_consumo': fuente,
            'recursos': s.detalles_mv or 'Recursos asignados',
            'estado': estado_mostrar,
            'fecha_fin': s.fecha_finalizacion_estimada.strftime('%Y-%m-%d') if s.fecha_finalizacion_estimada else 'N/A',
            'real': real,
        })

    # ── Alcance de los datos según el rol ───────────────────────────
    # El administrador ve el consumo de todo el clúster; el estudiante o
    # investigador solo lo relativo a sus propios proyectos (su Account,
    # su usuario Unix y sus jobs), sin KPIs ni gráficos globales.
    mis_accts = {p['acct'] for p in db_proyectos}
    mis_users = {p['unix_user'].lower() for p in db_proyectos if p.get('unix_user')}

    mis_kpis = {
        'cpu_h': sum(p['real']['cpu_h'] for p in db_proyectos),
        'gpu_h': sum(p['real']['gpu_h'] for p in db_proyectos),
        'jobs': sum(p['real']['jobs'] for p in db_proyectos),
        'proyectos': len(db_proyectos),
    }

    if not is_admin:
        real_users = [u for u in real_users
                      if (u.get('username') or '').lower() in mis_users]
        real_accounts = [a for a in real_accounts
                         if a.get('account') in mis_accts]
        real_jobs = [j for j in real_jobs
                     if j.get('account') in mis_accts
                     or (j.get('user') or '').lower() in mis_users]
        # Los agregados del clúster completo no se muestran a usuarios
        # normales: se vacían para que la vista no filtre consumo ajeno.
        breakdown = {'nodes': [], 'users': [], 'software': [], 'totals': {}}
        chart_monthly = {'labels': [], 'cpu_h': [], 'gpu_h': []}
        chart_software = {'labels': [], 'cpu_h': [], 'gpu_h': []}
        chart_nodes = {'labels': [], 'cpu_h': [], 'gpu_h': []}

    part_counts = {}
    for j in real_jobs:
        p = j.get('partition', '—')
        part_counts[p] = part_counts.get(p, 0) + 1
    chart_partitions = {
        'labels': list(part_counts.keys()),
        'jobs': list(part_counts.values()),
    }

    unread_count, unread_notifs = get_unread_notifications(user_id)
    return render_template('proyectos.html', is_admin=is_admin, proyectos=db_proyectos,
                           cluster=cluster_summary, mis_kpis=mis_kpis, real_users=real_users,
                           real_accounts=real_accounts, real_jobs=real_jobs,
                           tot_cpu_h=tot_cpu_h, breakdown=breakdown,
                           chart_monthly=chart_monthly, chart_software=chart_software,
                           chart_nodes=chart_nodes, chart_partitions=chart_partitions,
                           unread_count=unread_count, unread_notifs=unread_notifs)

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
    top_load = max((n['cpu_h'] for n in nodes_ctx), default=1) or 1

    total_cpu = 96
    total_ram = 512
    total_gpu = 4

    nodos = []
    for n in nodes_ctx:
        rel = min(int(n['cpu_h'] / top_load * 100), 100)
        estado = 'Activo' if rel > 0 else 'Ocioso'
        nodos.append({
            'nombre': n['name'],
            'cpu_uso': rel,
            'ram_uso': rel,
            'estado': estado,
            'jobs': n['jobs'],
            'cpu_h': n['cpu_h'],
            'gpu_h': n['gpu_h'],
            'gpu': 1 if n['is_gpu'] else 0,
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
        try:
            ssh = paramiko.SSHClient()
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            ssh.connect(
                hostname=ssh_config['host'],
                username=ssh_config['username'],
                password=ssh_config['password'],
                timeout=10
            )
            stdin, stdout, stderr = ssh.exec_command("top -bn1 | grep 'Cpu(s)' | awk '{print $2}'", timeout=10)
            cpu_live = float(stdout.read().decode().strip() or 0)
            stdin, stdout, stderr = ssh.exec_command("nproc", timeout=10)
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

from flask import session, redirect, url_for, abort

@app.route('/terminal')
def terminal():
    if 'user_id' not in session:
        return redirect(url_for('index'))
    is_admin = session.get('is_admin', False)
    user_id = session.get('user_id')
    user = db.session.get(Usuario, user_id)
    ssh_config = get_user_ssh_config(user.correo_electronico) if user else None
    unread_count, unread_notifs = get_unread_notifications(user_id)
    return render_template('terminal.html', is_admin=is_admin, ssh_config=ssh_config, unread_count=unread_count, unread_notifs=unread_notifs)

@app.route('/perfil')
def perfil():
    if 'user_id' not in session:
        return redirect(url_for('login'))
        
    user_id = session.get('user_id')
    user = db.session.get(Usuario, user_id)
    unread_count, unread_notifs = get_unread_notifications(user_id)
    is_admin = session.get('is_admin', False)
    
    return render_template('perfil.html', user=user, is_admin=is_admin, unread_count=unread_count, unread_notifs=unread_notifs)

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
        flash('Información de perfil actualizada', 'success')
    except Exception as e:
        registrar_error(e, contexto='perfil: actualizar nombre/correo del usuario')
        db.session.rollback()
        flash('Error: El correo electrónico ya está en uso', 'danger')
        
    return redirect(url_for('perfil'))

@app.route('/usuarios')
def lista_usuarios():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    db_usuarios_raw = Usuario.query.all()
    db_usuarios = []
    for u in db_usuarios_raw:
        db_usuarios.append({
            'id_usuario': u.id_usuario,
            'nombre_apellido': u.nombre_apellido,
            'correo_electronico': u.correo_electronico,
            'es_administrador': u.es_administrador,
            'foto_perfil': u.foto_perfil
        })
    
    user_id = session.get('user_id')
    unread_count, unread_notifs = get_unread_notifications(user_id)
    return render_template('usuarios.html', usuarios=db_usuarios, is_admin=True, unread_count=unread_count, unread_notifs=unread_notifs)

@app.route('/promover/<int:id>')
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
    
    if user.id_usuario == session.get('user_id'):
        session['is_admin'] = True
    
    flash(f'✓ {user.nombre_apellido} ahora es administrador', 'success')
    return redirect(url_for('lista_usuarios'))

@app.route('/degradar/<int:id>')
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
    
    if user.id_usuario == session.get('user_id'):
        session['is_admin'] = False
    
    flash(f'✓ Rol de administrador removido para {user.nombre_apellido}', 'info')
    return redirect(url_for('lista_usuarios'))

@app.route('/enviar-bienvenida-todos')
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
            </body></html>"""
        ok = enviar_correo(u.correo_electronico, 'Bienvenido a FNClust System', cuerpo)
        if ok:
            enviados += 1
        else:
            fallidos += 1

    flash(f'Correos enviados: {enviados} exitosos, {fallidos} fallidos.', 'success' if fallidos == 0 else 'warning')
    return redirect(url_for('lista_usuarios'))

@app.route('/cambiar_password', methods=['POST'])
def cambiar_password():
    if 'user_id' not in session:
        return redirect(url_for('index'))
    
    current_pw = request.form.get('current_password')
    new_pw = request.form.get('new_password')
    
    user = db.session.get(Usuario, session['user_id'])
    
    if bcrypt.check_password_hash(user.password_hash, current_pw):
        user.password_hash = bcrypt.generate_password_hash(new_pw).decode('utf-8')
        db.session.commit()
        flash('Contraseña actualizada con éxito', 'success')
    else:
        flash('La contraseña actual es incorrecta', 'danger')
        
    return redirect(url_for('perfil'))

# --- SSH Credentials ---
SSH_CREDENTIALS = {
    'fernandogustavonogueratorres@fpuna.edu.py': {
        'host': '192.168.1.9',
        'username': 'fnoguera',
        'password': '.fnoguera2026.'
    }
}

def get_user_ssh_config(user_email):
    return SSH_CREDENTIALS.get(user_email)


def enviar_correo(destinatario, asunto, cuerpo_html):
    try:
        msg = MIMEMultipart('alternative')
        msg['Subject'] = asunto
        msg['From'] = SMTP_FROM
        msg['To'] = destinatario
        msg.attach(MIMEText(cuerpo_html, 'html', 'utf-8'))
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=15) as server:
            server.starttls()
            server.login(SMTP_USERNAME, SMTP_PASSWORD)
            server.sendmail(SMTP_USERNAME, destinatario, msg.as_string())
        print(f"[CORREO] Enviado OK a {destinatario}")
        return True
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected) as e:
        registrar_error(e, contexto=f'enviar_correo: autenticacion/desconexion SMTP ({destinatario})')
        codigo = getattr(e, 'smtp_code', None)
        detalle = getattr(e, 'smtp_error', None)
        if isinstance(detalle, bytes):
            detalle = detalle.decode(errors='replace').strip()
        if isinstance(e, smtplib.SMTPServerDisconnected) and not detalle:
            detalle = 'Gmail cerro la conexion durante AUTH (535 Username and Password not accepted).'
        print(f"[CORREO] CREDENCIALES RECHAZADAS ({codigo or 'n/d'}) a {destinatario}: {detalle or e}")
        print(f"[CORREO]   Genera una Contraseña de Aplicacion NUEVA en "
              f"https://myaccount.google.com/apppasswords (requiere verificacion en 2 pasos) "
              f"y reemplazala en SMTP_PASSWORD.")
        return False
    except smtplib.SMTPException as e:
        registrar_error(e, contexto=f'enviar_correo: error SMTP ({destinatario})')
        print(f"[CORREO] ERROR SMTP a {destinatario}: {type(e).__name__}: {e}")
        return False
    except Exception as e:
        registrar_error(e, contexto=f'enviar_correo: error generico ({destinatario})')
        print(f"[CORREO] ERROR a {destinatario}: {type(e).__name__}: {e}")
        return False

def correo_destinatario_solicitud(solicitud):
    """Resuelve a quién se avisa sobre una solicitud.

    Prioriza el correo del solicitante y, si falta, cae al correo de la
    cuenta registrada que hizo el trámite.
    """
    if not solicitud:
        return None
    correo = (solicitud.correo_solicitante or '').strip()
    if correo:
        return correo
    usuario = db.session.get(Usuario, solicitud.id_usuario_solicitante)
    return usuario.correo_electronico if usuario else None


def get_unread_notifications(user_id):
    """Retorna (unread_count, unread_notifs) para un usuario dado."""
    count = Notificacion.query.filter_by(id_usuario_destino=user_id, leida=False).count()
    notifs = Notificacion.query.filter_by(id_usuario_destino=user_id, leida=False).order_by(Notificacion.fecha.desc()).limit(5).all()
    return count, notifs

@app.route('/terminal/exec', methods=['POST'])
def terminal_exec():
    if 'user_id' not in session:
        return jsonify({'error': 'No autorizado'}), 401
    
    user = db.session.get(Usuario, session['user_id'])
    if not user:
        return jsonify({'error': 'Usuario no encontrado'}), 404
    
    ssh_config = get_user_ssh_config(user.correo_electronico)
    if not ssh_config:
        return jsonify({'error': 'No tienes acceso SSH asignado'}), 403
    
    command = request.json.get('command', '')
    if not command.strip():
        return jsonify({'output': ''})
    
    blocked = ['rm -rf', 'mkfs', 'dd if=', 'shutdown', 'reboot', 'init 0', 'init 6']
    if any(cmd in command.lower() for cmd in blocked):
        return jsonify({'output': 'Comando bloqueado por seguridad\n'})
    
    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(
            hostname=ssh_config['host'],
            username=ssh_config['username'],
            password=ssh_config['password'],
            timeout=10
        )
        
        stdin, stdout, stderr = ssh.exec_command(command, timeout=30)
        output = stdout.read().decode('utf-8', errors='replace')
        error = stderr.read().decode('utf-8', errors='replace')
        ssh.close()
        
        if error:
            output += error
        
        if not output.strip():
            output = 'Comando ejecutado correctamente (sin salida)\n'
        
        return jsonify({'output': output})
    except paramiko.AuthenticationException as e:
        registrar_error(e, contexto='/terminal/exec: autenticacion SSH fallida')
        return jsonify({'output': 'Error: Autenticación SSH fallida\n'})
    except paramiko.SSHException as e:
        registrar_error(e, contexto='/terminal/exec: excepcion SSH')
        return jsonify({'output': f'Error SSH: {str(e)}\n'})
    except Exception as e:
        registrar_error(e, contexto='/terminal/exec: error de conexion SSH')
        return jsonify({'output': f'Error de conexión: {str(e)}\n'})

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

@app.route('/actualizar_foto', methods=['POST'])
def actualizar_foto():
    if 'user_id' not in session:
        return redirect(url_for('index'))
    
    if 'foto' not in request.files:
        flash('No se seleccionó ninguna imagen', 'danger')
        return redirect(url_for('perfil'))
    
    file = request.files['foto']
    if file.filename == '':
        flash('No se seleccionó ninguna imagen', 'danger')
        return redirect(url_for('perfil'))
    
    if file and allowed_file(file.filename):
        filename = secure_filename(f"user_{session['user_id']}_{file.filename}")
        file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
        
        user = db.session.get(Usuario, session['user_id'])
        user.foto_perfil = filename
        db.session.commit()
        
        flash('Foto de perfil actualizada', 'success')
    else:
        flash('Formato de archivo no permitido', 'danger')
        
    return redirect(url_for('perfil'))

# ═══════════════════════════════════════════════════════════════════════
#   CONFIGURACIÓN DEL SISTEMA — nombre del producto e icono (logo)
# ═══════════════════════════════════════════════════════════════════════

@app.route('/configuracion')
def configuracion():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    user = db.session.get(Usuario, session['user_id'])
    unread_count, unread_notifs = get_unread_notifications(session['user_id'])
    cfg = get_configuracion()
    return render_template('configuracion.html', user=user, is_admin=True,
                           unread_count=unread_count, unread_notifs=unread_notifs,
                           config=cfg,
                           slurm_status=get_slurm_status(),
                           slurm_secret_origen=_get_slurm_secret_origen(),
                           # No se extrae con pop: la clave debe seguir visible
                           # aunque el administrador recargue la página.
                           nueva_clave=session.get('_nueva_clave_hmac'))

@app.route('/configuracion/guardar', methods=['POST'])
def guardar_configuracion():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    cfg = get_configuracion()
    logo_dir = os.path.join(app.root_path, 'static', 'img')

    nombre = request.form.get('nombre_producto', '').strip()
    if nombre:
        cfg.nombre_producto = nombre

    if 'logo' in request.files and request.files['logo'].filename:
        file = request.files['logo']
        if file and allowed_file(file.filename):
            ext = file.filename.rsplit('.', 1)[1].lower()
            filename = secure_filename(f"logo_producto_{datetime.now().strftime('%Y%m%d%H%M%S')}.{ext}")
            file.save(os.path.join(logo_dir, filename))

            old = cfg.logo
            cfg.logo = filename
            if old and old != 'logo-FNC.png' and old != filename:
                old_path = os.path.join(logo_dir, old)
                if os.path.exists(old_path):
                    try:
                        os.remove(old_path)
                    except OSError:
                        pass
        else:
            flash('Formato de archivo no permitido. Use PNG, JPG o GIF.', 'danger')
            return redirect(url_for('configuracion'))

    if request.form.get('logo_default'):
        old = cfg.logo
        cfg.logo = 'logo-FNC.png'
        if old and old != 'logo-FNC.png':
            old_path = os.path.join(logo_dir, old)
            if os.path.exists(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass

    db.session.commit()
    flash('Configuración del sistema actualizada correctamente.', 'success')
    return redirect(url_for('configuracion'))

# ═══════════════════════════════════════════════════════════════════════
#   API REST SLURM — Endpoints
# ═══════════════════════════════════════════════════════════════════════

@app.route('/configuracion/rotar-clave-slurm', methods=['POST'])
def rotar_clave_slurm():
    """Genera una nueva clave HMAC y la muestra una única vez en /configuracion.
    La clave anterior deja de funcionar inmediatamente."""
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    nueva = secrets.token_urlsafe(48)
    cfg = get_configuracion()
    cfg.slurm_hmac_secret = nueva
    db.session.commit()

    session['_nueva_clave_hmac'] = nueva
    flash('Clave HMAC rotada. Copiala AHORA y actualizá la variable '
          'SLURM_HMAC_SECRET en el clúster. La clave anterior ya no funciona.', 'warning')
    return redirect(url_for('configuracion'))


@app.route('/configuracion/descartar-clave-slurm', methods=['POST'])
def descartar_clave_slurm():
    """Oculta la clave HMAC recién rotada. La clave sigue activa en el servidor."""
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    session.pop('_nueva_clave_hmac', None)
    flash('La clave se ocultó de esta pantalla. Seguí activa en el servidor; '
          'si no la copiaste, rotala de nuevo.', 'info')
    return redirect(url_for('configuracion'))


@app.route('/api/slurm/push', methods=['GET'])
def api_slurm_push_info():
    """GET informativo: este endpoint solo acepta POST firmado (HMAC)."""
    return jsonify({
        'endpoint': '/api/slurm/push',
        'metodo': 'POST',
        'nota': 'Recibe snapshots del clúster via POST, firmados con HMAC-SHA256 '
                '(headers X-Signature, X-Timestamp, X-Nonce).',
        'estado': 'ok',
    })


@app.route('/api/slurm/push', methods=['POST'])
@verify_hmac
def api_slurm_push():
    """Recepción de snapshot del clúster. Requiere firma HMAC-SHA256."""
    try:
        payload = request.get_json(force=True, silent=False)
    except Exception:
        return jsonify({'error': 'JSON inválido'}), 400

    if not isinstance(payload, dict):
        return jsonify({'error': 'El payload debe ser un objeto JSON'}), 400

    cluster = str(payload.get('cluster', 'nidtec'))[:64]
    data = payload.get('data')
    if not isinstance(data, dict):
        return jsonify({'error': "Falta la clave 'data' con el snapshot"}), 400

    ip_origen = (request.headers.get('X-Forwarded-For', request.remote_addr or '') or '').split(',')[0].strip()
    bytes_recibidos = len(request.get_data() or b'')

    snap = SlurmSnapshot(
        cluster=cluster,
        payload=payload,
        ip_origen=ip_origen,
        bytes_recibidos=bytes_recibidos,
    )
    db.session.add(snap)
    db.session.commit()

    # Limpieza perezosa: mantener solo los últimos 500 snapshots
    try:
        total = SlurmSnapshot.query.count()
        if total > 500:
            sobrantes = (SlurmSnapshot.query
                         .order_by(SlurmSnapshot.timestamp.asc())
                         .limit(total - 500).all())
            for s in sobrantes:
                db.session.delete(s)
            db.session.commit()
    except Exception as e:
        registrar_error(e, contexto='api_slurm_push: limpieza de snapshots antiguos')
        db.session.rollback()

    return jsonify({
        'ok': True,
        'id': snap.id,
        'cluster': cluster,
        'recibido_en': datetime.utcnow().isoformat() + 'Z',
    }), 200


@app.route('/api/slurm/status', methods=['GET'])
def api_slurm_status():
    """Estado del último push. Lo consume el front (polling cada 60 s)."""
    if 'user_id' not in session or not session.get('is_admin'):
        return jsonify({'ok': False, 'error': 'no-autorizado'}), 403

    st = get_slurm_status()
    return jsonify({
        'ok': True,
        'last_push': st['last_push'].timestamp() if st['last_push'] else None,
        'last_push_fmt': st['last_push'].strftime('%d/%m/%Y %H:%M:%S') if st['last_push'] else None,
        'segundos_desde_ultimo_push': st['segundos_desde_ultimo_push'],
        'ip_origen': st['ip_origen'],
        'cluster': st['cluster'],
        'total_recibidos': st['total_recibidos'],
    })

@app.after_request
def no_cache(response):
    if 'user_id' in session:
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    return response

@app.route('/logout')
def logout():
    session.clear()
    resp = make_response(redirect(url_for('index')))
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0, post-check=0, pre-check=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp

# ═══════════════════════════════════════════════════════════════════════
#   CSV IMPORT — Carga masiva de solicitudes antiguas
# ═══════════════════════════════════════════════════════════════════════

ALLOWED_CSV_EXTENSIONS = {'csv'}

def allowed_csv_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_CSV_EXTENSIONS

def parse_si_no(val):
    if val is None:
        return False
    s = str(val).strip().upper()
    return s in ('SI', 'SÍ', 'YES', 'TRUE', '1', 'ON')

def parse_date_flex(val):
    if not val or not str(val).strip():
        return None
    s = str(val).strip()
    for fmt in ('%d/%m/%Y', '%Y-%m-%d', '%d-%m-%Y'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None

@app.route('/cargar-csv', methods=['GET', 'POST'])
def cargar_csv():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    resultado = None

    if request.method == 'POST':
        if 'csv_file' not in request.files:
            flash('No se seleccionó ningún archivo.', 'danger')
            return redirect(request.url)

        file = request.files['csv_file']
        if file.filename == '':
            flash('Nombre de archivo vacío.', 'danger')
            return redirect(request.url)

        if not allowed_csv_file(file.filename):
            flash('Solo se permiten archivos .csv', 'danger')
            return redirect(request.url)

        try:
            content = file.read().decode('utf-8-sig')
        except Exception:
            try:
                content = file.read().decode('latin-1')
            except Exception:
                flash('No se pudo leer el archivo. Verificá la codificación (UTF-8).', 'danger')
                return redirect(request.url)

        reader = csv.DictReader(io.StringIO(content))
        if not reader.fieldnames:
            flash('El CSV no tiene encabezados o está vacío.', 'danger')
            return redirect(request.url)

        col_map = {}
        for col in reader.fieldnames:
            c = col.strip().lower().replace(' ', '_').replace('-', '_').replace('/', '_').replace('á', 'a').replace('é', 'e').replace('í', 'i').replace('ó', 'o').replace('ú', 'u')
            col_map[col] = c

        admin_user_id = session['user_id']
        insertadas = 0
        omitidas = 0
        errores = []

        for idx, row in enumerate(reader, start=2):
            try:
                def get_val(*keys):
                    for k in keys:
                        norm = k.strip().lower().replace(' ', '_').replace('-', '_').replace('á', 'a').replace('é', 'e').replace('í', 'i').replace('ó', 'o').replace('ú', 'u')
                        for orig, mapped in col_map.items():
                            if mapped == norm:
                                v = row.get(orig, '').strip()
                                if v:
                                    return v
                    return ''

                nombre_solicitante = get_val('nombre_solicitante', 'nombre')
                correo_solicitante = get_val('correo_solicitante', 'correo', 'email')
                facultad           = get_val('facultad')
                carrera            = get_val('carrera')
                nombre_proyecto    = get_val('nombre_proyecto', 'proyecto')
                asignatura_modulo  = get_val('asignatura_modulo', 'asignatura', 'modulo')
                profesor_tutor     = get_val('profesor_tutor', 'tutor')
                software_requerido = get_val('software_requerido', 'software')
                observaciones      = get_val('observaciones')
                autorizado_por     = get_val('autorizado_por', 'autorizado')
                detalles_mv        = get_val('detalles_mv', 'detalles')

                estado = get_val('estado')
                if not estado:
                    estado = 'PENDIENTE'
                estado = estado.upper()
                if estado == 'FINALIZADO':
                    estado = 'ACEPTADA'
                if estado not in ('PENDIENTE', 'ACEPTADA', 'RECHAZADA'):
                    estado = 'PENDIENTE'

                fecha_inicio_str          = get_val('fecha_inicio')
                fecha_fin_str             = get_val('fecha_finalizacion_estimada', 'fecha_fin', 'fecha_finalizacion')
                fecha_solicitud_str       = get_val('fecha_solicitud')

                acceso_nodos_str   = get_val('acceso_nodos', 'nodos')
                maquina_virtual_str = get_val('maquina_virtual', 'mv', 'vm')

                id_usuario = None
                if correo_solicitante:
                    user = Usuario.query.filter_by(correo_electronico=correo_solicitante).first()
                    if user:
                        id_usuario = user.id_usuario
                if id_usuario is None:
                    id_usuario = admin_user_id

                if not nombre_proyecto:
                    omitidas += 1
                    continue

                acceso_nodos_val = parse_si_no(acceso_nodos_str)
                maquina_virtual_val = parse_si_no(maquina_virtual_str)

                solicitud = Solicitud(
                    id_usuario_solicitante=id_usuario,
                    facultad=facultad,
                    carrera=carrera,
                    nombre_proyecto=nombre_proyecto,
                    asignatura_modulo=asignatura_modulo,
                    profesor_tutor=profesor_tutor,
                    software_requerido=software_requerido,
                    fecha_inicio=parse_date_flex(fecha_inicio_str) or datetime.now().date(),
                    fecha_finalizacion_estimada=parse_date_flex(fecha_fin_str) or datetime.now().date(),
                    observaciones=observaciones,
                    fecha_solicitud=parse_date_flex(fecha_solicitud_str) or datetime.now().date(),
                    nombre_solicitante=nombre_solicitante,
                    correo_solicitante=correo_solicitante,
                    estado=estado,
                    acceso_nodos=acceso_nodos_val,
                    maquina_virtual=maquina_virtual_val,
                    autorizado_por=autorizado_por,
                    detalles_mv=detalles_mv
                )
                db.session.add(solicitud)

                if estado == 'ACEPTADA':
                    db.session.flush()
                    num_resolucion = f"RES-CSV-{datetime.now().year}-{solicitud.id_solicitud:03d}"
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
                        id_administrador_autorizante=admin_user_id,
                        usuario_sistema_creado=f"usr_{solicitud.id_solicitud}",
                        acceso_nodos_fisicos=acceso_nodos_val,
                        requiere_maquina_virtual=maquina_virtual_val,
                        observaciones=observaciones
                    )
                    db.session.add(nuevo_proyecto)

                db.session.flush()
                registrar_historial(
                    id_solicitud=solicitud.id_solicitud,
                    estado_anterior=None,
                    estado_nuevo=estado,
                    id_usuario=admin_user_id,
                    observacion='Solicitud importada por CSV'
                )

                insertadas += 1

            except Exception as e:
                registrar_error(e, contexto=f'cargar_csv: fila {idx}')
                errores.append(f'Fila {idx}: {str(e)}')
                omitidas += 1
                continue

        try:
            db.session.commit()
        except Exception as e:
            registrar_error(e, contexto='cargar_csv: commit final de la importacion')
            db.session.rollback()
            errores.append('Error al guardar en la base de datos. Operación revertida.')
            insertadas = 0

        resultado = {
            'insertadas': insertadas,
            'omitidas': omitidas,
            'errores': errores
        }

        if insertadas > 0:
            flash(f'✓ {insertadas} solicitudes importadas correctamente.', 'success')
        if omitidas > 0:
            flash(f'⚠ {omitidas} filas omitidas (revisá la tabla de resultados).', 'warning')

        return render_template('cargar_csv.html', resultado=resultado)

    return render_template('cargar_csv.html', resultado=None)

@app.route('/exportar-csv')
def exportar_csv():
    if 'user_id' not in session:
        return redirect(url_for('index'))

    is_admin = session.get('is_admin', False)
    user_id = session.get('user_id')

    if is_admin:
        solicitudes = Solicitud.query.order_by(Solicitud.id_solicitud.desc()).all()
    else:
        solicitudes = Solicitud.query.filter_by(id_usuario_solicitante=user_id).order_by(Solicitud.id_solicitud.desc()).all()

    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow([
        'ID', 'Nombre Solicitante', 'Correo Solicitante', 'Facultad', 'Carrera',
        'Nombre Proyecto', 'Asignatura_Modulo', 'Profesor_Tutor',
        'Software Requerido', 'Estado', 'Observaciones',
        'Fecha Solicitud', 'Fecha Inicio', 'Fecha Finalizacion_Estimada',
        'Acceso Nodos', 'Maquina Virtual', 'Detalles MV', 'Autorizado_Por'
    ])

    for s in solicitudes:
        estado_mostrar = s.estado
        if s.estado == 'ACEPTADA' and s.fecha_finalizacion_estimada and s.fecha_finalizacion_estimada < datetime.now().date():
            estado_mostrar = 'FINALIZADO'

        writer.writerow([
            s.id_solicitud,
            s.nombre_solicitante,
            s.correo_solicitante,
            s.facultad,
            s.carrera,
            s.nombre_proyecto,
            s.asignatura_modulo,
            s.profesor_tutor,
            s.software_requerido,
            estado_mostrar,
            s.observaciones,
            s.fecha_solicitud,
            s.fecha_inicio,
            s.fecha_finalizacion_estimada,
            'SÍ' if s.acceso_nodos else 'NO',
            'SÍ' if s.maquina_virtual else 'NO',
            s.detalles_mv or '',
            s.autorizado_por or ''
        ])

    csv_bytes = output.getvalue().encode('utf-8-sig')
    response = make_response(csv_bytes)
    response.headers['Content-Type'] = 'text/csv; charset=utf-8-sig'
    response.headers['Content-Disposition'] = f'attachment; filename=solicitudes_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv'
    return response

@app.route('/solicitudes/borrar-todas', methods=['POST'])
def borrar_todas_solicitudes():
    if 'user_id' not in session or not session.get('is_admin'):
        flash('Acceso no autorizado', 'danger')
        return redirect(url_for('index'))

    try:
        db.session.execute(db.text("DELETE FROM recursos"))
        HistorialSolicitud.query.delete()
        Proyecto.query.delete()
        SolicitudAprobada.query.delete()
        Solicitud.query.delete()
        db.session.commit()
        flash('Todas las solicitudes y sus registros asociados fueron eliminados.', 'success')
    except Exception as e:
        registrar_error(e, contexto='borrar_todas_solicitudes: eliminar registros en cascada')
        db.session.rollback()
        flash(f'Error al borrar solicitudes: {str(e)}', 'danger')

    return redirect(request.referrer or url_for('dashboard'))

@app.route('/notificaciones/limpiar')
def limpiar_notificaciones():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    
    Notificacion.query.filter_by(id_usuario_destino=session['user_id']).update({Notificacion.leida: True})
    db.session.commit()
    return redirect(request.referrer or url_for('dashboard'))

@app.context_processor
def inject_globals():
    ctx = {}
    if 'user_id' in session:
        user = db.session.get(Usuario, session['user_id'])
        ctx['user'] = user
        ctx['is_admin'] = user.es_administrador if user else False
        notifs = Notificacion.query.filter_by(id_usuario_destino=session['user_id'], leida=False).order_by(Notificacion.fecha.desc()).limit(5).all()
        count = Notificacion.query.filter_by(id_usuario_destino=session['user_id'], leida=False).count()
        ctx['unread_notifs'] = notifs
        ctx['unread_count'] = count
    else:
        ctx['user'] = None
        ctx['is_admin'] = False
        ctx['unread_notifs'] = []
        ctx['unread_count'] = 0
    return ctx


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

    nueva_noticia = Noticia(titulo=titulo, descripcion=descripcion, fecha_evento=fecha_evento,
                            autor_id=session['user_id'], es_importante=es_importante)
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
        enviados, fallidos = 0, 0
        for correo in correos:
            ok = enviar_correo(correo, f"{'[IMPORTANTE] ' if es_importante else ''}{titulo}", cuerpo)
            if ok:
                enviados += 1
            else:
                fallidos += 1
        flash(f'Correo enviado a {enviados} usuarios' + (f' ({fallidos} fallaron)' if fallidos else '') + '.', 'success')

    flash('Noticia creada correctamente.', 'success')
    return redirect(url_for('noticias'))

@app.route('/noticias/eliminar/<int:id>')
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

# ═══════════════════════════════════════════════════════════════════════
#   OPEN CODE ADMIN PANEL — Job Submission + Embedded Terminal
# ═══════════════════════════════════════════════════════════════════════

@app.route('/admin/open-code')
@app.route('/administracion')
def admin_open_code():
    """Renderiza el panel de administración Open Code con formulario y terminal."""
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
    """Recibe datos del formulario, genera script SBATCH y ejecuta sbatch."""
    if 'user_id' not in session or not session.get('is_admin'):
        return jsonify({'error': 'No autorizado'}), 401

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
        sbatch_lines.append('scontrol show job $SLURM_JOB_ID')

    full_script = '\n'.join(sbatch_lines)

    try:
        with tempfile.NamedTemporaryFile(mode='w', suffix='.sh', delete=False, encoding='utf-8') as f:
            f.write(full_script)
            tmp_path = f.name

        result = subprocess.run(
            ['sbatch', tmp_path],
            capture_output=True, text=True, timeout=30, cwd='/tmp'
        )

        try:
            os.unlink(tmp_path)
        except Exception:
            pass

        if result.returncode != 0:
            return jsonify({'error': f'sbatch falló: {result.stderr.strip()}'}), 500

        m = re.search(r'Submitted batch job (\d+)', result.stdout)
        job_id = m.group(1) if m else 'desconocido'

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
        return jsonify({'error': f'Error interno: {str(e)}'}), 500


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
        registrar_error(e, contexto='_pty_read_loop: lectura del terminal (fallo inesperado)')
    finally:
        _cleanup_terminal(sid)

def _cleanup_terminal(sid):
    with _active_terminals_lock:
        entry = _active_terminals.pop(sid, None)
    if entry:
        mfd, pid = entry['master_fd'], entry['pid']
        try:
            os.kill(pid, signal.SIGKILL)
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
            os.execve('/bin/bash', ['/bin/bash', '--login'], os.environ)

        os.close(sfd)

        with _active_terminals_lock:
            _active_terminals[sid] = {'master_fd': mfd, 'pid': pid}

        t = threading.Thread(target=_pty_read_loop, args=(sid, mfd, pid), daemon=True)
        with _active_terminals_lock:
            _active_terminals[sid]['thread'] = t
        t.start()

        emit('terminal:started', {'ok': True})

    except Exception as e:
        registrar_error(e, contexto='terminal:start: iniciar terminal PTY')
        emit('terminal:output', {'data': f'Error al iniciar terminal: {str(e)}\n'})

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


# ─────────────────────────────────────────────────────────────────────
#  DETECCIÓN GLOBAL DE ERRORES
#  Captura cualquier excepción no controlada y la registra con la
#  ubicación exacta (archivo:línea) dentro de la carpeta del proyecto.
# ─────────────────────────────────────────────────────────────────────
from werkzeug.exceptions import HTTPException


@app.errorhandler(Exception)
def _manejar_error_global(e):
    if isinstance(e, HTTPException):
        return e
    registro = registrar_error(e, contexto='Peticion HTTP no manejada')
    ubicacion = f"{registro['archivo']}:{registro['linea']}"
    if request.path.startswith('/api/'):
        return jsonify({'error': 'Error interno del servidor',
                        'ubicacion': ubicacion}), 500
    return render_template('error.html', registro=registro), 500


@app.errorhandler(404)
def _manejar_error_404(e):
    if request.path.startswith('/api/'):
        return jsonify({'error': 'Recurso no encontrado'}), 404
    return render_template('error.html', registro=None, codigo=404,
                           mensaje='La pagina que buscas no existe.'), 404


# Excepciones fuera del ciclo de peticiones (hilos, arranque, scripts).
def _hook_excepcion(tipo, valor, tb):
    if valor is not None:
        registrar_error(valor, contexto='Excepcion no capturada (fuera de peticion)')
    sys.__excepthook__(tipo, valor, tb)


sys.excepthook = _hook_excepcion

if hasattr(threading, 'excepthook'):
    def _hook_hilo(args):
        if args.exc_value is not None:
            nombre = args.thread.name if args.thread else 'desconocido'
            registrar_error(args.exc_value,
                            contexto=f'Hilo en segundo plano: {nombre}')
    threading.excepthook = _hook_hilo


# ── Panel web de errores (solo administradores) ──────────────────────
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


def run_migrations():
    """Migraciones idempotentes del esquema. Se ejecuta al importar el módulo."""
    with app.app_context():
        try:
            db.create_all()

            # Migración: columna es_importante en noticias
            db.session.execute(db.text(
                "ALTER TABLE noticias ADD COLUMN IF NOT EXISTS es_importante BOOLEAN DEFAULT false"
            ))

            # Migración: tabla historial_solicitudes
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

            # Migración: columna slurm_hmac_secret en configuracion_sistema
            db.session.execute(db.text(
                "ALTER TABLE configuracion_sistema "
                "ADD COLUMN IF NOT EXISTS slurm_hmac_secret CHARACTER VARYING(255)"
            ))

            # Migración: tabla slurm_snapshots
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

            db.session.commit()
        except Exception as e:
            registrar_error(e, contexto='run_migrations: crear o actualizar tablas')
            db.session.rollback()


run_migrations()


if __name__ == '__main__':
    socketio.run(app, debug=True, port=5000, allow_unsafe_werkzeug=True)