#!/usr/bin/env bash
# Install the published harvester as the guide says, on a machine that has nothing but Docker:
#
#   clean_machine.sh            the commands of docs/user-guide/en/install.md in an empty folder; then
#                               the same with a domain, behind a Traefik, and with the port closed
#   clean_machine.sh commands   only print the commands
#
# For a machine that is thrown away: it needs the ports 8090 and 18443, and removes what it installed.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
guide="$here/../../docs/user-guide/en/install.md"
domain="harvester.test"
proxy="clean-machine-traefik"
proxy_port=18443  # on some machines of GitHub 443 is in use
state="$(mktemp -d)"

fail() {
  echo "clean_machine: $*" >&2
  exit 1
}

commands() {
  sed -n '/^## Install on another server$/,/^## Settings$/p' "$guide" \
    | sed -n '/^```bash$/,/^```$/{/^```/!p}'
}

# Leaves the shell in the folder of the project.
install_as_the_guide_says() {
  mkdir "$1"
  cd "$1"
  bash -euxo pipefail -c "$(commands)"
  cd text-extraction-harvester
}

finish() {
  local code=$?
  if ((code)); then
    docker compose logs --tail 40 >&2 || true
    docker logs --tail 40 "$proxy" >&2 || true
  fi
  docker compose down --volumes > /dev/null 2>&1 || true
  docker container rm --force "$proxy" > /dev/null 2>&1 || true
}

if [[ "${1:-}" == commands ]]; then
  commands
  exit
fi
[[ -n "$(commands)" ]] || fail "the guide has no commands"
if docker volume inspect text-extraction-harvester_data > /dev/null 2>&1; then
  fail "a harvester is installed here, and this would delete its data"
fi
trap finish EXIT
# Any address of this machine but 127.0.0.1, for the way in from outside.
outside="http://$(hostname -I | cut -d ' ' -f 1):8090"

# A server that is busy for a moment is no fault of the guide.
mkdir "$state/patient"
echo "retry = 5" > "$state/patient/.curlrc"
export CURL_HOME="$state/patient"

# 1. Without a variable
install_as_the_guide_says "$state/plain"
curl --silent --show-error --fail --noproxy '*' --max-time 10 --output /dev/null "$outside/setup" \
  || fail "$outside is not open"
mkdir "$state/plain-pages"
"$here/http_flow.sh" first http://127.0.0.1:8090 "$state/plain-pages"
docker compose down --volumes

# 2. With a domain. The name leads here, and the certificate is one that curl then trusts.
mkdir "$state/tls"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=$domain" \
  -addext "subjectAltName=DNS:$domain" -keyout "$state/tls/key.pem" -out "$state/tls/cert.pem" 2> /dev/null
cat > "$state/tls/tls.yml" << END
tls:
  stores:
    default:
      defaultCertificate:
        certFile: /tls/cert.pem
        keyFile: /tls/key.pem
END
cat > "$state/tls/.curlrc" << END
connect-to = "$domain:443:127.0.0.1:$proxy_port"
cacert = "$state/tls/cert.pem"
END
# As on a Hostinger VPS: in the network of the machine, and only for what asks for it.
docker run --detach --name "$proxy" --network host \
  --volume /var/run/docker.sock:/var/run/docker.sock:ro --volume "$state/tls:/tls:ro" \
  traefik:v3.7 --providers.docker=true --providers.docker.exposedbydefault=false \
  --providers.file.filename=/tls/tls.yml --entrypoints.websecure.address=":$proxy_port" > /dev/null

install_as_the_guide_says "$state/domain"
sed -i -e "s/^DOMAIN=.*/DOMAIN=$domain/" -e "s/^HARVESTER_PORT=.*/HARVESTER_PORT=127.0.0.1:8090/" .env
docker compose up -d --wait
export CURL_HOME="$state/tls"
for _ in {1..60}; do
  if curl --silent --fail --noproxy '*' --max-time 5 --output /dev/null "https://$domain/setup"; then break; fi
  sleep 1
done
mkdir "$state/domain-pages"
"$here/http_flow.sh" first "https://$domain" "$state/domain-pages"

# In the file of curl: domain, subdomains, path, secure, end, name, value.
secure="$(awk '$6 == "harvester_session" { print $4 }' "$state/domain-pages/first-admin.cookies")"
[[ "$secure" == TRUE ]] || fail "the cookie of the session is not Secure"
curl --silent --fail --noproxy '*' --max-time 10 --output /dev/null http://127.0.0.1:8090/login \
  || fail "the port does not answer on the machine itself"
if curl --silent --noproxy '*' --max-time 10 --output /dev/null "$outside/login"; then
  fail "$outside is still open"
fi
echo "clean_machine: ok"
