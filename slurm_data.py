# -*- coding: utf-8 -*-
"""Datos reales del cluster a partir de slurm_acct_db.sql (Slurm Accounting / MariaDB).
Este módulo parsea el dump una sola vez (cacheado) y expone métricas reales
(jobs, usuarios, nodos, software, uso mensual CPU/GPU) para alimentar los
templates del panel Flask. Solo usa la biblioteca estándar (sin pandas)."""
import re
import os
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SQL_PATH = os.path.join(BASE_DIR, 'slurm_acct_db.sql')

# ── Columnas de tablas de interés (índice -> nombre) ─────────────────
JOB_COLS = ['job_db_inx','mod_time','deleted','account','admin_comment','array_task_str',
 'array_max_tasks','array_task_pending','constraints','container','cpus_req','derived_ec',
 'derived_es','env_hash_inx','exit_code','extra','flags','failed_node','job_name','id_assoc',
 'id_array_job','id_array_task','id_block','id_job','id_qos','id_resv','id_wckey','id_user',
 'id_group','het_job_id','het_job_offset','kill_requid','state_reason_prev','licenses',
 'mcs_label','mem_req','nodelist','nodes_alloc','node_inx','partition','priority','qos_req',
 'restart_cnt','script_hash_inx','state','timelimit','time_submit','time_eligible',
 'time_start','time_end','time_suspended','gres_used','wckey','work_dir','std_err','std_in',
 'std_out','submit_line','system_comment','tres_alloc','tres_req']

STEP_COLS = ['job_db_inx','deleted','exit_code','id_step','step_het_comp','kill_requid',
 'nodelist','nodes_alloc','node_inx','state','step_name','task_cnt','task_dist','time_start',
 'time_end','time_suspended','user_sec','user_usec','sys_sec','sys_usec','act_cpufreq',
 'consumed_energy','container','req_cpufreq_min','req_cpufreq','req_cpufreq_gov',
 'submit_line','tres_alloc','tres_usage_in_ave','tres_usage_in_max','tres_usage_in_max_taskid',
 'tres_usage_in_max_nodeid','tres_usage_in_min','tres_usage_in_min_taskid',
 'tres_usage_in_min_nodeid','tres_usage_in_tot','tres_usage_out_ave','tres_usage_out_max',
 'tres_usage_out_max_taskid','tres_usage_out_max_nodeid','tres_usage_out_min',
 'tres_usage_out_min_taskid','tres_usage_out_min_nodeid','tres_usage_out_tot']

USAGE_DAY_COLS = ['creation_time','mod_time','deleted','id_tres','time_start','count',
 'alloc_secs','down_secs','pdown_secs','idle_secs','plan_secs','over_secs']
USAGE_MONTH_COLS = ['creation_time','mod_time','deleted','id_tres','time_start','count',
 'alloc_secs','down_secs','pdown_secs','idle_secs','plan_secs','over_secs']

TRES_COLS = ['creation_time','deleted','id','type','name']

# TRES id -> label humano
TRES_LABEL = {
    1: 'cpu', 2: 'mem', 3: 'energy', 4: 'node', 5: 'billing',
    6: 'fs/disk', 7: 'vmem', 8: 'pages', 1001: 'gpu', 1002: 'gpumem', 1003: 'gpuutil',
}

# UID Unix -> nombre de usuario (inferido de work_dir y submit_line del dump)
USER_NAMES = {
    1003: 'ccappo', 1004: 'jcolbes', 1009: 'jferreira', 1011: 'ajara',
    1012: 'eyala', 1014: 'jperez', 1015: 'vmartinez', 1019: 'gespinola',
    1020: 'proy_ia_marcas', 1029: 'mcastro', 1033: 'aroman', 0: 'system/slurm',
    1036: 'rbracho',
}

NODES = ['c1', 'c2', 'c3', 'c4']
GPU_NODES = {'c4'}          # nodo exclusivo con aceleradores
PARTITIONS = ['normal', 'gpu']


