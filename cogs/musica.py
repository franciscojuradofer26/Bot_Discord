import discord
import random
import os
import io
import gc
import time
import threading
import subprocess
import sys
import urllib.request
import asyncio
import yt_dlp
from ytmusicapi import YTMusic
from dotenv import load_dotenv
import imageio_ffmpeg
from discord.ext import commands, tasks
from discord import app_commands

from utilidades_yt import (
    opciones_yt,
    opciones_yt_web_cookies,
    opciones_yt_fallback,
    obtener_cadena_cookies,
    cookies_activas,
    marcar_cookies_invalidas,
    sincronizar_cookies_disco,
    obtener_ram_mb,
    limpiar_entrada_enlace,
    obtener_video_id,
    construir_url_youtube,
    obtener_playlist_id_yt,
    es_url_playlist_pura_yt,
    normalizar_url_playlist_yt,
    extraer_datos_spotify,
)
from keep_alive import actualizar_info
from db import buscar_canciones

load_dotenv()
ytmusic = YTMusic()

# ffmpeg viene dentro del paquete imageio-ffmpeg (sirve en Windows y en Linux/Render)
ruta_ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
try:
    if os.path.exists(ruta_ffmpeg):
        os.chmod(ruta_ffmpeg, 0o755)
except Exception:
    pass


async def resolver_cancion(entrada: str) -> tuple[str, str | None]:
    """
    Convierte cualquier entrada (enlace de YouTube, Spotify /intl-es/, SoundCloud, ID o búsqueda)
    en una URL limpia y reproducible por yt-dlp.
    """
    limpia = limpiar_entrada_enlace(entrada)
    if not limpia:
        raise ValueError("No se ha proporcionado ninguna canción o enlace.")

    titulo_previo = None

    # 1. Enlaces de Spotify
    if any(dom in limpia.lower() for dom in ('open.spotify.com', 'play.spotify.com', 'spotify.link', 'spoti.fi')):
        datos_sp = await asyncio.to_thread(extraer_datos_spotify, limpia)
        if datos_sp and datos_sp.get('tipo') == 'track':
            limpia = datos_sp['consulta']
            titulo_previo = datos_sp.get('titulo')
        elif limpia.startswith(('http://', 'https://')):
            raise ValueError("No se pudo leer ese enlace de Spotify. Verifica que la canción o lista sea pública.")

    # 2. Enlace de YouTube o ID válido
    url_yt = construir_url_youtube(limpia)
    if url_yt:
        return url_yt, titulo_previo

    # 3. Otras URLs directas válidas (SoundCloud, Bandcamp, etc.)
    if limpia.startswith(('http://', 'https://')):
        return limpia, titulo_previo

    # 4a. Coincidencia exacta en PostgreSQL custom
    if not titulo_previo:
        try:
            filas_db = await asyncio.wait_for(
                asyncio.to_thread(buscar_canciones, limpia, 5),
                timeout=6.0
            )
            texto_min = limpia.lower()
            for nombre_db, artista_db, enlace_db in filas_db:
                combinado_db = f"{nombre_db} - {artista_db}".lower()
                if texto_min == (nombre_db or '').lower() or texto_min == combinado_db:
                    url_db = construir_url_youtube(enlace_db) or limpiar_entrada_enlace(enlace_db)
                    if url_db:
                        return url_db, f"{nombre_db} - {artista_db}"
        except Exception:
            pass

    # 4b. Búsqueda en YouTube Music
    for filtro in ("songs", "videos"):
        try:
            resultados_ytm = await asyncio.wait_for(
                asyncio.to_thread(ytmusic.search, limpia, filter=filtro, limit=1),
                timeout=3.5
            )
            if resultados_ytm and resultados_ytm[0].get('videoId'):
                res = resultados_ytm[0]
                url_resuelta = construir_url_youtube(res['videoId'])
                if url_resuelta:
                    artistas = res.get('artists') or [{'name': ''}]
                    nombre = res.get('title', '')
                    artista_nom = artistas[0].get('name', '')
                    titulo_ytm = titulo_previo or f"{nombre} - {artista_nom}".strip(" -")
                    return url_resuelta, titulo_ytm
        except Exception as e:
            print(f"Aviso: búsqueda en YT Music ({filtro}) falló ({e})", flush=True)

    return f"ytsearch1:{limpia}", titulo_previo


