#! /usr/bin/env bash

 #
 # Copyright (c) 2023 Project CHIP Authors
 #
 # Licensed under the Apache License, Version 2.0 (the "License");
 # you may not use this file except in compliance with the License.
 # You may obtain a copy of the License at
 #
 # http://www.apache.org/licenses/LICENSE-2.0
 #
 # Unless required by applicable law or agreed to in writing, software
 # distributed under the License is distributed on an "AS IS" BASIS,
 # WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 # See the License for the specific language governing permissions and
 # limitations under the License.
ROOT_DIR=$(realpath "$(dirname "$0")/..")

## SET BACKEND PATH ENV
KEY="BACKEND_FILEPATH_ON_HOST"
VALUE=$(readlink -f "$ROOT_DIR/backend")
export "$KEY=$VALUE"

cd "$ROOT_DIR"

# Exit in case of error
set -e

# For the colored print_error/print_warning helpers used below.
source "$ROOT_DIR/scripts/version-check/version-lib.sh"

# Ensure .env exists
./scripts/install-default-env.sh

# Make the current branch available to the backend container, so it can
# keep re-checking the version policy for as long as the Test Harness stays
# up (see scripts/version-check/backend-version-watchdog.sh), not just at
# startup.
export TH_CURRENT_BRANCH=$(detect_current_branch "$ROOT_DIR")

# Check the current branch against the published version policy (minimum
# supported version / denylisted versions). This must not block startup on
# network failures (e.g. restrictive firewalls), only on an explicit policy
# violation.
if ! ./scripts/version-check/check-th-version.sh; then
    print_error "### Exit with Error ###"
    print_error "    This Test Harness version is not allowed to run. Attempting to stop any Test Harness containers that may already be running."
    ./scripts/stop.sh
    exit 1
fi

# Dev override files
BACKEND_COMPOSE_DEV="-f docker-compose.override-backend-dev.yml"
FRONTEND_COMPOSE_DEV="-f docker-compose.override-frontend-dev.yml"

# Wi-Fi override file, applied only if the host has wpa_supplicant (see below)
BACKEND_COMPOSE_WIFI="-f docker-compose.override-backend-wifi.yml"
WPA_SUPPLICANT_HOST_PATH="/var/run/wpa_supplicant"

# Exchange folder override file, applied only if the folder exists (see below)
BACKEND_COMPOSE_EXCHANGE="-f docker-compose.override-backend-exchange.yml"
EXCHANGE_HOST_PATH="/var/th-exchange"

DATE_STR=$(date +"%F-%H-%M-%S")

BACKEND_LOGFILE_PATH="logs/backend_service_start_$DATE_STR.log"
FRONTEND_LOGFILE_PATH="logs/frontend_service_start_$DATE_STR.log"

print_start_container() {
    echo "################################################################################" >> "$1" 2>&1
    echo "start.sh: Starting..." >> "$1" 2>&1
    echo "################################################################################" >> "$1" 2>&1
}

# Parse args for which docker compose overrides to use
BACKEND_COMPOSE=""
FRONTEND_COMPOSE=""
BACKEND_DEV=false
FRONTEND_DEV=false
for arg in "$@"
do
    case $arg in
        -b|--backend-dev)
        BACKEND_DEV=true
        BACKEND_COMPOSE=$BACKEND_COMPOSE_DEV
        shift # Remove --backend from processing
        ;;
        -f|--frontend-dev)
        FRONTEND_DEV=true
        FRONTEND_COMPOSE=$FRONTEND_COMPOSE_DEV
        shift # Remove --frontend from processing
        ;;
        *)
        OTHER_ARGUMENTS+=("$1")
        shift # Remove generic argument from processing
        ;;
    esac
done

# Give the backend access to the host's wpa_supplicant control socket (used by
# the CNET Wi-Fi test cases) only on hosts that have it. A plain bind mount of a
# missing path would fail (e.g. Docker Desktop on macOS) or make Docker create an
# empty directory on the host, which would defeat the is_dir() check the backend
# uses to decide whether to mount it into the SDK container.
if [ -d "$WPA_SUPPLICANT_HOST_PATH" ]; then
    BACKEND_COMPOSE="$BACKEND_COMPOSE $BACKEND_COMPOSE_WIFI"
fi

# Same reasoning for the exchange folder: it is created by
# scripts/setup-exchange-folder.sh (install/update) with the right owner, so only
# mount it when it exists instead of letting Docker create it as root.
if [ -d "$EXCHANGE_HOST_PATH" ]; then
    BACKEND_COMPOSE="$BACKEND_COMPOSE $BACKEND_COMPOSE_EXCHANGE"
else
    echo "NOTE: $EXCHANGE_HOST_PATH not found, so tests can't pass files in/out through it."
    echo "      Run ./scripts/setup-exchange-folder.sh to create it."