class _Tokenizer:
    """Divide el cuerpo de un INSERT en tuplas de valores crudos (strings)."""
    def __init__(self, text):
        self.text = text
        self.i = 0
        self.n = len(text)

    def tuples(self):
        out = []
        i = 0
        n = self.n
        while i < n:
            while i < n and self.text[i] != '(':
                i += 1
            if i >= n:
                break
            j = i + 1
            vals = []
            cur = []
            while j < n:
                c = self.text[j]
                if c == "'":
                    k = j + 1
                    buf = []
                    while k < n:
                        if self.text[k] == '\\':
                            if k + 1 < n:
                                buf.append(self.text[k + 1])
                            k += 2
                            continue
                        if self.text[k] == "'":
                            if k + 1 < n and self.text[k + 1] == "'":
                                buf.append("'")
                                k += 2
                                continue
                            break
                        buf.append(self.text[k])
                        k += 1
                    cur.append(''.join(buf))
                    j = k + 1
                elif c == ',':
                    vals.append(''.join(cur).strip())
                    cur = []
                    j += 1
                elif c == ')':
                    vals.append(''.join(cur).strip())
                    out.append(vals)
                    i = j + 1
                    break
                else:
                    cur.append(c)
                    j += 1
            else:
                break
        return out


def _load_inserts(table):
    sql = open(SQL_PATH, encoding='utf-8', errors='replace').read()
    pattern = re.compile(r"INSERT INTO `" + re.escape(table) + r"` VALUES\s*", re.I)
    out = []
    for m in pattern.finditer(sql):
        body = sql[m.end():]
        semi = body.find(';')
        chunk = body[:semi] if semi != -1 else body
        out.extend(_Tokenizer(chunk).tuples())
    return out


_cache = {}


def _build():
    data = {
        'jobs': [], 'tres': {},
        'usage_month': [],
        'cpu_month': {},   # id_tres -> {ts: alloc_secs}
    }
    for row in _load_inserts('tres_table'):
        d = dict(zip(TRES_COLS, row))
        data['tres'][int(d['id'])] = {'type': d['type'], 'name': d['name']}
    for row in _load_inserts('cluster_job_table'):
        data['jobs'].append(dict(zip(JOB_COLS, row)))
    for row in _load_inserts('cluster_usage_month_table'):
        d = dict(zip(USAGE_MONTH_COLS, row))
        data['usage_month'].append(d)
    return data


def get_data():
    if 'data' not in _cache:
        _cache['data'] = _build()
    return _cache['data']


def _num(v, conv=int):
    try:
        return conv(v)
    except (TypeError, ValueError):
        return None


def _ts(v):
    n = _num(v)
    if n is None:
        return None
    return datetime.fromtimestamp(n, tz=timezone.utc)


def _parse_tres(v):
    res = {}
    if not v:
        return res
    for pair in str(v).split(','):
        if '=' not in pair:
            continue
        k, val = pair.split('=', 1)
        try:
            res[int(k)] = int(val)
        except ValueError:
            pass
    return res


def _valid_dates(j):
    s = j.get('time_start_ts')
    e = j.get('time_end_ts')
    return bool(s and e and s.year > 2000 and e.year > 2000 and e >= s)


