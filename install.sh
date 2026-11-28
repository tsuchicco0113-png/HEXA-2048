#!/bin/sh
# HEXA 2048 installer for CardputerZero
# 使い方: cd ~/hexa2048 && sh install.sh   (sudo は付けずに実行)
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
U=$(id -un)
if [ "$U" = "root" ]; then
  echo "sudo を付けずに実行してください (sh install.sh)"; exit 1
fi
APPL=/usr/share/APPLaunch

echo "== packages"
sudo apt-get install -y python3-pil python3-numpy >/dev/null

echo "== files"
chmod +x "$DIR/hexa2048.py" "$DIR/hexa2048"
sudo ln -sf "$DIR/hexa2048" /usr/local/bin/hexa2048

echo "== 日本語フォント"
if ! python3 "$DIR/hexa2048.py" --check-font; then
  echo "   字がそろったフォントが無いので fonts-noto-cjk を入れます"
  sudo apt-get install -y fonts-noto-cjk >/dev/null
fi
[ -f /usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf ] || sudo apt-get install -y fonts-dejavu-core >/dev/null || true

echo "== permissions"
NEED_REBOOT=0
for g in video input; do
  if getent group "$g" >/dev/null && ! id -nG "$U" | tr ' ' '\n' | grep -qx "$g"; then
    sudo usermod -aG "$g" "$U"
    NEED_REBOOT=1
  fi
done

if [ -d "$APPL/applications" ]; then
  echo "== launcher (APPLaunch)"
  REF="$APPL/share/images/camera1.png"
  [ -f "$REF" ] || REF=64
  python3 "$DIR/make_icon.py" /tmp/hexa2048.png "$REF"
  sudo install -m 644 /tmp/hexa2048.png "$APPL/share/images/hexa2048.png"
  if [ ! -f "$APPL/applications/hexa2048.desktop" ]; then NEED_REBOOT=1; fi
  sudo tee "$APPL/applications/hexa2048.desktop" >/dev/null <<DESK
[Desktop Entry]
Type=Application
Name=HEXA 2048
Comment=2048 puzzle, tilt to slide
Exec=/usr/local/bin/hexa2048
Icon=share/images/hexa2048.png
Terminal=false
Categories=Game;
StartupNotify=false
DESK
fi

echo "== done"
/usr/local/bin/hexa2048 --probe || true
if [ "$NEED_REBOOT" = 1 ]; then
  echo ""
  echo "*** アイコン追加と権限の反映のため、再起動してください: sudo reboot"
fi
