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

// Llaves SSH: la implementación real está en templates/_ssh_key_modal.html.
// Estos alias solo evitan romper llamadas antiguas desde código cacheado.
function generarLlaves(id) {
    if (window.abrirModalSSH) window.abrirModalSSH(id);
}

function regenerarLlaves(id) {
    if (window.abrirModalSSH) window.abrirModalSSH(id);
}
