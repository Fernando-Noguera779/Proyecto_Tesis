"""
slurm_terminal.py — Validación y ejecución segura de comandos Slurm
para la terminal interactiva de FNClust System.

Se apoya en ``_slurm_comando_remoto()`` de ``app.py``, que intenta
``docker exec slurmctld ...`` primero y SSH como fallback.

La validación del lado del servidor es la autoridad. El frontend
(``templates/terminal.html``) usa ``comandos_disponibles()`` sólo para
pintar ayuda y dar feedback temprano; nunca se confía en esas reglas
para la ejecución real.
"""

from __future__ import annotations

import os
import re
import shlex
from typing import Callable, Iterable

# ---------------------------------------------------------------------------
# Configuración global
# ---------------------------------------------------------------------------

# Acciones que modifican estado. En la terminal web conviene dejarlas
# desactivadas (True = permitidas). Se puede activar sin tocar código con
# SLURM_TERMINAL_ACCIONES=1 en el .env / entorno del proceso.
PERMITIR_ACCIONES: bool = (
    os.environ.get('SLURM_TERMINAL_ACCIONES', '').strip().lower()
    in {'1', 'true', 'yes', 'si', 'sí', 'on'}
)

# Límites anti-abuso
MAX_TOKENS = 40
MAX_LONGITUD_LINEA = 2000

# Caracteres que jamás deben aparecer en un argumento (metacaracteres shell)
_CARACTERES_PELIGROSOS = set(';|&$`><\n\r\\')

# Patrones de valor reutilizables
_RE_JOBID = re.compile(r'^\d+(?:[._][A-Za-z0-9]+)?$')  # 15, 15.0, 15.batch, 15_1
_RE_USUARIO = re.compile(r'^[A-Za-z0-9_.\-]{1,64}$')
_RE_PARTICION = re.compile(r'^[A-Za-z0-9_.\-*]{1,64}$')
_RE_FECHA = re.compile(
    r'^(?:\d{4}-\d{2}-\d{2}'
    r'(?:[T ]\d{2}:\d{2}(?::\d{2})?)?'
    r'|now(?:[+-]\d+[smhdwMy])?'
    r'|today|yesterday|midnight|noon'
    r'|[+-]?\d+[smhdwMy]?)$'
)
_RE_FORMATO = re.compile(r'^[A-Za-z0-9_%.,:/()\- ]{1,512}$')
_RE_ESTADO = re.compile(r'^[A-Z0-9_,]{1,128}$')
_RE_NOMBRE = re.compile(r'^[A-Za-z0-9_.\-]{1,128}$')
_RE_CUENTA = re.compile(r'^[A-Za-z0-9_.\-]{1,64}$')
_RE_CLAVE_VALOR = re.compile(r'^[A-Za-z][A-Za-z0-9_]*=.*$')  # para scontrol update
_RE_REPORTE_POS = re.compile(
    r'^(?:top|cluster|user|job|account|reservation|db'
    r'|[A-Za-z][A-Za-z0-9_]*=.+'
    r'|\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?'
    r'|now|today|yesterday)$',
    re.IGNORECASE,
)

# Estados válidos de Slurm (los más comunes)
_ESTADOS_SLURM = {
    'PENDING', 'RUNNING', 'SUSPENDED', 'COMPLETING', 'COMPLETED',
    'CONFIGURING', 'CANCELLED', 'FAILED', 'TIMEOUT', 'PREEMPTED',
    'NODE_FAIL', 'BOOT_FAIL', 'DEADLINE', 'OUT_OF_MEMORY',
    'REQUEUED', 'REQUEUE_HOLD', 'RESIZING', 'REVOKED', 'SPECIAL_EXIT',
    'STAGE_OUT', 'STOPPED', 'SIGNALING', 'PD', 'R', 'S', 'CG', 'CD',
    'CF', 'CA', 'F', 'TO', 'PR', 'NF', 'BF', 'DL', 'OOM', 'RQ', 'RH',
    'RS', 'RV', 'SE', 'SO', 'ST', 'SI',
}


