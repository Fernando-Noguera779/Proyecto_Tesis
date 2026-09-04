# Póster SOLABIMA — Borrador

## FNCLust: Gestión integral y monitoreo en tiempo real del Clúster de Computación Científica del NIDTEC

| | |
|---|---|
| **Autores** | Fernando Gustavo Noguera Torres |
| **Coautor** | Cristian Cappo |
| **Institución** | Núcleo de Investigación y Desarrollo Tecnológico (NIDTEC) — Facultad Politécnica, Universidad Nacional de Asunción (UNA) |
| **Área** | Computación de Alto Rendimiento (HPC), Bioinformática, Gestión de Infraestructura |

---

## Motivación / Introducción

La investigación científica contemporánea — en particular la **biología computacional, la bioinformática y la medicina de precisión** — exige capacidades de procesamiento masivo para ejecutar simulaciones complejas y analizar grandes volúmenes de datos.

En la Universidad Nacional de Asunción, las infraestructuras de **computación de alto rendimiento (HPC)** son el motor fundamental que impulsa proyectos científicos avanzados basados en la computación; sin embargo, su gestión eficiente es indispensable para que los investigadores traduzcan modelos teóricos en resultados tangibles dentro de los plazos de los ciclos académicos.

**Problemática:**
- Administración **manual de usuarios** y asignación **descentralizada de credenciales**.
- Dificultad para el **monitoreo en tiempo real** de nodos y recursos.
- Dependencia de **clientes SSH externos** y falta de interfaces intuitivas.
- Curva de aprendizaje pronunciada que **desincentiva el aprovechamiento** del clúster.
- Sin visibilidad granular del **ciclo de vida de los proyectos**, afectando la productividad de los equipos científicos.

**Objetivo:** Diseñar e implementar una plataforma web que actúe como **capa de abstracción** entre el usuario final y el clúster, centralizando y automatizando la gestión del ciclo de vida completo: solicitud de acceso → aprobación → proyecto (Account) → ejecución de trabajos → monitoreo.

---

## Arquitectura

Capa web (Flask + PostgreSQL) como **capa de abstracción** sobre el clúster SLURM, con integración nativa mediante SSH.

```
┌────────────────────────────────────────────────────────────────┐
│  USUARIOS (Investigadores · Estudiantes · Administradores)      │
└───────────────────────────┬───────────────────────────────────┘
                            │ HTTPS
┌───────────────────────────▼───────────────────────────────────┐
│  PORTAL WEB — Flask (Python 3.10+, Bootstrap 5, Jinja2)        │
│  · Portal de solicitudes y aprobaciones de acceso              │
│  · Dashboard de monitoreo en tiempo real                       │
│  · Terminal interactiva (xterm.js + WebSocket / PTY)           │
│  · Noticias, notificaciones e importación de datos (CSV/PDF)   │
└───────────────┬──────────────────────────────┬─────────────────┘
                │ SSH (Paramiko)                │
┌───────────────▼──────────────────────┐  ┌─────▼──────────────────┐
│  CLUSTER HPC — SLURM                │  │  PostgreSQL            │
│  · Particiones: normal · gpu        │  │  · Usuarios, solicitudes│
│  · Accounts (proyectos) + QOS +     │  │  · Proyectos, consumo   │
│    FairShare (Slurm Accounting)     │  │    estilo sacct/sreport │
│  · Monitoreo de nodos (CPU/RAM/GPU) │  │  · Configuración        │
└─────────────────────────────────────┘  └─────────────────────────┘
```

### Capas del sistema
| Capa | Tecnología | Función |
|---|---|---|
| **Presentación** | Bootstrap 5, Font Awesome, xterm.js, JavaScript | Interfaces del portal y terminal web |
| **Aplicación** | Python / Flask, Flask-SocketIO, Jinja2 | Lógica de negocio, rutas y sesiones |
| **Integración** | Paramiko (SSH), PTY | Monitoreo de nodos, terminal remota |
| **Datos** | PostgreSQL, Flask-SQLAlchemy | Persistencia de solicitudes, usuarios y proyectos |
| **Infraestructura** | Clúster SLURM (particiones `normal`, `gpu`) | Procesamiento HPC y contabilización |

### Modelo de contabilización acorde a SLURM
- **Account = Proyecto** de investigación (con su *Association* de usuarios).
- **QOS** = límites simultáneos de recursos (`GrpTRES`, `MaxWall`) — los trabajos en exceso quedan en cola.
- **FairShare** = prioridad por participación y uso histórico, evitando monopolización sin dejar nodos ociosos.

