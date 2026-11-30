#!/usr/bin/env bash
# Si algún paso falla, el build se para y Render te avisa
set -e

# 1. Instalar las librerías de Python usando wheels precompilados (activa lazy-extractors en yt-dlp y ahorra ~90 MB de RAM)
pip install --no-cache-dir -U --pre -r requirements.txt

# 2. Asegurar permisos de ejecución para el binario FFmpeg de imageio-ffmpeg
python -c "import imageio_ffmpeg, os; p = imageio_ffmpeg.get_ffmpeg_exe(); os.chmod(p, 0o755); print('FFmpeg binario ejecutable:', p)"

# 3. Instalar Deno (motor JS ligero para descifrar firmas EJS bajo demanda)
echo "Instalando Deno..."
curl -fsSL https://deno.land/install.sh | DENO_INSTALL="$(pwd)/.deno" sh -s -- -y
chmod +x ./.deno/bin/deno 2>/dev/null || true
./.deno/bin/deno --version

# 4. Instalar proveedor CLI de Proof-of-Origin Tokens (sin demonio residente para ahorrar ~200 MB de RAM en Render Free)
echo "Instalando proveedor CLI PO Token (bgutil-pot)..."
mkdir -p ./.bgutil/plugin
curl -fsSL "https://github.com/jim60105/bgutil-ytdlp-pot-provider-rs/releases/latest/download/bgutil-pot-linux-x86_64" -o ./.bgutil/bgutil-pot
chmod +x ./.bgutil/bgutil-pot
curl -fsSL "https://github.com/jim60105/bgutil-ytdlp-pot-provider-rs/releases/latest/download/bgutil-ytdlp-pot-provider-rs.zip" -o ./.bgutil/plugin.zip
python -c "import zipfile; zipfile.ZipFile('./.bgutil/plugin.zip').extractall('./.bgutil/plugin')"
rm -f ./.bgutil/plugin.zip
./.bgutil/bgutil-pot --version

echo "Build completado correctamente."