# ---------------------------------------------------------------------------
# Validadores de valores
# ---------------------------------------------------------------------------

def _val_any(v: str) -> bool:
    """Acepta cualquier valor no vacío y sin metacaracteres de shell."""
    return bool(v) and not any(c in v for c in _CARACTERES_PELIGROSOS)


def _val_jobid(v: str) -> bool:
    return bool(_RE_JOBID.match(v))


def _val_usuario(v: str) -> bool:
    return bool(_RE_USUARIO.match(v))


def _val_particion(v: str) -> bool:
    return bool(_RE_PARTICION.match(v))


def _val_fecha(v: str) -> bool:
    return bool(_RE_FECHA.match(v))


def _val_formato(v: str) -> bool:
    return bool(_RE_FORMATO.match(v))


def _val_estado(v: str) -> bool:
    if not _RE_ESTADO.match(v.upper()):
        return False
    estados = [s.strip().upper() for s in v.split(',') if s.strip()]
    return bool(estados) and all(s in _ESTADOS_SLURM for s in estados)


def _val_nombre(v: str) -> bool:
    return bool(_RE_NOMBRE.match(v))


def _val_cuenta(v: str) -> bool:
    return bool(_RE_CUENTA.match(v))


def _val_clave_valor(v: str) -> bool:
    return bool(_RE_CLAVE_VALOR.match(v))


def _val_reporte_pos(v: str) -> bool:
    return bool(_RE_REPORTE_POS.match(v)) or _val_clave_valor(v)


def _val_wrap(v: str) -> bool:
    """``sbatch --wrap`` no admite metacaracteres de shell."""
    return _val_any(v) and not any(c in v for c in ';|&$`><\n\r')


# ---------------------------------------------------------------------------
# Reglas por comando
# ---------------------------------------------------------------------------
# Estructura de cada regla:
#   'flags_booleanos': set de flags sin valor
#   'flags_con_valor': dict {flag: validador(valor) -> bool}  (None = cualquier valor seguro)
#   'subcomandos':     dict {subcomando: regla_propia}  (para scontrol/sreport)
#   'posicionales':    cuántos tokens sueltos admite
#   'validador_pos':   función(valor) -> bool para cada posicional
#   'requiere_uno_de': lista de grupos; cada grupo = set de flags de los que
#                      al menos uno debe aparecer. '<posicional>' cuenta como
#                      token posicional. Ej: [{'--wrap'}, {'<posicional>'}]
#   'requiere_alguno': set; al menos uno de esos flags debe estar presente
#   'sugerencia':      texto de ayuda que se muestra en errores
#   'ejemplos':        ejemplos para el panel de ayuda del frontend
#   'accion':          True si modifica estado (sujeto a PERMITIR_ACCIONES)

