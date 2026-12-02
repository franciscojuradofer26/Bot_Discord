import os
import sys
import shutil
import base64
import hashlib
import re
import json
import time
import atexit
import subprocess
import urllib.parse
import urllib.request
import http.cookiejar

for _st in (sys.stdout, sys.stderr):
    if _st and hasattr(_st, 'reconfigure'):
        try:
            _st.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
        except Exception:
            pass

DIRECTORIO_BASE = os.path.dirname(os.path.abspath(__file__))

# Registrar el plugin de PO Tokens (bgutil-ytdlp-pot-provider-rs) ANTES de importar yt_dlp
RUTA_BGUTIL_PLUGIN = os.path.join(DIRECTORIO_BASE, ".bgutil", "plugin")
if os.path.isdir(RUTA_BGUTIL_PLUGIN) and RUTA_BGUTIL_PLUGIN not in sys.path:
    sys.path.insert(0, RUTA_BGUTIL_PLUGIN)

import yt_dlp

try:
    import curl_cffi  # noqa: F401
    from yt_dlp.networking.impersonate import ImpersonateTarget
    IMPERSONATE_CHROME = ImpersonateTarget('chrome')
    IMPERSONATE_SAFARI = ImpersonateTarget('safari')
except Exception:
    IMPERSONATE_CHROME = None
    IMPERSONATE_SAFARI = None

# Rutas de binarios locales instalados en build.sh
RUTA_DENO_LOCAL = os.path.join(DIRECTORIO_BASE, ".deno", "bin", "deno.exe" if os.name == 'nt' else "deno")
RUTA_BGUTIL_LOCAL = os.path.join(DIRECTORIO_BASE, ".bgutil", "bgutil-pot.exe" if os.name == 'nt' else "bgutil-pot")
PUERTO_POT = int(os.getenv("POT_SERVER_PORT", "4416"))
_PROCESO_POT = None

# Rutas para cookies de YouTube
RUTA_COOKIES_SECRETO = "/etc/secrets/cookies.txt"
RUTA_COOKIES_LOCAL = os.path.join(DIRECTORIO_BASE, "cookies.txt")
RUTA_COOKIES_TEMP = "/tmp/cookies.txt" if os.name != 'nt' else os.path.join(DIRECTORIO_BASE, "temp_cookies.txt")

MODO_DEBUG = os.getenv("YTDLP_DEBUG") == "1"


def _leer_rss_proc(ruta_status: str) -> float:
    try:
        if os.path.exists(ruta_status):
            with open(ruta_status, "r", encoding="utf-8") as f:
                for linea in f:
                    if linea.startswith("VmRSS:"):
                        return int(linea.split()[1]) / 1024.0
    except Exception:
        pass
    return 0.0


def obtener_ram_mb() -> float:
    """Devuelve la suma real de RAM RSS (Python + servidor bgutil-pot) en MiB."""
    total = _leer_rss_proc("/proc/self/status")
    if _PROCESO_POT is not None and _PROCESO_POT.poll() is None:
        total += _leer_rss_proc(f"/proc/{_PROCESO_POT.pid}/status")
    return round(total, 1)


# =========================================================
# 1. UTILIDADES DE PARSEO Y CONSTRUCCIÓN DE ENLACES
# =========================================================
DOMINIOS_CONOCIDOS_RE = re.compile(
    r'^(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be|youtube-nocookie\.com|'
    r'open\.spotify\.com|spotify\.link|spoti\.fi|soundcloud\.com|on\.soundcloud\.com)/',
    re.IGNORECASE
)

URL_EMBEBIDA_RE = re.compile(r'https?://[^\s<>"]+', re.IGNORECASE)
YOUTUBE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{11}$')


