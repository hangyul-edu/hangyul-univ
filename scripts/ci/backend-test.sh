#!/usr/bin/env bash
# Run the complete backend test suite inside the Docker "test" image (the production runtime image
# plus hash-locked test dependencies) against disposable PostgreSQL 16, Redis 7 and an S3-compatible
# endpoint (moto). Used by CI, by the git hooks and locally. Synthetic credentials only: the demo
# payment provider, console mail/SMS — nothing can reach a real provider.
#
#   scripts/ci/backend-test.sh [pytest args...]          builds the test image from the working tree
#   HG_TEST_IMAGE=<image> scripts/ci/backend-test.sh     uses an already built test image
#
# Exits non-zero when any test fails or errors. Prints exact counts from the JUnit report.
set -Eeuo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
img="${HG_TEST_IMAGE:-}"
if [[ -z "$img" ]]; then
  img="hangyul-univ-test:local"
  docker build -q -f "$root/server/Dockerfile" --target test -t "$img" "$root" >/dev/null
fi
id="hgut-$$-$RANDOM"; net="$id"; pg="$id-pg"; rd="$id-redis"; s3="$id-s3"
out="${HG_TEST_OUT:-$root/.test-results}"; mkdir -p "$out"; chmod 777 "$out"
cleanup() { docker rm -f "$pg" "$rd" "$s3" >/dev/null 2>&1 || true; docker network rm "$net" >/dev/null 2>&1 || true; }
trap cleanup EXIT

docker network create "$net" >/dev/null
docker run -d --name "$rd" --network "$net" redis:7.4-alpine >/dev/null
docker run -d --name "$pg" --network "$net" -e POSTGRES_USER=hangyul -e POSTGRES_PASSWORD=test-only \
  -e POSTGRES_DB=hangyul_univ_test postgres:16.16-alpine >/dev/null
docker run -d --name "$s3" --network "$net" --entrypoint python "$img" -m moto.server -H 0.0.0.0 -p 5000 >/dev/null
for _ in $(seq 60); do docker exec "$pg" pg_isready -U hangyul -q 2>/dev/null && break; sleep 1; done
for _ in $(seq 30); do docker exec "$s3" python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:5000/')" >/dev/null 2>&1 && break; sleep 1; done
docker exec "$s3" python -c "import boto3;boto3.client('s3',endpoint_url='http://127.0.0.1:5000',region_name='us-east-1',aws_access_key_id='test',aws_secret_access_key='test-only').create_bucket(Bucket='hg-test')"
sleep 2

set +e
docker run --rm --network "$net" -w /srv/server \
  -e HG_ENV=development -e HG_PAYMENT_PROVIDER=demo -e HG_TOSS_ENV=test -e HG_LIVE_PAYMENT_ENABLED=false \
  -e HG_DATABASE_URL="postgresql+psycopg://hangyul:test-only@$pg:5432/hangyul_univ_test" \
  -e HG_TEST_DATABASE_URL="postgresql+psycopg://hangyul:test-only@$pg:5432/hangyul_univ_test" \
  -e HG_REDIS_URL="redis://$rd:6379/5" -e HOME=/tmp \
  -e HG_TEST_S3_ENDPOINT="http://$s3:5000" -e HG_TEST_S3_ACCESS_KEY=test -e HG_TEST_S3_SECRET_KEY=test-only -e HG_TEST_S3_BUCKET=hg-test \
  --tmpfs /tmp --tmpfs /srv/server/var:uid=10001 -v "$out:/out" \
  "$img" python -m pytest -p no:cacheprovider -rs --junitxml=/out/junit.xml "$@" > "$out/console.txt" 2>&1
set -e
tail -n 25 "$out/console.txt" | grep -v WARNING || true
python3 - "$out/junit.xml" <<'PY'
import sys, xml.etree.ElementTree as ET
r = ET.parse(sys.argv[1]).getroot(); s = r if r.tag == "testsuite" else r.find("testsuite")
t, f, e, k = (int(s.get(x, 0)) for x in ("tests", "failures", "errors", "skipped"))
print(f"univ backend tests: {t} collected, {t - f - e - k} passed, {f} failed, {e} errors, {k} skipped")
for c in s.iter("testcase"):
    if c.find("failure") is not None or c.find("error") is not None:
        print(f"  FAILED {c.get('classname')}::{c.get('name')}")
sys.exit(1 if (f or e or t == 0) else 0)
PY
