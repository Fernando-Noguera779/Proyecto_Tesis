# -*- coding: utf-8 -*-
"""Registra accounts de Slurm existentes como proyectos en la BD.

Uso en Kepri (desde el directorio de la app, con el venv activo):
    python registrar_accounts_proyectos.py

Es idempotente: si ya existe un Proyecto con ese slurm_account, lo omite.
Crea Solicitud + SolicitudAprobada + Proyecto + ParticipacionProyecto
mínimos para que /proyectos los reconozca.
"""
from datetime import date, datetime, timedelta

from app import (
    app,
    db,
    Usuario,
    Investigador,
    Solicitud,
    SolicitudAprobada,
    Proyecto,
    ParticipacionProyecto,
)

# Accounts que aparecen en snapshot como "sin proyecto".
# Ajusta esta lista si necesitas agregar/quitar.
ACCOUNTS = [
    {
        "slurm_account": "root",
        "nombre_proyecto": "Cuenta root (sistema)",
        "investigador": "Administrador root",
        "correo": "root@nidtec.local",
        "unix_user": "root",
    },
    {
        "slurm_account": "fgustavo",
        "nombre_proyecto": "Cuenta fgustavo",
        "investigador": "Fernando Gustavo Noguera Torres",
        "correo": "fgustavo@nidtec.local",
        "unix_user": "fgustavo",
    },
    {
        "slurm_account": "arasy",
        "nombre_proyecto": "Proyecto ARASY",
        "investigador": "ARASY",
        "correo": "arasy@nidtec.local",
        "unix_user": "arasy",
    },
    {
        "slurm_account": "prj15_prueba",
        "nombre_proyecto": "Prueba prj15",
        "investigador": "Fernando Gustavo Noguera Torres",
        "correo": "fnoguera.prj15@nidtec.local",
        "unix_user": "fnoguera",
    },
    {
        "slurm_account": "prj16_prueba",
        "nombre_proyecto": "Prueba prj16",
        "investigador": "Fernando Gustavo Noguera Torres",
        "correo": "fnoguera.prj16@nidtec.local",
        "unix_user": "fnoguera",
    },
    {
        "slurm_account": "prj18_demo_bd",
        "nombre_proyecto": "Demo BD prj18",
        "investigador": "Juan Perez",
        "correo": "jperez.prj18@nidtec.local",
        "unix_user": "jperez",
    },
]


def obtener_o_crear_usuario_admin():
    admin = Usuario.query.filter_by(es_administrador=True).first()
    if admin:
        return admin
    admin = Usuario.query.first()
    if admin:
        return admin
    raise RuntimeError("No hay usuarios en la BD; crea un usuario primero.")

def obtener_o_crear_investigador(data):
    # 1. Buscar por correo electrónico
    inv = Investigador.query.filter_by(correo_electronico=data["correo"]).first()
    if inv:
        if not inv.unix_user and data.get("unix_user"):
            inv.unix_user = data["unix_user"]
        return inv

    # 2. Si no existe por correo, buscar por unix_user (para evitar el error de duplicado)
    if data.get("unix_user"):
        inv = Investigador.query.filter_by(unix_user=data["unix_user"]).first()
        if inv:
            # Si ya existe con ese unix_user, lo reutilizamos y actualizamos su correo si es necesario
            print(f"  -> Reutilizando investigador existente para unix_user: {data['unix_user']}")
            return inv

    # 3. Si no existe ni por correo ni por unix_user, crear uno nuevo
    inv = Investigador(
        nombre_completo=data["investigador"],
        correo_electronico=data["correo"],
        institucion="NIDTEC",
        unix_user=data.get("unix_user"),
    )
    db.session.add(inv)
    db.session.flush()
    return inv

def main():
    with app.app_context():
        admin = obtener_o_crear_usuario_admin()
        hoy = date.today()
        creados = 0
        omitidos = 0

        for data in ACCOUNTS:
            acct = data["slurm_account"]
            existente = Proyecto.query.filter_by(slurm_account=acct).first()
            if existente:
                print(f"OMITIDO {acct}: ya existe proyecto id={existente.id_proyecto}")
                omitidos += 1
                continue

            inv = obtener_o_crear_investigador(data)

            solicitud = Solicitud(
                id_usuario_solicitante=admin.id_usuario,
                facultad="NIDTEC",
                carrera="N/A",
                nombre_proyecto=data["nombre_proyecto"],
                asignatura_modulo="N/A",
                profesor_tutor=getattr(admin, "nombre_apellido", None) or admin.correo_electronico,
                software_requerido="N/A",
                fecha_inicio=hoy - timedelta(days=30),
                fecha_finalizacion_estimada=hoy + timedelta(days=365),
                observaciones=f"Proyecto registrado automáticamente para account {acct}.",
                fecha_solicitud=hoy,
                nombre_solicitante=data["investigador"],
                correo_solicitante=data["correo"],
                estado="ACEPTADA",
                usuario_creado=True,
                acceso_nodos=False,
                maquina_virtual=False,
                detalles_mv=None,
                autorizado_por=str(admin.id_usuario),
            )
            solicitud.slurm_account = acct
            solicitud.slurm_qos = acct
            solicitud.slurm_particion = "cpu"
            solicitud.slurm_unix_user = data.get("unix_user")
            db.session.add(solicitud)
            db.session.flush()

            aprobada = SolicitudAprobada(
                id_solicitud_origen=solicitud.id_solicitud,
                estado_aprobacion="PROCESADA",
                fecha_aprobacion=datetime.utcnow(),
            )
            db.session.add(aprobada)
            db.session.flush()

            proyecto = Proyecto(
                id_solicitud_aprobada=aprobada.id_solicitud_aprobada,
                id_administrador_autorizante=admin.id_usuario,
                usuario_sistema_creado=data.get("unix_user"),
                acceso_nodos_fisicos=False,
                requiere_maquina_virtual=False,
                observaciones=f"Registrado automáticamente para {acct}.",
            )
            proyecto.slurm_account = acct
            proyecto.slurm_qos = acct
            proyecto.slurm_creado = True
            proyecto.slurm_particion = "cpu"
            proyecto.slurm_cpu_limit = 64
            proyecto.slurm_gpu_limit = 0
            proyecto.slurm_maxwall = "07-00:00:00"
            proyecto.slurm_fairshare = 50
            db.session.add(proyecto)
            db.session.flush()

            participacion = ParticipacionProyecto(
                id_proyecto=proyecto.id_proyecto,
                id_investigador=inv.id_investigador,
                rol_en_proyecto="PRINCIPAL",
                requiere_acceso_cluster=True,
                estado_acceso="ACTIVO",
            )
            participacion.fecha_alta = datetime.utcnow()
            db.session.add(participacion)

            creados += 1
            print(f"CREADO {acct} -> proyecto id={proyecto.id_proyecto}")

        db.session.commit()
        print(f"\nListo. Creados: {creados}, Omitidos: {omitidos}")


if __name__ == "__main__":
    main()