REGLAS: dict[str, dict] = {
    # ------------------------------------------------------------------ sinfo
    'sinfo': {
        'flags_booleanos': {
            '-N', '--Node', '-l', '--long', '-h', '--noheader',
            '-r', '--responding', '-d', '--dead', '-i', '--int',
            '-s', '--summarize', '-v', '--verbose', '--help',
            '--exact', '--list-reasons', '--usage',
        },
        'flags_con_valor': {
            '-o': _val_formato, '--format': _val_formato,
            '-O': _val_formato, '--Format': _val_formato,
            '-p': _val_particion, '--partition': _val_particion,
            '-n': _val_any, '--nodes': _val_any,
            '-t': _val_estado, '--states': _val_estado,
            '-F': _val_formato,
            '--sort': _val_any,
        },
        'posicionales': 0,
        'sugerencia': (
            'sinfo describe nodos/particiones y NO acepta usuario. '
            'Para un usuario usá: squeue -u <user> o sacct -u <user>. '
            'Ejemplos: sinfo -N -l | sinfo -p cpu | sinfo -t idle'
        ),
        'ejemplos': ['sinfo -N -l', 'sinfo -p cpu', 'sinfo -t idle'],
    },

    # ----------------------------------------------------------------- squeue
    'squeue': {
        'flags_booleanos': {
            '-l', '--long', '-h', '--noheader', '-a', '--all',
            '-r', '--array', '-s', '--steps',
            '-v', '--verbose', '--start', '--help', '--only-job-state',
        },
        'flags_con_valor': {
            '-u': _val_usuario, '--user': _val_usuario,
            '-p': _val_particion, '--partition': _val_particion,
            '-t': _val_estado, '--states': _val_estado,
            '-j': _val_jobid, '--jobs': _val_jobid,
            '-n': _val_nombre, '--name': _val_nombre,
            '-w': _val_any, '--nodelist': _val_any,
            '-o': _val_formato, '--format': _val_formato,
            '-O': _val_formato,
            '-q': _val_any, '--qos': _val_any,
            '-A': _val_cuenta, '--account': _val_cuenta,
            '-i': _val_any, '--iterate': _val_any,
        },
        'posicionales': 0,
        'sugerencia': (
            'squeue acepta -u <user>, -p <partición>, -j <jobid>, -t <estado>. '
            'Ejemplos: squeue -u fnoguera2 | squeue -t RUNNING | squeue -l'
        ),
        'ejemplos': ['squeue -l', 'squeue -t RUNNING', 'squeue -j 15'],
    },

    # ------------------------------------------------------------------ sacct
    'sacct': {
        'flags_booleanos': {
            '-a', '--allusers', '-h', '--noheader', '-l', '--long',
            '-X', '--allocations', '-P', '--parsable', '--parsable2',
            '-p', '--brief', '-v', '--verbose', '--help',
            '--duplicates', '--whole-hetjob',
        },
        'flags_con_valor': {
            '-u': _val_usuario, '--user': _val_usuario,
            '-S': _val_fecha, '--starttime': _val_fecha,
            '-E': _val_fecha, '--endtime': _val_fecha,
            '-j': _val_jobid, '--jobs': _val_jobid,
            '-s': _val_estado, '--state': _val_estado,
            '-n': _val_any,
            '-o': _val_formato, '--format': _val_formato,
            '-O': _val_formato,
            '-A': _val_cuenta, '--account': _val_cuenta,
            '-q': _val_any, '--qos': _val_any,
            '--name': _val_nombre,
            '--units': _val_any,
        },
        'posicionales': 0,
        'sugerencia': (
            'sacct acepta -u <user>, -S <inicio>, -E <fin>, -j <jobid>. '
            'OJO: por defecto solo muestra HOY. Usá -S para histórico. '
            'Ejemplo: sacct -u fnoguera2 -S 2026-01-01 --format=JobID,JobName,State,Elapsed'
        ),
        'ejemplos': [
            'sacct -S today',
            'sacct -u fnoguera2 -S 2026-01-01 --format=JobID,JobName,State,Elapsed',
            'sacct -j 15',
        ],
    },

    # --------------------------------------------------------------- scontrol
    'scontrol': {
        'subcomandos': {
            'show': {
                'posicionales': 6,
                'flags_booleanos': {
                    '-o', '--oneliner', '-d', '--details', '--help',
                },
                'ejemplos': [
                    'scontrol show job 15',
                    'scontrol show partition cpu',
                    'scontrol show config',
                ],
            },
            'hold':      {'posicionales': 5, 'validador_pos': _val_jobid, 'accion': True},
            'release':   {'posicionales': 5, 'validador_pos': _val_jobid, 'accion': True},
            'requeue':   {'posicionales': 5, 'validador_pos': _val_jobid, 'accion': True},
            'suspend':   {'posicionales': 5, 'validador_pos': _val_jobid, 'accion': True},
            'resume':    {'posicionales': 5, 'validador_pos': _val_jobid, 'accion': True},
            'top':       {'posicionales': 0, 'accion': True},
            'ping':      {'posicionales': 0},
            'write':     {'posicionales': 2, 'accion': True},
            'update': {
                'posicionales': 10,
                'validador_pos': lambda v: _val_clave_valor(v) or _val_jobid(v),
                'accion': True,
            },
        },
        'posicionales': 0,   # los posicionales se validan por subcomando
        'sugerencia': (
            'scontrol requiere subcomando: show|hold|release|requeue|suspend|resume|top|ping|write|update. '
            'Ejemplos: scontrol show job 15 | scontrol show partition cpu | scontrol show config'
        ),
        'ejemplos': ['scontrol show job 15', 'scontrol show partition cpu'],
    },

    # ------------------------------------------------------------------ sstat
    'sstat': {
        'flags_booleanos': {
            '-a', '--allsteps', '-h', '--noheader', '-P', '--parsable',
            '-v', '--verbose', '--help',
        },
        'flags_con_valor': {
            '-j': _val_jobid, '--jobs': _val_jobid,
            '-o': _val_formato, '--format': _val_formato,
            '-O': _val_formato,
            '-i': _val_any, '--pid': _val_any,
        },
        'posicionales': 0,
        'requiere_alguno': {'-j', '--jobs'},
        'sugerencia': (
            'sstat exige -j <jobid> y solo funciona con jobs RUNNING. '
            'Para terminados usá sacct -j <jobid>. '
            'Ejemplo: sstat -j 15 --format=JobID,MaxRSS,AveCPU'
        ),
        'ejemplos': ['sstat -j 15 --format=JobID,MaxRSS,AveCPU'],
    },

    # ---------------------------------------------------------------- sreport
    'sreport': {
        'flags_booleanos': {
            '-h', '--noheader', '-P', '--parsable', '-n', '--help',
        },
        'flags_con_valor': {
            '-T': _val_any, '--tres': _val_any,
            '-t': _val_any, '--time': _val_any,
            '--cluster': _val_nombre, '-M': _val_nombre,
        },
        'subcomandos': {
            'cluster': {
                'posicionales': 6, 'validador_pos': _val_reporte_pos,
            },
            'user': {
                'posicionales': 6, 'validador_pos': _val_reporte_pos,
            },
            'job': {
                'posicionales': 6, 'validador_pos': _val_reporte_pos,
            },
            'account': {
                'posicionales': 6, 'validador_pos': _val_reporte_pos,
            },
            'reservation': {
                'posicionales': 6, 'validador_pos': _val_reporte_pos,
            },
            'db': {
                'posicionales': 6, 'validador_pos': _val_reporte_pos,
            },
        },
        'posicionales': 0,
        # start=/end=/etc. son "clave=valor" que viajan como posicional
        'sugerencia': (
            'sreport requiere subcomando: cluster|user|job|account|reservation|db. '
            'Ejemplo: sreport user top start=2026-12-01 end=2026-12-31'
        ),
        'ejemplos': [
            'sreport user top start=2026-12-01 end=2026-12-31',
            'sreport cluster utilization start=today',
        ],
    },

    # ----------------------------------------------------------------- sbatch
    'sbatch': {
        'flags_booleanos': {
            '--help', '--parsable', '--wait', '--test-only', '--verbose',
        },
        'flags_con_valor': {
            '--job-name': _val_nombre, '-J': _val_nombre,
            '--partition': _val_particion, '-p': _val_particion,
            '--account': _val_cuenta, '-A': _val_cuenta,
            '--time': _val_any, '-t': _val_any,
            '--mem': _val_any, '--mem-per-cpu': _val_any,
            '--cpus-per-task': _val_any, '-c': _val_any,
            '--nodes': _val_any, '-N': _val_any,
            '--ntasks': _val_any, '-n': _val_any,
            '--output': _val_any, '-o': _val_any,
            '--error': _val_any, '-e': _val_any,
            '--chdir': _val_any, '-D': _val_any,
            '--qos': _val_any, '--wrap': _val_wrap,
            '--array': _val_any,
        },
        'posicionales': 1,                # el script .sbatch
        'validador_pos': lambda v: not v.startswith('-') and _val_any(v),
        'requiere_uno_de': [{'--wrap'}, {'<posicional>'}],
        'accion': True,
        'sugerencia': (
            'sbatch acepta un archivo .sbatch o --wrap="cmd". '
            '--wrap se valida: no se permiten ; | & $ ` > < en su interior. '
            'Ejemplo: sbatch --job-name=test --wrap="hostname"'
        ),
        'ejemplos': [
            'sbatch mi_job.sbatch',
            'sbatch --job-name=test --wrap="hostname"',
        ],
    },

    # ---------------------------------------------------------------- scancel
    'scancel': {
        'flags_booleanos': {'-v', '--verbose', '--help', '--full'},
        'flags_con_valor': {
            '-u': _val_usuario, '--user': _val_usuario,
            '-t': _val_estado, '--state': _val_estado,
            '-n': _val_nombre, '--name': _val_nombre,
            '-A': _val_cuenta, '--account': _val_cuenta,
            '-p': _val_particion, '--partition': _val_particion,
            '-q': _val_any, '--qos': _val_any,
            '--signal': _val_any,
        },
        'posicionales': 10,               # varios jobids
        'validador_pos': _val_jobid,
        'accion': True,
        'sugerencia': (
            'scancel acepta <jobid>, -u <user>, --name=<nombre>, -t <estado>. '
            'CUIDADO: scancel -u <user> cancela TODOS los jobs del usuario. '
            'Ejemplos: scancel 15 | scancel -u fnoguera2 -t PENDING'
        ),
        'ejemplos': ['scancel 15', 'scancel -u fnoguera2 -t PENDING'],
    },
}


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------

