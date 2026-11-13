# -*- coding: utf-8 -*-
"""Verificación rápida de las correcciones de seguridad de FNClust.

Uso:
    python scripts/security_smoke.py                 # contra http://127.0.0.1:5000
    python scripts/security_smoke.py --base http://127.0.0.1:5001
    python scripts/security_smoke.py --rate-limit    # prueba también el bloqueo

No modifica datos: sólo hace peticiones GET y POST que deben ser rechazadas.
La prueba de rate limiting SÍ bloquea la IP durante LOGIN_VENTANA segundos.
"""
import argparse
import hashlib
import sys

import requests
from itsdangerous import URLSafeTimedSerializer
from flask.sessions import TaggedJSONSerializer

FALLOS = []


def comprobar(nombre, condicion, detalle=''):
    estado = 'OK  ' if condicion else 'FALLO'
    print(f'[{estado}] {nombre}' + (f' -> {detalle}' if detalle and not condicion else ''))
    if not condicion:
        FALLOS.append(nombre)


def cookie_forjada(secret_key, datos):
    """Genera una cookie de sesión de Flask firmada con una clave dada."""
    serializador = URLSafeTimedSerializer(
        secret_key,
        salt='cookie-session',
        serializer=TaggedJSONSerializer(),
        signer_kwargs={
            'key_derivation': 'hmac',
            'digest_method': hashlib.sha1,
        },
    )
    return serializador.dumps(datos)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', default='http://127.0.0.1:5000')
    parser.add_argument('--rate-limit', action='store_true',
                        help='probar el bloqueo por intentos fallidos (bloquea la IP)')
    args = parser.parse_args()
    base = args.base.rstrip('/')

    sesion = requests.Session()
    sesion.headers.update({'User-Agent': 'FNClust-security-smoke/1.0'})

    # 1. /login responde y trae token CSRF + cabeceras de seguridad
    r = sesion.get(base + '/login', timeout=10)
    comprobar('/login responde 200', r.status_code == 200, str(r.status_code))
    comprobar('formulario de login incluye _csrf_token', '_csrf_token' in r.text)
    comprobar('cabecera X-Content-Type-Options', r.headers.get('X-Content-Type-Options') == 'nosniff')
    comprobar('cabecera X-Frame-Options', r.headers.get('X-Frame-Options') in ('SAMEORIGIN', 'DENY'))
    comprobar('cabecera Content-Security-Policy', bool(r.headers.get('Content-Security-Policy')))

    # 2. Cookies de sesión con flags seguros
    cookies = '; '.join(r.headers.get('Set-Cookie', '').split(','))
    comprobar('cookie de sesión HttpOnly', 'HttpOnly' in cookies)
    comprobar('cookie de sesión SameSite', 'SameSite=Lax' in cookies or 'SameSite=Strict' in cookies)

    # 3. Depurador de Werkzeug bloqueado
    r = sesion.get(base + '/console', timeout=10)
    comprobar('/console devuelve 404', r.status_code == 404, str(r.status_code))

    # 4. Rutas protegidas sin sesión
    for ruta in ('/usuarios', '/configuracion', '/dashboard'):
        r = sesion.get(base + ruta, timeout=10, allow_redirects=False)
        comprobar(f'{ruta} sin sesión redirige', r.status_code in (301, 302, 303), str(r.status_code))

    # 5. POST sin token CSRF debe rechazarse
    r = sesion.post(base + '/login', data={'correo': 'x@x.com', 'password': 'x'},
                    timeout=10, allow_redirects=False)
    comprobar('POST /login sin CSRF -> 400', r.status_code == 400, str(r.status_code))

    r = sesion.post(base + '/promover/1', data={}, timeout=10, allow_redirects=False)
    comprobar('POST /promover/1 sin CSRF -> 400', r.status_code == 400, str(r.status_code))

    # 6. Acciones sensibles ya no aceptan GET
    r = sesion.get(base + '/promover/1', timeout=10, allow_redirects=False)
    comprobar('GET /promover/1 -> 405', r.status_code == 405, str(r.status_code))
    r = sesion.get(base + '/logout', timeout=10, allow_redirects=False)
    comprobar('GET /logout -> 405', r.status_code == 405, str(r.status_code))

    # 7. Cookie forjada con la antigua SECRET_KEY hardcodeada
    forjada = cookie_forjada('cluster_nidtec_secret', {
        'user_id': 1, 'user_name': 'admin', 'user_email': 'admin@x.com',
        'is_admin': True,
    })
    r = requests.get(base + '/usuarios', timeout=10, allow_redirects=False,
                     cookies={'session': forjada})
    comprobar('cookie forjada con clave antigua rechazada',
              r.status_code in (301, 302, 303, 400, 403), str(r.status_code))

    # 8. Rate limiting (opcional, bloquea la IP)
    if args.rate_limit:
        codigos = []
        for _ in range(25):
            r = sesion.post(base + '/login', data={
                'correo': 'rate@test.local', 'password': 'incorrecta1',
                '_csrf_token': extraer_csrf(sesion, base),
                'captcha_answer': '0',
            }, timeout=10, allow_redirects=False)
            codigos.append(r.status_code)
        comprobar('rate limiting devuelve 429', 429 in codigos, str(codigos))

    print()
    if FALLOS:
        print(f'{len(FALLOS)} comprobación(es) fallaron:')
        for f in FALLOS:
            print('  -', f)
        return 1
    print('Todas las comprobaciones pasaron.')
    return 0


def extraer_csrf(sesion, base):
    """Obtiene un token CSRF válido recargando /login."""
    r = sesion.get(base + '/login', timeout=10)
    import re
    m = re.search(r'name="_csrf_token" value="([^"]+)"', r.text)
    return m.group(1) if m else ''


if __name__ == '__main__':
    sys.exit(main())