def limpiar_entrada_enlace(texto: str) -> str:
    """
    Limpia espacios, paréntesis angulares de Discord (<https://...>), textos de 'Compartir'
    desde móvil y añade https:// a enlaces pegados sin esquema.
    """
    if not texto:
        return ""
    limpio = texto.strip()
    if limpio.startswith('<') and limpio.endswith('>'):
        limpio = limpio[1:-1].strip()

    if not limpio.startswith(('http://', 'https://')) and ('http://' in limpio or 'https://' in limpio):
        m = URL_EMBEBIDA_RE.search(limpio)
        if m:
            limpio = m.group(0).rstrip('.,;)>]')

    if DOMINIOS_CONOCIDOS_RE.match(limpio):
        limpio = f"https://{limpio}"

    return limpio


def _es_host_youtube(host: str) -> bool:
    host = host.lower().split(':')[0]
    return (
        host in ('youtu.be', 'www.youtu.be', 'youtube.com', 'youtube-nocookie.com')
        or host.endswith('.youtube.com')
        or host.endswith('.youtube-nocookie.com')
    )


def obtener_video_id(url_o_id: str) -> str | None:
    """
    Extrae de forma estricta el ID de 11 caracteres de YouTube.
    Nunca confunde palabras normales de 11 letras (ej. 'Inolvidable') con un ID de vídeo.
    """
    limpio = limpiar_entrada_enlace(url_o_id)
    if not limpio:
        return None

    if limpio.startswith(('http://', 'https://')):
        try:
            parsed = urllib.parse.urlparse(limpio)
        except Exception:
            return None

        host = parsed.netloc.lower().split(':')[0]
        if not _es_host_youtube(host):
            return None

        if host in ('youtu.be', 'www.youtu.be'):
            segmentos = [s for s in parsed.path.split('/') if s]
            if segmentos and YOUTUBE_ID_RE.fullmatch(segmentos[0]):
                return segmentos[0]
            return None

        qs = urllib.parse.parse_qs(parsed.query)
        v_vals = qs.get('v')
        if v_vals and YOUTUBE_ID_RE.fullmatch(v_vals[0]):
            return v_vals[0]

        segmentos = [s for s in parsed.path.split('/') if s]
        if len(segmentos) >= 2 and segmentos[0] in ('shorts', 'live', 'embed', 'v', 'e', 'watch'):
            if YOUTUBE_ID_RE.fullmatch(segmentos[1]):
                return segmentos[1]

        return None

    if YOUTUBE_ID_RE.fullmatch(limpio):
        if not limpio.isalpha():
            return limpio
        saltos_camel = sum(1 for a, b in zip(limpio, limpio[1:]) if a.islower() and b.isupper())
        if saltos_camel >= 2:
            return limpio

    return None


def construir_url_youtube(url_o_id: str) -> str | None:
    """Devuelve la URL canónica 'https://www.youtube.com/watch?v=<ID>' o None si no es un vídeo válido."""
    vid = obtener_video_id(url_o_id)
    if vid:
        return f"https://www.youtube.com/watch?v={vid}"
    return None


def obtener_playlist_id_yt(texto: str) -> str | None:
    """Extrae el parámetro 'list=' de una URL de YouTube si existe."""
    limpio = limpiar_entrada_enlace(texto)
    if not limpio.startswith(('http://', 'https://')):
        return None
    try:
        parsed = urllib.parse.urlparse(limpio)
        if not _es_host_youtube(parsed.netloc):
            return None
        qs = urllib.parse.parse_qs(parsed.query)
        list_vals = qs.get('list')
        if list_vals and re.fullmatch(r'[A-Za-z0-9_-]+', list_vals[0]):
            return list_vals[0]
    except Exception:
        pass
    return None


def es_url_playlist_pura_yt(texto: str) -> bool:
    """True si es un enlace de playlist de YouTube sin vídeo concreto (/playlist?list=...)."""
    return obtener_playlist_id_yt(texto) is not None and obtener_video_id(texto) is None