def crear_embed(info, titulo, cabecera):
    thumbnail = info.get('thumbnail')
    duracion = info.get('duration') or 0
    minutos, segundos = divmod(duracion, 60)
    texto_duracion = f"{int(minutos)}:{int(segundos):02d}" if duracion else "Desconocida / Directo"

    embed = discord.Embed(title=cabecera, description=f"**{titulo}**", color=discord.Color.purple())
    if thumbnail:
        embed.set_image(url=thumbnail)
    embed.add_field(name="⏳ Duración", value=texto_duracion)
    return embed


def obtener_stream_y_headers(info: dict) -> tuple[str | None, dict]:
    if not info:
        return None, {}

    headers_base = dict(info.get('http_headers') or {})

    if info.get('url'):
        return info['url'], headers_base

    req_fmts = info.get('requested_formats') or []
    for f in reversed(req_fmts):
        if f.get('acodec') != 'none' and not f.get('has_drm') and f.get('url'):
            headers_fmt = {**headers_base, **(f.get('http_headers') or {})}
            return f['url'], headers_fmt

    formatos = info.get('formats') or []
    for f in reversed(formatos):
        proto = (f.get('protocol') or '').lower()
        if f.get('acodec') != 'none' and not f.get('has_drm') and f.get('url') and 'm3u8' not in proto:
            headers_fmt = {**headers_base, **(f.get('http_headers') or {})}
            return f['url'], headers_fmt

    for f in reversed(formatos):
        if f.get('acodec') != 'none' and not f.get('has_drm') and f.get('url'):
            headers_fmt = {**headers_base, **(f.get('http_headers') or {})}
            return f['url'], headers_fmt

    return None, headers_base


def _compactar_info(datos: dict, usa_cookies: bool, modo: str) -> dict:
    """
    Extrae únicamente los campos necesarios para reproducir y mostrar el embed,
    liberando de inmediato varios MB de diccionarios (formats, subtitles, etc.).
    """
    url_stream, headers = obtener_stream_y_headers(datos)
    return {
        'url': url_stream,
        'http_headers': headers,
        'title': datos.get('title'),
        'thumbnail': datos.get('thumbnail'),
        'duration': datos.get('duration'),
        'webpage_url': datos.get('webpage_url'),
        'protocol': datos.get('protocol'),
        'ext': datos.get('ext'),
        'format_id': datos.get('format_id'),
        '_usando_cookies': usa_cookies,
        '_modo_extraccion': modo,
    }


class FuenteAudioConLog(discord.FFmpegAudio):
    def __init__(self, source: str, *, executable: str = 'ffmpeg', headers: dict = None, cookie_str: str = ""):
        self.stderr_buf = io.BytesIO()
        args = [
            '-reconnect', '1',
            '-reconnect_streamed', '1',
            '-reconnect_delay_max', '5'
        ]

        cabeceras = []
        user_agent = None
        if headers:
            for k, v in headers.items():
                if k.lower() == 'user-agent':
                    user_agent = v
                elif k.lower() != 'cookie':
                    cabeceras.append(f"{k}: {v}")

        if not user_agent:
            user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

        args.extend(['-user_agent', user_agent])

        if cookie_str:
            cabeceras.append(f"Cookie: {cookie_str}")

        if cabeceras:
            texto_headers = "\r\n".join(cabeceras) + "\r\n"
            args.extend(['-headers', texto_headers])

        args.append('-i')
        args.append(source)
        args.extend((
            '-vn',
            '-f', 's16le',
            '-ar', '48000',
            '-ac', '2',
            '-loglevel', 'warning',
            '-blocksize', str(discord.player.OpusEncoder.FRAME_SIZE)
        ))
        args.append('pipe:1')

        super().__init__(
            source,
            executable=executable,
            args=args,
            stdin=subprocess.DEVNULL,
            stderr=self.stderr_buf
        )
        self.primer_paquete = True

    def read(self) -> bytes:
        ret = self._stdout.read(discord.player.OpusEncoder.FRAME_SIZE)
        if self.primer_paquete:
            self.primer_paquete = False
            if not ret or len(ret) != discord.player.OpusEncoder.FRAME_SIZE:
                time.sleep(0.1)
                err = self.stderr_buf.getvalue().decode(errors='ignore').strip()
                print(f"❌ Error crítico de FFmpeg al iniciar audio: {err}", flush=True)
            else:
                print(f"🔊 FFmpeg transmitiendo audio con éxito ({len(ret)} bytes, RAM: {obtener_ram_mb()} MiB)", flush=True)
        if len(ret) != discord.player.OpusEncoder.FRAME_SIZE:
            return b''
        return ret

    def is_opus(self) -> bool:
        return False