---

## Servicios (Funcionalidades)

| Servicio | Descripción |
|---|---|
| **Portal de solicitudes** | Formulario institucional de pedido de recursos con autocompletado de Facultad/Carrera, exportación a **PDF**, edición y seguimiento del estado. |
| **Flujo de aprobación** | `solicitud` → `solicitud_aprobada` (con n° de resolución) → `proyecto`, con notificaciones in-app y por **correo** al solicitante. |
| **Proyectos como Accounts** | Cada proyecto se presenta como un *Account* de Slurm con su *Association*, **QOS** y **FairShare**, incluyendo referencia de comandos `sacctmgr`. |
| **Dashboard de monitoreo** | Métricas críticas en tiempo real: tiempos de ejecución, ciclo de vida de proyectos, asignación de nodos y consumo de memoria (CPU/RAM/GPU), agrupadas por partición. |
| **Panel de administración (sbatch)** | Envío de trabajos con selección de **Partición, Account y QOS** (genera `#SBATCH --account=` / `--qos=`), vista previa del script y estado de la cola (estilo `sacct`). |
| **Terminal web integrada** | Emulador de terminal accesible desde el portal (PTY + WebSocket), eliminando la necesidad de clientes SSH externos; comandos peligrosos bloqueados por lista negra. |
| **Análisis predictivo** | Proyección de saturación GPU, fair-share por usuario y recomendaciones automáticas. |
| **Comunicación** | Noticias (con envío masivo de correo opcional) y notificaciones internas. |
| **Datos & Configuración** | Importación/exportación masiva (CSV), e información administrativa editable desde la interfaz. |

### Flujo de uso (ciclo de vida del proyecto)
1. El investigador **se registra y completa la solicitud** de uso del clúster.
2. El **administrador aprueba o rechaza** la solicitud; al aprobar se crea el **Proyecto (Account)** con su QOS y FairShare.
3. El usuario **consulta recursos y envía trabajos** (`sbatch`) desde el panel, asociándolos a su Account/QOS.
4. El dashboard **monitorea en tiempo real** la ejecución y el consumo, permitiendo detectar cuellos de botella de forma proactiva.
5. Se generan **informes de utilización** desde la lógica de Slurm (`sacct`, `sreport`).

---

## Cálculos Matemáticos

El sistema implementa modelos de análisis operativo calibrados con datos reales del clúster (`slurm_acct_db.sql`):

### Métricas de consumo (contabilización por proyecto)
| Métrica | Fórmula |
|---|---|
| CPU-hora | `cpu_h = duración(h) × cpus_asignados` |
| GPU-hora | `gpu_h = duración(h) × gpus_asignados` |
| Memoria GB-hora | `mem_gb_h = duración(h) × (mem_MB / 1024)` |
| Participación de cómputo | `share_i = cpu_h_i / Σ cpu_h × 100` |

### Calibración de parámetros (desde el historial real)
| Parámetro | Fórmula |
|---|---|
| Tasa de llegadas | `λ = trabajos_válidos / horas_observadas` (llegadas/hora) |
| Duración media | `μ_dur = Σ dur / n_válidos` |
| Tasa de fallo/fuga | `α = trabajos_fallidos / n_válidos` |
| Máx. concurrentes | *Sweep-line*: ordenar eventos `(inicio, +1)` y `(fin, −1)`; `cur += Δ`, se conserva `max(cur)` |

### Modelo predictivo (demanda de recursos)
| Modelo | Fórmula |
|---|---|
| Distribución de llegadas | **Poisson**: `P(k) = e^(−λ) · λ^k / k!` (muestreo por inversión de la CDF) |
| Intensidad de tráfico | `ρ = λ × duración_media` (Erlangs) |
| Probabilidad de pérdida | **Erlang B**: `B(ρ,L) = (ρ^L / L!) / Σₖ₌₀^L (ρ^k / k!)` |
| Licencias requeridas | Menor `L` tal que `B(ρ,L) ≤ 1 − nivel_servicio` |
| **Monte Carlo** | 10.000 iteraciones × 720 h (30 días), llegadas Poisson(λ), duración LogNormal(μ, σ=0.3), fugas con P=α → máximo de trabajos concurrentes por iteración |
| Licencia recomendada | `L_auto = ⌈P95 × (1 + margen)⌉`, `L_compra = clamp(L_auto, L_min, L_max)` |
| Sensibilidad | `ρ_eff = λ × m × duración × (1 − α·0.5)` (barrido de α y multiplicador m) |