def _node_set(nodelist):
    if not nodelist or nodelist == 'None assigned':
        return []
    out = []
    for part in nodelist.replace(' ', '').split(','):
        m = re.match(r'c\[(\d+)-(\d+)\]$', part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            out += ['c%d' % i for i in range(a, b + 1)]
        elif part[:1] == 'c' and part[1:].isdigit():
            out.append(part)
    return out


def _normalize_jobs():
    jobs = []
    for r in get_data()['jobs']:
        t_start = _ts(r.get('time_start'))
        t_end = _ts(r.get('time_end'))
        t_submit = _ts(r.get('time_submit'))
        tres_alloc = _parse_tres(r.get('tres_alloc'))
        tres_req = _parse_tres(r.get('tres_req'))
        exit_code = r.get('derived_ec') or r.get('exit_code') or ''
        try:
            exit_main = int(str(exit_code).split(':')[0])
        except (TypeError, ValueError):
            exit_main = None
        jobs.append({
            'id': r.get('id_job'),
            'name': r.get('job_name'),
            'user_id': _num(r.get('id_user')),
            'account': r.get('account'),
            'partition': r.get('partition'),
            'nodelist': r.get('nodelist'),
            'nodes': _num(r.get('nodes_alloc')) or 0,
            'state': _num(r.get('state')),
            'exit_main': exit_main,
            'cpus_alloc': tres_alloc.get(1) or _num(r.get('cpus_req')) or 0,
            'mem_alloc_mb': tres_alloc.get(2) or _num(r.get('mem_req')) or 0,
            'gpu_alloc': tres_alloc.get(1001) or tres_req.get(1001) or 0,
            'gpu_req': tres_req.get(1001) or 0,
            'gres_used': r.get('gres_used') or '',
            'submit_line': r.get('submit_line'),
            'time_submit_ts': t_submit,
            'time_start_ts': t_start,
            'time_end_ts': t_end,
            'dummy': True,
        })
        if t_start and t_end and _valid_dates(jobs[-1]):
            jobs[-1]['dur_h'] = (t_end - t_start).total_seconds() / 3600.0
        else:
            jobs[-1]['dur_h'] = 0.0
        jobs[-1]['nodes_tuple'] = _node_set(r.get('nodelist'))
    return jobs


# ── estados Slurm (bitmask) ──────────────────────────────────────────
def _state_label(state, exit_main=0):
    """Estado final legible: prioriza el código de salida real del job."""
    if exit_main is not None and exit_main != 0:
        sigs = {1: 'HUP', 2: 'INT', 9: 'KILL', 15: 'TERM'}
        sig = sigs.get(exit_main % 256, 'SIG%d' % exit_main)
        return 'FAILED (%s)' % sig if exit_main < 256 else 'FAILED (exit %d)' % exit_main
    if exit_main == 0:
        return 'COMPLETED'
    # sin exit code: según el flag de estado
    if state is None:
        return 'Desconocido'
    return 'FINALIZADO (%d)' % state


def _software_of(name, submit_line):
    full = ((name or '') + ' ' + (submit_line or '')).lower()
    def has(*kws):
        return any(k in full for k in kws)
    if has('lmp'):
        return 'LAMMPS'
    if has('pmemd') or has('tleap') or has('sander'):
        return 'AMBER / AmberTools'
    if has('rungms') or has('gms'):
        return 'GAMESS'
    if has('oxdna'):
        return 'oxDNA'
    if has('julia'):
        return 'Julia'
    if has('vienna') or has('nucleic'):
        return 'ViennaRNA'
    if has('gridsearch') or has('dtree') or has('rforest') or has('svm') or has('xgboost'):
        return 'ML Sklearn (GridSearch)'
    if has('shap') or has('yolo') or has('lora') or has('gencmp') or has('cond_') \
       or has('test-yolo') or has('def_ml') or has('evolutivo') or has('evo_real') \
       or has('agg_ea') or has('algorithm'):
        return 'Deep Learning / IA'
    if has('python') or has('.py') or has('sbatch') or has('bash') or has('interactive'):
        return 'Python / Scripts'
    if has('nvidia-smi') or has('hostname') or has('mpi_hello') or has('bandwidthtest'):
        return 'Tests / Benchmark'
    if has('dengue') or has('denv'):
        return 'Bioinformática'
    return 'Otras aplicaciones'


# ── Colores por categoría de software (para gráficos) ────────────────
SOFTWARE_COLORS = {
    'LAMMPS': '#00B4D8',
    'AMBER / AmberTools': '#8B5CF6',
    'GAMESS': '#F59E0B',
    'oxDNA': '#10B981',
    'Julia': '#EC4899',
    'ViennaRNA': '#3B82F6',
    'ML Sklearn (GridSearch)': '#EF4444',
    'Deep Learning / IA': '#6366F1',
    'Python / Scripts': '#14B8A6',
    'Tests / Benchmark': '#94A3B8',
    'Bioinformática': '#22C55E',
    'Otras aplicaciones': '#64748B',
}

_SLUG_MAP = {'á': 'a', 'é': 'e', 'í': 'i', 'ó': 'o', 'ú': 'u', 'ü': 'u', 'ñ': 'n'}


def _software_key(name):
    """Clave estable y URL-friendly para una categoría de software."""
    s = (name or '').lower()
    s = ''.join(_SLUG_MAP.get(ch, ch) for ch in s)
    s = re.sub(r'[^a-z0-9]+', '_', s).strip('_')
    return s or 'otras_aplicaciones'


def _max_concurrent(events):
    """Máximo de trabajos simultáneos dado una lista de (inicio, fin) en epoch."""
    ev = []
    for s, e in events:
        ev.append((s, 1))
        ev.append((e, -1))
    ev.sort(key=lambda x: (x[0], -x[1]))
    cur = mx = 0
    for _, d in ev:
        cur += d
        if cur > mx:
            mx = cur
    return mx


def _hist_meta(c):
    """Rangos y tamaños típicos por categoría (para la tabla histórica)."""
    dmin = c.get('dur_min') or 0.5
    dmax = max(c.get('dur_max') or dmin, dmin)
    cpus = sorted({int(x) for x in c.get('cpus_all', []) if x and x > 0})
    ram = sorted({int(round(x)) for x in c.get('ram_all', []) if x and x >= 0.5})
    gpu = round(c['gpu_jobs'] / c['jobs'], 2) if c['jobs'] else 0
    return {
        'min': max(1, int(dmin * 60)),
        'max': max(2, int(dmax * 60)),
        'cpus': (cpus or [4, 8, 16])[:4],
        'ram': (ram or [8, 16, 32])[:4],
        'gpu': gpu,
    }


def _merge_cat(dst, src):
    """Acumula una categoría dentro de otra (para 'Otras aplicaciones')."""
    for k in ('jobs', 'valid', 'cpu_h', 'gpu_h', 'mem_gb_h', 'dur_sum', 'failed', 'gpu_jobs'):
        dst[k] = dst.get(k, 0) + src.get(k, 0)
    dmin = src.get('dur_min')
    if dmin is not None:
        dst['dur_min'] = dmin if dst.get('dur_min') is None else min(dst['dur_min'], dmin)
    dst['dur_max'] = max(dst.get('dur_max') or 0, src.get('dur_max') or 0)
    dst['ev'].extend(src.get('ev', []))
    dst['cpus_all'].extend(src.get('cpus_all', []))
    dst['ram_all'].extend(src.get('ram_all', []))
    if dst.get('first') is None or (src.get('first') is not None and src['first'] < dst['first']):
        dst['first'] = src.get('first')
    if src.get('last') is not None and (dst.get('last') is None or src['last'] > dst['last']):
        dst['last'] = src.get('last')


def _user_name(uid):
    return USER_NAMES.get(uid, uid if isinstance(uid, str) else 'uid-%s' % uid)


def monthly_usage():
    """Serie mensual real de CPU-h y GPU-h desde cluster_usage_month_table."""
    cpu_series = {}
    gpu_series = {}
    for r in get_data()['usage_month']:
        tres = _num(r['id_tres'])
        ts = _num(r['time_start'])
        alloc = _num(r['alloc_secs']) or 0
        month = datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y-%m')
        if tres == 1:
            cpu_series[month] = cpu_series.get(month, 0) + alloc
        elif tres == 1001:
            gpu_series[month] = gpu_series.get(month, 0) + alloc
    months = sorted(set(list(cpu_series.keys()) + list(gpu_series.keys())))
    out = []
    for m in months:
        out.append({
            'month': m,
            'label': datetime.strptime(m, '%Y-%m').strftime('%b \'%y'),
            'cpu_h': round(cpu_series.get(m, 0) / 3600.0, 1),
            'gpu_h': round(gpu_series.get(m, 0) / 3600.0, 1),
        })
    return out


def job_breakdown():
    jobs = _normalize_jobs()
    valid = [j for j in jobs if _valid_dates(j)]

    # acumuladores por usuario
    users = {}
    for j in valid:
        u = _user_name(j['user_id'])
        d = users.setdefault(u, {'name': u, 'jobs': 0, 'cpu_h': 0.0, 'gpu_h': 0.0,
                                 'mem_gb_h': 0.0})
        d['jobs'] += 1
        d['cpu_h'] += j['dur_h'] * j['cpus_alloc']
        d['gpu_h'] += j['dur_h'] * j['gpu_alloc']
        d['mem_gb_h'] += j['dur_h'] * (j['mem_alloc_mb'] / 1024.0)

    total_cpu = sum(d['cpu_h'] for d in users.values()) or 1
    for d in users.values():
        d['cpu_h'] = round(d['cpu_h'], 1)
        d['gpu_h'] = round(d['gpu_h'], 1)
        d['mem_gb_h'] = round(d['mem_gb_h'], 0)
        d['pct'] = int(d['cpu_h'] / total_cpu * 100)

    users_list = sorted(users.values(), key=lambda x: -x['cpu_h'])

    # por software
    sw = {}
    alljobs = jobs
    for j in alljobs:
        app = _software_of(j['name'], j.get('submit_line'))
        d = sw.setdefault(app, {'name': app, 'jobs': 0, 'cpu_h': 0.0, 'gpu_h': 0.0})
        d['jobs'] += 1
        if _valid_dates(j):
            d['cpu_h'] += j['dur_h'] * j['cpus_alloc']
            d['gpu_h'] += j['dur_h'] * j['gpu_alloc']
    for d in sw.values():
        d['cpu_h'] = round(d['cpu_h'], 1)
        d['gpu_h'] = round(d['gpu_h'], 1)
    sw_list = sorted(sw.values(), key=lambda x: -x['cpu_h'])

    # por nodo (c1-c4)
    nodes = {n: {'name': n, 'jobs': 0, 'cpu_h': 0.0, 'gpu_h': 0.0} for n in NODES}
    for n in NODES:
        nodes[n]['is_gpu'] = n in GPU_NODES
    for j in valid:
        for nd in j['nodes_tuple']:
            if nd in nodes:
                nodes[nd]['jobs'] += 1
                nodes[nd]['cpu_h'] += j['dur_h'] * j['cpus_alloc']
                nodes[nd]['gpu_h'] += j['dur_h'] * j['gpu_alloc']
    for d in nodes.values():
        d['cpu_h'] = round(d['cpu_h'], 1)
        d['gpu_h'] = round(d['gpu_h'], 1)
    nodes_list = [nodes[n] for n in NODES]

    gpu_jobs = sum(1 for j in alljobs if j['gpu_alloc'] or j['gpu_req'] or 'gpu' in (j['name'] or '').lower())

    return {
        'users': users_list,
        'software': sw_list,
        'nodes': nodes_list,
        'totals': {
            'jobs': len(alljobs),
            'jobs_valid': len(valid),
            'gpu_jobs': gpu_jobs,
            'users_active': len(users_list),
            'cpu_h': round(sum(d['cpu_h'] for d in users_list), 1),
            'gpu_h': round(sum(d['gpu_h'] for d in users_list), 1),
        },
    }


def user_usage():
    """Uso REAL por usuario del clúster: jobs, CPU-h, GPU-h, memoria y
    participación sobre el cómputo total (para cruzar con proyectos)."""
    jobs = _normalize_jobs()
    valid = [j for j in jobs if _valid_dates(j)]
    users = {}
    order = []
    for j in valid:
        uid = j['user_id']
        u = users.get(uid)
        if u is None:
            u = {'uid': uid, 'username': _user_name(uid), 'jobs': 0, 'gpu_jobs': 0,
                 'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0}
            users[uid] = u
            order.append(uid)
        u['jobs'] += 1
        du = j['dur_h']
        u['cpu_h'] += du * j['cpus_alloc']
        u['gpu_h'] += du * j['gpu_alloc']
        u['mem_gb_h'] += du * (j['mem_alloc_mb'] / 1024.0)
        if j['gpu_alloc']:
            u['gpu_jobs'] += 1
    tot = sum(u['cpu_h'] for u in users.values()) or 1
    out = []
    for uid in order:
        u = users[uid]
        out.append({
            'username': u['username'],
            'uid': u['uid'],
            'jobs': u['jobs'],
            'gpu_jobs': u['gpu_jobs'],
            'cpu_h': round(u['cpu_h'], 1),
            'gpu_h': round(u['gpu_h'], 1),
            'mem_gb_h': round(u['mem_gb_h'], 0),
            'share_cpu': int(u['cpu_h'] / tot * 100),
        })
    out.sort(key=lambda x: -x['cpu_h'])
    return out


def account_usage():
    """Uso REAL por Account (campo `account` de Slurm): CPU-h, GPU-h, jobs y
    usuarios asociados. Los trabajos sin account se agrupan como 'default'."""
    jobs = _normalize_jobs()
    accts = {}
    valid = [j for j in jobs if _valid_dates(j)]
    for j in valid:
        a = (j['account'] or '').strip()
        if not a or a == 'NULL':
            a = 'default'
        d = accts.setdefault(a, {'account': a, 'jobs': 0, 'cpu_h': 0.0,
                                 'gpu_h': 0.0, 'mem_gb_h': 0.0, 'users': set()})
        d['jobs'] += 1
        du = j['dur_h']
        d['cpu_h'] += du * j['cpus_alloc']
        d['gpu_h'] += du * j['gpu_alloc']
        d['mem_gb_h'] += du * (j['mem_alloc_mb'] / 1024.0)
        d['users'].add(j['user_id'])
    out = []
    for a in accts:
        d = accts[a]
        out.append({
            'account': d['account'],
            'jobs': d['jobs'],
            'cpu_h': round(d['cpu_h'], 1),
            'gpu_h': round(d['gpu_h'], 1),
            'mem_gb_h': round(d['mem_gb_h'], 0),
            'users': [_user_name(u) for u in sorted(d['users'], key=str)],
        })
    out.sort(key=lambda x: -x['cpu_h'])
    return out


def _new_cat():
    return {
        'jobs': 0, 'valid': 0, 'cpu_h': 0.0, 'gpu_h': 0.0, 'mem_gb_h': 0.0,
        'dur_sum': 0.0, 'dur_min': None, 'dur_max': 0.0, 'failed': 0,
        'gpu_jobs': 0, 'ev': [], 'cpus_all': [], 'ram_all': [],
        'first': None, 'last': None,
    }


def software_stats(top=7):
    """Métricas reales por categoría de software + parámetros calibrados
    para alimentar la simulación en analisis_predictivo.html:
       λ (llegadas/hora), duración media (h), α (tasa de fallos real),
       límites L_min/L_max derivados del máximo de concurrentes observado."""
    jobs = _normalize_jobs()
    valid = [j for j in jobs if _valid_dates(j)]
    cats = {}
    for j in jobs:
        nm = _software_of(j['name'], j.get('submit_line'))
        c = cats.setdefault(nm, _new_cat())
        c['jobs'] += 1
        if _valid_dates(j):
            c['valid'] += 1
            du = j['dur_h']
            c['cpu_h'] += du * j['cpus_alloc']
            c['gpu_h'] += du * j['gpu_alloc']
            c['mem_gb_h'] += du * (j['mem_alloc_mb'] / 1024.0)
            c['dur_sum'] += du
            c['dur_min'] = du if c['dur_min'] is None else min(c['dur_min'], du)
            c['dur_max'] = max(c['dur_max'], du)
            c['ev'].append((j['time_start_ts'].timestamp(), j['time_end_ts'].timestamp()))
            c['cpus_all'].append(j['cpus_alloc'] or 0)
            c['ram_all'].append(round((j['mem_alloc_mb'] or 0) / 1024.0, 1))
            c['first'] = min(c['first'], j['time_start_ts']) if c['first'] else j['time_start_ts']
            c['last'] = max(c['last'], j['time_start_ts']) if c['last'] else j['time_start_ts']
        if j['gpu_alloc'] or j['gpu_req']:
            c['gpu_jobs'] += 1

    if valid:
        span_h = (max(j['time_start_ts'] for j in valid) -
                  min(j['time_start_ts'] for j in valid)).total_seconds() / 3600.0
    else:
        span_h = 1.0

    ordered = sorted(cats.items(), key=lambda kv: -kv[1]['cpu_h'])
    keep = ordered[:top]
    if len(ordered) > top:
        merged = _new_cat()
        for nm, c in ordered[top:]:
            _merge_cat(merged, c)
        appended = False
        for i, (nm, c) in enumerate(keep):
            if nm == 'Otras aplicaciones':
                _merge_cat(c, merged)
                appended = True
                break
        if not appended:
            keep.append(('Otras aplicaciones', merged))

    out = []
    for nm, c in keep:
        lam = (c['valid'] / span_h) if span_h else 0.0
        mdur = (c['dur_sum'] / c['valid']) if c['valid'] else 0.5
        alpha = (c['failed'] / c['valid']) if c['valid'] else 0.0
        maxc = _max_concurrent(c['ev'])
        lmin = max(1, maxc)
        lmax = max(lmin + 1, maxc * 3 + 2)
        out.append({
            'key': _software_key(nm),
            'nombre': nm,
            'color': SOFTWARE_COLORS.get(nm, '#64748B'),
            'jobs': c['jobs'],
            'valid': c['valid'],
            'cpu_h': round(c['cpu_h'], 1),
            'gpu_h': round(c['gpu_h'], 1),
            'mem_gb_h': round(c['mem_gb_h'], 0),
            'max_conc': maxc,
            'gpu_share': round(c['gpu_jobs'] / c['jobs'], 2) if c['jobs'] else 0,
            'def': {
                'lambda': round(max(lam, 1e-3), 5),
                'duracion': round(mdur, 2),
                'alpha': round(alpha, 2),
                'margen': 0.15,
                'lmin': lmin,
                'lmax': lmax,
            },
            'hist': _hist_meta(c),
        })
    return out


def weekly_usage(weeks=52):
    """Serie semanal REAL de trabajos desde cluster_job_table (para el control
    de fuga de datos / backtesting y el histórico de analisis_predictivo)."""
    jobs = _normalize_jobs()
    stamp = [(j['time_start_ts'], j['time_end_ts'], j) for j in jobs if j.get('time_start_ts')]
    if not stamp:
        return {'fechas': [], 'n_semanas': weeks, 'por_nodo': {},
                'total': [], 'software': {}, 'software_visto': [],
                'software_keys': [], 'registros': 0}
    ref = max((j['time_end_ts'] for j in jobs if j.get('time_end_ts')),
              default=max(s for s, _, _ in stamp))
    week = 7 * 86400.0
    fechas = []
    for i in range(weeks):
        d = ref - timedelta(seconds=week * (weeks - i - 1))
        fechas.append(d.strftime('%Y-%m-%d'))
    totals = [0] * weeks
    por_nodo = {n: [0] * weeks for n in NODES}
    nodo_idx = {n: i for i, n in enumerate(NODES)}
    por_sw = {}
    seen = {}
    regs = 0
    for start, _end, j in stamp:
        idx = int((ref - start).total_seconds() // week)
        if idx < 0 or idx >= weeks:
            continue
        regs += 1
        totals[idx] += 1
        for nd in j['nodes_tuple']:
            if nd in nodo_idx:
                por_nodo[nd][idx] += 1
        nm = _software_of(j['name'], j.get('submit_line'))
        key = _software_key(nm)
        seen.setdefault(key, nm)
        por_sw.setdefault(key, [0] * weeks)[idx] += 1
    return {
        'fechas': fechas,
        'n_semanas': weeks,
        'por_nodo': por_nodo,
        'total': totals,
        'software': por_sw,
        'software_visto': [seen[k] for k in sorted(seen)],
        'software_keys': sorted(seen),
        'registros': regs,
    }


def job_history(limit=60):
    """Trabajos REALES recientes con campos aptos para la tabla histórica de
    analisis_predictivo (fecha, software, duración, CPUs, RAM, GPU, estado)."""
    jobs = _normalize_jobs()
    jobs.sort(key=_submit_key, reverse=True)
    out = []
    for j in jobs[:limit]:
        st = _state_label(j['state'], j['exit_main'])
        out.append({
            'id': j['id'],
            'fecha': j['time_start_ts'].strftime('%Y-%m-%d %H:%M') if j['time_start_ts'] else None,
            'software': _software_of(j['name'], j.get('submit_line')),
            'duracion_min': int(round(j['dur_h'] * 60)),
            'cpus': j['cpus_alloc'],
            'ram_gb': round(j['mem_alloc_mb'] / 1024.0, 1),
            'gpu': bool(j['gpu_alloc'] or j['gpu_req']),
            'estado': 'Éxito' if st == 'COMPLETED' else 'Fallo',
            'user': _user_name(j['user_id']),
            'account': j['account'] or 'default',
            'node': j['nodelist'] or '—',
            'partition': j['partition'] or 'normal',
        })
    return out


def _submit_key(j):
    return j.get('time_submit_ts') or datetime(1970, 1, 1, tzinfo=timezone.utc)


def recent_jobs(limit=8):
    jobs = _normalize_jobs()
    jobs.sort(key=_submit_key, reverse=True)
    out = []
    for j in jobs[:limit]:
        out.append(_job_view(j))
    return out


def _job_view(j):
    return {
        'id': j['id'],
        'name': j['name'],
        'user': _user_name(j['user_id']),
        'node': j['nodelist'] or '—',
        'nodes': j['nodes'],
        'partition': j['partition'],
        'cpus': j['cpus_alloc'],
        'mem_gb': round(j['mem_alloc_mb'] / 1024.0, 1),
        'gpu': j['gpu_alloc'],
        'state': _state_label(j['state'], j['exit_main']),
        'start': j['time_start_ts'].strftime('%Y-%m-%d %H:%M') if j['time_start_ts'] else None,
        'dur_h': round(j['dur_h'], 2),
    }


def job_queue(limit=20):
    """Vista 'sacct' reciente de trabajos."""
    jobs = _normalize_jobs()
    jobs.sort(key=_submit_key, reverse=True)
    out = []
    for j in jobs[:limit]:
        st = _state_label(j['state'], j['exit_main'])
        estado = 'COMPLETED' if st == 'COMPLETED' else st
        out.append({
            'jobid': j['id'],
            'name': j['name'],
            'user': _user_name(j['user_id']),
            'account': j['account'] or 'nidtec',
            'partition': j['partition'] or 'normal',
            'state': estado,
            'gpu': j['gpu_alloc'],
            'cpus': j['cpus_alloc'],
            'node': j['nodelist'] or '—',
            'start': j['time_start_ts'].strftime('%Y-%m-%d %H:%M') if j['time_start_ts'] else '—',
            'time': '%dh %02dm' % (int(j['dur_h']), int(j['dur_h'] % 1 * 60)),
        })
    return out


def overview():
    """Métricas globales compactas para tarjetas del dashboard."""
    b = job_breakdown()['totals']
    m = monthly_usage()
    last = m[-1] if m else {}
    return {
        'jobs': b['jobs'],
        'jobs_valid': b['jobs_valid'],
        'gpu_jobs': b['gpu_jobs'],
        'users_active': b['users_active'],
        'cpu_h_total': b['cpu_h'],
        'gpu_h_total': b['gpu_h'],
        'month_cpu_h': last.get('cpu_h', 0),
        'month_gpu_h': last.get('gpu_h', 0),
        'month_label': last.get('label', ''),
    }


if __name__ == '__main__':
    o = overview()
    print('overview:', o)
    print('\nmonthly:')
    for m in monthly_usage():
        print(' ', m)
    print('\nbreakdown totals:', job_breakdown()['totals'])
    print('\nrecent jobs:')
    for j in recent_jobs(5):
        print(' ', j)
    print('\nuser_usage:')
    for u in user_usage()[:6]:
        print(' ', u)
    print('\naccount_usage:')
    for a in account_usage():
        print(' ', a)
    print('\nsoftware_stats:')
    for s in software_stats():
        print('  %-28s jobs=%3d cpu_h=%8.1f gpu_h=%7.1f max_conc=%d lam=%s' % (
            s['nombre'], s['jobs'], s['cpu_h'], s['gpu_h'], s['max_conc'], s['def']['lambda']))
    print('\nweekly_usage regs:', weekly_usage(52)['registros'])
    print('job_history[0]:', job_history(3)[0] if job_history(3) else None)
