# -*- coding: utf-8 -*-
"""
Sistema centralizado de deteccion de errores del CLUSTER NIDTEC.

Cada vez que ocurre un error (controlado o no), este modulo:

  1. Localiza el punto EXACTO dentro de la carpeta del proyecto donde se
     origino el problema, reportando ``archivo.py:linea``.
  2. Guarda el detalle en ``logs/errores.log`` (una linea JSON por error).
  3. Imprime un banner bien visible en la consola.

Asi, al ver un error, se sabe de inmediato que archivo de la carpeta revisar.

El modulo no depende de Flask ni de SQLAlchemy: puede importarse desde
cualquier script (app.py, slurm_data.py, virtual_cluster.py, etc.).
"""

import os
import sys
import json
import traceback
from datetime import datetime

# Ruta raiz del proyecto (donde vive este archivo).
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, 'logs')
LOG_FILE = os.path.join(LOG_DIR, 'errores.log')
MAX_BYTES = 2 * 1024 * 1024  # rotar el log si supera ~2 MB

# Archivos del propio sistema de errores: no cuentan como "origen".
_ARCHIVOS_INTERNOS = {os.path.abspath(__file__)}

# Carpetas que no son codigo del proyecto aunque esten dentro de la raiz.
_CARPETAS_EXCLUIDAS = {
    '.git', '.hg', '.svn', 'venv', '.venv', 'env', 'site-packages',
    '__pycache__', 'node_modules', '.pytest_cache',
}


# ─────────────────────────────────────────────────────────────────────
#  Localizacion del error dentro de la carpeta
# ─────────────────────────────────────────────────────────────────────
def _dentro_del_proyecto(ruta):
    """True si ``ruta`` pertenece al proyecto (y no es este modulo)."""
    if not ruta:
        return False
    try:
        abs_ruta = os.path.abspath(ruta)
    except Exception:
        return False
    if abs_ruta in _ARCHIVOS_INTERNOS:
        return False
    try:
        if os.path.commonpath([abs_ruta, BASE_DIR]) != BASE_DIR:
            return False
    except ValueError:
        return False
    relativa = os.path.relpath(abs_ruta, BASE_DIR)
    partes = relativa.replace('\\', '/').split('/')
    return not any(p in _CARPETAS_EXCLUIDAS for p in partes)


def _ubicacion_origen(tb):
    """Ultimo frame del traceback que cae dentro de la carpeta del proyecto."""
    if tb is None:
        return None
    origen = None
    for frame in traceback.extract_tb(tb):
        if _dentro_del_proyecto(frame.filename):
            origen = frame
    return origen


def _ubicacion_actual(skip=1):
    """Frame de quien llama (saltando los archivos internos de este modulo)."""
    frame = sys._getframe(skip)
    while frame is not None and os.path.abspath(frame.f_code.co_filename) in _ARCHIVOS_INTERNOS:
        frame = frame.f_back
    if frame is None:
        return None
    return (frame.f_code.co_filename, frame.f_lineno, frame.f_code.co_name)


def _relativa(ruta):
    try:
        return os.path.relpath(os.path.abspath(ruta), BASE_DIR).replace('\\', '/')
    except Exception:
        return ruta


def _contexto_http():
    """Datos de la peticion actual, si estamos dentro de una."""
    datos = {}
    try:
        from flask import request, session, has_request_context
        if has_request_context():
            datos['ruta'] = f"{request.method} {request.path}"
            try:
                uid = session.get('user_id')
                if uid is not None:
                    datos['usuario'] = session.get('user_name') or f'id:{uid}'
            except Exception:
                pass
    except Exception:
        pass
    return datos


# ─────────────────────────────────────────────────────────────────────
#  Escritura y consola
# ─────────────────────────────────────────────────────────────────────
def _rotar_si_hace_falta():
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > MAX_BYTES:
            backup = LOG_FILE + '.1'
            if os.path.exists(backup):
                os.remove(backup)
            os.replace(LOG_FILE, backup)
    except Exception:
        pass


