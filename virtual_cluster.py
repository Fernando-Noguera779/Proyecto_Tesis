# -*- coding: utf-8 -*-
"""CLUSTER NIDTEC - Simulador de clúster virtual (prueba end-to-end).

Simula el flujo completo antes de usar un clúster Slurm real:

    python virtual_cluster.py bootstrap     # 1) crea usuarios demo + solicitudes (PENDIENTE)
    python virtual_cluster.py aprobar       # 2) aprueba las solicitudes (como haría un admin)
    python virtual_cluster.py provision     # 3) crea Accounts/QOS/asociaciones (sacctmgr simulado)
    python virtual_cluster.py run           # 4) simula jobs y envía snapshots a la web (daemon)
    python virtual_cluster.py push          #     alternativa: envía un único snapshot
    python virtual_cluster.py estado        #     ver el estado simulado del clúster
    python virtual_cluster.py reset         #     borrar el estado del simulador

Recursos simulados: c1·c2·c3 (compartidos) y c4 (exclusivo) — 32 CPUs,
128 GB RAM y 1 GPU por nodo.  Cada proyecto aprobado se convierte en un
Account de Slurm con su QOS (GrpTRES) y su asociación, igual que haría
sacctmgr; los jobs generados se contabilizan por account y se envían al
endpoint /api/slurm/push (firmado HMAC) que consume el panel web.
"""
import argparse
import hashlib
import hmac
import json
import os
import random
import secrets
import sys
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
from collections import defaultdict
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(BASE_DIR, 'virtual_cluster_state.json')


def _cargar_env_local():
    """Carga BASE_DIR/.env (mismas variables que la app)."""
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


def _url_bd():
    url = os.environ.get('DATABASE_URL')
    if url:
        return url
    from urllib.parse import quote_plus
    usuario = os.environ.get('DB_USER') or 'postgres'
    password = os.environ.get('DB_PASSWORD') or ''
    host = os.environ.get('DB_HOST') or 'localhost'
    puerto = os.environ.get('DB_PORT') or '5432'
    nombre = os.environ.get('DB_NAME') or 'CLUSTER_NIDTEC'
    return (f"postgresql://{usuario}:{quote_plus(password)}"
            f"@{host}:{puerto}/{nombre}")


DB_URI = os.environ.get('NIDTEC_DB_URI') or _url_bd()
WEB_URL = os.environ.get('WEB_URL') or 'http://127.0.0.1:5000'

# (nombre, cpus, mem_gb, gpu)  —— inventario del clúster virtual
NODES = [
    {'name': 'c1', 'cpus': 32, 'mem_gb': 128, 'gpu': 0},
    {'name': 'c2', 'cpus': 32, 'mem_gb': 128, 'gpu': 0},
    {'name': 'c3', 'cpus': 32, 'mem_gb': 128, 'gpu': 0},
    {'name': 'c4', 'cpus': 32, 'mem_gb': 128, 'gpu': 1},
]
NODE_BY_NAME = {n['name']: n for n in NODES}
PARTITIONS = {
    'normal': ['c1', 'c2', 'c3'],
    'gpu': ['c4'],
}

# Política por defecto al aprobar (mismo orden que la UI: 50/30/20)
DEFAULT_POLICY = [
    {'fairshare': 50, 'grptres': 'cpu=64,gres/gpu=2', 'gpu': 2, 'maxwall': '07-00:00:00'},
    {'fairshare': 30, 'grptres': 'cpu=48,gres/gpu=1', 'gpu': 1, 'maxwall': '03-00:00:00'},
    {'fairshare': 20, 'grptres': 'cpu=32',            'gpu': 0, 'maxwall': '01-00:00:00'},
]

# Password por defecto de los usuarios demo
DEMO_PASSWORD = 'demo1234'


def _tipo_software(texto):
    """Devuelve el tipo de software que usa el proyecto (para 'Jobs por software')."""
    t = (texto or '').lower()
    prioridades = [
        ('TensorFlow', ('tensorflow', 'keras', 'tf.keras', 'tf ')),
        ('PyTorch', ('pytorch', 'torch')),
        ('CUDA', ('cuda',)),
        ('OpenFOAM', ('openfoam',)),
        ('GROMACS', ('gromacs',)),
        ('LAMMPS', ('lammps', 'lmp')),
        ('BLAST', ('blast', 'ncbi')),
        ('MPI', ('mpi', 'openmpi')),
        ('Matlab', ('matlab',)),
        ('Python', ('python', 'numpy', 'pandas', 'sklearn', 'scipy')),
    ]
    for nombre, kws in prioridades:
        if any(k in t for k in kws):
            return nombre
    return 'Otras aplicaciones'

