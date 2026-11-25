#!/bin/bash
# Builds ~/Applications/Video DL.app: a double-clickable launcher for app.py.
# Re-run after moving this folder. First run also sets up .venv.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
APP="${1:-$HOME/Applications/Video DL.app}"

[ -x "$DIR/.venv/bin/python" ] || { python3 -m venv "$DIR/.venv" && "$DIR/.venv/bin/pip" install -q pywebview; }

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Video DL</string>
  <key>CFBundleIdentifier</key><string>local.video-dl</string>
  <key>CFBundleExecutable</key><string>launch</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
EOF
# Finder-launched apps get a bare PATH; add Homebrew so yt-dlp/ffmpeg are found.
cat > "$APP/Contents/MacOS/launch" <<EOF
#!/bin/bash
export PATH="/opt/homebrew/bin:/usr/local/bin:\$PATH"
exec "$DIR/.venv/bin/python" "$DIR/app.py"
EOF
chmod +x "$APP/Contents/MacOS/launch"
echo "Built: $APP"
