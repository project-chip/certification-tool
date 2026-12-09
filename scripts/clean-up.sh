#! /usr/bin/env bash
#
# Copyright (c) 2024 Project CHIP Authors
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

ROOT_DIR=$(realpath $(dirname "$0")/..)
SCRIPT_DIR="$ROOT_DIR/scripts"

# Keep in sync with scripts/setup-exchange-folder.sh
EXCHANGE_DIR="/var/th-exchange"

# Add utility operations to this script
source "$SCRIPT_DIR/utils.sh"

# Exit in case of error
set -e

clean_up_environment() {
    rm -rf $HOME/apps
    rm -rf $HOME/.cache/pypoetry

    # Empty (not remove) the exchange folder; sudo because the SDK container creates
    # files as root. The TH never deletes this content any other way.
    if [ -d "$EXCHANGE_DIR" ]; then
        print_script_step "Emptying the exchange folder $EXCHANGE_DIR"
        sudo find "$EXCHANGE_DIR/in" "$EXCHANGE_DIR/out" -mindepth 1 -delete \
            || echo "WARNING: could not empty $EXCHANGE_DIR, continuing."
    fi

    print_script_step "Resetting Database"
    if [ -z "$(docker ps -q -f name=^certification-tool-backend-1$)" ]; then
        # docker compose needs a .env file to read (see stop.sh)
        "$ROOT_DIR/scripts/install-default-env.sh"
        docker compose -f "$ROOT_DIR/docker-compose.yml" -f "$ROOT_DIR/docker-compose.override-backend-dev.yml" up db backend --detach --no-build --pull never
    fi
    docker exec certification-tool-backend-1 bash -c "./prestart.sh ; poetry install ; ./scripts/reset_db.py"

    print_script_step "Stopping all docker containers"
    $ROOT_DIR/scripts/stop.sh

    print_script_step "Cleaning All Images"
    docker network prune -f
    docker system prune -af --volumes
}

print_start_of_script

echo
echo "This operation will erase all the data from the database, delete"
echo "$HOME/apps and $HOME/.cache/pypoetry, empty the content of $EXCHANGE_DIR/in"
echo "and $EXCHANGE_DIR/out (provider logs, binaries and other files you keep there),"
echo "and run 'docker system prune -af --volumes'."
echo "The Docker prune affects the whole machine, not just the Test-Harness, and removes:"
echo "  - all stopped containers"
echo "  - all images not used by a running container"
echo "  - all unused networks"
echo "  - all unused anonymous volumes"
echo "  - all build cache"
read -p "Are you sure you want to clean up the Test-Harness environment? [y/N] " -n 1 -r
echo

if [[ $REPLY =~ ^[Yy]$ ]]; then
    clean_up_environment
else
    echo
    echo "Cancelling..."
fi

print_end_of_script