# ── Datos demo: usuarios + solicitudes ──────────────────────────────
DEMO = [
    {
        'email': 'mlopez@demo.edu',
        'nombre': 'Maria Lopez',
        'facultad': 'Politécnica',
        'carrera': 'Ingeniería Informática',
        'proyecto': 'Clasificación de imágenes satelitales',
        'modulo': 'Cómputo de Alto Rendimiento',
        'tutor': 'Dr. Fernando Noguera',
        'software': 'Python, TensorFlow, CUDA',
        'particion': 'gpu',
    },
    {
        'email': 'jvazquez@demo.edu',
        'nombre': 'Juan Vazquez',
        'facultad': 'Politécnica',
        'carrera': 'Ingeniería de Sistemas',
        'proyecto': 'Análisis de secuencias genómicas',
        'modulo': 'Bioinformática',
        'tutor': 'Dr. Carolina Torres',
        'software': 'BLAST, Python, numpy',
        'particion': 'normal',
    },
    {
        'email': 'atorres@demo.edu',
        'nombre': 'Ana Torres',
        'facultad': 'Politécnica',
        'carrera': 'Ingeniería Mecánica',
        'proyecto': 'Simulación CFD aerodinámica',
        'modulo': 'Mecánica Computacional',
        'tutor': 'Dr. Luis Ramirez',
        'software': 'OpenFOAM, MPI',
        'particion': 'normal',
    },
]

_SLURM_ACCENTS = {'á': 'a', 'é': 'e', 'í': 'i', 'ó': 'o', 'ú': 'u', 'ü': 'u', 'ñ': 'n'}


def slug(texto, max_len=40):
    s = ''.join(_SLURM_ACCENTS.get(ch, ch) for ch in (texto or '').lower())
    s = ''.join(ch if ch.isalnum() else '_' for ch in s)
    return s.strip('_')[:max_len].strip('_')


def account_de_investigador(nombre_apellido):
    """Mismo criterio que app.py: inicial + primer apellido."""
    import re
    partes = [re.sub(r'[^A-Za-z0-9]', '', p) for p in
              re.split(r'\s+', (nombre_apellido or '').strip()) if p]
    if not partes:
        return 'default'
    if len(partes) == 1:
        return slug(partes[0]) or 'default'
    return (slug(partes[0])[:1] + slug(partes[1])) or 'default'


def unix_user_de_correo(correo):
    return (correo or '').split('@')[0].strip().lower() or 'usuario'


def job_de_proyecto(nombre_proyecto):
    return slug(nombre_proyecto, max_len=24) or 'job'


# ══════════════════════════════════════════════════════════════════════
#   Base de datos (misma configuración que app.py)
# ══════════════════════════════════════════════════════════════════════
def conectar():
    import psycopg2
    return psycopg2.connect(DB_URI)


def _cur(cursor, sql, params=()):
    cursor.execute(sql, params)
    if cursor.description:
        cols = [d[0] for d in cursor.description]
        return [dict(zip(cols, row)) for row in cursor.fetchall()]
    return []


def leer_secreto_hmac():
    """Lee la clave HMAC activa: BD (preferida) -> variable de entorno."""
    try:
        conn = conectar()
        cur = conn.cursor()
        rows = _cur(cur, "SELECT slurm_hmac_secret FROM configuracion_sistema ORDER BY id LIMIT 1")
        cur.close()
        conn.close()
        if rows and rows[0].get('slurm_hmac_secret'):
            return rows[0]['slurm_hmac_secret'].encode()
    except Exception:
        pass
    env = os.environ.get('SLURM_HMAC_SECRET')
    return env.encode() if env else None


# ══════════════════════════════════════════════════════════════════════
#   1) bootstrap: usuarios demo + solicitudes PENDIENTE
# ══════════════════════════════════════════════════════════════════════
def bootstrap():
    import bcrypt
    conn = conectar()
    cur = conn.cursor()
    hoy = datetime.now().date()
    fin = hoy + timedelta(days=90)
    creados = 0

    for n, demo in enumerate(DEMO, start=1):
        # Usuario (no duplicar)
        rows = _cur(cur, "SELECT id_usuario FROM usuarios WHERE correo_electronico = %s",
                    (demo['email'],))
        if rows:
            id_usuario = rows[0]['id_usuario']
        else:
            hash_pw = bcrypt.hashpw(DEMO_PASSWORD.encode(), bcrypt.gensalt()).decode()
            _cur(cur, """INSERT INTO usuarios
                         (nombre_apellido, correo_electronico, password_hash, es_administrador, foto_perfil)
                         VALUES (%s, %s, %s, FALSE, 'default_avatar.png')
                         RETURNING id_usuario""", (demo['nombre'], demo['email'], hash_pw))
            id_usuario = _cur(cur, "SELECT currval('usuarios_id_usuario_seq')")[0]['currval']
            creados += 1

        # Solicitud PENDIENTE (no duplicar por proyecto + solicitante)
        rows = _cur(cur, """SELECT id_solicitud FROM solicitudes
                            WHERE nombre_proyecto = %s AND correo_solicitante = %s
                              AND id_usuario_solicitante = %s""",
                    (demo['proyecto'], demo['email'], id_usuario))
        if rows:
            print(f"  · ya existe solicitud '{demo['proyecto']}' (id {rows[0]['id_solicitud']})")
            continue

        _cur(cur, """INSERT INTO solicitudes
                     (id_usuario_solicitante, facultad, carrera, asignatura_modulo,
                      profesor_tutor, fecha_inicio, fecha_finalizacion_estimada,
                      nombre_proyecto, software_requerido, estado, fecha_solicitud,
                      usuario_creado, acceso_nodos, maquina_virtual, detalles_mv,
                      nombre_solicitante, correo_solicitante, observaciones)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'PENDIENTE',%s,
                             FALSE, FALSE, false, NULL, %s, %s,
                             'Creada automáticamente por virtual_cluster.py bootstrap')""",
                  (id_usuario, demo['facultad'], demo['carrera'], demo['modulo'],
                   demo['tutor'], hoy, fin, demo['proyecto'], demo['software'],
                   datetime.now(), demo['nombre'], demo['email']))
        creados += 1
        print(f"  · solicitud creada: '{demo['proyecto']}' -> {demo['email']} (PENDIENTE)")

    conn.commit()
    cur.close()
    conn.close()
    print(f"\nListo. Usuarios demo creados con contraseña '{DEMO_PASSWORD}':")
    for d in DEMO:
        print(f"    {d['email']}  /  {DEMO_PASSWORD}")
    print("\nPaso siguiente:  python virtual_cluster.py aprobar")