def _es_accion(comando: str, args: list[str]) -> bool:
    """Determina si la invocación modificará estado en Slurm."""
    regla = REGLAS.get(comando)
    if not regla:
        return False
    if regla.get('accion'):
        return True
    # scontrol: la acción depende del subcomando
    sub = regla.get('subcomandos') or {}
    if sub and args and args[0] in sub:
        return bool(sub[args[0]].get('accion'))
    return False


def _resolver_regla(comando: str, args: list[str]) -> tuple[dict | None, list[str]]:
    """
    Devuelve (regla_efectiva, args_sin_subcomando).
    Para scontrol/sreport, la regla es la del subcomando y los args son el resto.
    """
    regla = REGLAS.get(comando)
    if not regla:
        return None, args
    sub = regla.get('subcomandos')
    if sub:
        if not args or args[0] not in sub:
            return None, args   # se gestiona como error fuera
        return {**regla, **sub[args[0]], 'subcomandos': None}, args[1:]
    return regla, args


def _normalizar_flags_cortos(
    args: Iterable[str],
    fl_bool: set[str],
    fl_val: set[str],
) -> list[str]:
    """
    Expande combinaciones tipo ``-Nl`` → ``['-N', '-l']`` y valores pegados
    tipo ``-j15`` → ``['-j', '15']``. No toca ``--flags`` ni ``--flag=valor``.
    """
    salida: list[str] = []
    for a in args:
        if (
            len(a) > 2
            and a[0] == '-'
            and not a.startswith('--')
            and '=' not in a
        ):
            # Primero: combinación de flags booleanos (-Nl, -la, ...)
            if all(('-' + c) in fl_bool for c in a[1:]):
                salida.extend('-' + c for c in a[1:])
                continue
            # Segundo: flag corto con valor pegado (-j15, -c4, ...)
            if ('-' + a[1]) in fl_val:
                salida.extend([a[:2], a[2:]])
                continue
        salida.append(a)
    return salida


