from flask import Flask, render_template, jsonify, request
from threading import Thread
import os

app = Flask(__name__)

# Variable global para que Flask y Discord se comuniquen
estado_bot = "iniciando"
info_bot = {
    "servidores": 0,
    "cancion_actual": None,
    "cola_longitud": 0,
    "en_voz": False
}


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
    """Endpoint de salud técnica (sin exponer secretos) para verificar motor de audio en la nube."""
    import utilidades_yt as uyt
    datos = {
        "estado_bot": estado_bot,
        "yt_dlp": uyt.yt_dlp.version.__version__,
        "js_runtime": uyt.JS_TIPO,
        "pot_server_activo": uyt.POT_ACTIVO,
        "cookies_cargadas": uyt.HAY_COOKIES,
        "cookies_sesion_activa": uyt.cookies_activas(),
    }

    if request.args.get("test") == "1":
        import asyncio
        from cogs.musica import resolver_cancion, extraer_info, crear_fuente_audio
        vid_test = request.args.get("q", "1hFiGfJM3L4")
        try:
            url_res, titulo_res = asyncio.run(resolver_cancion(vid_test))
            info = asyncio.run(extraer_info(url_res))
            fuente = crear_fuente_audio(info)
            try:
                frame = fuente.read()
                datos["prueba_audio"] = {
                    "ok": len(frame) > 0,
                    "bytes_pcm_leidos": len(frame),
                    "url_resuelta": url_res,
                    "titulo": titulo_res or info.get("title"),
                    "protocolo": info.get("protocol"),
                    "ext": info.get("ext"),
                    "modo_extraccion": info.get("_modo_extraccion"),
                    "usando_cookies": bool(info.get("_usando_cookies")),
                }
            finally:
                fuente.cleanup()
        except Exception as e:
            datos["prueba_audio"] = {
                "ok": False,
                "error": str(e)[:500]
            }

    return jsonify(datos)


def run():
    puerto = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=puerto)


def keep_alive():
    t = Thread(target=run, daemon=True)
    t.start()