# ══════════════════════════════════════════════════════════════════════
#   2) aprobar: aprueba las solicitudes PENDIENTE (rol administrador)
# ══════════════════════════════════════════════════════════════════════
def aprobar():
    conn = conectar()
    cur = conn.cursor()
    rows = _cur(cur,
        "SELECT id_solicitud, id_usuario_solicitante, nombre_proyecto, software_requerido, "
        "       nombre_solicitante, correo_solicitante, observaciones "
        "FROM solicitudes WHERE estado = 'PENDIENTE' "
        "AND NOT EXISTS (SELECT 1 FROM solicitudes_aprobadas sa "
        "                WHERE sa.id_solicitud_origen = solicitudes.id_solicitud)")
    if not rows:
        print("No hay solicitudes PENDIENTE por aprobar.")
        return

    for s in rows:
        _cur(cur, """UPDATE solicitudes SET estado='ACEPTADA', usuario_creado=TRUE,
                     acceso_nodos=TRUE, maquina_virtual=FALSE,
                     autorizado_por='Administrador Demo'
                     WHERE id_solicitud=%s""", (s['id_solicitud'],))

        _cur(cur, """INSERT INTO solicitudes_aprobadas
                     (id_solicitud_origen, fecha_aprobacion, resolucion_numero, estado_aprobacion)
                     VALUES (%s, NOW(), %s, 'PROCESADA') RETURNING id_solicitud_aprobada""",
             (s['id_solicitud'], f"RES-{datetime.now().year}-{s['id_solicitud']:03d}"))
        id_aprobacion = _cur(cur, "SELECT currval('solicitudes_aprobadas_id_solicitud_aprobada_seq')")[0]['currval']

        _cur(cur, """INSERT INTO proyectos
                     (id_solicitud_aprobada, id_administrador_autorizante,
                      usuario_sistema_creado, acceso_nodos_fisicos, requiere_maquina_virtual, observaciones)
                     VALUES (%s, 1, %s, TRUE, FALSE, %s)""",
             (id_aprobacion, f"usr_{s['id_solicitud']}", s.get('observaciones')))

        _cur(cur, """INSERT INTO notificaciones (id_usuario_destino, mensaje, fecha, leida, tipo)
                     VALUES (%s, %s, NOW(), FALSE, 'ESTADO')""",
             (s['id_usuario_solicitante'],
              f"Tu solicitud para '{s['nombre_proyecto']}' ha sido ACEPTADA y se ha creado el proyecto."))
        _cur(cur, """INSERT INTO historial_solicitudes
                     (id_solicitud, fecha, estado_anterior, estado_nuevo, id_usuario, observacion)
                     VALUES (%s, NOW(), 'PENDIENTE', 'ACEPTADA', 1, 'Aprobada por virtual_cluster.py')""",
             (s['id_solicitud'],))
        print(f"  · aprobada solicitud #{s['id_solicitud']}: '{s['nombre_proyecto']}'")

    conn.commit()
    cur.close()
    conn.close()
    print("\nListo. Paso siguiente:  python virtual_cluster.py provision")


def proyectos_aprobados():
    """Proyectos aprobados con los datos necesarios para provisionar Accounts."""
    conn = conectar()
    cur = conn.cursor()
    rows = _cur(cur, """SELECT s.id_solicitud, s.nombre_proyecto, s.software_requerido,
                               s.nombre_solicitante, s.correo_solicitante
                        FROM solicitudes_aprobadas sa
                        JOIN solicitudes s ON s.id_solicitud = sa.id_solicitud_origen
                        JOIN proyectos p ON p.id_solicitud_aprobada = sa.id_solicitud_aprobada
                        ORDER BY s.id_solicitud""")
    cur.close()
    conn.close()
    return rows


