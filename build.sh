#!/usr/bin/env bash
# Si algún paso falla, el build se para y Render te avisa
set -e

# 1. Instalar las librerías base estables de Python
pip install --no-cache-dir -U -r requirements.txt

# 1b. Compilar yt-dlp desde la rama master de GitHub con lazy_extractors activados (~90 MiB menos de RAM)
echo "Compilando yt-dlp (master) con lazy_extractors..."
rm -rf /tmp/yt-dlp
git clone --depth 1 https://github.com/yt-dlp/yt-dlp.git /tmp/yt-dlp
python - << 'EOF'
p = '/tmp/yt-dlp/yt_dlp/extractor/youtube/_video.py'
t = open(p, encoding='utf-8').read()
old = "        # TODO: Remove the line below when player JS variant `tcl` support is solved\n        skipped.add('player_response')\n"
assert old in t, "No se encontro bloque skipped.add('player_response') esperado"
open(p, 'w', encoding='utf-8').write(t.replace(old, ''))
print("Parche _skipped_webpage_data aplicado correctamente.")
EOF
(cd /tmp/yt-dlp && python devscripts/make_lazy_extractors.py)
pip install --no-cache-dir --no-deps /tmp/yt-dlp
rm -rf /tmp/yt-dlp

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
