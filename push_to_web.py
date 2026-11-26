# -*- coding: utf-8 -*-
"""
push_to_web.py — Snapshot REAL del clúster NIDTEC (ARANDU).
Consulta `sacct` dentro de `slurmctld` vía `docker exec` y envía
los jobs reales al servidor FNClust por el canal firmado (HMAC).
Incluye agrupación lógica de cuentas (default, root, admin) y
análisis heurístico del software utilizado.
"""
import hashlib
import hmac
import json
import os
import re
import subprocess
import time
import uuid
import requests
from datetime import datetime, timedelta

# ── Configuración ──────────────────────────────────────────────────────
URL = os.environ.get("NIDTEC_PUSH_URL", "http://localhost:5000/api/slurm/push")
CLAVE_STR = os.environ.get(
    "NIDTEC_HMAC_KEY",
    "vmJ9t5aNCu1OoG5yK97R05ZlCR2ZcWeO569varjrbhcdOVNZYF86BmjUxXI903T3"
)
CLAVE = CLAVE_STR.encode("utf-8")
CLUSTER_NAME = "ARANDU"
SLURM_CONTAINER = os.environ.get("SLURM_CONTAINER", "slurmctld")
DIAS_HISTORIAL = int(os.environ.get("DIAS_HISTORIAL", "90"))

# Lista de administradores para la agrupación de cuentas
ADMINS = ["ccappo", "admin", "root"]


# ── Consulta REAL de jobs vía `sacct` ─────────────────────────────────
def generar_jobs_reales(dias=DIAS_HISTORIAL):
    """Ejecuta `sacct` dentro del contenedor slurmctld y devuelve los jobs
    en el formato que espera el template de FNClust."""
    fecha_ini = (datetime.utcnow() - timedelta(days=dias)).strftime("%Y-%m-%d")

    cmd = [
        "docker", "exec", SLURM_CONTAINER,
        "sacct", "-a",
        f"--starttime={fecha_ini}",
        "--format=JobID,JobName,User,Account,Partition,State,AllocCPUS,AllocTRES,NodeList,Start,Elapsed",
        "--noheader", "--parsable2",
    ]

    try:
        resultado = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except FileNotFoundError as e:
        print(f"❌ docker no encontrado: {e}")
        return []
    except subprocess.TimeoutExpired:
        print("❌ sacct excedió el timeout de 30s")
        return []

    if resultado.returncode != 0:
        print(f"❌ sacct falló: {resultado.stderr.strip()}")
        return []

    jobs = []
    for linea in resultado.stdout.strip().split("\n"):
        if not linea.strip():
            continue
        partes = linea.split("|")
        if len(partes) < 11:
            continue

        job_id, job_name, user, account, partition, state, cpus, tres, nodelist, start, elapsed = partes[:11]

        # Ignorar sub-jobs (.batch, .extern, .0, etc.)
        if "." in job_id:
            continue

        # Parsear GPU de AllocTRES (ej: "gres/gpu=1")
        gpu = 0
        if tres:
            m = re.search(r"gres/gpu=(\d+)", tres)
            if m:
                gpu = int(m.group(1))

        # Parsear CPUs
        try:
            cpus_int = int(cpus)
        except ValueError:
            cpus_int = 0

        # Parsear Elapsed → horas (DD-HH:MM:SS, HH:MM:SS o MM:SS)
        elapsed_hours = _parse_elapsed(elapsed)

        jobs.append({
            "jobid": job_id.strip(),
            "name": job_name.strip(),
            "user": user.strip(),
            "account": account.strip(),
            "partition": partition.strip(),
            "state": state.strip(),
            "cpus": cpus_int,
            "gpu": gpu,
            "node": nodelist.strip(),
            "start": start.strip(),
            "time": elapsed.strip(),
            "elapsed_hours": elapsed_hours,
            "gres": f"gpu:{gpu}" if gpu else "",
        })

    return jobs


