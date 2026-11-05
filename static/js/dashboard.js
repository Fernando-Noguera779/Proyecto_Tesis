// Búsqueda
function filtrarSolicitudes() {
    const term = document.getElementById('buscadorSolicitudes').value.toLowerCase().trim();
    const cards = document.querySelectorAll('.request-card');
    let visible = 0;
    cards.forEach(card => {
        const texto = card.textContent.toLowerCase();
        if (!term || texto.includes(term)) { card.style.display = ''; visible++; }
        else { card.style.display = 'none'; }
    });
    const empty = document.getElementById('emptySearch');
    if (empty) empty.remove();
    const container = document.getElementById('contenedorSolicitudes');
    if (visible === 0 && term && container) {
        const msg = document.createElement('div');
        msg.id = 'emptySearch';
        msg.className = 'glass-card empty-state';
        msg.innerHTML = `<i class="fas fa-search text-muted d-block"></i><h5 class="text-muted mb-2">Sin resultados</h5><p class="text-muted small mb-0">Ninguna solicitud coincide con "<strong>${document.getElementById('buscadorSolicitudes').value}</strong>"</p>`;
        container.appendChild(msg);
    }
}
function limpiarBusqueda() {
    document.getElementById('buscadorSolicitudes').value = '';
    filtrarSolicitudes();
}

// Polling frescura SLURM
if (document.getElementById('slurmFreshness')) {
    const refresh = () => {
        fetch('/api/slurm/status', { credentials: 'same-origin' })
            .then(r => r.json())
            .then(data => {
                const box = document.getElementById('slurmFreshness');
                if (!box) return;
                if (!data.ok || !data.last_push) {
                    box.innerHTML = `<div class="alert alert-secondary d-flex align-items-center gap-2 mb-0 py-2 px-3"><i class="fas fa-plug text-muted"></i><span class="small text-muted">API SLURM: sin datos recibidos todavía.</span></div>`;
                    return;
                }
                const min = Math.floor(data.segundos_desde_ultimo_push / 60);
                const ok = min < 10, warn = min < 60;
                const cls = ok ? 'alert-success' : (warn ? 'alert-warning' : 'alert-danger');
                const icon = ok ? 'fa-check-circle' : (warn ? 'fa-clock' : 'fa-exclamation-triangle');
                const msg = ok ? `Clúster sincronizado (${min} min)` : warn ? `Clúster con retraso (${min} min)` : `Clúster sin reportar (${Math.floor(min / 60)} h)`;
                box.innerHTML = `<div class="alert ${cls} d-flex align-items-center gap-2 mb-0 py-2 px-3"><i class="fas ${icon}"></i><span class="small">${msg} · ${data.total_recibidos || 0} snapshots.</span></div>`;
            })
            .catch(() => {});
    };
    refresh();
    setInterval(refresh, 60000);
}

// Llaves SSH
let llavePrivadaGlobal = '', usuarioGlobal = '';

async function generarLlaves(id) {
    if (!confirm('¿Generar llaves SSH? Se creará una cuenta Unix en el clúster.')) return;
    const btn = event.target.closest('button');
    const orig = btn.innerHTML;
    btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i>'; btn.disabled = true;
    try {
        const res = await fetch(`/admin/generar-llaves/${id}`, { method: 'POST', headers: { 'Content-Type': 'application/json' } });
        const data = await res.json();
        if (data.success) mostrarModalLlaves(data);
        else alert('Error: ' + (data.error || 'Desconocido'));
    } catch (err) { alert('Error de conexión: ' + err.message); }
    finally { btn.innerHTML = orig; btn.disabled = false; }
}

async function regenerarLlaves(id, btn) {
    if (!confirm('⚠️ ¿Regenerar las claves SSH? La anterior dejará de funcionar.')) return;
    const orig = btn ? btn.innerHTML : '';
    if (btn) { btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i>'; btn.disabled = true; }
    try {
        const res = await fetch(`/admin/regenerar-llaves/${id}`, { method: 'POST', headers: { 'Content-Type': 'application/json' } });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.success) { alert('Error: ' + (data.error || `HTTP ${res.status}`)); return; }
        mostrarModalLlaves(data);
    } catch (err) { alert('Error de conexión: ' + err.message); }
    finally { if (btn) { btn.innerHTML = orig; btn.disabled = false; } }
}

function mostrarModalLlaves(data) {
    llavePrivadaGlobal = data.llave_privada;
    usuarioGlobal = data.usuario;
    document.getElementById('modalSshUser').textContent = data.usuario;
    document.getElementById('modalSshHost').textContent = `${data.host_usado} (Puerto: ${data.puerto_usado})`;
    document.getElementById('modalSshKey').value = data.llave_privada;
    document.getElementById('modalCmdSsh').textContent = `ssh -i id_rsa_${data.usuario} ${data.usuario}@${data.host_usado} -p ${data.puerto_usado}`;
    new bootstrap.Modal(document.getElementById('modalLlavesSSH')).show();
}

function descargarLlaveSSH() {
    if (!llavePrivadaGlobal) return;
    const blob = new Blob([llavePrivadaGlobal], { type: 'text/plain' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = `id_rsa_${usuarioGlobal}`;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    URL.revokeObjectURL(url);
}
