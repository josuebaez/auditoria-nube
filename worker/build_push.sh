#!/usr/bin/env bash
# Construye la imagen del trabajador con el Motor indicado y la sube a ECR.
#
#   ./build_push.sh <Motor.zip | carpeta-del-motor> [etiqueta]
#
# La etiqueta por omisión es la huella del Motor (así la imagen y el paquete
# que sube la oficina se reconocen). Después:
#   cd ../infra && terraform apply -var imagen_tag=<etiqueta>
set -euo pipefail
cd "$(dirname "$0")"

ORIGEN="${1:?Indica el zip o la carpeta del Motor}"
REPO="$(cd ../infra && terraform output -raw ecr_repositorio)"
REGION="$(cd ../infra && terraform output -json config_oficina | python3 -c 'import json,sys;print(json.load(sys.stdin)["region"])')"

rm -rf motor _tmp_motor && mkdir -p _tmp_motor
if [[ -d "$ORIGEN" ]]; then
  cp -R "$ORIGEN" motor
else
  unzip -q "$ORIGEN" -d _tmp_motor
  # El paquete del 8-oct trae un tar.gz dentro (motor-limpio/motor)
  TGZ="$(find _tmp_motor -name '*.tar.gz' -not -path '*__MACOSX*' | head -1 || true)"
  [[ -n "$TGZ" ]] && tar -xzf "$TGZ" -C _tmp_motor
  CLI="$(find _tmp_motor -name cli.py -path '*motor*' -not -path '*__MACOSX*' | head -1)"
  [[ -z "$CLI" ]] && { echo "No encontré cli.py del Motor en $ORIGEN"; exit 1; }
  cp -R "$(dirname "$CLI")" motor
fi
find motor -name '__MACOSX' -prune -exec rm -rf {} + ; find motor -name '._*' -delete
rm -rf _tmp_motor

HUELLA="$(python3 auditor/huella.py motor)"
ETIQUETA="${2:-$(echo "$HUELLA" | sed 's/sha256://')}"
echo "Motor: $HUELLA  →  imagen $REPO:$ETIQUETA"

aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "${REPO%%/*}"
docker build --platform linux/amd64 -t "$REPO:$ETIQUETA" .
docker push "$REPO:$ETIQUETA"
rm -rf motor

echo
echo "Listo. Ahora: (cd ../infra && terraform apply -var imagen_tag=$ETIQUETA)"