def _parse_elapsed(elapsed_str):
    """Convierte 'DD-HH:MM:SS' o 'HH:MM:SS' o 'MM:SS' a horas (float)."""
    if not elapsed_str:
        return 0.0
    s = elapsed_str.strip()

    m = re.match(r"^(\d+)-(\d+):(\d+):(\d+)$", s)
    if m:
        d, h, mi, se = map(int, m.groups())
        return d * 24 + h + mi / 60 + se / 3600

    m = re.match(r"^(\d+):(\d+):(\d+)$", s)
    if m:
        h, mi, se = map(int, m.groups())
        return h + mi / 60 + se / 3600

    m = re.match(r"^(\d+):(\d+)$", s)
    if m:
        mi, se = map(int, m.groups())
        return mi / 60 + se / 3600

    return 0.0


# ── Nodos reales vía `sinfo` ──────────────────────────────────────────
def _obtener_nodos_sinfo():
    cmd = ["docker", "exec", SLURM_CONTAINER,
           "sinfo", "-N", "-h", "-o", "%N|%T|%c|%m|%P"]
    try:
        resultado = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if resultado.returncode != 0:
            return []
    except Exception:
        return []

    nodos = []
    for linea in resultado.stdout.strip().split("\n"):
        if not linea:
            continue
        partes = linea.split("|")
        if len(partes) < 5:
            continue
        name, state, cpus, mem, part = partes[:5]
        st = "idle" if "idle" in state.lower() else ("alloc" if "alloc" in state.lower() else "down")
        nodos.append({
            "name": name.strip(),
            "state": st,
            "cpus": cpus.strip(),
            "memory_mb": mem.strip(),
            "partition": part.strip().rstrip("*"),
            "is_gpu": "gpu" in part.lower(),
            "cpu_h": 0.0,
            "gpu_h": 0.0,
            "jobs": 0,
        })
    return nodos