def normalizar_url_playlist_yt(texto: str) -> str:
    """Construye una URL limpia de playlist para yt-dlp."""
    limpio = limpiar_entrada_enlace(texto)
    list_id = obtener_playlist_id_yt(limpio)
    if not list_id:
        return limpio
    vid = obtener_video_id(limpio)
    if list_id.startswith('RD') and vid:
        return f"https://www.youtube.com/watch?v={vid}&list={list_id}"
    return f"https://www.youtube.com/playlist?list={list_id}"


def extraer_datos_spotify(texto: str) -> dict | None:
    """Resuelve enlaces de Spotify (incluyendo /intl-es/, spotify.link, pistas, álbumes y playlists)."""
    limpio = limpiar_entrada_enlace(texto)
    if not limpio.startswith(('http://', 'https://')):
        return None

    try:
        parsed = urllib.parse.urlparse(limpio)
        host = parsed.netloc.lower().split(':')[0]
    except Exception:
        return None

    if host in ('spotify.link', 'www.spotify.link', 'spoti.fi', 'www.spoti.fi'):
        try:
            req_redir = urllib.request.Request(limpio, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req_redir, timeout=5) as resp:
                limpio = resp.geturl()
                host = urllib.parse.urlparse(limpio).netloc.lower().split(':')[0]
        except Exception as e:
            print(f"⚠️ Aviso resolviendo enlace corto de Spotify: {e}", flush=True)
            return None

    if host not in ('open.spotify.com', 'play.spotify.com'):
        return None

    m = re.search(
        r'open\.spotify\.com/(?:intl-[a-zA-Z0-9-]+/)?(?:embed/)?(track|playlist|album)/([A-Za-z0-9]+)',
        limpio
    )
    if not m:
        return None

    tipo, sp_id = m.group(1), m.group(2)
    embed_url = f"https://open.spotify.com/embed/{tipo}/{sp_id}"

    try:
        req = urllib.request.Request(embed_url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=6) as r:
            html = r.read().decode('utf-8', errors='ignore')

        m_next = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html)
        if m_next:
            nd = json.loads(m_next.group(1))
            entity = nd.get('props', {}).get('pageProps', {}).get('state', {}).get('data', {}).get('entity', {})

            if tipo == 'track':
                titulo = (entity.get('title') or entity.get('name') or '').strip()
                artistas = [a.get('name', '').strip() for a in entity.get('artists', []) if a.get('name')]
                if titulo:
                    artista_principal = artistas[0] if artistas else ''
                    todos_artistas = ', '.join(artistas[:3])
                    consulta = f"{titulo} {todos_artistas}".strip()
                    titulo_mostrar = f"{titulo} - {artista_principal}".strip(" -")
                    return {'tipo': 'track', 'consulta': consulta, 'titulo': titulo_mostrar}

            elif tipo in ('playlist', 'album'):
                titulo_lista = (entity.get('title') or entity.get('name') or 'Lista de Spotify').strip()
                artistas_album = [a.get('name', '').strip() for a in entity.get('artists', []) if a.get('name')]
                artista_defecto = artistas_album[0] if artistas_album else ''
                pistas = []
                for t in entity.get('trackList', []):
                    t_titulo = (t.get('title') or '').strip()
                    t_sub = (t.get('subtitle') or artista_defecto).replace('\xa0', ' ').strip()
                    if t_titulo:
                        combinado = f"{t_titulo} - {t_sub}".strip(" -")
                        pistas.append({'consulta': combinado, 'titulo': combinado})
                if pistas:
                    return {'tipo': tipo, 'titulo': titulo_lista, 'canciones': pistas}
    except Exception as e:
        print(f"⚠️ Aviso leyendo embed de Spotify ({tipo}/{sp_id}): {e}", flush=True)

    if tipo == 'track':
        try:
            url_codificada = urllib.parse.quote(f"https://open.spotify.com/track/{sp_id}", safe='')
            req_oe = urllib.request.Request(
                f"https://open.spotify.com/oembed?url={url_codificada}",
                headers={'User-Agent': 'Mozilla/5.0'}
            )
            with urllib.request.urlopen(req_oe, timeout=4) as r:
                datos_oe = json.loads(r.read().decode())
                titulo_oe = (datos_oe.get('title') or '').strip()
                if titulo_oe:
                    return {'tipo': 'track', 'consulta': titulo_oe, 'titulo': titulo_oe}
        except Exception as e:
            print(f"⚠️ Aviso en fallback oEmbed de Spotify: {e}", flush=True)

    return None