def _tokenizar_valor(token: str) -> tuple[str, str | None]:
    """
    Soporta ``--flag=valor``. Devuelve ``(flag, valor | None)``.
    """
    if token.startswith('--') and '=' in token:
        nombre, _, valor = token.partition('=')
        return nombre, valor
    return token, None


def _cumple_requisito_uno_de(
    grupos: Iterable[set[str]],
    flags_vistos: set[str],
    posicionales: int,
) -> bool:
    for grupo in grupos:
        if '<posicional>' in grupo and posicionales > 0:
            return True
        if any(flag in flags_vistos for flag in grupo):
            return True
    return False


# ---------------------------------------------------------------------------
# Validación principal
# ---------------------------------------------------------------------------

def _validar_argumentos(comando: str, args: list[str]) -> tuple[bool, str]:
    # 0) Límites globales
    if len(args) > MAX_TOKENS:
        return False, f'Demasiados argumentos ({len(args)} > {MAX_TOKENS}).'
    if any(len(a) > MAX_LONGITUD_LINEA for a in args):
        return False, 'Un argumento excede la longitud máxima permitida.'

    regla_base = REGLAS.get(comando)
    if not regla_base:
        return False, (
            f'Comando no permitido: {comando}. '
            f'Disponibles: {", ".join(sorted(REGLAS))}'
        )

    # 1) Resolver subcomando si aplica
    regla, args_resto = _resolver_regla(comando, args)
    if regla is None:
        return False, regla_base.get(
            'sugerencia',
            f'{comando} requiere un subcomando válido.',
        )

    # 2) Modo seguro para acciones
    if not PERMITIR_ACCIONES and _es_accion(comando, args):
        return False, (
            f'La acción "{comando} {" ".join(args[:2])}" está deshabilitada '
            f'en la terminal web (PERMITIR_ACCIONES=False). '
            f'Usá la UI o pedí permisos de administrador.'
        )

    # 3) Caracteres peligrosos (revisar TODOS los tokens, incluido el flag crudo)
    for a in args:
        if any(c in a for c in _CARACTERES_PELIGROSOS):
            return False, f'Argumento no permitido (metacaracteres shell): {a!r}'

    fl_bool = set(regla.get('flags_booleanos', ()))
    fl_val = dict(regla.get('flags_con_valor', {}))
    val_pos = regla.get('validador_pos')
    max_pos = regla.get('posicionales', 0)

    # 4) Expandir flags cortos combinados / valores pegados
    args_resto = _normalizar_flags_cortos(args_resto, fl_bool, set(fl_val))

    # 5) Recorrer tokens
    flags_vistos: set[str] = set()
    posicionales = 0
    i = 0
    while i < len(args_resto):
        token = args_resto[i]

        # --flag=valor
        nombre, valor_inline = _tokenizar_valor(token)
        if nombre in fl_val:
            flags_vistos.add(nombre)
            validador: Callable[[str], bool] | None = fl_val[nombre]
            if valor_inline is not None:
                valor = valor_inline
                consumir_siguiente = False
            elif i + 1 < len(args_resto):
                valor = args_resto[i + 1]
                consumir_siguiente = True
            else:
                return False, f'{comando}: el flag {nombre} requiere un valor.'

            if not valor:
                return False, f'{comando}: el flag {nombre} requiere un valor.'
            if not _val_any(valor):
                return False, f'{comando}: valor no permitido para {nombre}: {valor!r}'
            if validador is not None and not validador(valor):
                return False, (
                    f'{comando}: valor inválido para {nombre}: {valor!r}. '
                    f'{regla.get("sugerencia", "")}'
                )
            if nombre == '--wrap' and not _val_wrap(valor):
                return False, (
                    'sbatch --wrap no admite metacaracteres de shell '
                    '(; | & $ ` > <). Envolvé la lógica en un script .sbatch.'
                )
            i += 2 if consumir_siguiente else 1
            continue

        if token in fl_bool:
            flags_vistos.add(token)
            i += 1
            continue

        if token.startswith('-'):
            return False, (
                f'{comando}: flag no permitido: {token}. '
                f'{regla.get("sugerencia", "")}'
            )

        # Posicional
        posicionales += 1
        if val_pos and not val_pos(token):
            return False, (
                f'{comando}: argumento posicional inválido: {token!r}. '
                f'{regla.get("sugerencia", "")}'
            )
        i += 1

    # 6) Límite de posicionales
    if posicionales > max_pos:
        return False, (
            f'{comando}: {posicionales} argumentos posicionales (máx {max_pos}). '
            f'{regla.get("sugerencia", "")}'
        )

    # 7) Requisitos de flags / posicionales
    req_uno = regla.get('requiere_uno_de')
    if req_uno and not _cumple_requisito_uno_de(req_uno, flags_vistos, posicionales):
        return False, (
            f'{comando}: falta un argumento obligatorio. '
            f'{regla.get("sugerencia", "")}'
        )

    req_alguno = regla.get('requiere_alguno')
    if req_alguno and not any(f in flags_vistos for f in req_alguno):
        return False, (
            f'{comando}: requiere al menos uno de {sorted(req_alguno)}. '
            f'{regla.get("sugerencia", "")}'
        )

    return True, ''


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------

