# -*- coding: utf-8 -*-
"""
push_to_web.py — Simulación del clúster NIDTEC (ARANDU).
Genera datos realistas con nodos c1, c2, c3, gpu; usuarios reales;
jobs con horas reales; y cuentas por proyecto.
"""
import hashlib
import hmac
import json
import os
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


# ── Nodos del NIDTEC (3 CPU + 1 GPU) ──────────────────────────────────
NODOS_BASE = [
    {"name": "c1", "state": "idle", "cpus": "8", "memory_mb": "16000", "partition": "normal", "is_gpu": False},
    {"name": "c2", "state": "idle", "cpus": "8", "memory_mb": "16000", "partition": "normal", "is_gpu": False},
    {"name": "c3", "state": "idle", "cpus": "8", "memory_mb": "16000", "partition": "normal", "is_gpu": False},
    {"name": "gpu", "state": "idle", "cpus": "16", "memory_mb": "64000", "partition": "gpu", "is_gpu": True},
]


def generar_jobs_simulados():
    ahora = datetime.utcnow()
    return [
        {"job_id": "101", "job_name": "carga_barcazas", "user": "fgustavo", "account": "fgustavo",
         "state": "COMPLETED", "nodes": "c1", "cpus": 4, "gpu": 0, "elapsed_hours": 2.5,
         "partition": "normal", "start": (ahora - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        {"job_id": "102", "job_name": "prueba_proyecto", "user": "fgustavo", "account": "fgustavo",
         "state": "COMPLETED", "nodes": "c2", "cpus": 8, "gpu": 0, "elapsed_hours": 1.0,
         "partition": "normal", "start": (ahora - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        {"job_id": "103", "job_name": "carga_barcazas", "user": "rbracho", "account": "rbracho",
         "state": "COMPLETED", "nodes": "c3", "cpus": 8, "gpu": 0, "elapsed_hours": 3.0,
         "partition": "normal", "start": (ahora - timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        {"job_id": "104", "job_name": "carga_barcazas", "user": "rbracho", "account": "rbracho",
         "state": "COMPLETED", "nodes": "c1", "cpus": 4, "gpu": 0, "elapsed_hours": 1.0,
         "partition": "normal", "start": (ahora - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        {"job_id": "105", "job_name": "prueba_fuego", "user": "jvera", "account": "jvera",
         "state": "COMPLETED", "nodes": "gpu", "cpus": 8, "gpu": 1, "elapsed_hours": 4.0,
         "partition": "gpu", "start": (ahora - timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        {"job_id": "106", "job_name": "prueba_fuego", "user": "jvera", "account": "jvera",
         "state": "COMPLETED", "nodes": "gpu", "cpus": 16, "gpu": 1, "elapsed_hours": 2.0,
         "partition": "gpu", "start": (ahora - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        {"job_id": "107", "job_name": "training_model", "user": "ccappo", "account": "ccappo",
         "state": "COMPLETED", "nodes": "c2", "cpus": 8, "gpu": 0, "elapsed_hours": 5.0,
         "partition": "normal", "start": (ahora - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        {"job_id": "108", "job_name": "test_root", "user": "root", "account": "root",
         "state": "COMPLETED", "nodes": "c1", "cpus": 2, "gpu": 0, "elapsed_hours": 0.5,
         "partition": "normal", "start": (ahora - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")},
    ]


def recolectar():
    jobs = generar_jobs_simulados()
    ahora = datetime.utcnow()

    # ── Nodos ──────────────────────────────────────────────────────
    nodos = []
    for n in NODOS_BASE:
        jobs_en_nodo = [j for j in jobs if j["nodes"] == n["name"]]
        estado = "alloc" if jobs_en_nodo else "idle"
        nodos.append({
            **n,
            "state": estado,
            "cpu_h": round(sum(j["elapsed_hours"] * j["cpus"] for j in jobs_en_nodo), 2),
            "gpu_h": round(sum(j["elapsed_hours"] for j in jobs_en_nodo), 2) if n["is_gpu"] else 0.0,
            "jobs": len(jobs_en_nodo),
        })

    # ── Agrupar por cuenta y usuario ───────────────────────────────
    accounts_map = {}
    users_map = {}
    for j in jobs:
        cpu_h = j["elapsed_hours"] * j["cpus"]
        gpu_h = j["elapsed_hours"] if j["partition"] == "gpu" else 0.0

        acct = j["account"]
        if acct not in accounts_map:
            accounts_map[acct] = {"account": acct, "cpu_h": 0.0, "gpu_h": 0.0, "mem_gb_h": 0.0, "jobs": 0}
        accounts_map[acct]["cpu_h"] += cpu_h
        accounts_map[acct]["gpu_h"] += gpu_h
        accounts_map[acct]["jobs"] += 1

        user = j["user"]
        if user not in users_map:
            users_map[user] = {"username": user, "uid": 0, "jobs": 0, "gpu_jobs": 0,
                               "cpu_h": 0.0, "gpu_h": 0.0, "mem_gb_h": 0.0, "share_cpu": 0}
        users_map[user]["cpu_h"] += cpu_h
        users_map[user]["gpu_h"] += gpu_h
        users_map[user]["jobs"] += 1
        if j["partition"] == "gpu":
            users_map[user]["gpu_jobs"] += 1

    accounts = list(accounts_map.values())
    users = list(users_map.values())

    tot_cpu = sum(u["cpu_h"] for u in users) or 1
    for u in users:
        u["share_cpu"] = round(u["cpu_h"] / tot_cpu * 100, 1)

    # ── Jobs con TODAS las claves (jobid y time incluidas) ─────────
    jobs_out = []
    for j in jobs:
        elapsed_str = f"{int(j['elapsed_hours'])}:{int((j['elapsed_hours'] % 1) * 60):02d}:00"
        jobs_out.append({
            # Claves que usa el template
            "jobid":     j["job_id"],
            "name":      j["job_name"],
            "user":      j["user"],
            "account":   j["account"],
            "partition": j["partition"],
            "state":     j["state"],
            "cpus":      j["cpus"],
            "gpu":       j["gpu"],
            "node":      j["nodes"],
            "start":     j["start"],
            "time":      elapsed_str,
            # Alias por compatibilidad
            "job_id":    j["job_id"],
            "job_name":  j["job_name"],
            "username":  j["user"],
            "ncpus":     j["cpus"],
            "gres":      f"gpu:{j['gpu']}" if j["gpu"] else "",
            "nodes":     j["nodes"],
            "nodelist":  j["nodes"],
            "elapsed":   elapsed_str,
        })

    # ── Overview ───────────────────────────────────────────────────
    overview = {
        "nodes_total": len(nodos),
        "nodes_idle": sum(1 for n in nodos if n["state"] == "idle"),
        "nodes_alloc": sum(1 for n in nodos if n["state"] == "alloc"),
        "jobs": len(jobs_out),
        "users_active": len(users),
        "cpu_h_total": round(sum(a["cpu_h"] for a in accounts), 2),
        "gpu_h_total": round(sum(a["gpu_h"] for a in accounts), 2),
        "gpu_jobs": sum(1 for j in jobs_out if j["gpu"] > 0),
    }

    # ── Serie mensual (6 meses) ────────────────────────────────────
    monthly = []
    for i in range(6):
        mes = ahora - timedelta(days=30 * (5 - i))
        monthly.append({
            "label": mes.strftime("%b %Y"),
            "cpu_h": round(50 + i * 30 + (i % 3) * 20, 1),
            "gpu_h": round(5 + i * 10 + (i % 2) * 8, 1),
        })

    # ── Serie semanal (12 semanas) ─────────────────────────────────
    weekly_usage = {
        "fechas": [(ahora - timedelta(weeks=11 - i)).strftime("%Y-%m-%d") for i in range(12)],
        "n_semanas": 12,
        "total": [round(40 + i * 8 + (i % 4) * 10, 1) for i in range(12)],
        "por_nodo": {
            "c1": [round(10 + i * 2, 1) for i in range(12)],
            "c2": [round(10 + i * 3, 1) for i in range(12)],
            "c3": [round(10 + i * 2, 1) for i in range(12)],
            "gpu": [round(5 + i * 1.5, 1) for i in range(12)],
        },
        "software": {},
        "software_visto": [],
        "software_keys": [],
        "registros": 12,
    }

    # ── Software ───────────────────────────────────────────────────
    software_stats = [
        {"name": "Python", "cpu_h": 120.5, "gpu_h": 45.0},
        {"name": "R", "cpu_h": 80.0, "gpu_h": 0.0},
        {"name": "MATLAB", "cpu_h": 45.5, "gpu_h": 12.0},
        {"name": "TensorFlow", "cpu_h": 30.0, "gpu_h": 60.0},
        {"name": "PyTorch", "cpu_h": 25.0, "gpu_h": 55.0},
    ]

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


# ── Envío ─────────────────────────────────────────────────────────────
def main():
    print(f"🔍 Generando snapshot simulado del clúster {CLUSTER_NAME}...")
    body = recolectar()

    print(f"   → Nodos: {len(body['data']['nodes'])}")
    print(f"   → Jobs:  {len(body['data']['jobs'])}")
    print(f"   → Cuentas: {len(body['data']['accounts'])}")
    print(f"   → Usuarios: {len(body['data']['users'])}")
    print("   → Consumo por cuenta:")
    for a in body["data"]["accounts"]:
        print(f"       {a['account']:12s}  {a['cpu_h']:8.2f} CPU-h  {a['gpu_h']:6.2f} GPU-h  ({a['jobs']} jobs)")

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
