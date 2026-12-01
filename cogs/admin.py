import discord
from discord.ext import commands
from discord import app_commands
import psycopg2
import yt_dlp
import asyncio
from utilidades_yt import opciones_yt, opciones_yt_fallback, construir_url_youtube, cookies_activas, marcar_cookies_invalidas
from db import registrar_cancion, inicializar_db

ADMIN_IDS = [
    1014250698612944976, 1140072371500363887, 472140234822516743,
    806948074287136820, 1345376311283159052, 1016855844312326194,
    825133272617975829, 1383012295600504966, 1118290829304406141,
    1135693655353610321, 956949020318785576, 797108474805878784,
    882671505056628776
]


def es_admin():
    def predicate(interaction: discord.Interaction):
        return interaction.user.id in ADMIN_IDS
    return app_commands.check(predicate)


class Admin(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        # Inicializamos y despertamos PostgreSQL en segundo plano sin bloquear el arranque del bot
        asyncio.create_task(asyncio.to_thread(inicializar_db))

    @app_commands.command(name="register", description="Registra una canción custom en la base de datos")
    @app_commands.describe(
        nombre="Ej: Columbia",
        artista="Ej: Quevedo",
        enlace="El enlace de YouTube (cualquier formato: web, móvil, music, youtu.be o shorts)"
    )
    @es_admin()
    async def register(self, interaction: discord.Interaction, nombre: str, artista: str, enlace: str):
        await interaction.response.defer(ephemeral=True)

        url_canonica = construir_url_youtube(enlace)
        if not url_canonica:
            await interaction.followup.send("❌ **Error:** El enlace no corresponde a un vídeo válido de YouTube.")
            return

        # Comprobamos que el vídeo existe usando la misma cascada resiliente del reproductor
        def comprobar():
            intentos = []
            if cookies_activas():
                intentos.append(opciones_yt(usar_cookies=True, simulate=True, check_formats=False))
            intentos.append(opciones_yt(usar_cookies=False, simulate=True, check_formats=False))
            intentos.append(opciones_yt_fallback(simulate=True, check_formats=False))

            ultimo_error = None
            for idx, opts in enumerate(intentos):
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        ydl.extract_info(url_canonica, download=False)
                        return
                except Exception as e:
                    ultimo_error = e
                    if idx == 0 and "page needs to be reloaded" in str(e).lower():
                        marcar_cookies_invalidas("error recarga de página")
            if ultimo_error:
                raise ultimo_error

        try:
            await asyncio.to_thread(comprobar)
        except Exception as e:
            print(f"Error comprobando enlace en /register ({url_canonica}): {e}")
            await interaction.followup.send("❌ **Error:** El enlace tiene formato válido, pero YouTube lo ha borrado, es privado o no está disponible.")
            return

        try:
            await asyncio.to_thread(registrar_cancion, url_canonica, nombre.strip(), artista.strip())
            await interaction.followup.send(f"✅ ¡Éxito! **{nombre.strip()}** de **{artista.strip()}** guardada en tu base de datos (`{url_canonica}`).")
        except psycopg2.IntegrityError:
            await interaction.followup.send("⚠️ Esa canción (vídeo de YouTube) ya estaba registrada en la base de datos.")
        except Exception as e:
            print(f"Error guardando canción: {e}")
            await interaction.followup.send(f"❌ Error al guardar en la base de datos: {e}")


async def setup(bot):
    await bot.add_cog(Admin(bot))