def validar_linea(linea: str) -> tuple[bool, str, str, list[str]]:
    """
    Parsea y valida una línea completa (lo que el usuario teclea en la terminal).
    Devuelve ``(ok, comando, mensaje_error, tokens)``.
    """
    linea = (linea or '').strip()
    if not linea:
        return False, '', 'Comando vacío.', []
    if len(linea) > MAX_LONGITUD_LINEA:
        return False, '', f'Línea demasiado larga (>{MAX_LONGITUD_LINEA}).', []

    try:
        tokens = shlex.split(linea)
    except ValueError as e:
        return False, '', f'Parseo inválido: {e}', []

    if not tokens:
        return False, '', 'Comando vacío.', []

    comando, *args = tokens
    ok, err = _validar_argumentos(comando, args)
    return ok, comando, err, tokens


def _slurm_comando_remoto(comando: str, timeout: int = 30):
    """
    Puente perezoso a ``app._slurm_comando_remoto``.

    Se importa dentro de la función para evitar import circular al arrancar
    Flask. Los tests pueden monkeypatchear este símbolo sin cargar app.py.
    """
    from app import _slurm_comando_remoto as ejecutor  # noqa: WPS433
    return ejecutor(comando, timeout=timeout)


def _slurm_terminal(linea: str) -> tuple[bool, str, str, str]:
    """
    Valida y ejecuta una línea de la terminal FNClust.

    Devuelve ``(ok, stdout, stderr, linea_normalizada)``.
    Si la validación falla, ``ok=False`` y ``stderr`` trae el motivo.
    """
    ok, _comando, err, tokens = validar_linea(linea)
    if not ok:
        return False, '', err, (linea or '').strip()

    # Normalizar para auditoría y ejecución (comillas respetadas)
    linea_norm = ' '.join(shlex.quote(t) for t in tokens)

    try:
        ok_exec, out, err_exec = _slurm_comando_remoto(linea_norm)
    except Exception as e:  # nunca debería lanzar, pero por si acaso
        return False, '', f'Error ejecutando en Slurm: {e}', linea_norm

    return ok_exec, out or '', err_exec or '', linea_norm