def crear_fuente_audio(info):
    url_stream, headers_dict = obtener_stream_y_headers(info)
    if not url_stream:
        raise ValueError("No se pudo obtener el enlace de streaming de audio.")

    cookie_str = obtener_cadena_cookies() if info.get('_usando_cookies') else ""

    return FuenteAudioConLog(
        url_stream,
        executable=ruta_ffmpeg,
        headers=headers_dict,
        cookie_str=cookie_str
    )


def _desempaquetar_entrada(datos: dict | None) -> dict | None:
    if datos and 'entries' in datos:
        entradas = [e for e in datos['entries'] if e]
        if entradas:
            return entradas[0]
        return None
    return datos


_LOCK_EXTRACCION = threading.Lock()


async def extraer_info(url: str) -> dict:
    """
    Extrae metadatos y URL de audio serializando las llamadas a Deno para impedir
    picos simultáneos de memoria RAM en contenedores de 512 MiB.
    """
    def extraer():
        with _LOCK_EXTRACCION:
            intentos = []
            if cookies_activas():
                intentos.append(("safari_webpage", True, opciones_yt(usar_cookies=True)))
                intentos.append(("web_webpage", True, opciones_yt_web_cookies()))
            intentos.append(("pot_limpio", False, opciones_yt(usar_cookies=False)))

            errores = []
            for nombre_modo, usa_cookies, opts in intentos:
                try:
                    compacto = None
                    try:
                        with yt_dlp.YoutubeDL(opts) as ydl:
                            bruto = _desempaquetar_entrada(ydl.extract_info(url, download=False))
                            if bruto:
                                compacto = _compactar_info(bruto, usa_cookies, nombre_modo)
                                del bruto
                    finally:
                        if usa_cookies and cookies_activas():
                            sincronizar_cookies_disco()
                    if compacto:
                        gc.collect()
                        return compacto
                except Exception as e:
                    msg = str(e) or repr(e)
                    errores.append((nombre_modo, msg))
                    print(f"⚠️ Extracción modo '{nombre_modo}' falló ({msg[:180]})", flush=True)
                    if usa_cookies and any(k in msg.lower() for k in ("page needs to be reloaded", "not a bot", "sign in")):
                        marcar_cookies_invalidas("fallo en extracción autenticada")
                finally:
                    gc.collect()

            for modo, msg in errores:
                if modo == "pot_limpio":
                    raise RuntimeError(msg)
            raise RuntimeError(errores[-1][1] if errores else "No se pudo extraer la información del audio.")

    return await asyncio.wait_for(asyncio.to_thread(extraer), timeout=75.0)


