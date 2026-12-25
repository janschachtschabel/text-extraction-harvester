#!/usr/bin/env bash
# Update a harvester from one image to another on the same volume:
#
#   upgrade_flow.sh OLD NEW           the database may change or not
#   upgrade_flow.sh OLD NEW changed   it has to, else this fails
#
# OLD gets a main admin, a second user, a worker and a source through the pages (http_flow.sh), with
# the forms of this checkout. NEW takes over the volume: all of that is still there. If NEW has
# changed the database, it has written a backup before, and OLD lives on from that one.
# The container and the volume go afterwards. Exit code 3: OLD itself does not start or does not
# know these forms, so nothing is said about NEW.
set -euo pipefail

old="$1" new="$2" expected="${3:-}"
stage=
here="$(cd "$(dirname "$0")" && pwd)"
name="harvester-upgrade-$$"
state="$(mktemp -d)"
hardened=(--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true
  --memory 1g --volume "$name:/data")

finish() {
  local code=$?
  if ((code)); then docker logs "$name" 2>&1 | tail -n 40 >&2 || true; fi
  docker container rm --force "$name" > /dev/null 2>&1 || true
  docker volume rm "$name" > /dev/null 2>&1 || true
  if ((code)) && [[ "$stage" == old ]]; then exit 3; fi
}
trap finish EXIT

fail() {
  echo "upgrade_flow: $*" >&2
  exit 1
}

start() {
  local probe="import urllib.request; urllib.request.urlopen('http://127.0.0.1:9090/ready', timeout=2)"
  docker run --detach --name "$name" "${hardened[@]}" --publish 127.0.0.1::8080 "$1" > /dev/null
  for _ in {1..120}; do
    if docker exec "$name" python -c "$probe" 2> /dev/null; then return; fi
    sleep 0.5
  done
  fail "$1 is not ready after 60 seconds"
}

remove() {
  docker stop --time 30 "$name" > /dev/null
  docker container rm "$name" > /dev/null
}

flow() {
  "$here/http_flow.sh" "$1" "http://$(docker port "$name" 8080/tcp | head -n 1)" "$state"
}

# The version of the database.
schema() {
  docker exec "$name" python -c "
import sqlite3
database = sqlite3.connect('file:/data/harvester.db?mode=ro', uri=True)
print(database.execute('SELECT version_num FROM alembic_version').fetchone()[0])"
}

docker volume create "$name" > /dev/null
stage=old
start "$old"
flow first
before="$(schema)"
remove
stage=new

start "$new"
flow again
after="$(schema)"
backups="$(docker exec "$name" sh -c 'ls /data/backups/before-update-*.tar.gz 2> /dev/null || true')"
remove

if [[ "$after" == "$before" ]]; then
  [[ "$expected" != changed ]] || fail "the database stays at $before, so no backup was tried"
  [[ -z "$backups" ]] || fail "a backup although the database stayed at $before: $backups"
  echo "upgrade_flow: $old to $new ok, the database stays at $before"
  exit
fi
[[ -n "$backups" ]] || fail "no backup before the database went from $before to $after"
[[ "$backups" != *$'\n'* ]] || fail "more than one backup: $backups"
docker run --rm "${hardened[@]}" "$old" harvester-admin restore "$backups" > /dev/null
start "$old"
flow again
[[ "$(schema)" == "$before" ]] || fail "the backup is not from before the update"
echo "upgrade_flow: $old to $new and back ok, the database went from $before to $after"