# =========================================================
# 2. GESTIÓN DE COOKIES Y ENTORNO LIGERO (<200 MiB RAM)
# =========================================================
def _sanitizar_texto_cookies(texto_bruto: str) -> str:
    lineas_limpias = ['# Netscape HTTP Cookie File']
    for linea in texto_bruto.splitlines():
        linea = linea.strip()
        if not linea or linea.startswith('#'):
            continue
        if '\t' in linea and len(linea.split('\t')) >= 7:
            lineas_limpias.append(linea)
            continue
        partes = re.split(r'\s+', linea)
        if len(partes) >= 7:
            lineas_limpias.append('\t'.join(partes[:6] + [' '.join(partes[6:])]))
    return '\n'.join(lineas_limpias) + '\n'


def _validar_cookies(ruta_archivo: str) -> tuple[int, bool]:
    cj = http.cookiejar.MozillaCookieJar()
    try:
        cj.load(ruta_archivo, ignore_discard=True, ignore_expires=True)
        conteo = len(cj)
        nombres = {c.name for c in cj}
        tiene_sesion = 'LOGIN_INFO' in nombres or any('SAPISID' in n for n in nombres)
        return conteo, tiene_sesion
    except Exception as e:
        print(f"⚠️ Error al parsear archivo de cookies: {e}", flush=True)
        return 0, False


_HASH_SEMILLA_COOKIES = ""
_ULTIMO_HASH_COOKIES = ""
_COOKIES_ROTADAS = False


