from flask import Flask, render_template, jsonify, request
from threading import Thread
import os
import gc

app = Flask(__name__)

estado_bot = "iniciando"
_bot_ref = None
info_bot = {
    "servidores": 0,
    "cancion_actual": None,
    "cola_longitud": 0,
    "en_voz": False
}


def registrar_bot(bot):
    global _bot_ref
    _bot_ref = bot


def cambiar_estado(nuevo_estado):
    global estado_bot
    estado_bot = nuevo_estado


def actualizar_info(servidores=None, cancion=None, cola_longitud=None, en_voz=None):
    global info_bot
    if servidores is not None:
        info_bot["servidores"] = servidores
    if cancion is not None:
        info_bot["cancion_actual"] = cancion
    if cola_longitud is not None:
        info_bot["cola_longitud"] = cola_longitud
    if en_voz is not None:
        info_bot["en_voz"] = en_voz


@app.route('/')
def home():
    return render_template('index.html')


@app.route('/status')
def status():
    return jsonify({
        "estado": estado_bot,
        **info_bot
    })


@app.route('/diagnostico')
def diagnostico():
    """Endpoint de salud técnica y memoria RAM (sin exponer secretos)."""
    import utilidades_yt as uyt
    gc.collect()
    datos = {
        "estado_bot": estado_bot,
        "ram_rss_mb": uyt.obtener_ram_mb(),
        "yt_dlp": uyt.yt_dlp.version.__version__,
        "js_runtime": uyt.JS_TIPO,
        "pot_cli_disponible": uyt.POT_ACTIVO,
        "cookies_cargadas": uyt.HAY_COOKIES,
        "cookies_sesion_activa": uyt.cookies_activas(),
        "clientes_voz_activos": len(_bot_ref.voice_clients) if _bot_ref else 0,
    }

    if request.args.get("test") == "1":
        import asyncio
        from cogs.musica import resolver_cancion, extraer_info, crear_fuente_audio
        vid_test = request.args.get("q", "1hFiGfJM3L4")
        url_res = None
        try:
            url_res, titulo_res = asyncio.run(resolver_cancion(vid_test))
            info = asyncio.run(extraer_info(url_res))
            fuente = crear_fuente_audio(info)
            try:
                total_bytes = sum(len(fuente.read()) for _ in range(25))
                datos["prueba_audio"] = {
                    "ok": total_bytes >= 3840 * 10,
                    "bytes_pcm_leidos": total_bytes,
                    "url_resuelta": url_res,
                    "titulo": titulo_res or info.get("title"),
                    "format_id": info.get("format_id"),
                    "protocolo": info.get("protocol"),
                    "ext": info.get("ext"),
                    "modo_extraccion": info.get("_modo_extraccion"),
                    "usando_cookies": bool(info.get("_usando_cookies")),
                    "ram_tras_prueba_mb": uyt.obtener_ram_mb(),
                }
            finally:
                fuente.cleanup()
                gc.collect()
        except Exception as e:
            detalle_err = {
                "ok": False,
                "url_resuelta": url_res,
                "error": (str(e) or repr(e))[:500],
            }
            if url_res:
                try:
                    opts_diag = uyt.opciones_yt(ignore_no_formats_error=True, check_formats=False)
                    with uyt.yt_dlp.YoutubeDL(opts_diag) as ydl:
                        raw = ydl.extract_info(url_res, download=False)
                        fmts = (raw or {}).get("formats") or []
                        detalle_err["formatos_detectados"] = [
                            {
                                "id": f.get("format_id"),
                                "ext": f.get("ext"),
                                "acodec": f.get("acodec"),
                                "vcodec": f.get("vcodec"),
                                "proto": f.get("protocol"),
                                "drm": bool(f.get("has_drm")),
                            }
                            for f in fmts[:15]
                        ]
                        del raw
                        gc.collect()
                except Exception as e_diag:
                    detalle_err["diag_error"] = str(e_diag)[:200]
            datos["prueba_audio"] = detalle_err

    return jsonify(datos)


def run():
    puerto = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=puerto)


def keep_alive():
    t = Thread(target=run, daemon=True)
    t.start()