# ── Recolección y agregación ──────────────────────────────────────────
def recolectar():
    jobs = generar_jobs_reales()
    ahora = datetime.utcnow()

    if not jobs:
        print("⚠️ No se obtuvieron jobs de Slurm. Enviando snapshot vacío.")

    # ── Agrupar por cuenta (proyectos reales, default, root, admin) ──
    accounts_map = {}
    users_map = {}

    for j in jobs:
        cpu_h = j["elapsed_hours"] * j["cpus"]
        gpu_h = j["elapsed_hours"] * j["gpu"]
        user = j["user"] or "desconocido"
        raw_acct = j["account"] or "default"

        # Lógica de categorización.
        # Los accounts de proyecto (p. ej. prj66_..., arasy, docencia) deben
        # conservar su nombre real para que la web pueda contabilizarlos por
        # Proyecto.slurm_account.
        if raw_acct.startswith("prj") or raw_acct in {"arasy", "docencia"}:
            acct = raw_acct
        elif raw_acct == "root" or user == "root":
            acct = "root"
        elif user in ADMINS:
            acct = "admin"
        elif raw_acct == user or raw_acct in ["default", "fgustavo", "rbracho", "jvera", "fnoguera", "jperez"]:
            acct = "default"
        else:
            acct = raw_acct  # Otros accounts reales/proyectos

        if acct not in accounts_map:
            accounts_map[acct] = {
                "account": acct, "cpu_h": 0.0, "gpu_h": 0.0,
                "mem_gb_h": 0.0, "jobs": 0, "users": set()
            }

        accounts_map[acct]["cpu_h"] += cpu_h
        accounts_map[acct]["gpu_h"] += gpu_h
        accounts_map[acct]["jobs"] += 1
        accounts_map[acct]["users"].add(user)

        # Agrupación individual por usuario
        if user not in users_map:
            users_map[user] = {"username": user, "uid": 0, "jobs": 0, "gpu_jobs": 0,
                               "cpu_h": 0.0, "gpu_h": 0.0, "mem_gb_h": 0.0, "share_cpu": 0}
        users_map[user]["cpu_h"] += cpu_h
        users_map[user]["gpu_h"] += gpu_h
        users_map[user]["jobs"] += 1
        if j["gpu"] > 0:
            users_map[user]["gpu_jobs"] += 1

    accounts = list(accounts_map.values())
    for a in accounts:
        a["users"] = sorted(list(a["users"]))

    users = list(users_map.values())
    tot_cpu = sum(u["cpu_h"] for u in users) or 1
    for u in users:
        u["share_cpu"] = round(u["cpu_h"] / tot_cpu * 100, 1)

    # ── Nodos ──────────────────────────────────────────────────────
    nodos = _obtener_nodos_sinfo()
    for n in nodos:
        jobs_en_nodo = [j for j in jobs if n["name"] in (j["node"] or "").split(",")]
        n["cpu_h"] = round(sum(j["elapsed_hours"] * j["cpus"] for j in jobs_en_nodo), 2)
        n["gpu_h"] = round(sum(j["elapsed_hours"] * j["gpu"] for j in jobs_en_nodo), 2)
        n["jobs"] = len(jobs_en_nodo)
        n["state"] = "alloc" if jobs_en_nodo else n.get("state", "idle")

    # ── Overview ───────────────────────────────────────────────────
    overview = {
        "nodes_total": len(nodos),
        "nodes_idle": sum(1 for n in nodos if n["state"] == "idle"),
        "nodes_alloc": sum(1 for n in nodos if n["state"] == "alloc"),
        "jobs": len(jobs),
        "users_active": len(users),
        "cpu_h_total": round(sum(a["cpu_h"] for a in accounts), 2),
        "gpu_h_total": round(sum(a["gpu_h"] for a in accounts), 2),
        "gpu_jobs": sum(1 for j in jobs if j["gpu"] > 0),
    }

    # ── Serie mensual (6 meses simulados) ──────────────────────────
    monthly = []
    for i in range(6):
        mes = ahora - timedelta(days=30 * (5 - i))
        monthly.append({
            "label": mes.strftime("%b %Y"),
            "cpu_h": round(overview["cpu_h_total"] / 6, 1),
            "gpu_h": round(overview["gpu_h_total"] / 6, 1),
        })

    # ── Serie semanal (12 semanas simuladas) ───────────────────────
    weekly_usage = {
        "fechas": [(ahora - timedelta(weeks=11 - i)).strftime("%Y-%m-%d") for i in range(12)],
        "n_semanas": 12,
        "total": [round(overview["cpu_h_total"] / 12, 1)] * 12,
        "por_nodo": {n["name"]: [round(n["cpu_h"] / 12, 1)] * 12 for n in nodos},
        "software": {},
        "software_visto": [],
        "software_keys": [],
        "registros": 12,
    }

    # ── Software: Inferencia inteligente (aplicación usada) ────────
    sw_map = {}
    SOFTWARE_KEYWORDS = {
        "Python": ["python", "py", "pip", "conda", "jupyter", "notebook"],
        "MATLAB": ["matlab", "octave"],
        "ANSYS": ["ansys", "fluent", "cfx"],
        "TensorFlow": ["tensorflow", "tf", "keras"],
        "PyTorch": ["pytorch", "torch"],
        "C/C++ (GCC)": ["gcc", "g++", "cpp", "c++"],
        "R": ["rscript", "r-project"],
        "Bash / Shell": ["bash", "sh", "script", "wrap", "sbatch"]
    }

    for j in jobs:
        nombre_lower = (j["name"] or "").lower()

        # 1. Intentar adivinar por el nombre del Job
        sw_detectado = None
        for app, keywords in SOFTWARE_KEYWORDS.items():
            if any(k in nombre_lower for k in keywords):
                sw_detectado = app
                break

        # 2. Si no se detecta por nombre, usar las GPU (si hay)
        if not sw_detectado:
            if j["gpu"] > 0:
                sw_detectado = "ML / GPU (PyTorch/TF)"
            else:
                sw_detectado = "Cálculo Genérico / CPU"

        if sw_detectado not in sw_map:
            sw_map[sw_detectado] = {"name": sw_detectado, "cpu_h": 0.0, "gpu_h": 0.0}

        sw_map[sw_detectado]["cpu_h"] += j["elapsed_hours"] * j["cpus"]
        sw_map[sw_detectado]["gpu_h"] += j["elapsed_hours"] * j["gpu"]

    # Ordenar por uso de CPU y tomar los 8 más usados
    software_stats = sorted(sw_map.values(), key=lambda x: x["cpu_h"], reverse=True)[:8]

    # ── Jobs para el template (con alias) ──────────────────────────
    jobs_out = []
    for j in jobs:
        jobs_out.append({
            "jobid": j["jobid"],
            "name": j["name"],
            "user": j["user"],
            "account": j["account"],
            "partition": j["partition"],
            "state": j["state"],
            "cpus": j["cpus"],
            "gpu": j["gpu"],
            "node": j["node"],
            "start": j["start"],
            "time": j["time"],
            "job_id": j["jobid"],
            "job_name": j["name"],
            "username": j["user"],
            "ncpus": j["cpus"],
            "gres": j["gres"],
            "nodes": j["node"],
            "nodelist": j["node"],
            "elapsed": j["time"],
        })

    return {
        "cluster": CLUSTER_NAME,
        "data": {
            "overview": overview,
            "nodes": nodos,
            "jobs": jobs_out,
            "accounts": accounts,
            "users": users,
            "software": software_stats,
            "monthly": monthly,
            "weekly_usage": weekly_usage,
        },
    }


