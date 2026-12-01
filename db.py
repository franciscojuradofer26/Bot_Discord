import os
import threading
import psycopg2
from dotenv import load_dotenv

load_dotenv()

_conexion = None
_db_lock = threading.RLock()


def obtener_conexion():
    """Obtiene una conexión activa a PostgreSQL, reconectando automáticamente si es necesario."""
    global _conexion
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        return None

    if _conexion is not None and _conexion.closed == 0:
        try:
            with _conexion.cursor() as cur:
                cur.execute("SELECT 1;")
            return _conexion
        except Exception:
            try:
                _conexion.close()
            except Exception:
                pass
            _conexion = None

    try:
        _conexion = psycopg2.connect(db_url, connect_timeout=8)
        _conexion.autocommit = True
        return _conexion
    except Exception as e:
        print(f"⚠️ Error conectando a PostgreSQL: {e}", flush=True)
        _conexion = None
        return None


def inicializar_db():
    """Crea las tablas necesarias si no existen."""
    with _db_lock:
        conn = obtener_conexion()
        if not conn:
            return
        try:
            with conn.cursor() as cursor:
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS canciones (
                        enlace TEXT PRIMARY KEY,
                        nombre TEXT,
                        artista TEXT
                    )
                ''')
                cursor.execute('''
                    CREATE TABLE IF NOT EXISTS sesion_cookies (
                        id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
                        hash_semilla TEXT NOT NULL,
                        contenido TEXT NOT NULL,
                        rotadas BOOLEAN NOT NULL DEFAULT FALSE,
                        actualizado_en TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                ''')
        except Exception as e:
            print(f"⚠️ Error inicializando tablas en PostgreSQL: {e}", flush=True)


def buscar_canciones(termino: str, limite: int = 25):
    """Busca canciones registradas por nombre o artista."""
    with _db_lock:
        conn = obtener_conexion()
        if not conn:
            return []
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT nombre, artista, enlace FROM canciones WHERE nombre ILIKE %s OR artista ILIKE %s LIMIT %s",
                    (f"%{termino}%", f"%{termino}%", limite)
                )
                return cursor.fetchall()
        except Exception as e:
            print(f"⚠️ Error buscando canciones en BBDD: {e}", flush=True)
            return []


def registrar_cancion(enlace: str, nombre: str, artista: str):
    """Registra una canción custom en la base de datos."""
    with _db_lock:
        conn = obtener_conexion()
        if not conn:
            raise RuntimeError("No hay conexión con la base de datos PostgreSQL.")
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO canciones (enlace, nombre, artista) VALUES (%s, %s, %s)",
                (enlace, nombre, artista)
            )


def cargar_estado_cookies(hash_semilla: str) -> tuple[str | None, bool]:
    """Recupera las cookies refrescadas por yt-dlp para la semilla actual tras reinicios de Render."""
    if not hash_semilla:
        return None, False
    with _db_lock:
        conn = obtener_conexion()
        if not conn:
            return None, False
        try:
            inicializar_db()
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT contenido, rotadas FROM sesion_cookies WHERE id = 1 AND hash_semilla = %s",
                    (hash_semilla,)
                )
                fila = cursor.fetchone()
                if fila:
                    return fila[0], bool(fila[1])
        except Exception as e:
            print(f"⚠️ Aviso leyendo estado de cookies en BBDD: {e}", flush=True)
    return None, False


def guardar_estado_cookies(hash_semilla: str, contenido: str, rotadas: bool = False):
    """Persiste las cookies actualizadas (p. ej. __Secure-1PSIDTS) en PostgreSQL."""
    if not hash_semilla or not contenido:
        return
    with _db_lock:
        conn = obtener_conexion()
        if not conn:
            return
        try:
            inicializar_db()
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sesion_cookies (id, hash_semilla, contenido, rotadas, actualizado_en)
                    VALUES (1, %s, %s, %s, now())
                    ON CONFLICT (id) DO UPDATE SET
                        hash_semilla = EXCLUDED.hash_semilla,
                        contenido = EXCLUDED.contenido,
                        rotadas = EXCLUDED.rotadas,
                        actualizado_en = now()
                    """,
                    (hash_semilla, contenido, rotadas)
                )
        except Exception as e:
            print(f"⚠️ Aviso guardando estado de cookies en BBDD: {e}", flush=True)
