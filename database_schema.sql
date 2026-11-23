-- Esquema COMPLETO de CLUSTER_NIDTEC

-- --- Tabla: administradores ---
CREATE TABLE IF NOT EXISTS administradores (
    id_administrador SERIAL NOT NULL,
    id_usuario INTEGER NOT NULL,
    perfil_administrador CHARACTER VARYING(255)
);

-- --- Tabla: usuarios ---
CREATE TABLE IF NOT EXISTS usuarios (
    id_usuario SERIAL NOT NULL,
    nombre_apellido CHARACTER VARYING(255) NOT NULL,
    correo_electronico CHARACTER VARYING(255) NOT NULL,
    es_administrador BOOLEAN DEFAULT false,
    password_hash CHARACTER VARYING(255) NOT NULL,
    foto_perfil CHARACTER VARYING(255)
);

-- --- Tabla: investigadores (persona física, sin credenciales web) ---
CREATE TABLE IF NOT EXISTS investigadores (
    id_investigador SERIAL PRIMARY KEY,
    nombre_completo CHARACTER VARYING(255) NOT NULL,
    correo_electronico CHARACTER VARYING(255) NOT NULL UNIQUE,
    institucion CHARACTER VARYING(255),
    id_usuario INTEGER UNIQUE REFERENCES usuarios(id_usuario) ON DELETE SET NULL,
    unix_user CHARACTER VARYING(64) UNIQUE,
    creado TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_investigadores_correo
    ON investigadores (lower(correo_electronico));

-- --- Tabla: historial_solicitudes ---
CREATE TABLE IF NOT EXISTS historial_solicitudes (
    id_historial SERIAL PRIMARY KEY,
    id_solicitud INTEGER NOT NULL,
    fecha TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    estado_anterior CHARACTER VARYING(50),
    estado_nuevo CHARACTER VARYING(50) NOT NULL,
    id_usuario INTEGER,
    observacion TEXT
);

-- --- Tabla: solicitudes_aprobadas ---
CREATE TABLE IF NOT EXISTS solicitudes_aprobadas (
    id_solicitud_aprobada SERIAL NOT NULL,
    id_solicitud_origen INTEGER NOT NULL,
    fecha_aprobacion TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    resolucion_numero CHARACTER VARYING(50),
    estado_aprobacion CHARACTER VARYING(20) DEFAULT 'PROCESADA'::character varying
);

-- --- Tabla: proyectos ---
CREATE TABLE IF NOT EXISTS proyectos (
    id_proyecto SERIAL NOT NULL,
    id_solicitud_aprobada INTEGER NOT NULL,
    id_administrador_autorizante INTEGER NOT NULL,
    usuario_sistema_creado CHARACTER VARYING(100),
    acceso_nodos_fisicos BOOLEAN DEFAULT false,
    requiere_maquina_virtual BOOLEAN DEFAULT false,
    observaciones TEXT,
    slurm_account CHARACTER VARYING(100) UNIQUE,
    slurm_qos CHARACTER VARYING(100),
    slurm_creado BOOLEAN DEFAULT false
);

-- --- Tabla: participacion_proyecto (Investigador ↔ Proyecto) ---
CREATE TABLE IF NOT EXISTS participacion_proyecto (
    id_participacion SERIAL PRIMARY KEY,
    id_proyecto INTEGER NOT NULL REFERENCES proyectos(id_proyecto) ON DELETE CASCADE,
    id_investigador INTEGER NOT NULL REFERENCES investigadores(id_investigador) ON DELETE CASCADE,
    rol_en_proyecto CHARACTER VARYING(20) NOT NULL DEFAULT 'PRINCIPAL',
    requiere_acceso_cluster BOOLEAN NOT NULL DEFAULT false,
    estado_acceso CHARACTER VARYING(20) NOT NULL DEFAULT 'PENDIENTE',
    fecha_alta TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_participacion_proyecto_investigador
        UNIQUE (id_proyecto, id_investigador),
    CONSTRAINT ck_participacion_rol
        CHECK (rol_en_proyecto IN ('PRINCIPAL', 'AYUDANTE', 'CONSULTOR')),
    CONSTRAINT ck_participacion_estado
        CHECK (estado_acceso IN ('ACTIVO', 'PENDIENTE', 'REVOCADO'))
);

CREATE INDEX IF NOT EXISTS ix_participacion_proyecto
    ON participacion_proyecto (id_proyecto);
CREATE INDEX IF NOT EXISTS ix_participacion_investigador
    ON participacion_proyecto (id_investigador);

-- --- Tabla: recursos ---
CREATE TABLE IF NOT EXISTS recursos (
    id_recurso SERIAL NOT NULL,
    id_proyecto INTEGER NOT NULL,
    tipo_caracteristica CHARACTER VARYING(100) NOT NULL,
    valor CHARACTER VARYING(100) NOT NULL
);

-- --- Tabla: solicitudes ---
CREATE TABLE IF NOT EXISTS solicitudes (
    id_solicitud SERIAL NOT NULL,
    id_usuario_solicitante INTEGER NOT NULL,
    fecha_solicitud TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    facultad CHARACTER VARYING(255) NOT NULL,
    carrera CHARACTER VARYING(255) NOT NULL,
    asignatura_modulo CHARACTER VARYING(255),
    profesor_tutor CHARACTER VARYING(255) NOT NULL,
    fecha_inicio DATE NOT NULL,
    fecha_finalizacion_estimada DATE NOT NULL,
    nombre_proyecto CHARACTER VARYING(255) NOT NULL,
    software_requerido TEXT,
    estado CHARACTER VARYING(20) DEFAULT 'PENDIENTE'::character varying,
    observaciones TEXT,
    usuario_creado BOOLEAN DEFAULT false,
    acceso_nodos BOOLEAN DEFAULT false,
    maquina_virtual BOOLEAN DEFAULT false,
    detalles_mv TEXT,
    autorizado_por CHARACTER VARYING(255),
    nombre_solicitante CHARACTER VARYING(255),
    correo_solicitante CHARACTER VARYING(255)
);

-- --- Tabla: notificaciones ---
CREATE TABLE IF NOT EXISTS notificaciones (
    id_notificacion SERIAL NOT NULL,
    id_usuario_destino INTEGER NOT NULL,
    mensaje CHARACTER VARYING(500) NOT NULL,
    fecha TIMESTAMP WITHOUT TIME ZONE,
    leida BOOLEAN,
    tipo CHARACTER VARYING(50)
);

-- --- Tabla: noticias ---
CREATE TABLE IF NOT EXISTS noticias (
    id_noticia SERIAL NOT NULL,
    titulo CHARACTER VARYING(255) NOT NULL,
    descripcion TEXT NOT NULL,
    fecha_creacion TIMESTAMP WITHOUT TIME ZONE,
    fecha_evento DATE,
    es_importante BOOLEAN DEFAULT false,
    autor_id INTEGER
);

-- Migración: agrega la columna en bases de datos ya creadas (idempotente)
ALTER TABLE noticias ADD COLUMN IF NOT EXISTS es_importante BOOLEAN DEFAULT false;

-- --- Tabla: configuracion_sistema (una sola fila con la config global) ---
CREATE TABLE IF NOT EXISTS configuracion_sistema (
    id SERIAL NOT NULL,
    nombre_producto CHARACTER VARYING(255) NOT NULL DEFAULT 'FNOGUERA CLUSTER',
    logo CHARACTER VARYING(255) NOT NULL DEFAULT 'logo-FNC.png',
    actualizada TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- --- Tabla: claves_ssh (solo pública; NUNCA llave privada) ---------------
-- Nota: no se declaran FK físicas porque el esquema legacy no garantiza
-- PRIMARY KEY en usuarios/solicitudes en todas las instalaciones.
CREATE TABLE IF NOT EXISTS claves_ssh (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL,
    solicitud_id INTEGER NOT NULL,
    public_key TEXT NOT NULL,
    fingerprint CHARACTER VARYING(128) NOT NULL,
    status CHARACTER VARYING(10) NOT NULL DEFAULT 'ACTIVE',
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMP WITHOUT TIME ZONE,
    CONSTRAINT ck_claves_ssh_status CHECK (status IN ('ACTIVE', 'REVOKED'))
);

CREATE INDEX IF NOT EXISTS ix_claves_ssh_solicitud_status
    ON claves_ssh (solicitud_id, status);

-- --- Tabla: auditoria_ssh (eventos KEY_GENERATED/UPLOADED/REVOKED) ------
CREATE TABLE IF NOT EXISTS auditoria_ssh (
    id SERIAL PRIMARY KEY,
    fecha TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    evento CHARACTER VARYING(30) NOT NULL,
    user_id INTEGER,
    solicitud_id INTEGER NOT NULL,
    fingerprint CHARACTER VARYING(128),
    detalle TEXT,
    ip_origen CHARACTER VARYING(64)
);

CREATE INDEX IF NOT EXISTS ix_auditoria_ssh_fecha ON auditoria_ssh (fecha DESC);
CREATE INDEX IF NOT EXISTS ix_auditoria_ssh_solicitud ON auditoria_ssh (solicitud_id);

