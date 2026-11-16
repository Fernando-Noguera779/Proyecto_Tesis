"""Pruebas unitarias de _validar_usuario_unix (sin Flask, SSH ni BD)."""
import os

# Evita tocar la BD real al importar app.py (run_migrations corre al importar).
os.environ['DATABASE_URL'] = 'sqlite:///:memory:'

import pytest  # noqa: E402

from app import _validar_usuario_unix  # noqa: E402


VALIDOS = ['fnoguera', 'user-1', 'a', 'a' * 32]

INVALIDOS = [
    '',
    'user; rm -rf /',
    'user name',
    'A',
    'a' * 33,
    'user$(id)',
    'user|cat',
    '../etc',
]


@pytest.mark.parametrize('nombre', VALIDOS)
def test_usuario_unix_valido(nombre):
    assert _validar_usuario_unix(nombre) == nombre
    # Idempotente: validar dos veces devuelve el mismo valor.
    assert _validar_usuario_unix(_validar_usuario_unix(nombre)) == nombre


@pytest.mark.parametrize('nombre', INVALIDOS)
def test_usuario_unix_invalido(nombre):
    with pytest.raises(ValueError):
        _validar_usuario_unix(nombre)


@pytest.mark.parametrize('nombre', [None, 123, ['a']])
def test_usuario_unix_no_string(nombre):
    with pytest.raises(ValueError):
        _validar_usuario_unix(nombre)
