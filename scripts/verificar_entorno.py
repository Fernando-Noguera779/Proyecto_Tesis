#!/usr/bin/env python3
"""Verifica la configuración de entorno antes de arrancar FNClust.

Uso (en el servidor Linux, desde la carpeta del proyecto):

    ./venv/bin/python scripts/verificar_entorno.py

No imprime contraseñas: solo indica qué falta y si la conexión funciona.
"""
import os
import pathlib
import sys

RAIZ = pathlib.Path(__file__).resolve().parent.parent
ENV = RAIZ / '.env'

sys.stdout.reconfigure(encoding='utf-8', errors='replace')


def cargar_env():
    if not ENV.is_file():
        return False
    with open(ENV, encoding='utf-8') as fh:
        for linea in fh:
            linea = linea.strip()
            if not linea or linea.startswith('#') or '=' not in linea:
                continue
            clave, valor = linea.split('=', 1)
            os.environ.setdefault(clave.strip(),
                                  valor.strip().strip('"').strip("'"))
    return True


def main():
    print(f'Proyecto: {RAIZ}')
    if not cargar_env():
        print('[!] No existe .env. Copiá .env.example a .env y completá los valores.')
    else:
        print('[OK] .env encontrado.')

    problemas = []
    secreto = (os.environ.get('SECRET_KEY') or '').strip()
    if len(secreto) < 32 or 'generar-con' in secreto:
        problemas.append('SECRET_KEY vacía o de ejemplo (mínimo 32 caracteres).')
    if not os.environ.get('DATABASE_URL') and not (os.environ.get('DB_PASSWORD') or '').strip():
        problemas.append('Falta DB_PASSWORD (o definí DATABASE_URL).')
    if not (os.environ.get('DB_NAME') or '').strip():
        problemas.append('Falta DB_NAME (por defecto se usa CLUSTER_NIDTEC).')

    if problemas:
        print('\nPendientes:')
        for p in problemas:
            print('  -', p)
    else:
        print('[OK] Variables obligatorias completas.')

    try:
        import psycopg2
    except ImportError:
        print('[!] psycopg2 no está instalado en este venv.')
        return 1

    try:
        conexion = psycopg2.connect(
            host=os.environ.get('DB_HOST') or 'localhost',
            port=os.environ.get('DB_PORT') or '5432',
            user=os.environ.get('DB_USER') or 'postgres',
            password=os.environ.get('DB_PASSWORD') or '',
            dbname=os.environ.get('DB_NAME') or 'CLUSTER_NIDTEC',
            connect_timeout=5,
        )
        conexion.close()
        print('[OK] Conexión a PostgreSQL correcta.')
    except Exception as e:  # noqa: BLE001
        print('[!] No se pudo conectar a PostgreSQL:', str(e).strip())
        return 1

    return 0 if not problemas else 1


if __name__ == '__main__':
    sys.exit(main())
