#!/usr/bin/env bash
# Construye la imagen del trabajador con el Motor indicado y la sube a ECR.
#
#   ./build_push.sh <Motor.zip | carpeta-del-motor> [etiqueta]
#
# La etiqueta por omisión es <huella del Motor>-w<huella del trabajador>: cambia si cambia el Motor
# o el código de esta carpeta, y el repositorio no deja reescribirla (etiquetas inmutables). Si ya
# existe, no se vuelve a subir. La etiqueta queda en ../infra/imagen.auto.tfvars; después:
#   cd ../infra && terraform apply
set -euo pipefail
cd "$(dirname "$0")"

ORIGEN="${1:?Indica el zip o la carpeta del Motor}"
# En Windows (Git Bash) «python3» suele ser el acceso directo de la Microsoft Store: se usa «py -3»
# y se quitan los fines de línea de Windows de lo que imprime.
python3() {
  if command python3 -c "" >/dev/null 2>&1; then command python3 "$@"; else py -3 "$@"; fi | tr -d '\r'
}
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
TRABAJADOR="$(python3 - <<'PY'
import hashlib
from pathlib import Path
h = hashlib.sha256()
archivos = [p for p in Path("auditor").rglob("*") if p.is_file() and "__pycache__" not in p.parts]
for p in sorted(archivos + [Path("Dockerfile"), Path("requirements.txt"), Path("parche_motor.py")]):
    h.update(p.as_posix().encode() + b"\0" + p.read_bytes().replace(b"\r\n", b"\n") + b"\0")
print(h.hexdigest()[:8])
PY
)"
ETIQUETA="${2:-$(echo "$HUELLA" | sed 's/sha256://')-w$TRABAJADOR}"
echo "Motor: $HUELLA · trabajador: $TRABAJADOR  →  imagen $REPO:$ETIQUETA"

if aws ecr describe-images --region "$REGION" --repository-name "${REPO#*/}" \
     --image-ids imageTag="$ETIQUETA" >/dev/null 2>&1; then
  echo "La imagen $ETIQUETA ya está publicada: no se vuelve a subir."
else
  aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "${REPO%%/*}"
  docker build --platform linux/amd64 -t "$REPO:$ETIQUETA" .
  docker push "$REPO:$ETIQUETA"
fi
rm -rf motor

echo "imagen_tag = \"$ETIQUETA\"" > ../infra/imagen.auto.tfvars
echo
echo "Listo. Etiqueta guardada en infra/imagen.auto.tfvars. Ahora: (cd ../infra && terraform apply)"