def _escribir_log(registro):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        _rotar_si_hace_falta()
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(json.dumps(registro, ensure_ascii=False) + '\n')
    except Exception:
        pass


def _imprimir_banner(registro):
    sep = '=' * 72
    lineas = [
        '',
        sep,
        '  [!] ERROR DETECTADO -- revisar la carpeta del proyecto',
        sep,
        f'  Revisar  : {registro["archivo"]}:{registro["linea"]}',
        f'  Funcion  : {registro["funcion"]}()',
        f'  Tipo     : {registro["tipo"]}',
        f'  Mensaje  : {registro["mensaje"]}',
    ]
    if registro.get('contexto'):
        lineas.append(f'  Contexto : {registro["contexto"]}')
    if registro.get('ruta'):
        lineas.append(f'  Peticion : {registro["ruta"]}')
    if registro.get('usuario'):
        lineas.append(f'  Usuario  : {registro["usuario"]}')
    lineas.append(sep)
    lineas.append('')
    try:
        print('\n'.join(lineas), flush=True)
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────────────
#  API publica
# ─────────────────────────────────────────────────────────────────────
def registrar_error(exc=None, contexto=None, extra=None, mostrar_banner=True):
    """Registra un error y devuelve el diccionario con su ubicacion.

    Parametros
    ----------
    exc : BaseException | None
        La excepcion capturada. Si es ``None`` se usa el frame que llama.
    contexto : str | None
        Descripcion corta de que se estaba haciendo (ej. "Enviar solicitud").
    extra : dict | None
        Datos adicionales utiles para depurar.
    mostrar_banner : bool
        Si ``True`` (por defecto) imprime el banner en consola.
    """
    if exc is None:
        exc = RuntimeError('Error sin excepcion asociada')
    tb = getattr(exc, '__traceback__', None)

    frame_origen = _ubicacion_origen(tb)
    if frame_origen is not None:
        archivo = _relativa(frame_origen.filename)
        linea = frame_origen.lineno
        funcion = frame_origen.name
    else:
        actual = _ubicacion_actual(skip=1)
        if actual:
            archivo, linea, funcion = _relativa(actual[0]), actual[1], actual[2]
        else:
            archivo, linea, funcion = 'desconocido', 0, '?'

    registro = {
        'fecha': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'tipo': type(exc).__name__,
        'mensaje': str(exc)[:1000],
        'archivo': archivo,
        'linea': linea,
        'funcion': funcion,
        'contexto': contexto,
    }
    registro.update(_contexto_http())
    if extra:
        registro['extra'] = extra
    try:
        registro['traceback'] = ''.join(
            traceback.format_exception(type(exc), exc, tb)
        )[:8000]
    except Exception:
        registro['traceback'] = ''

    _escribir_log(registro)
    if mostrar_banner:
        _imprimir_banner(registro)
    return registro


def leer_errores(limit=200):
    """Devuelve los ultimos ``limit`` errores (mas recientes primero)."""
    registros = []
    if not os.path.exists(LOG_FILE):
        return registros
    try:
        with open(LOG_FILE, 'r', encoding='utf-8') as f:
            lineas = f.readlines()
    except Exception:
        return registros

    for linea in lineas[-limit:]:
        linea = linea.strip()
        if not linea:
            continue
        try:
            registros.append(json.loads(linea))
        except Exception:
            continue
    registros.reverse()
    return registros


def resumen_por_ubicacion(limit=100000):
    """Cuenta cuantos errores hay por cada ``archivo:linea``."""
    conteo = {}
    for r in leer_errores(limit=limit):
        clave = f"{r.get('archivo', '?')}:{r.get('linea', 0)}"
        conteo[clave] = conteo.get(clave, 0) + 1
    return conteo


def limpiar_errores():
    """Vacia el archivo de log. Devuelve ``True`` si tuvo exito."""
    try:
        if os.path.exists(LOG_FILE):
            os.remove(LOG_FILE)
        return True
    except Exception:
        return False