### Estadísticos y cola de prioridad
| Concepto | Fórmula |
|---|---|
| Percentiles | `pᵢ = valor[⌊p·(n−1)⌋]` (P90, P95, P99 para dimensionamiento) |
| Fair-share por usuario | `cuota_i = n_i / Σn × 100` → nivel ALTO (≥40%) / MEDIO (≥20%) / NORMAL |
| Saturación de GPUs | `saturación % = gpus_ocupadas / total_gpus × 100` → ALTO ≥75% · MEDIO ≥40% · BAJO <40% |
| Proyección a 14 días | `N(d) = Σ 1` *(solicitudes GPU activas cuyo intervalo [inicio, fin] contiene el día d)* |
| Prioridad de cola | Pendientes: `P = score_gpu × 10 + antigüedad(días)` · En ejecución: `P = 100 + score_gpu` |
| Score GPU | `+2` por palabra clave del catálogo, `+3` por uso intensivo (deep learning, CUDA, entrenamiento) |
| Progreso de ocupación | `progreso = transcurridos / duración_total × 100` · Confianza de liberación: ≤3d→92%, ≤7d→84%, ≤15d→72%, ≤30d→58%, resto→45% |

### Validación (backtest sin fuga de datos)
| Métrica | Fórmula |
|---|---|
| **MAPE** | `(1/n) Σ |predᵢ − realᵢ| / realᵢ × 100` (solo sobre el conjunto de test) |
| **MAE** | `(1/n) Σ |predᵢ − realᵢ|` |
| Control de fuga | Ajuste de `λ = media(train)` y subcompra detectada si `pico_test > P95_train` |

---

## Método

La solución se diseñó e implementó con un enfoque incremental sobre el entorno real del clúster del NIDTEC:
1. **Análisis** de los procesos administrativos del clúster e identificación de cuellos de botella.
2. **Diseño** de la arquitectura web como capa de abstracción y del esquema de datos (PostgreSQL).
3. **Implementación** del portal, dashboard, integración SLURM/SSH y terminal web.
4. **Validación** con datos reales del clúster (`slurm_acct_db.sql`) y monitoreo en producción.

---

## Resultados

- **Gestión ágil y transparente** del clúster: el ciclo completo (solicitud → proyecto → cómputo) quedó automatizado.
- **Reducción de tiempos de configuración** y de la **carga administrativa** del gestor del sistema.
- **Visibilidad en tiempo real** para detectar y corregir cuellos de botella de forma proactiva.
- **Acceso remoto supervisado** desde el portal, eliminando dependencia de software externo.
- Contabilización de consumo por proyecto alineada con el modelo **Slurm Accounting** (Account/QOS/FairShare), garantizando uso equitativo de `normal` y `gpu`.

---

## Conclusiones y Trabajo Futuro

El sistema demostró ser una solución **robusta** que cierra la brecha entre la complejidad del hardware HPC y la usabilidad, transformando la gestión del clúster en un proceso ágil y transparente para la comunidad científica de la UNA.

**Trabajo futuro:**
- Migración de credenciales a **variables de entorno / gestor de secretos** y endurecimiento del control de acceso al clúster.
- Ampliación del **análisis predictivo** (planificación de cargas, optimización de cuotas).
- Integración con **sistemas de identidad institucional** (LDAP/SSO) y recursos HPC adicionales.
- Soporte para **Workflows bioinformáticos** específicos de las líneas de investigación del NIDTEC.

---

## Palabras Clave

SLURM · gestión de clúster · monitoreo de recursos · automatización · computación de alto rendimiento · infraestructura académica · acceso remoto · optimización operativa

---

### Sugerencias de diagramas/figuras para el póster
1. **Imagen central:** diagrama de arquitectura (como el de arriba).
2. **Fotografías/paneles:** captura del dashboard de monitoreo, del formulario de solicitud y de la terminal web.
3. **Mini-figura:** esquema del modelo Account/QOS/FairShare.
4. **Timeline:** ciclo de vida del proyecto (solicitud → aprobación → Account → sbatch → monitoreo).
5. **Ecuación destacada:** fórmula Erlang B con ρ y el flujo Poisson → Monte Carlo → P95 → dimensionamiento, resumidos en un panel visual.