fi

# Do not exit in case of error
set +e

echo "*** Starting 'db' and 'proxy' docker containers"
docker compose -f docker-compose.yml up db proxy --detach --pull never
if [ $? -ne 0 ]; then
    echo "### Exit with Error ###"
    echo "    Unable to start containers."
    echo "    You can also pull the images manually using this command: $ 'docker compose -f docker-compose.yml pull db proxy'"
    exit 1
fi

echo "*** Starting 'backend' docker container"
docker compose -f docker-compose.yml $BACKEND_COMPOSE up backend --detach --no-build --pull never
if [ $? -ne 0 ]; then
    echo "### Exit with Error ###"
    echo "    Unable to start backend container."
    echo "    Check if the tag is correct in the docker compose file."
    echo "    You can also build the image manually using this command: $ './backend/scripts/build-docker-image.sh'"
    exit 1
fi

echo "*** Starting 'frontend' docker container"
docker compose -f docker-compose.yml $FRONTEND_COMPOSE up frontend --detach --no-build --pull never
if [ $? -ne 0 ]; then
    echo "### Exit with Error ###"
    echo "    Unable to start frontend container."
    echo "    Check if the tag is correct in the docker compose file."
    echo "    You can also build the image manually using this command: $ './frontend/scripts/build-docker-image.sh'"
    exit 1
fi

print_start_container "$FRONTEND_LOGFILE_PATH"

if [ "$FRONTEND_DEV" = true ] ; then
    echo "!!!! Matter TH frontend started in development mode."
    echo "!!!! Manually start frontend by connecting to the frontend container"
else
    echo -n "Waiting for frontend to start"
    CHECK_FRONTEND_SERVICE="docker compose exec frontend curl --fail -s --output /dev/null http://localhost:4200"
    until $CHECK_FRONTEND_SERVICE >> "$FRONTEND_LOGFILE_PATH" 2>&1
    do
        echo -n "."
        sleep 5
    done
    echo " done"
fi

print_start_container "$BACKEND_LOGFILE_PATH"

if [ "$BACKEND_DEV" = true ] ; then
    echo "!!!! Matter TH backend started in development mode."
    echo "!!!! Manually start backend by connecting to the backend container"
else
    echo -n "Waiting for backend to start"
    CHECK_BACKEND_SERVICE="docker compose exec backend curl --fail -s --output /dev/null http://localhost/docs"
    until $CHECK_BACKEND_SERVICE >> "$BACKEND_LOGFILE_PATH" 2>&1
    do
        echo -n "."
        sleep 5
    done

    # The check above only confirms the backend app itself is serving
    # requests inside its own container. Traefik (the 'proxy' service) only
    # routes to the backend once Docker reports its healthcheck as healthy,
    # so wait for the backend to also be reachable through the proxy before
    # declaring startup complete - otherwise callers (e.g. th-cli) can hit
    # Traefik's "no healthy backend" 404 in the gap between the two.
    echo -n " waiting for proxy to route to backend"
    # Traefik routes by Host header (docker-compose.yml's Host(`${DOMAIN}`) rule),
    # not just by reaching the port, so this must send the configured DOMAIN -
    # otherwise a non-default DOMAIN in .env would make this check fail forever.
    DOMAIN=$(grep -E '^DOMAIN=' .env 2>/dev/null | tail -1 | cut -d'=' -f2-)
    DOMAIN=${DOMAIN:-localhost}
    CHECK_BACKEND_VIA_PROXY=(curl --fail -s -H "Host: $DOMAIN" --output /dev/null "http://localhost/docs")
    PROXY_READY_TIMEOUT=300
    PROXY_READY_ELAPSED=0
    until "${CHECK_BACKEND_VIA_PROXY[@]}" >> "$BACKEND_LOGFILE_PATH" 2>&1
    do
        if [ "$PROXY_READY_ELAPSED" -ge "$PROXY_READY_TIMEOUT" ]; then
            echo
            echo "### Exit with Error ###"
            echo "    Timed out after ${PROXY_READY_TIMEOUT}s waiting for the proxy to route to the backend (Host: $DOMAIN)."
            echo "    See $BACKEND_LOGFILE_PATH for details."
            exit 1
        fi
        echo -n "."
        sleep 5
        PROXY_READY_ELAPSED=$((PROXY_READY_ELAPSED + 5))
    done
    echo " done"
fi

echo "Backend startup process completed" >> "$BACKEND_LOGFILE_PATH" 2>&1
docker compose logs backend >> "$BACKEND_LOGFILE_PATH" 2>&1

echo "Frontend startup process completed" >> "$FRONTEND_LOGFILE_PATH" 2>&1
docker compose logs frontend >> "$FRONTEND_LOGFILE_PATH" 2>&1

echo "Script 'start.sh' completed successfully"