# =========================================================
# INTERFAZ DE BOTONES (UI)
# =========================================================
class ReproductorView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Pausar", style=discord.ButtonStyle.primary, emoji="⏸️")
    async def boton_pausa(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = interaction.guild.voice_client
        if vc and vc.is_playing():
            vc.pause()
            await interaction.response.send_message("⏸️ Canción pausada.", ephemeral=True)
        else:
            await interaction.response.send_message("❌ No hay nada sonando ahora mismo.", ephemeral=True)

    @discord.ui.button(label="Reanudar", style=discord.ButtonStyle.success, emoji="▶️")
    async def boton_reanudar(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = interaction.guild.voice_client
        if vc and vc.is_paused():
            vc.resume()
            await interaction.response.send_message("▶️ Canción reanudada.", ephemeral=True)
        else:
            await interaction.response.send_message("❌ La música no estaba pausada.", ephemeral=True)

    @discord.ui.button(label="Saltar", style=discord.ButtonStyle.danger, emoji="⏭️")
    async def boton_saltar(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = interaction.guild.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
            await interaction.response.send_message("⏭️ Canción saltada. Cargando la siguiente...", ephemeral=True)
        else:
            await interaction.response.send_message("❌ No hay nada sonando para saltar.", ephemeral=True)


# =========================================================
# MOTOR PRINCIPAL DE MÚSICA
# =========================================================
class Musica(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.temporizadores = {}
        self.colas = {}
        self.control_inactividad.start()
        self.auto_keepalive_render.start()

    def cog_unload(self):
        self.control_inactividad.cancel()
        self.auto_keepalive_render.cancel()

    async def _conectar_voz_seguro(self, interaction: discord.Interaction, canal_voz: discord.abc.Connectable):
        """
        Conecta o mueve al bot al canal de voz limpiando cualquier sesión fantasma previa
        y ensordeciéndose (self_deaf=True) para ahorrar ancho de banda y RAM.
        """
        vc = interaction.guild.voice_client
        if vc and not vc.is_connected():
            print("⚠️ [Voz] Limpiando cliente de voz desconectado previo...", flush=True)
            try:
                await vc.disconnect(force=True)
            except Exception:
                pass
            vc = None

        if not vc:
            # Si Discord aún muestra una sesión fantasma tras un reinicio, forzamos limpieza antes de conectar
            if interaction.guild.me and interaction.guild.me.voice:
                print("⚠️ [Voz] Detectada sesión fantasma en el servidor; reseteando estado de voz...", flush=True)
                try:
                    await interaction.guild.change_voice_state(channel=None)
                    await asyncio.sleep(0.8)
                except Exception:
                    pass

            print(f"🔌 [Voz] Conectando al canal '{canal_voz}' (RAM: {obtener_ram_mb()} MiB)...", flush=True)
            vc = await canal_voz.connect(timeout=20.0, reconnect=True, self_deaf=True)
            print(f"✅ [Voz] Conectado correctamente a '{canal_voz}'.", flush=True)
        elif vc.channel != canal_voz:
            await vc.move_to(canal_voz)
            try:
                await interaction.guild.change_voice_state(channel=canal_voz, self_deaf=True)
            except Exception:
                pass

        return vc

    def _al_terminar(self, guild_id, vc, canal_texto, fuente=None):
        def despues_de_reproducir(error):
            if error:
                print(f"❌ Error en reproducción FFmpeg: {error}", flush=True)
            if fuente and hasattr(fuente, 'stderr_buf'):
                time.sleep(0.05)
                err_salida = fuente.stderr_buf.getvalue().decode(errors='ignore').strip()
                if err_salida:
                    print(f"📋 FFmpeg stderr log: {err_salida[-500:]}", flush=True)
            gc.collect()
            coro = self.reproducir_siguiente(guild_id, vc, canal_texto)
            asyncio.run_coroutine_threadsafe(coro, self.bot.loop)
        return despues_de_reproducir

    async def reproducir_siguiente(self, guild_id, vc, canal_texto):
        while guild_id in self.colas and len(self.colas[guild_id]) > 0:
            if not vc or not vc.is_connected():
                actualizar_info(cancion=None, cola_longitud=0, en_voz=False)
                return
            siguiente_cancion = self.colas[guild_id].pop(0)
            titulo = siguiente_cancion['titulo']
            try:
                url_reproducible = siguiente_cancion.get('url')
                if not url_reproducible and siguiente_cancion.get('busqueda'):
                    url_reproducible, titulo_res = await resolver_cancion(siguiente_cancion['busqueda'])
                    if titulo_res and not titulo:
                        titulo = titulo_res

                info = await extraer_info(url_reproducible)
                fuente_audio = crear_fuente_audio(info)
                vc.play(fuente_audio, after=self._al_terminar(guild_id, vc, canal_texto, fuente=fuente_audio))

                actualizar_info(
                    cancion=titulo,
                    cola_longitud=len(self.colas.get(guild_id, [])),
                    en_voz=True
                )

                await canal_texto.send(embed=crear_embed(info, titulo, "💿 Sonando ahora"), view=ReproductorView())
                return
            except Exception as e:
                error_msg = str(e).strip() or repr(e)
                print(f"Error extrayendo audio en cola ({titulo}): {error_msg}", flush=True)
                try:
                    if "not a bot" in error_msg.lower() or "sign in to confirm" in error_msg.lower():
                        await canal_texto.send(
                            "⚠️ **YouTube ha bloqueado la petición en el servidor.**\n"
                            "Renueva el archivo `cookies.txt` desde una ventana de incógnito cerrada."
                        )
                    else:
                        await canal_texto.send(f"⚠️ No he podido reproducir **{titulo}**, paso a la siguiente.")
                except Exception:
                    pass

        actualizar_info(cancion=None, cola_longitud=0, en_voz=vc.is_connected() if vc else False)

    async def sugerencias_canciones(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        try:
            consulta = current.strip()
            if not consulta or consulta.startswith(('http://', 'https://')):
                return []

            async def _buscar_db():
                try:
                    return await asyncio.wait_for(
                        asyncio.to_thread(buscar_canciones, consulta, 10),
                        timeout=1.2
                    )
                except Exception:
                    return []

            async def _buscar_ytm():
                try:
                    return await asyncio.wait_for(
                        asyncio.to_thread(ytmusic.search, consulta, filter="songs", limit=20),
                        timeout=1.5
                    )
                except Exception:
                    return []

            filas_db, resultados_yt = await asyncio.gather(_buscar_db(), _buscar_ytm())

            opciones = []
            urls_vistas = set()

            for fila in filas_db:
                nombre_db, artista_db, enlace_db = fila
                url_canonica = construir_url_youtube(enlace_db) or limpiar_entrada_enlace(enlace_db)
                if url_canonica and len(url_canonica) <= 100 and url_canonica not in urls_vistas:
                    urls_vistas.add(url_canonica)
                    texto_visual = f"💾 {nombre_db} - {artista_db}"
                    opciones.append(app_commands.Choice(name=texto_visual[:100], value=url_canonica))

            for res in resultados_yt:
                if len(opciones) >= 25:
                    break
                video_id_yt = res.get('videoId', '')
                url_yt = construir_url_youtube(video_id_yt)
                if url_yt and url_yt not in urls_vistas:
                    urls_vistas.add(url_yt)
                    artistas = res.get('artists') or [{'name': 'Desconocido'}]
                    texto_yt = f"🎵 {res.get('title', 'Canción')} - {artistas[0].get('name', 'Desconocido')}"
                    opciones.append(app_commands.Choice(name=texto_yt[:100], value=url_yt))

            return opciones[:25]
        except Exception:
            return []

    async def _cargar_playlist(self, interaction: discord.Interaction, enlace: str, al_principio: bool = False):
        canal_voz = interaction.user.voice.channel
        limpia = limpiar_entrada_enlace(enlace)
        guild_id = interaction.guild.id
        if guild_id not in self.colas:
            self.colas[guild_id] = []

        # Caso A: Playlist o Álbum de Spotify
        if any(dom in limpia.lower() for dom in ('open.spotify.com', 'play.spotify.com', 'spotify.link', 'spoti.fi')):
            datos_sp = await asyncio.to_thread(extraer_datos_spotify, limpia)
            if not datos_sp or datos_sp.get('tipo') not in ('playlist', 'album') or not datos_sp.get('canciones'):
                await interaction.followup.send("❌ No se pudo leer esa playlist o álbum de Spotify (asegúrate de que sea pública).")
                return

            nuevas = [
                {'url': None, 'busqueda': p['consulta'], 'titulo': p['titulo']}
                for p in datos_sp['canciones']
            ]
            if al_principio:
                self.colas[guild_id] = nuevas + self.colas[guild_id]
            else:
                self.colas[guild_id].extend(nuevas)

            vc = await self._conectar_voz_seguro(interaction, canal_voz)
            actualizar_info(cola_longitud=len(self.colas[guild_id]), en_voz=True)
            await interaction.followup.send(
                f"📚 ¡Éxito! Se han añadido **{len(nuevas)}** canciones de Spotify (**{datos_sp['titulo']}**) a la cola."
            )

            if vc and not vc.is_playing() and not vc.is_paused():
                await self.reproducir_siguiente(guild_id, vc, interaction.channel)
            return

        # Caso B: Playlist o Mix de YouTube
        url_pl = normalizar_url_playlist_yt(limpia)

        def extraer_pl():
            for usar_ck in ([True, False] if cookies_activas() else [False]):
                try:
                    opts = opciones_yt(usar_cookies=usar_ck, extract_flat='in_playlist', noplaylist=False, check_formats=False)
                    try:
                        with yt_dlp.YoutubeDL(opts) as ydl:
                            return ydl.extract_info(url_pl, download=False)
                    finally:
                        if usar_ck and cookies_activas():
                            sincronizar_cookies_disco()
                except Exception as e:
                    if usar_ck:
                        marcar_cookies_invalidas("fallo leyendo playlist")
                    else:
                        raise e
                finally:
                    gc.collect()

        info = await asyncio.wait_for(asyncio.to_thread(extraer_pl), timeout=25.0)
        if not info or 'entries' not in info:
            await interaction.followup.send("❌ Eso no parece ser una playlist válida o accesible.")
            return

        canciones_raw = [c for c in info['entries'] if c]
        nuevas = []
        for c in canciones_raw:
            url_item = (
                construir_url_youtube(c.get('url') or '')
                or construir_url_youtube(c.get('id') or '')
            )
            if not url_item and (c.get('url') or '').startswith(('http://', 'https://')):
                url_item = c['url']
            if url_item:
                nuevas.append({
                    'url': url_item,
                    'titulo': c.get('title') or 'Canción de la playlist'
                })

        if not nuevas:
            await interaction.followup.send("❌ La playlist está vacía o es privada.")
            return

        if al_principio:
            self.colas[guild_id] = nuevas + self.colas[guild_id]
        else:
            self.colas[guild_id].extend(nuevas)

        vc = await self._conectar_voz_seguro(interaction, canal_voz)
        actualizar_info(cola_longitud=len(self.colas[guild_id]), en_voz=True)
        await interaction.followup.send(f"📚 ¡Éxito! Se han añadido **{len(nuevas)}** canciones a la cola.")

        if vc and not vc.is_playing() and not vc.is_paused():
            await self.reproducir_siguiente(guild_id, vc, interaction.channel)

    async def _reproducir_o_encolar(self, interaction: discord.Interaction, cancion: str, al_principio: bool):
        """Lógica común de /play y /playnext optimizada en RAM y tiempos de respuesta."""
        await interaction.response.defer()
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.followup.send("❌ ¡Tienes que meterte en un canal de voz primero!")
            return

        canal_voz = interaction.user.voice.channel
        entrada_limpia = limpiar_entrada_enlace(cancion)
        t0 = time.monotonic()
        print(f"▶️ [/play] Solicitud de '{interaction.user}': {entrada_limpia!r} (RAM: {obtener_ram_mb()} MiB)", flush=True)

        try:
            es_spotify_lista = bool(
                any(d in entrada_limpia.lower() for d in ('open.spotify.com', 'play.spotify.com'))
                and any(seg in entrada_limpia.lower() for seg in ('/playlist/', '/album/'))
            )
            if es_url_playlist_pura_yt(entrada_limpia) or es_spotify_lista:
                await self._cargar_playlist(interaction, entrada_limpia, al_principio=al_principio)
                return

            # 1. Resolver y extraer el stream ANTES o junto con voz para responder siempre rápido
            url_reproducible, titulo_previo = await resolver_cancion(entrada_limpia)
            print(f"🔍 [/play] Enlace resuelto ({time.monotonic()-t0:.1f}s): {url_reproducible}", flush=True)

            info = await extraer_info(url_reproducible)
            titulo = titulo_previo or info.get('title', 'Canción desconocida')
            url_final_cola = construir_url_youtube(info.get('webpage_url') or '') or url_reproducible
            print(f"🎬 [/play] Stream extraído ({time.monotonic()-t0:.1f}s, RAM: {obtener_ram_mb()} MiB): {titulo}", flush=True)

            # 2. Conectar al canal de voz de forma segura (limpiando posibles sesiones fantasma)
            vc = await self._conectar_voz_seguro(interaction, canal_voz)

            guild_id = interaction.guild.id
            if guild_id not in self.colas:
                self.colas[guild_id] = []

            if vc.is_playing() or vc.is_paused():
                entrada = {'url': url_final_cola, 'titulo': titulo}
                if al_principio:
                    self.colas[guild_id].insert(0, entrada)
                    await interaction.followup.send(f"🚀 **Pase VIP:** Añadida a la cola para sonar **justo después** de la actual:\n**{titulo}**")
                else:
                    self.colas[guild_id].append(entrada)
                    await interaction.followup.send(f"📝 Añadida a la cola: **{titulo}** (Posición: {len(self.colas[guild_id])})")

                actualizar_info(cola_longitud=len(self.colas[guild_id]), en_voz=True)
            else:
                fuente_audio = crear_fuente_audio(info)
                vc.play(fuente_audio, after=self._al_terminar(guild_id, vc, interaction.channel, fuente=fuente_audio))
                actualizar_info(cancion=titulo, cola_longitud=len(self.colas.get(guild_id, [])), en_voz=True)
                await interaction.followup.send(embed=crear_embed(info, titulo, "💿 Poniendo temazo"), view=ReproductorView())
                print(f"✅ [/play] Reproduciendo '{titulo}' en {time.monotonic()-t0:.1f}s totales (RAM: {obtener_ram_mb()} MiB)", flush=True)

        except asyncio.TimeoutError:
            print("❌ [/play] Timeout conectando a voz o extrayendo audio.", flush=True)
            await interaction.followup.send(
                "⏱️ **Tiempo de espera agotado** al conectar al canal de voz o extraer el audio. "
                "Prueba de nuevo en unos segundos (verifica que el bot tenga permisos de **Conectar** y **Hablar** en ese canal)."
            )
        except Exception as e:
            error_msg = str(e).strip() or repr(e)
            print(f"❌ Error en play/playnext: {error_msg}", flush=True)
            es_bot_error = any(frase in error_msg.lower() for frase in [
                "confirm you're not a bot",
                "confirm you’re not a bot",
                "sign in to confirm",
                "not a bot",
                "too many requests"
            ])
            if es_bot_error:
                await interaction.followup.send(
                    "⚠️ **YouTube ha bloqueado temporalmente la IP del servidor.**\n"
                    "👉 Exporta `cookies.txt` desde una **ventana de incógnito** cerrada y actualízalo en Render."
                )
            else:
                await interaction.followup.send(f"❌ Ocurrió un error: {error_msg[:1800]}")

    @app_commands.command(name="play", description="Busca y reproduce música de YT Music, YouTube, Spotify o SoundCloud")
    @app_commands.autocomplete(cancion=sugerencias_canciones)
    async def play(self, interaction: discord.Interaction, cancion: str):
        await self._reproducir_o_encolar(interaction, cancion, al_principio=False)

    @app_commands.command(name="playnext", description="Pone una canción la primera de la cola (Pase VIP)")
    @app_commands.autocomplete(cancion=sugerencias_canciones)
    async def playnext(self, interaction: discord.Interaction, cancion: str):
        await self._reproducir_o_encolar(interaction, cancion, al_principio=True)

    @app_commands.command(name="queue", description="Muestra las próximas canciones en la lista de espera")
    async def queue(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id
        if guild_id not in self.colas or len(self.colas[guild_id]) == 0:
            await interaction.response.send_message("📭 La cola está vacía ahora mismo.")
            return

        lista = self.colas[guild_id]
        texto = "📋 **Lista de Reproducción Actual:**\n\n"
        for i, cancion in enumerate(lista[:15]):
            texto += f"**{i+1}.** {cancion['titulo']}\n"
        if len(lista) > 15:
            texto += f"\n*... y {len(lista) - 15} canciones más esperando.*"
        await interaction.response.send_message(texto)

    @app_commands.command(name="radio", description="Genera una radio aleatoria basada en YouTube Music")
    @app_commands.describe(criterios="Ej: Bad Bunny, Eladio Carrion")
    async def radio(self, interaction: discord.Interaction, criterios: str):
        await interaction.response.defer()
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.followup.send("❌ ¡Tienes que meterte en un canal de voz primero!")
            return

        canal_voz = interaction.user.voice.channel
        try:
            resultados = await asyncio.to_thread(ytmusic.search, criterios, filter="songs", limit=50)
            if not resultados:
                await interaction.followup.send("❌ No he encontrado canciones para esos artistas.")
                return

            random.shuffle(resultados)
            guild_id = interaction.guild.id
            if guild_id not in self.colas:
                self.colas[guild_id] = []

            palabras_prohibidas = ['live', 'en vivo', 'superbowl', 'super bowl', 'show', 'performance', 'concierto', 'concert', 'mix']
            canciones_filtradas = 0

            for res in resultados:
                titulo_cancion = res.get('title', '').lower()
                es_directo = any(palabra in titulo_cancion for palabra in palabras_prohibidas)
                duracion = res.get('duration_seconds') or 0
                es_muy_larga = duracion > 600

                url_video = construir_url_youtube(res.get('videoId') or '')
                if url_video and not es_directo and not es_muy_larga:
                    artistas = res.get('artists') or [{'name': 'Desconocido'}]
                    titulo = f"{res['title']} - {artistas[0]['name']}"
                    self.colas[guild_id].append({'url': url_video, 'titulo': titulo})
                    canciones_filtradas += 1

            vc = await self._conectar_voz_seguro(interaction, canal_voz)
            await interaction.followup.send(f"📻 **¡Modo Radio YT Activado!** He filtrado y añadido **{canciones_filtradas}** temazos basados en: *{criterios}*")

            if vc and not vc.is_playing() and not vc.is_paused():
                await self.reproducir_siguiente(guild_id, vc, interaction.channel)

        except Exception as e:
            error_msg = str(e).strip() or repr(e)
            print(f"Error en radio: {error_msg}", flush=True)
            await interaction.followup.send(f"❌ Ocurrió un error sintonizando la radio: {error_msg[:1800]}")

    @app_commands.command(name="playlist", description="Carga una lista de reproducción entera de YouTube o Spotify")
    @app_commands.describe(enlace="El enlace de la playlist o álbum de YouTube / Spotify")
    async def playlist(self, interaction: discord.Interaction, enlace: str):
        await interaction.response.defer()
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.followup.send("❌ ¡Tienes que meterte en un canal de voz primero!")
            return

        try:
            await self._cargar_playlist(interaction, enlace, al_principio=False)
        except Exception as e:
            error_msg = str(e).strip() or repr(e)
            print(f"Error en playlist: {error_msg}", flush=True)
            await interaction.followup.send(f"❌ Ocurrió un error leyendo la playlist: {error_msg[:1800]}")

    @app_commands.command(name="clear", description="Vacía toda la lista de canciones en espera")
    async def clear(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id
        if guild_id in self.colas and len(self.colas[guild_id]) > 0:
            cantidad = len(self.colas[guild_id])
            self.colas[guild_id].clear()
            actualizar_info(cola_longitud=0)
            await interaction.response.send_message(f"🗑️ Se han eliminado **{cantidad}** canciones de la cola. La canción actual seguirá sonando.")
        else:
            await interaction.response.send_message("📭 La cola ya está vacía.", ephemeral=True)

    @app_commands.command(name="stop", description="Detiene la música por completo sin salirse del canal")
    async def stop(self, interaction: discord.Interaction):
        vc = interaction.guild.voice_client
        guild_id = interaction.guild.id

        if vc and (vc.is_playing() or vc.is_paused()):
            if guild_id in self.colas:
                self.colas[guild_id].clear()
            vc.stop()
            actualizar_info(cancion=None, cola_longitud=0)
            await interaction.response.send_message("🛑 Música detenida por completo. La cola ha sido vaciada.")
        else:
            await interaction.response.send_message("❌ No estoy reproduciendo nada ahora mismo.", ephemeral=True)

    @app_commands.command(name="leave", description="Echa al bot del canal de voz")
    async def leave(self, interaction: discord.Interaction):
        vc = interaction.guild.voice_client
        if vc:
            guild_id = interaction.guild.id
            if guild_id in self.colas:
                self.colas[guild_id].clear()
            await vc.disconnect()
            actualizar_info(cancion=None, cola_longitud=0, en_voz=False)
            await interaction.response.send_message("👋 ¡Me piro, adiós!")
        else:
            await interaction.response.send_message("❌ No estoy en ningún canal de voz.")

    @tasks.loop(minutes=1.0)
    async def control_inactividad(self):
        for vc in list(self.bot.voice_clients):
            guild_id = vc.guild.id
            if vc.is_playing() or vc.is_paused():
                self.temporizadores[guild_id] = 0
            else:
                self.temporizadores[guild_id] = self.temporizadores.get(guild_id, 0) + 1
                if self.temporizadores[guild_id] >= 10:
                    try:
                        await vc.channel.send("💤 Llevo 10 minutos sin hacer nada. ¡Me salgo para ahorrar energía!")
                    except Exception:
                        pass
                    if guild_id in self.colas:
                        self.colas[guild_id].clear()
                    await vc.disconnect()
                    self.temporizadores[guild_id] = 0
                    actualizar_info(cancion=None, cola_longitud=0, en_voz=False)

    @tasks.loop(minutes=5.0)
    async def auto_keepalive_render(self):
        url_base = os.getenv("RENDER_EXTERNAL_URL") or os.getenv("APP_URL")
        if not url_base:
            return

        hay_audio_activo = any(vc.is_playing() or vc.is_paused() for vc in self.bot.voice_clients)
        if hay_audio_activo:
            def _ping():
                try:
                    url_ping = f"{url_base.rstrip('/')}/status"
                    req = urllib.request.Request(url_ping, headers={'User-Agent': 'RenderKeepAlive/1.0'})
                    with urllib.request.urlopen(req, timeout=5) as r:
                        r.read()
                except Exception as e:
                    print(f"⚠️ Error en ping keepalive de Render: {e}", flush=True)
            await asyncio.to_thread(_ping)

    @control_inactividad.before_loop
    async def antes_de_inactividad(self):
        await self.bot.wait_until_ready()

    @auto_keepalive_render.before_loop
    async def antes_de_keepalive(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Musica(bot))