# ── Firma HMAC ────────────────────────────────────────────────────────
def firmar(body):
    ts = str(int(time.time()))
    nonce = uuid.uuid4().hex
    cuerpo = json.dumps(body, separators=(",", ":"), sort_keys=True)
    mensaje = f"{ts}.{nonce}.".encode("utf-8") + cuerpo.encode("utf-8")
    firma = hmac.new(CLAVE, mensaje, hashlib.sha256).hexdigest()
    return {
        "headers": {
            "X-Signature": firma,
            "X-Timestamp": ts,
            "X-Nonce": nonce,
            "Content-Type": "application/json",
        },
        "data": cuerpo,
    }


def main():
    print(f"🔍 Consultando Slurm real del clúster {CLUSTER_NAME}...")
    body = recolectar()

    print(f"   → Nodos:    {len(body['data']['nodes'])}")
    print(f"   → Jobs:     {len(body['data']['jobs'])}")
    print(f"   → Cuentas:  {len(body['data']['accounts'])}")
    print(f"   → Usuarios: {len(body['data']['users'])}")
    print("   → Consumo por cuenta (agrupado):")
    for a in body["data"]["accounts"]:
        usuarios_str = ", ".join(a['users']) if a['users'] else "sin usuarios"
        print(f"       {a['account']:20s}  {a['cpu_h']:8.2f} CPU-h  ({a['jobs']} jobs) · [{usuarios_str}]")

    print("   → Software detectado:")
    for s in body["data"]["software"]:
        print(f"       {s['name']:25s}  {s['cpu_h']:8.2f} CPU-h  {s['gpu_h']:6.2f} GPU-h")

    req = firmar(body)
    try:
        print(f"\n📤 Enviando snapshot a {URL}...")
        r = requests.post(URL, headers=req["headers"], data=req["data"], timeout=30)
        print(f"✅ Status: {r.status_code}")
        print(f"   Respuesta: {r.text}")
        r.raise_for_status()
    except requests.exceptions.HTTPError as e:
        print(f"❌ Error HTTP: {e}")
    except requests.exceptions.ConnectionError:
        print(f"❌ No se pudo conectar a {URL}. ¿Está corriendo Flask?")
    except Exception as e:
        print(f"❌ Error: {e}")


if __name__ == "__main__":
    main()
