-- ═══════════════════════════════════════════════════════════════════════
-- Migración PostgreSQL: separación Usuario / Investigador y acceso
-- técnico por proyecto (Account Slurm).
--
-- Base de datos: CLUSTER_NIDTEC
-- Ejecutar como superusuario o dueño de las tablas:
--   psql -U postgres -d CLUSTER_NIDTEC -f migracion_investigadores_postgresql.sql
--
-- Es idempotente: puede ejecutarse más de una vez sin duplicar datos.
-- ═══════════════════════════════════════════════════════════════════════

\set ON_ERROR_STOP on

BEGIN;

-- ── 1. Proyecto: Account y QOS de Slurm ────────────────────────────────
ALTER TABLE proyectos
    ADD COLUMN IF NOT EXISTS slurm_account CHARACTER VARYING(100);
ALTER TABLE proyectos
    ADD COLUMN IF NOT EXISTS slurm_qos CHARACTER VARYING(100);
ALTER TABLE proyectos
    ADD COLUMN IF NOT EXISTS slurm_creado BOOLEAN DEFAULT false;

-- ── 2. Investigador: persona física, Usuario web opcional (1 a 1) ──────
CREATE TABLE IF NOT EXISTS investigadores (
    id_investigador     SERIAL PRIMARY KEY,
    nombre_completo     CHARACTER VARYING(255) NOT NULL,
    correo_electronico  CHARACTER VARYING(255) NOT NULL UNIQUE,
    institucion         CHARACTER VARYING(255),
    id_usuario          INTEGER UNIQUE
                        REFERENCES usuarios(id_usuario) ON DELETE SET NULL,
    unix_user           CHARACTER VARYING(64) UNIQUE,
    creado              TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_investigadores_correo
    ON investigadores (lower(correo_electronico));

-- ── 3. Participación Investigador ↔ Proyecto ───────────────────────────
CREATE TABLE IF NOT EXISTS participacion_proyecto (
    id_participacion        SERIAL PRIMARY KEY,
    id_proyecto             INTEGER NOT NULL
                            REFERENCES proyectos(id_proyecto) ON DELETE CASCADE,
    id_investigador         INTEGER NOT NULL
                            REFERENCES investigadores(id_investigador) ON DELETE CASCADE,
    rol_en_proyecto         CHARACTER VARYING(20) NOT NULL DEFAULT 'PRINCIPAL',
    requiere_acceso_cluster BOOLEAN NOT NULL DEFAULT false,
    estado_acceso           CHARACTER VARYING(20) NOT NULL DEFAULT 'PENDIENTE',
    fecha_alta              TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP,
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

-- ── 4. Compatibilidad con proyectos aprobados antes de esta migración ──
-- El account existía solo en la solicitud; se replica al proyecto.
UPDATE proyectos p
   SET slurm_account = s.slurm_account,
       slurm_qos = COALESCE(p.slurm_qos, s.slurm_qos)
  FROM solicitudes_aprobadas sa
  JOIN solicitudes s
    ON s.id_solicitud = sa.id_solicitud_origen
 WHERE p.id_solicitud_aprobada = sa.id_solicitud_aprobada
   AND p.slurm_account IS NULL
   AND s.slurm_account IS NOT NULL;

-- Un Account de Slurm no puede pertenecer a dos proyectos.
CREATE UNIQUE INDEX IF NOT EXISTS ix_proyectos_slurm_account
    ON proyectos (slurm_account);

COMMIT;

-- ── Verificación rápida ────────────────────────────────────────────────
-- SELECT id_proyecto, slurm_account, slurm_qos, slurm_creado FROM proyectos;
-- SELECT id_investigador, nombre_completo, correo_electronico, id_usuario, unix_user FROM investigadores;
-- SELECT id_proyecto, id_investigador, rol_en_proyecto, requiere_acceso_cluster, estado_acceso FROM participacion_proyecto;
