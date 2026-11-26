(function() {
    var modal = null;
    var timerInterval = null;
    var warningShown = false;

    function actualizarReloj(segundos) {
        var m = Math.floor(segundos / 60);
        var s = segundos % 60;
        var txt = m + ':' + (s < 10 ? '0' : '') + s;
        var el = document.getElementById('sessionTimerDisplay');
        if (el) el.textContent = txt;
        var bar = document.getElementById('sessionTimerBar');
        if (bar) {
            var total = parseInt(bar.getAttribute('data-total') || 1200, 10);
            var pct = Math.min(100, (segundos / total) * 100);
            bar.style.width = pct + '%';
            bar.setAttribute('aria-valuenow', pct);
            if (pct < 20) bar.className = 'progress-bar bg-danger';
            else if (pct < 40) bar.className = 'progress-bar bg-warning';
            else bar.className = 'progress-bar bg-success';
        }
    }

    function mostrarModal() {
        if (warningShown) return;
        warningShown = true;
        var m = document.getElementById('sessionExpiryModal');
        if (m) {
            var bsModal = new bootstrap.Modal(m, { backdrop: 'static', keyboard: false });
            bsModal.show();
            modal = bsModal;
        }
    }

    function ocultarModal() {
        if (modal) {
            modal.hide();
            modal = null;
        }
        warningShown = false;
    }

    // /logout only accepts POST (CSRF protegido). Navegar con GET devuelve
    // 405, así que se reutiliza el formulario de la barra superior cuando
    // está disponible y, si no, se envía un POST con el token de la cookie.
    function tokenCSRF() {
        var campo = document.querySelector('input[name="_csrf_token"]');
        if (campo && campo.value) {
            return campo.value;
        }
        var coincidencia = document.cookie.match(
            /(?:^|;\s*)csrf_token=([^;]*)/
        );
        return coincidencia ? decodeURIComponent(coincidencia[1]) : '';
    }

    function cerrarSesion() {
        var formulario = document.querySelector('form[action$="/logout"]');
        if (formulario) {
            formulario.submit();
            return;
        }

        var token = tokenCSRF();
        fetch('/logout', {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/x-www-form-urlencoded',
                'X-CSRF-Token': token
            },
            body: '_csrf_token=' + encodeURIComponent(token)
        }).then(function() {
            window.location.replace('/');
        }).catch(function() {
            window.location.replace('/');
        });
    }

    function extenderSesion() {
        var token = tokenCSRF();
        fetch('/extender-sesion', {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/x-www-form-urlencoded',
                'X-CSRF-Token': token
            },
            body: '_csrf_token=' + encodeURIComponent(token)
        })
            .then(function(r) { return r.json(); })
            .then(function(data) {
                if (data.ok) {
                    ocultarModal();
                    actualizarReloj(data.remaining);
                } else {
                    cerrarSesion();
                }
            })
            .catch(function() { cerrarSesion(); });
    }

    function checkSession() {
        fetch('/tiempo-sesion')
            .then(function(r) { return r.json(); })
            .then(function(data) {
                if (!data.ok) {
                    cerrarSesion();
                    return;
                }
                var rem = data.remaining;
                actualizarReloj(rem);
                if (rem <= 0) {
                    cerrarSesion();
                } else if (rem <= 60 && !warningShown) {
                    mostrarModal();
                }
            })
            .catch(function() {});
    }

    function iniciar() {
        if (document.getElementById('sessionExpiryModal')) {
            checkSession();
            timerInterval = setInterval(checkSession, 5000);
            document.getElementById('btnExtenderSesion').addEventListener('click', extenderSesion);
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', iniciar);
    } else {
        iniciar();
    }
})();
