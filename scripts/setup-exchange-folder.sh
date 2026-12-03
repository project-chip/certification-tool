#! /usr/bin/env bash
#
# Copyright (c) 2026 Project CHIP Authors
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

# Creates the exchange folder: a persistent folder with the same absolute path on the
# TH host, in the backend and in the SDK container, used to pass files in (in/) and
# out (out/) of the tests. Safe to run repeatedly (install and update both run it).
#
# Files created by the SDK container are owned by root. A default ACL for the TH user
# keeps everything created later (including sub-folders) manageable without sudo.

ROOT_DIR=$(realpath "$(dirname "$0")/..")
SCRIPT_DIR="$ROOT_DIR/scripts"

source "$SCRIPT_DIR/utils.sh"

# Keep in sync with EXCHANGE_PATH in backend/.../sdk_tests/support/sdk_container.py
EXCHANGE_DIR="/var/th-exchange"
TH_USER="${SUDO_USER:-$USER}"

print_start_of_script

print_script_step "Setting up the exchange folder: $EXCHANGE_DIR"

sudo mkdir -p "$EXCHANGE_DIR/in" "$EXCHANGE_DIR/out"
if [ $? -ne 0 ]; then
    printf "Unable to create $EXCHANGE_DIR\n"
    exit 1
fi

# Owner is the TH user (not root), so the folder is not left root-owned the way Docker
# would create it. Also fixes folders created earlier by Docker. Not recursive on
# purpose: existing content is not touched, the ACL below covers it.
sudo chown "$TH_USER" "$EXCHANGE_DIR" "$EXCHANGE_DIR/in" "$EXCHANGE_DIR/out"
sudo chmod 775 "$EXCHANGE_DIR" "$EXCHANGE_DIR/in" "$EXCHANGE_DIR/out"

if command -v setfacl > /dev/null 2>&1; then
    # Access ACL for what exists, default ACL for what the SDK container creates later.
    sudo setfacl -R -m "u:$TH_USER:rwx" "$EXCHANGE_DIR"
    sudo setfacl -R -d -m "u:$TH_USER:rwx" "$EXCHANGE_DIR"
    printf "ACL set: $TH_USER can manage everything created in $EXCHANGE_DIR\n"
else
    # Without ACLs, files created in the folder by the container (root) can be removed
    # by the TH user, but sub-folders created by the container can't.
    printf "WARNING: setfacl not found (install the 'acl' package).\n"
    printf "         Use 'sudo rm -rf' for sub-folders created by the SDK container in $EXCHANGE_DIR.\n"
fi

printf "Exchange folder ready: $EXCHANGE_DIR (in/, out/). The TH never deletes its content.\n"

print_end_of_script
