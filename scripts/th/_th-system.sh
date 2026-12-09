#!/bin/bash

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

ROOT_DIR=$(realpath "$(dirname "$0")/../..")
cd "$ROOT_DIR"

# Function to display OS information
get_os_info() {
    if [ -f /etc/os-release ]; then
        # If available, use /etc/os-release file
        . /etc/os-release
        echo "Name: $NAME"
        echo "Version: $VERSION"
        echo "ID: $ID"
        echo "ID Like: $ID_LIKE"
    elif compgen -G "/etc/*-release" > /dev/null; then
        # If /etc/os-release is not available, use other available /etc/*-release file
        echo "OS Information from /etc/*-release:"
        cat /etc/*-release
    else
        # Print a message if unable to determine OS information
        echo "Cannot determine OS information."
    fi
}

# Function to display kernel information
get_kernel_info() {
    echo "Kernel Information:"
    uname -a | fold -w 88 -s
}

# Function to display CPU information
get_cpu_info() {
    echo "CPU Information:"
    lscpu | grep -E "^Architecture:|^CPU op-mode\(s\):|^CPU\(s\):|^Vendor ID:|^Model name:|^CPU max MHz:|^CPU min MHz:" \
           | sed 's/^[ \t]*//;s/[ \t]*$//'
}

# Function to display memory information
get_memory_info() {
    echo "Memory Information:"
    free -h
}

# Function to display storage information
get_disk_info() {
    echo "Storage Information:"
    df -h --total | awk 'END {print "Total: " $2 "\nUsed: " $3 "\nAvailable: " $4 "\nUsed%: " $5}'
}

# Prints the effective default ACL rights of user $2 on directory $1, or nothing when
# there is no entry named for that user. Matching "default:user:<name>:" on purpose:
# "default:user::" is the owner entry and says nothing about the TH user. getfacl adds
# "#effective:<rights>" when the mask restricts the entry, and that is what counts.
exchange_default_acl_rights() {
    local entry
    entry=$(getfacl -p "$1" 2>/dev/null | awk -v p="default:user:$2:" 'index($0,p)==1 {print; exit}')
    [ -n "$entry" ] || return 0
    if [[ "$entry" == *"#effective:"* ]]; then
        echo "${entry##*#effective:}"
    else
        entry=${entry#default:user:$2:}
        echo "${entry%%[[:space:]]*}"
    fi
}

# Function to display the exchange folder (files in/out of tests) status
get_exchange_info() {
    # Keep in sync with scripts/setup-exchange-folder.sh
    local dir="/var/th-exchange"
    local th_user="${SUDO_USER:-$USER}"
    echo "Exchange Folder:"
    if [ ! -d "$dir" ]; then
        echo "$dir not found. Run scripts/setup-exchange-folder.sh and restart the TH."
        return
    fi
    echo "Path: $dir (owner: $(stat -c '%U' "$dir"), mode: $(stat -c '%a' "$dir"))"
    if [ -w "$dir/in" ] && [ -w "$dir/out" ]; then
        echo "in/ and out/: writable by $USER"
    else
        echo "in/ and/or out/ missing or not writable by $USER. Run scripts/setup-exchange-folder.sh."
    fi
    if command -v getfacl > /dev/null 2>&1; then
        # Check in/ and out/ themselves: new sub-folders inherit from their parent only.
        local subdir rights
        for subdir in in out; do
            rights=$(exchange_default_acl_rights "$dir/$subdir" "$th_user")
            if [ "$rights" = "rwx" ]; then
                echo "Default ACL $subdir/: $th_user has rwx (files created by the SDK container stay manageable)"
            else
                echo "Default ACL $subdir/: $th_user has ${rights:-no entry}, expected rwx (run scripts/setup-exchange-folder.sh)"
            fi
        done
    else
        echo "Default ACL: cannot check, getfacl not found (install 'acl')"
    fi
    echo "Size: $(du -sh "$dir" 2>/dev/null | cut -f1)"
    if docker ps --format '{{.Names}}' 2>/dev/null | grep -q '^certification-tool-backend-1$'; then
        if docker exec certification-tool-backend-1 test -d "$dir" 2>/dev/null; then
            echo "Mounted in backend container: yes"
        else
            echo "Mounted in backend container: no (restart the TH with scripts/start.sh)"
        fi
    fi
}

# Call the functions to display the information
get_os_info
echo

get_kernel_info
echo

get_cpu_info
echo

get_memory_info
echo

get_disk_info
echo

get_exchange_info