def _hash_texto(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8", errors="ignore")).hexdigest()[:16]


def _preparar_cookies():
    global _HASH_SEMILLA_COOKIES, _ULTIMO_HASH_COOKIES, _COOKIES_ROTADAS

    contenido_semilla = None
    env_cookies = os.getenv("YOUTUBE_COOKIES") or os.getenv("COOKIES_DATA")
    if env_cookies and env_cookies.strip():
        try:
            bruto = env_cookies.strip()
            if not bruto.startswith("# Netscape") and "\t" not in bruto:
                try:
                    bruto = base64.b64decode(bruto).decode('utf-8')
                except Exception:
                    pass
            contenido_semilla = _sanitizar_texto_cookies(bruto)
        except Exception as e:
            print(f"⚠️ Error procesando YOUTUBE_COOKIES: {e}", flush=True)

    if not contenido_semilla:
        for ruta_origen in (RUTA_COOKIES_SECRETO, RUTA_COOKIES_LOCAL):
            if os.path.exists(ruta_origen):
                try:
                    with open(ruta_origen, "r", encoding="utf-8", errors="ignore") as f:
                        contenido_semilla = _sanitizar_texto_cookies(f.read())
                    break
                except Exception as e:
                    print(f"⚠️ Error leyendo cookies desde {ruta_origen}: {e}", flush=True)

    if not contenido_semilla:
        return None

    _HASH_SEMILLA_COOKIES = _hash_texto(contenido_semilla)
    contenido_final = contenido_semilla

    # En contenedor Linux (Render), restaurar cookies refrescadas desde PostgreSQL si pertenecen a la misma semilla
    if os.name != 'nt':
        try:
            from db import cargar_estado_cookies, guardar_estado_cookies
            guardado_db, rotadas_db = cargar_estado_cookies(_HASH_SEMILLA_COOKIES)
            if guardado_db:
                contenido_final = guardado_db
                _COOKIES_ROTADAS = rotadas_db
            else:
                guardar_estado_cookies(_HASH_SEMILLA_COOKIES, contenido_semilla, rotadas=False)
        except Exception as e:
            print(f"⚠️ Aviso sincronizando cookies iniciales con BBDD: {e}", flush=True)

    try:
        with open(RUTA_COOKIES_TEMP, "w", encoding="utf-8") as f:
            f.write(contenido_final)
        _ULTIMO_HASH_COOKIES = _hash_texto(contenido_final)
        return RUTA_COOKIES_TEMP
    except Exception as e:
        print(f"⚠️ Error escribiendo cookies temporales: {e}", flush=True)
        return None


ARCHIVO_COOKIES = _preparar_cookies()
TOTAL_COOKIES, SESION_VALIDA = _validar_cookies(ARCHIVO_COOKIES) if ARCHIVO_COOKIES else (0, False)
HAY_COOKIES = ARCHIVO_COOKIES is not None and TOTAL_COOKIES > 0


def cookies_activas() -> bool:
    return bool(HAY_COOKIES and SESION_VALIDA and ARCHIVO_COOKIES and not _COOKIES_ROTADAS)


def sincronizar_cookies_disco():
    """Si yt-dlp refrescó tokens (ej. __Secure-1PSIDTS) en /tmp/cookies.txt, los guarda en PostgreSQL."""
    global _ULTIMO_HASH_COOKIES
    if os.name == 'nt' or not cookies_activas() or not _HASH_SEMILLA_COOKIES:
        return
    if not ARCHIVO_COOKIES or not os.path.exists(ARCHIVO_COOKIES):
        return
    try:
        with open(ARCHIVO_COOKIES, "r", encoding="utf-8", errors="ignore") as f:
            actual = f.read()
        nuevo_hash = _hash_texto(actual)
        if actual and nuevo_hash != _ULTIMO_HASH_COOKIES:
            _ULTIMO_HASH_COOKIES = nuevo_hash
            from db import guardar_estado_cookies
            guardar_estado_cookies(_HASH_SEMILLA_COOKIES, actual, rotadas=False)
    except Exception as e:
        print(f"⚠️ Aviso al persistir refresco de cookies: {e}", flush=True)


def marcar_cookies_invalidas(motivo: str = ""):
    global _COOKIES_ROTADAS
    if not _COOKIES_ROTADAS:
        _COOKIES_ROTADAS = True
        detalle = f" ({motivo})" if motivo else ""
        print(f"⚠️ Cookies de YouTube marcadas como caducadas/rotadas{detalle}.", flush=True)
        if os.name != 'nt' and _HASH_SEMILLA_COOKIES and ARCHIVO_COOKIES and os.path.exists(ARCHIVO_COOKIES):
            try:
                with open(ARCHIVO_COOKIES, "r", encoding="utf-8", errors="ignore") as f:
                    actual = f.read()
                from db import guardar_estado_cookies
                guardar_estado_cookies(_HASH_SEMILLA_COOKIES, actual, rotadas=True)
            except Exception:
                pass


def obtener_cadena_cookies() -> str:
    if not cookies_activas() or not os.path.exists(ARCHIVO_COOKIES):
        return ""
    try:
        cj = http.cookiejar.MozillaCookieJar()
        cj.load(ARCHIVO_COOKIES, ignore_discard=True, ignore_expires=True)
        cookies_dict = {}
        for c in cj:
            if any(d in c.domain for d in ('youtube', 'google', 'googlevideo')):
                cookies_dict[c.name] = c.value
        return "; ".join(f"{k}={v}" for k, v in cookies_dict.items())
    except Exception as e:
        print(f"⚠️ Error al formatear cookies para FFmpeg: {e}", flush=True)
        return ""


def _detectar_js_runtime():
    if os.path.exists(RUTA_DENO_LOCAL):
        try:
            os.chmod(RUTA_DENO_LOCAL, 0o755)
        except Exception:
            pass
        return 'deno', RUTA_DENO_LOCAL
    deno_sistema = shutil.which("deno")
    if deno_sistema:
        return 'deno', deno_sistema
    node_sistema = shutil.which("node") or shutil.which("nodejs")
    if node_sistema:
        return 'node', node_sistema
    return None, None


def _iniciar_servidor_pot() -> tuple[bool, str | None]:
    """Arranca el microservidor Rust bgutil-pot (muy ligero en RAM) para generar PO Tokens en <50ms."""
    global _PROCESO_POT
    ruta_bin = RUTA_BGUTIL_LOCAL if os.path.exists(RUTA_BGUTIL_LOCAL) else shutil.which("bgutil-pot")
    url_ping = f"http://127.0.0.1:{PUERTO_POT}/ping"

    try:
        with urllib.request.urlopen(url_ping, timeout=0.5) as r:
            if r.status == 200:
                return True, ruta_bin or "activo"
    except Exception:
        pass

    if not ruta_bin:
        return False, None

    try:
        os.chmod(ruta_bin, 0o755)
    except Exception:
        pass

    try:
        _PROCESO_POT = subprocess.Popen(
            [ruta_bin, "server", "--host", "127.0.0.1", "--port", str(PUERTO_POT)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )

        def _detener_pot():
            if _PROCESO_POT and _PROCESO_POT.poll() is None:
                try:
                    _PROCESO_POT.terminate()
                except Exception:
                    pass

        atexit.register(_detener_pot)

        for _ in range(15):
            try:
                with urllib.request.urlopen(url_ping, timeout=0.5) as r:
                    if r.status == 200:
                        return True, ruta_bin
            except Exception:
                time.sleep(0.2)
    except Exception as e:
        print(f"⚠️ No se pudo iniciar bgutil-pot: {e}", flush=True)

    return False, ruta_bin


JS_TIPO, JS_PATH = _detectar_js_runtime()
POT_ACTIVO, POT_CLI_PATH = _iniciar_servidor_pot()

print("----------------------------------------", flush=True)
print(f"🎬 yt-dlp versión: {yt_dlp.version.__version__} (RAM total inicial: {obtener_ram_mb()} MiB)", flush=True)
if JS_TIPO and JS_PATH:
    print(f"🦕 JS Runtime ({JS_TIPO}): encontrado ({JS_PATH})", flush=True)
else:
    print("⚠️ JS Runtime: NO encontrado", flush=True)

if POT_ACTIVO:
    print(f"🛡️ PO Token Server (bgutil-pot): ACTIVO en 127.0.0.1:{PUERTO_POT}", flush=True)

if HAY_COOKIES and SESION_VALIDA:
    print(f"🍪 Cookies cargadas: {TOTAL_COOKIES} entradas activas", flush=True)
elif HAY_COOKIES and not SESION_VALIDA:
    print(f"⚠️ Cookies: {TOTAL_COOKIES} entradas sin sesión activa de YouTube.", flush=True)
else:
    print("ℹ️ Cookies: sin archivo de cookies.", flush=True)
print("----------------------------------------", flush=True)


class _LoggerYTDLP:
    def debug(self, msg):
        if MODO_DEBUG:
            print(msg, flush=True)

    def info(self, msg):
        if MODO_DEBUG:
            print(msg, flush=True)

    def warning(self, msg):
        texto = str(msg)
        if "cookies are no longer valid" in texto or "rotated in the browser" in texto:
            marcar_cookies_invalidas("rotadas en el navegador")
        print(f"[yt-dlp WARN] {texto}", flush=True)

    def error(self, msg):
        print(f"[yt-dlp] {msg}", flush=True)


FORMATO_AUDIO_OPTIMO = (
    "bestaudio[protocol^=http][protocol!*=m3u8][ext=webm]/"
    "bestaudio[protocol^=http][protocol!*=m3u8]/"
    "bestaudio/"
    "best[acodec!=none]"
)


def _base_opciones() -> dict:
    opciones = {
        'format': FORMATO_AUDIO_OPTIMO,
        'check_formats': 'selected',
        'extractor_retries': 1,
        'noplaylist': True,
        'quiet': not MODO_DEBUG,
        'verbose': MODO_DEBUG,
        'no_warnings': False,
        'default_search': 'ytsearch',
        'remote_components': ['ejs:github'],
        'socket_timeout': 12,
        'logger': _LoggerYTDLP(),
    }
    if IMPERSONATE_CHROME is not None:
        opciones['impersonate'] = IMPERSONATE_CHROME
    if JS_TIPO and JS_PATH:
        opciones['js_runtimes'] = {JS_TIPO: {'path': JS_PATH}}
    return opciones


def opciones_yt(usar_cookies: bool | None = None, **extra) -> dict:
    opciones = _base_opciones()
    con_cookies = cookies_activas() if usar_cookies is None else (usar_cookies and cookies_activas())

    extractor_youtube = {
        'formats': ['duplicate'],
    }
    extractor_args = {'youtube': extractor_youtube}

    if con_cookies:
        opciones['cookiefile'] = ARCHIVO_COOKIES
        if IMPERSONATE_SAFARI is not None:
            opciones['impersonate'] = IMPERSONATE_SAFARI
        # Usa ytInitialPlayerResponse embebido en GET /watch con Safari UA (HLS + HTTPS + PO Token local sin tocar POST /youtubei/v1/player)
        extractor_youtube['webpage_client'] = ['web_safari']
        extractor_youtube['player_client'] = ['web_safari']
        extractor_youtube['player_js_variant'] = ['actual']
        if POT_ACTIVO:
            extractor_args['youtubepot-bgutilhttp'] = {'base_url': [f'http://127.0.0.1:{PUERTO_POT}']}
    else:
        opciones['extractor_retries'] = 0
        extractor_youtube['webpage_client'] = ['web_safari']
        extractor_youtube['player_client'] = ['web_safari', 'visionos']
        extractor_youtube['player_js_variant'] = ['actual']
        if POT_ACTIVO:
            extractor_args['youtubepot-bgutilhttp'] = {'base_url': [f'http://127.0.0.1:{PUERTO_POT}']}

    opciones['extractor_args'] = extractor_args
    opciones.update(extra)
    return opciones


def opciones_yt_web_cookies(**extra) -> dict:
    """Segundo intento autenticado leyendo ytInitialPlayerResponse con cliente web Chrome + PO Token."""
    opciones = _base_opciones()
    opciones['extractor_retries'] = 0
    if cookies_activas():
        opciones['cookiefile'] = ARCHIVO_COOKIES
    extractor_args = {
        'youtube': {
            'webpage_client': ['web'],
            'player_client': ['web'],
            'player_js_variant': ['actual'],
            'formats': ['duplicate'],
        }
    }
    if POT_ACTIVO:
        extractor_args['youtubepot-bgutilhttp'] = {'base_url': [f'http://127.0.0.1:{PUERTO_POT}']}
    opciones['extractor_args'] = extractor_args
    opciones.update(extra)
    return opciones


def opciones_yt_fallback(**extra) -> dict:
    opciones = _base_opciones()
    opciones['extractor_retries'] = 0
    extractor_args = {
        'youtube': {
            'player_client': ['visionos', 'ios_producer'],
            'player_skip': ['webpage', 'configs'],
            'innertube_host': ['youtubei.googleapis.com'],
            'formats': ['duplicate'],
        }
    }
    opciones['extractor_args'] = extractor_args
    opciones.update(extra)
    return opciones