# ══════════════════════════════════════════════════════════════════════
#   Estado del simulador (archivo JSON persistente)
# ══════════════════════════════════════════════════════════════════════
def _estado_vacio():
    return {
        'creado': None,
        'sim_now': None,
        'accounts': {},      # account -> detalle (qos, fairshare, partition, users, totals, monthly)
        'jobs': [],          # jobs activos (RUNNING / PENDING)
        'recent': [],        # últimos jobs COMPLETED (vista sacct)
        'next_job_id': 1000,
    }


def cargar_estado():
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return _estado_vacio()


def guardar_estado(estado):
    with open(STATE_PATH, 'w', encoding='utf-8') as f:
        json.dump(estado, f, ensure_ascii=False, indent=2, default=str)


def _dt(iso):
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso)
    except Exception:
        return None


def _iso(dt):
    return dt.isoformat() if dt else None


# ══════════════════════════════════════════════════════════════════════
#   3) provision: sacctmgr simulado (Accounts, QOS, asociaciones)
# ══════════════════════════════════════════════════════════════════════
def _garantizar_accounts(est):
    """Provisiona los Accounts de los proyectos aprobados + 'docencia' (sin imprimir)."""
    proyectos = proyectos_aprobados()

    if not est.get('sim_now'):
        est['sim_now'] = _iso(datetime.now().replace(minute=0, second=0, microsecond=0))
        est['creado'] = _iso(datetime.now())

    nuevas = []
    for i, p in enumerate(proyectos):
        investigador = p['nombre_solicitante'] or 'Investigador'
        acct = account_de_investigador(investigador)
        user = unix_user_de_correo(p['correo_solicitante'])
        sw = (p['software_requerido'] or '').lower()
        es_gpu = any(k in sw for k in ('gpu', 'tensorflow', 'cuda', 'keras', 'pytorch'))
        pol = DEFAULT_POLICY[i % len(DEFAULT_POLICY)]
        particion = 'gpu' if (es_gpu or 'gres/gpu' in pol['grptres']) else 'normal'

        if acct not in est['accounts']:
            est['accounts'][acct] = {
                'account': acct,
                'qos': f"qos_{acct}",
                'fairshare': pol['fairshare'],
                'grptres': pol['grptres'],
                'maxwall': pol['maxwall'],
                'partition': particion,
                'project': p['nombre_proyecto'],
                'software': _tipo_software(p['software_requerido']),
                'users': [user],
                'monthly': {},   # mes -> {'cpu_h','gpu_h','mem_gb_h','jobs'}
                'totals': {'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0, 'jobs': 0, 'gpu_jobs': 0},
            }
            nuevas.append(acct)

    # Cuenta 'docencia' siempre presente (como la jerarquía de ejemplo)
    if 'docencia' not in est['accounts']:
        est['accounts']['docencia'] = {
            'account': 'docencia', 'qos': 'qos_docencia', 'fairshare': 20,
            'grptres': 'cpu=32', 'maxwall': '01-00:00:00', 'partition': 'normal',
            'project': 'Docencia', 'users': [],
            'monthly': {}, 'totals': {'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0, 'jobs': 0, 'gpu_jobs': 0},
        }
        nuevas.append('docencia')
    return est, nuevas


def provision(estado=None):
    est = estado if estado is not None else cargar_estado()
    est, nuevas = _garantizar_accounts(est)
    proyectos = proyectos_aprobados()

    lineas = ["CLUSTER NIDTEC  (particiones por tipo de recurso: normal · gpu)"]
    cmd = []
    for i, p in enumerate(proyectos):
        investigador = p['nombre_solicitante'] or 'Investigador'
        acct = account_de_investigador(investigador)
        user = unix_user_de_correo(p['correo_solicitante'])
        pol = DEFAULT_POLICY[i % len(DEFAULT_POLICY)]
        lineas.append(f" +-- Account: {acct:<22} FairShare={pol['fairshare']:>3}   QOS: {pol['grptres']}")
        lineas.append(f" |      +-- Association: investigador: {investigador} -> usuario {user}")
        cmd += [
            f"# Proyecto: {p['nombre_proyecto']}",
            f"sacctmgr add account {acct} Description=\"{p['nombre_proyecto']}\"",
            f"sacctmgr add user {user} Account={acct}",
            f"sacctmgr add qos qos_{acct} set GrpTRES={pol['grptres']} MaxWall={pol['maxwall']}",
            f"sacctmgr modify account {acct} set qos=qos_{acct} fairshare={pol['fairshare']}",
            f"sbatch --account={acct} --qos=qos_{acct} trabajo.sh",
            f"sreport cluster AccountUtilizationByUser Account={acct} Start=2026-01-01 End=2026-12-31",
        ]
    if 'docencia' in est['accounts']:
        lineas.append(" +-- Account: docencia                FairShare=20   QOS: cpu=32")
        lineas.append(" |      +-- Association: ...")

    guardar_estado(est)
    print('\n'.join(lineas))
    print('\n# Creacion del Account (proyecto) y sus asociaciones (simulado)')
    print('\n'.join(cmd))
    print('\n(Comandos equivalentes a sacctmgr; el simulador los aplica sobre el clúster virtual.)')
    if not nuevas:
        print('\nNota: los Accounts ya estaban provisionados (idempotente).')
    return est


# ══════════════════════════════════════════════════════════════════════
#   Simulador de jobs
# ══════════════════════════════════════════════════════════════════════
def _nodo_libre(cpus, gpu, en_uso, pendientes_por_nodo):
    for nodo in NODES:
        if gpu and nodo['gpu'] == 0:
            continue
        uso = en_uso[nodo['name']]
        if uso['cpus'] + cpus <= nodo['cpus'] and uso['gpu'] + gpu <= nodo['gpu']:
            return nodo['name']
    return None


def _limites_qos(acct):
    grp = acct.get('grptres', '')
    lim_cpu, lim_gpu = 64, 0
    for part in grp.split(','):
        if part.startswith('cpu='):
            try:
                lim_cpu = int(part.split('=', 1)[1])
            except (ValueError, IndexError):
                pass
        elif part.startswith('gres/gpu='):
            try:
                lim_gpu = int(part.split('=', 1)[1])
            except (ValueError, IndexError):
                pass
    return lim_cpu, lim_gpu


def _acumular(est, account, user, cpus, gpu, mem_gb, dur_h, mes, gpu_job):
    acct = est['accounts'].get(account)
    if acct:
        m = acct['monthly'].setdefault(mes, {'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0, 'jobs': 0, 'gpu_jobs': 0})
        m['cpu_h'] += cpus * dur_h
        m['gpu_h'] += gpu * dur_h
        m['mem_gb_h'] += mem_gb * dur_h
        m['jobs'] += 1
        if gpu_job:
            m['gpu_jobs'] += 1
        t = acct['totals']
        t['cpu_h'] += cpus * dur_h
        t['gpu_h'] += gpu * dur_h
        t['mem_gb_h'] += mem_gb * dur_h
        t['jobs'] += 1
        if gpu_job:
            t['gpu_jobs'] += 1


def _avanzar(est, tick_min):
    """Avanza el reloj simulado, completa jobs vencidos, inicia pendientes y lanza nuevos."""
    sim = _dt(est['sim_now']) or datetime.now().replace(minute=0, second=0, microsecond=0)
    sim += timedelta(minutes=tick_min)

    en_uso = {n['name']: {'cpus': 0, 'gpu': 0} for n in NODES}

    # 1) Completar / actualizar jobs runnning, calcular uso por nodo
    restantes = []
    for j in est['jobs']:
        start = _dt(j['start'])
        if j['state'] == 'RUNNING' and start:
            if sim >= start + timedelta(hours=j['dur_h']):
                j['end'] = _iso(start + timedelta(hours=j['dur_h']))
                j['state'] = 'COMPLETED'
                mes = start.strftime('%Y-%m')
                _acumular(est, j['account'], j['user'], j['cpus'], j['gpu'],
                          j['mem_gb'], j['dur_h'], mes, j['gpu'] > 0)
                est['recent'].insert(0, dict(j))
                est['recent'] = est['recent'][:50]
                continue  # no cuenta como activo
            en_uso[j['node']]['cpus'] += j['cpus']
            en_uso[j['node']]['gpu'] += j['gpu']
        if j['state'] == 'RUNNING':
            restantes.append(j)
        elif j['state'] == 'PENDING':
            restantes.append(j)
    est['jobs'] = restantes

    # 2) Intentar lanzar jobs PENDING que ya quepan
    pendientes = [j for j in est['jobs'] if j['state'] == 'PENDING']
    est['jobs'] = [j for j in est['jobs'] if j['state'] != 'PENDING']
    reencolar = []
    for j in pendientes:
        nodo = _nodo_libre(j['cpus'], j['gpu'], en_uso, {})
        if nodo:
            j['node'] = nodo
            j['state'] = 'RUNNING'
            j['start'] = _iso(sim)
            en_uso[nodo]['cpus'] += j['cpus']
            en_uso[nodo]['gpu'] += j['gpu']
            est['jobs'].append(j)
        else:
            reencolar.append(j)
    est['jobs'].extend(reencolar)

    # 3) Lanzar jobs nuevos por account (ritmo según FairShare)
    rng = random.Random(int(sim.timestamp()))
    activos_por_acct = defaultdict(lambda: {'cpus': 0, 'gpu': 0})
    for j in est['jobs']:
        if j['state'] == 'RUNNING':
            activos_por_acct[j['account']]['cpus'] += j['cpus']
            activos_por_acct[j['account']]['gpu'] += j['gpu']

    for account, acct in est['accounts'].items():
        if not acct.get('users'):
            continue
        fs = acct.get('fairshare', 50)
        p_por_h = max(0.03, (fs / 50.0) * 0.45)   # llegadas/hora aproximadas
        n_cola = sum(1 for j in est['jobs'] if j['state'] == 'PENDING' and j['account'] == account)
        for _ in range(2):
            if rng.random() > (p_por_h * tick_min / 60.0):
                continue
            if n_cola >= 15:   # cola llena: el usuario espera, no encola más
                break
            particion = acct.get('partition', 'normal')
            es_gpu = 'gres/gpu' in acct.get('grptres', '')
            gpu = 1 if es_gpu else 0
            # tamaño del job según partición (CPU o GPU)
            cpus = rng.randrange(4, 17, 4) if gpu else rng.randrange(4, 25, 4)
            mem = min(round(cpus * 4), 96)
            dur = round(rng.uniform(2, 12), 1)
            lim_cpu, lim_gpu = _limites_qos(acct)
            tag = job_de_proyecto(acct.get('project') or account)
            user = (acct['users'] or ['usuario'])[0]
            activo = activos_por_acct[account]

            if activo['cpus'] + cpus > lim_cpu:
                reason = 'QOSGrpCpuLimit'
            elif es_gpu and lim_gpu and activo['gpu'] + gpu > lim_gpu:
                reason = 'QOSGrpGRES'
            else:
                reason = None

            if reason:
                est['jobs'].append({
                    'id': est['next_job_id'], 'account': account, 'user': user,
                    'name': f"{tag}_{'gpu' if gpu else 'cpu'}",
                    'partition': particion, 'node': None, 'cpus': cpus, 'gpu': gpu,
                    'mem_gb': mem, 'state': 'PENDING', 'start': None, 'dur_h': dur,
                    'reason': reason,
                })
                est['next_job_id'] += 1
                continue

            nodo = _nodo_libre(cpus, gpu, en_uso, {})
            j = {
                'id': est['next_job_id'], 'account': account, 'user': user,
                'name': f"{tag}_{'gpu' if gpu else 'cpu'}",
                'partition': particion, 'node': nodo, 'cpus': cpus, 'gpu': gpu,
                'mem_gb': mem, 'dur_h': dur,
            }
            est['next_job_id'] += 1
            if nodo:
                j['state'] = 'RUNNING'
                j['start'] = _iso(sim)
                j['reason'] = None
                en_uso[nodo]['cpus'] += cpus
                en_uso[nodo]['gpu'] += gpu
            else:
                j['state'] = 'PENDING'
                j['start'] = None
                j['reason'] = 'Resources' if not gpu else 'QOSGrpGRES'
            est['jobs'].append(j)

    est['sim_now'] = _iso(sim)
    return est


def _mes_anterior(est, meses=6):
    sim = _dt(est['sim_now']) or datetime.now()
    out = []
    for _ in range(meses):
        m = sim.strftime('%Y-%m')
        cpu = total_gpu = 0.0
        for acct in est['accounts'].values():
            mm = acct.get('monthly', {}).get(m)
            if mm:
                cpu += mm['cpu_h']
                total_gpu += mm['gpu_h']
        out.append({'month': m, 'label': sim.strftime("%b '%y"), 'cpu_h': round(cpu, 1), 'gpu_h': round(total_gpu, 1)})
        sim = sim.replace(day=1) - timedelta(days=1)
    out.reverse()
    return out


def construir_payload(est):
    """Arma el snapshot en el formato que consume /api/slurm/push."""
    est, _ = _garantizar_accounts(est) if not est.get('accounts') else (est, None)

    # ── jobs activos + recientes (vista sacct) ──
    jobs_sacct = []
    for j in est['jobs'] + est['recent']:
        st = j['state']
        start = _dt(j.get('start'))
        dur = j['dur_h']
        jobs_sacct.append({
            'jobid': j['id'],
            'name': j.get('name', ''),
            'user': j['user'],
            'account': j['account'],
            'partition': j.get('partition', 'normal'),
            'state': st,
            'gpu': j.get('gpu', 0),
            'cpus': j.get('cpus', 0),
            'node': j.get('node') or '—',
            'start': start.strftime('%Y-%m-%d %H:%M') if start else '—',
            'time': '%dh %02dm' % (int(dur), int(dur % 1 * 60)),
        })

    # ── accounts ──
    accounts = []
    for a in est['accounts'].values():
        accounts.append({
            'account': a['account'],
            'jobs': a['totals']['jobs'],
            'cpu_h': round(a['totals']['cpu_h'], 1),
            'gpu_h': round(a['totals']['gpu_h'], 1),
            'mem_gb_h': round(a['totals']['mem_gb_h'], 0),
            'users': a.get('users', []),
        })

    # ── usuarios unix (basados en los accounts) ──
    users_map = {}
    for a in est['accounts'].values():
        for u in a.get('users', []):
            d = users_map.setdefault(u, {'jobs': 0, 'gpu_jobs': 0, 'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0})
            d['jobs'] += a['totals']['jobs']
            d['gpu_jobs'] += a['totals']['gpu_jobs']
            d['cpu_h'] += a['totals']['cpu_h']
            d['gpu_h'] += a['totals']['gpu_h']
            d['mem_gb_h'] += a['totals']['mem_gb_h']
    tot_cpu = sum(d['cpu_h'] for d in users_map.values()) or 1
    users = [{'username': u, 'uid': 2000 + i, 'jobs': d['jobs'], 'gpu_jobs': d['gpu_jobs'],
              'cpu_h': round(d['cpu_h'], 1), 'gpu_h': round(d['gpu_h'], 1),
              'mem_gb_h': round(d['mem_gb_h'], 0),
              'pct': int(d['cpu_h'] / tot_cpu * 100),
              'share_cpu': int(d['cpu_h'] / tot_cpu * 100)}
             for i, (u, d) in enumerate(sorted(users_map.items()))]

    # ── nodos ──
    sim = _dt(est['sim_now']) or datetime.now()
    en_uso = {n['name']: {'cpus': 0, 'gpu': 0, 'jobs': 0, 'cpu_h': 0.0, 'gpu_h': 0.0} for n in NODES}
    for j in est['jobs']:
        if j['state'] == 'RUNNING' and j.get('node'):
            start = _dt(j.get('start'))
            if start:
                horas = max((sim - start).total_seconds() / 3600.0, 0.0)
            else:
                horas = 0.0
            en_uso[j['node']]['cpus'] += j['cpus']
            en_uso[j['node']]['gpu'] += j['gpu']
            en_uso[j['node']]['jobs'] += 1
            en_uso[j['node']]['cpu_h'] += horas * j['cpus']
            en_uso[j['node']]['gpu_h'] += horas * j['gpu']
    nodes = []
    for n in NODES:
        u = en_uso[n['name']]
        nodes.append({
            'name': n['name'], 'jobs': u['jobs'],
            'cpu_h': round(u['cpu_h'], 1), 'gpu_h': round(u['gpu_h'], 1),
            'is_gpu': bool(n['gpu']),
            'cpus_total': n['cpus'], 'mem_gb': n['mem_gb'],
            'cpus_uso': u['cpus'], 'gpus_uso': u['gpu'],
        })

    # ── software (tipo de software del proyecto, por account) ──
    soft = defaultdict(lambda: {'name': '', 'jobs': 0, 'cpu_h': 0.0, 'gpu_h': 0.0})
    for a in est['accounts'].values():
        nombre = a.get('software') or _tipo_software(a.get('project')) or 'Otras aplicaciones'
        d = soft[nombre]
        d['name'] = nombre
        d['jobs'] += a['totals']['jobs']
        d['cpu_h'] += a['totals']['cpu_h']
        d['gpu_h'] += a['totals']['gpu_h']
    software = [{'name': v['name'], 'jobs': v['jobs'], 'cpu_h': round(v['cpu_h'], 1), 'gpu_h': round(v['gpu_h'], 1)}
                for v in soft.values()]

    monthly = _mes_anterior(est)
    ultimo = monthly[-1] if monthly else {}
    total_cpu = sum(a['totals']['cpu_h'] for a in est['accounts'].values())
    total_gpu = sum(a['totals']['gpu_h'] for a in est['accounts'].values())
    total_jobs = sum(a['totals']['jobs'] for a in est['accounts'].values())

    overview = {
        'jobs': total_jobs,
        'jobs_valid': total_jobs,
        'gpu_jobs': sum(a['totals']['gpu_jobs'] for a in est['accounts'].values()),
        'users_active': len(users),
        'cpu_h_total': round(total_cpu, 1),
        'gpu_h_total': round(total_gpu, 1),
        'month_cpu_h': ultimo.get('cpu_h', 0),
        'month_gpu_h': ultimo.get('gpu_h', 0),
        'month_label': ultimo.get('label', ''),
    }

    return {
        'cluster': 'nidtec-virtual',
        'data': {
            'overview': overview,
            'nodes': nodes,
            'users': users,
            'software': software,
            'monthly': monthly,
            'accounts': accounts,
            'jobs': jobs_sacct,
        },
    }


def firmar(secret, body_raw):
    ts = int(time.time())
    nonce = secrets.token_hex(16)
    msg = f"{ts}.{nonce}.".encode() + body_raw
    sig = hmac.new(secret, msg, hashlib.sha256).hexdigest()
    return {'X-Signature': sig, 'X-Timestamp': str(ts), 'X-Nonce': nonce}


def enviar(est, url):
    secret = leer_secreto_hmac()
    if not secret:
        print("ERROR: no hay clave HMAC configurada.")
        print("  1. En el panel web: /configuracion -> 'Rotar clave Slurm' y copiala, o")
        print("  2. exportá SLURM_HMAC_SECRET=... antes de ejecutar la web y este script.")
        return False

    payload = construir_payload(est)
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    headers = firmar(secret, body)
    headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(f"{url.rstrip('/')}/api/slurm/push", data=body, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            r = json.loads(resp.read().decode('utf-8'))
            print(f"  → push ok (id {r.get('id')}) · jobs={payload['data']['overview']['jobs']} "
                  f"cpu-h={payload['data']['overview']['cpu_h_total']} "
                  f"gpu-h={payload['data']['overview']['gpu_h_total']}")
            return r.get('ok', False)
    except urllib.error.HTTPError as e:
        detalle = e.read().decode('utf-8', 'replace') if e.fp else ''
        print(f"  ✗ push rechazado HTTP {e.code}: {detalle[:200]}")
    except Exception as e:
        print(f"  ✗ no se pudo enviar a {url}: {e}")
        print("   ¿Está corriendo la app? (python app.py)")
    return False


# ══════════════════════════════════════════════════════════════════════
#   Comandos CLI
# ══════════════════════════════════════════════════════════════════════
def cmd_push(args):
    est = cargar_estado()
    if not est.get('accounts'):
        est = provision(est)
    _avanzar(est, args.tick_min or 60)
    guardar_estado(est)
    enviar(est, args.web)


def cmd_run(args):
    print(f"Simulador de clúster virtual iniciado → envía a {args.web}/api/slurm/push cada {args.interval}s")
    print("  (Ctrl+C para detener)\n")
    est = cargar_estado()
    est = provision(est)
    guardar_estado(est)
    try:
        while True:
            est = _avanzar(est, args.tick_min)
            guardar_estado(est)
            enviar(est, args.web)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nSimulador detenido.")


def cmd_estado(args):
    est = cargar_estado()
    if not est.get('accounts'):
        print("El simulador aun no tiene Accounts provisionados. Ejecutá: python virtual_cluster.py provision")
        return
    print(f"Reloj simulado : {est.get('sim_now')}")
    print("\nAccounts provisionados:")
    for acct in est['accounts'].values():
        t = acct['totals']
        print(f"  {acct['account']:<20} partition={acct.get('partition'):<8} "
              f"QOS={acct['grptres']:<20} fs={acct['fairshare']:>3}%  "
              f"jobs={t['jobs']:<4} cpu-h={round(t['cpu_h'],1):>10}  gpu-h={round(t['gpu_h'],1):>8}")
    activos = [j for j in est['jobs'] if j['state'] == 'RUNNING']
    pend = [j for j in est['jobs'] if j['state'] == 'PENDING']
    print(f"\nJobs activos: {len(activos)} · pendientes: {len(pend)}")
    for j in est['jobs']:
        print(f"   #{j['id']:<5} {j['state']:<9} {j['account']:<16} {j['name']:<16} "
              f"cpus={j['cpus']:<3} gpu={j.get('gpu',0)} nodo={j.get('node') or '—'}")


def cmd_reset(args):
    import os
    if os.path.exists(STATE_PATH):
        os.remove(STATE_PATH)
        print("Estado del simulador borrado.")
    else:
        print("No hay estado que borrar.")


def main():
    p = argparse.ArgumentParser(prog='virtual_cluster.py', description='Simulador de clúster virtual CLUSTER NIDTEC')
    sub = p.add_subparsers(dest='cmd')

    sp = sub.add_parser('bootstrap', help='crea usuarios demo + solicitudes PENDIENTE')
    sp2 = sub.add_parser('aprobar', help='aprueba las solicitudes PENDIENTE')
    sp3 = sub.add_parser('provision', help='crea Accounts/QOS/asociaciones (sacctmgr simulado)')
    sp4 = sub.add_parser('push', help='envía un único snapshot')
    sp4.add_argument('--tick-min', type=int, default=60, help='minutos simulados por paso (default 60)')
    sp4.add_argument('--web', default=WEB_URL)
    sp5 = sub.add_parser('run', help='daemon: simula y envía snapshots periódicamente')
    sp5.add_argument('--interval', type=int, default=10, help='segundos entre envíos (default 10)')
    sp5.add_argument('--tick-min', type=int, default=60, help='minutos simulados por paso (default 60)')
    sp5.add_argument('--web', default=WEB_URL)
    sp6 = sub.add_parser('estado', help='muestra el estado simulado del clúster')
    sp7 = sub.add_parser('reset', help='borra el estado del simulador')

    args = p.parse_args()
    if args.cmd == 'bootstrap':
        bootstrap()
    elif args.cmd == 'aprobar':
        aprobar()
    elif args.cmd == 'provision':
        provision()
    elif args.cmd == 'push':
        cmd_push(args)
    elif args.cmd == 'run':
        cmd_run(args)
    elif args.cmd == 'estado':
        cmd_estado(args)
    elif args.cmd == 'reset':
        cmd_reset(args)
    else:
        p.print_help()


if __name__ == '__main__':
    main()