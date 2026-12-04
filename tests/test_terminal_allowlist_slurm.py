# -*- coding: utf-8 -*-
"""La allowlist genérica no debe bloquear comandos Slurm validados."""
import os
import uuid

os.environ['DATABASE_URL'] = 'sqlite:///:memory:'
os.environ.setdefault('SECRET_KEY', 'allowlist-test-secret')
os.environ.setdefault('ARANDU_USER', 'admin-pruebas')
os.environ.setdefault('ARANDU_PASSWORD', 'no-real')

import pytest  # noqa: E402

import app as modulo  # noqa: E402

CSRF = 'csrf-allowlist'


@pytest.fixture()
def cliente(monkeypatch):
    with modulo.app.app_context():
        modulo.db.session.remove()
        modulo.db.drop_all()
        modulo.db.create_all()

        admin = modulo.Usuario(
            nombre_apellido='Admin',
            correo_electronico=f'admin+{uuid.uuid4().hex[:8]}@ejemplo.org',
            password_hash='hash',
            es_administrador=True,
        )
        modulo.db.session.add(admin)
        modulo.db.session.commit()

        remotos = []
        monkeypatch.setattr(
            modulo, 'get_user_ssh_config',
            lambda email: {'host': '127.0.0.1', 'port': 3022,
                           'username': 'root', 'password': 'x'},
        )
        monkeypatch.setattr(
            modulo, '_slurm_comando_remoto',
            lambda comando, timeout=25: (remotos.append(comando) or True, 'JOBID\n', ''),
        )
        # Allowlist "antigua": incluye sinfo/squeue pero NO sacct.
        monkeypatch.setattr(modulo, 'TERMINAL_ALLOWLIST', ['ls', 'sinfo', 'squeue'])

        with modulo.app.test_client() as prueba:
            with prueba.session_transaction() as sesion:
                sesion['user_id'] = admin.id_usuario
                sesion['is_admin'] = True
                sesion['_csrf_token'] = CSRF
            yield prueba, remotos

        modulo.db.session.remove()


def _post(cliente, comando):
    return cliente.post(
        '/terminal/exec',
        json={'command': comando},
        headers={'X-CSRF-Token': CSRF},
    )


def test_sacct_pasa_aunque_no_este_en_allowlist_generica(cliente):
    prueba, remotos = cliente

    respuesta = _post(prueba, 'sacct -u fnoguera2 -S 2026-12-01')

    assert respuesta.status_code == 200
    assert respuesta.json['ok'] is True
    assert 'JOBID' in respuesta.json['output']
    assert remotos == ['sacct -u fnoguera2 -S 2026-12-01']


def test_comando_no_slurm_si_respeta_allowlist(cliente):
    prueba, _remotos = cliente

    respuesta = _post(prueba, 'uptime')

    assert respuesta.status_code == 403
    assert respuesta.json['error'] == 'comando no permitido'