def comandos_disponibles() -> dict:
    """
    Devuelve un resumen legible de comandos y sugerencias para el frontend.

    Incluye flags permitidos, subcomandos y ejemplos para que
    ``templates/terminal.html`` pueda pintar ayuda sin duplicar reglas.
    """
    resumen: dict[str, dict] = {}
    for nombre, regla in REGLAS.items():
        subcomandos = regla.get('subcomandos') or {}
        es_accion = bool(regla.get('accion')) or any(
            sub.get('accion') for sub in subcomandos.values()
        )
        resumen[nombre] = {
            'accion': es_accion,
            'consulta_permitida': (
                not regla.get('accion')
                or any(not sub.get('accion') for sub in subcomandos.values())
            ),
            'subcomandos': sorted(subcomandos.keys()),
            'subcomandos_accion': sorted(
                sub_nombre
                for sub_nombre, sub in subcomandos.items()
                if sub.get('accion')
            ),
            'flags_booleanos': sorted(regla.get('flags_booleanos', ())),
            'flags_con_valor': sorted(regla.get('flags_con_valor', {})),
            'posicionales': regla.get('posicionales', 0),
            'sugerencia': regla.get('sugerencia', ''),
            'ejemplos': list(regla.get('ejemplos', [])),
            'habilitado': PERMITIR_ACCIONES if es_accion else True,
        }
    return resumen
