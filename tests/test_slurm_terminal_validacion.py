# -*- coding: utf-8 -*-
"""Validación de comandos de la terminal Slurm (sin levantar Flask)."""
import pytest

import slurm_terminal


@pytest.mark.parametrize("linea,esperado", [
    ("sinfo", True),
    ("sinfo -N -l", True),
    ("sinfo -Nl", True),
    ("sinfo -o '%P %a %D'", True),
    ("sinfo fnoguera", False),
    ("squeue -u fnoguera2", True),
    ("squeue -u fnoguera2 -t RUNNING", True),
    ("squeue -j 15", True),
    ("squeue -j15", True),
    ("squeue -j abc", False),
    ("sacct -u fnoguera2 -S 2026-12-01", True),
    ("sacct -S notafecha", False),
    ("scontrol", False),
    ("scontrol show job 15", True),
    ("scontrol show", True),
    ("sstat", False),
    ("sstat -j 15", True),
    ("sreport user top start=2026-12-01", True),
    ("sreport user top start=2026-12-01 end=2026-12-31", True),
    ("sinfo ; rm -rf /", False),
    ("squeue --inventado", False),
    ("sinfo -u fnoguera", False),
])
def test_validar_linea(linea, esperado):
    ok, _comando, _error, _tokens = slurm_terminal.validar_linea(linea)
    assert ok is esperado


def test_acciones_deshabilitadas_por_defecto():
    ok, _comando, error, _tokens = slurm_terminal.validar_linea("sbatch mi.sbatch")
    assert ok is False
    assert "deshabilitada" in error


def test_acciones_habilitadas_y_wrap_seguro(monkeypatch):
    monkeypatch.setattr(slurm_terminal, 'PERMITIR_ACCIONES', True)

    ok, _comando, _error, _tokens = slurm_terminal.validar_linea("sbatch mi.sbatch")
    assert ok is True

    ok, _comando, error, _tokens = slurm_terminal.validar_linea(
        "sbatch --wrap='hostname && sleep 5'"
    )
    assert ok is False
    assert "metacaracteres" in error


def test_slurm_terminal_normaliza_y_devuelve_linea(monkeypatch):
    capturado = {}

    def _remoto(comando, timeout=30):
        capturado['comando'] = comando
        capturado['timeout'] = timeout
        return True, 'PARTITION AVAIL\n', ''

    monkeypatch.setattr(slurm_terminal, '_slurm_comando_remoto', _remoto)

    ok, salida, error, normalizada = slurm_terminal._slurm_terminal(
        "squeue -o '%i %u' -u fnoguera2"
    )

    assert ok is True
    assert 'PARTITION AVAIL' in salida
    assert error == ''
    assert normalizada == "squeue -o '%i %u' -u fnoguera2"
    assert capturado['comando'] == normalizada


def test_comandos_disponibles_tiene_ayuda_para_frontend():
    resumen = slurm_terminal.comandos_disponibles()

    assert 'sinfo' in resumen
    assert resumen['sinfo']['ejemplos']
    assert resumen['sinfo']['habilitado'] is True
    assert resumen['sbatch']['accion'] is True
    assert resumen['sbatch']['habilitado'] is False
    assert resumen['scontrol']['subcomandos_accion']
