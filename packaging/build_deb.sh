#!/bin/sh
# かさね窓のDEBを作る：  sh packaging/build_deb.sh
set -e
cd "$(dirname "$0")/.."
VER=$(grep '^VERSION' kasanemado.py | cut -d'"' -f2)
B=build/kasanemado_${VER}_all
rm -rf "$B"
mkdir -p "$B/DEBIAN" "$B/usr/bin" "$B/usr/share/kasanemado" "$B/usr/share/applications" \
         "$B/usr/share/icons/hicolor/scalable/apps" "$B/usr/share/doc/kasanemado"
sed "s/^Version: .*/Version: ${VER}/" packaging/control > "$B/DEBIAN/control"
install -m644 kasanemado.py "$B/usr/share/kasanemado/"
install -m644 packaging/kasanemado.desktop "$B/usr/share/applications/"
install -m644 icon.svg "$B/usr/share/icons/hicolor/scalable/apps/kasanemado.svg"
install -m644 LICENSE "$B/usr/share/doc/kasanemado/copyright"
printf '#!/bin/sh\nexec python3 /usr/share/kasanemado/kasanemado.py "$@"\n' > "$B/usr/bin/kasanemado"
chmod 755 "$B/usr/bin/kasanemado"
dpkg-deb --root-owner-group --build "$B" "kasanemado_${VER}_all.deb"
echo "できました: kasanemado_${VER}_all.deb"
