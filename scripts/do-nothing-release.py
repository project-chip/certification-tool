#!/usr/bin/env python3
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
"""
Do-nothing script for a Test Harness event/final release.

Walks through each step of the release, printing the instructions and the
exact commands to run, then waits for the operator to confirm the step is done.
Nothing is executed. Values entered along the way are saved to a state file so
the checklist can be resumed with --resume (or jumped with --step N).

Usage:
    ./scripts/do-nothing-release.py
    ./scripts/do-nothing-release.py --resume
    ./scripts/do-nothing-release.py --step 7
    ./scripts/do-nothing-release.py --list
"""

import argparse
import datetime
import json
import sys
import textwrap
from pathlib import Path

STATE_FILE = Path.home() / ".th-release-state.json"

TH_REPO = "project-chip/certification-tool"
SDK_REPO = "project-chip/connectedhomeip"
SLACK_CHANNEL = "#matter-csg-thd"
CERT_BINS_IMAGE = "connectedhomeip/chip-cert-bins"
CERT_BINS_WORKFLOW = "sdk-bin.yaml"
BACKEND_IMAGE = "ghcr.io/project-chip/csa-certification-tool-backend"
FRONTEND_IMAGE = "ghcr.io/project-chip/csa-certification-tool-frontend"
USER_GUIDE = "docs/Matter_TH_User_Guide/Matter_TH_User_Guide.adoc"
BACKEND_CONFIG = "test_collections/matter/config.py"


# ---------------------------------------------------------------------------
# Terminal helpers
# ---------------------------------------------------------------------------

BOLD = "\033[1m"
CYAN = "\033[36m"
YELLOW = "\033[33m"
RESET = "\033[0m"
if not sys.stdout.isatty():
    BOLD = CYAN = YELLOW = RESET = ""


def say(text: str) -> None:
    print(textwrap.dedent(text).strip("\n"))
    print()


def cmd(text: str) -> None:
    for line in textwrap.dedent(text).strip("\n").splitlines():
        print(f"    {CYAN}{line}{RESET}")
    print()


def note(text: str) -> None:
    print(f"{YELLOW}NOTE:{RESET} {textwrap.dedent(text).strip()}")
    print()


def ask(state: dict, key: str, prompt: str, default: str = "") -> str:
    """Prompts for a value, offering the saved (or given) value as the default."""
    current = state.get(key) or default
    suffix = f" [{current}]" if current else ""
    while True:
        value = input(f"{prompt}{suffix}: ").strip() or current
        if value:
            state[key] = value
            save_state(state)
            return value


def wait_done() -> None:
    while True:
        answer = input(f"{BOLD}Done? [y = next step / q = quit]{RESET} ").strip().lower()
        if answer in ("y", "yes"):
            print()
            return
        if answer in ("q", "quit"):
            print(f"Progress saved to {STATE_FILE}. Resume with --resume.")
            sys.exit(0)


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2))


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def short(sha: str) -> str:
    return sha[:7]


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


def step_release_info(s: dict) -> None:
    """Collect release identifiers"""
    say(
        """
        Enter the identifiers for this release. They are reused by later steps.
        Branch naming follows previous final releases, e.g. v2.15+spring2026
        (no '-betaN' for a final release).
        """
    )
    ask(s, "th_version", "TH release version (e.g. v2.17+spring2027)")
    ask(s, "prev_th_version", "Previous TH release branch, for changelogs (e.g. v2.16-beta3+winter2026)")
    ask(s, "matter_version", "Matter version (e.g. 1.7)")
    ask(s, "sdk_branch", "SDK release branch in connectedhomeip (e.g. v1.7-branch)")
    say(
        """
        Branches the release is built from. The main repo's release branch is
        cut from the latest beta branch, not main. backend and cli ship from
        their develop branches; frontend ships from main.
        """
    )
    ask(s, "beta_branch", "Main repo beta branch to base the release on (e.g. v2.17-beta1+spring2027)")
    ask(s, "backend_branch", "backend branch to ship from (e.g. v2.17-develop)")
    ask(s, "cli_branch", "cli branch to ship from (e.g. v2.17-cli-develop)")


def step_prereqs(s: dict) -> None:
    """Check access and credentials"""
    say(
        f"""
        Make sure you have:

          1. Permission to run workflows on {SDK_REPO} (needed to dispatch the
             '{CERT_BINS_WORKFLOW}' workflow that builds and publishes
             {CERT_BINS_IMAGE}). If you don't have it, line up someone who does.
          2. Write access to {TH_REPO} and its backend/frontend/cli
             submodule repos (to merge PRs and push the release branch).
          3. An x86_64 machine with docker for generating the user guide PDF
             (the asciidoctor image is not multi-arch).
          4. Access to post in {SLACK_CHANNEL}.

        Check that the gh CLI is authenticated:
        """
    )
    cmd("gh auth status")


def step_wait_for_prs(s: dict) -> None:
    """Wait for the pending SDK PRs to land"""
    say(
        f"""
        Kishok usually posts the list of PRs that must land on
        {SDK_REPO}@{s['sdk_branch']} before the build. Confirm that every PR on
        that list has merged. No tag is needed; the build uses the tip of the
        branch.
        """
    )
    cmd(f"gh pr list -R {SDK_REPO} --base {s['sdk_branch']} --state open")


def step_pick_sha(s: dict) -> None:
    """Record the SDK SHA (tip of the SDK release branch)"""
    say("Get the current tip-of-tree commit of the SDK release branch:")
    cmd(f"git ls-remote https://github.com/{SDK_REPO} refs/heads/{s['sdk_branch']}")
    ask(s, "sdk_sha", "Full 40-char SDK SHA")


def step_announce_build(s: dict) -> None:
    """Post the 'starting build' message in Slack"""
    say(
        f"""
        Post in {SLACK_CHANNEL} before starting the build, so people can confirm
        or flag pending PRs. Suggested message:
        """
    )
    cmd(
        f"""
        Hi all, we're about to start the build of the chip-cert-bins image for
        the Matter {s['matter_version']} Test Harness release ({s['th_version']}).
        Branch: {s['sdk_branch']}
        SHA:    {s['sdk_sha']}
        Please let us know if there are any pending PRs that still need to land.
        """
    )
    note("Give people time to respond. If anyone objects, go back to step 3 (--step 3).")


def step_build_cert_bins(s: dict) -> None:
    """Build and publish the chip-cert-bins image"""
    sha, branch = s["sdk_sha"], s["sdk_branch"]
    say(
        f"""
        The '{CERT_BINS_WORKFLOW}' workflow ("Build Certification Image v2") in
        {SDK_REPO} builds the apps and publishes {CERT_BINS_IMAGE} to Docker
        Hub. It only runs when dispatched manually, and tags the image with
        the commit at the tip of the dispatched branch.

        First confirm the branch tip is still the SHA you announced:
        """
    )
    cmd(f"git ls-remote https://github.com/{SDK_REPO} refs/heads/{branch}   # expect {sha}")
    note("If the tip moved, go back to step 4 (--step 4) and re-announce the new SHA.")
    say("Dispatch the workflow on the SDK release branch and follow the run:")
    cmd(
        f"""
        gh workflow run {CERT_BINS_WORKFLOW} -R {SDK_REPO} --ref {branch}
        gh run list -R {SDK_REPO} --workflow {CERT_BINS_WORKFLOW} --branch {branch} --limit 3
        gh run watch -R {SDK_REPO} <run-id>
        """
    )
    note(f"Check the run's commit in 'gh run list' is {short(sha)} before waiting on it.")


def step_verify_cert_bins(s: dict) -> None:
    """Verify the chip-cert-bins image is published"""
    say("Confirm the image was published (the workflow builds arm64 only):")
    cmd(f"docker buildx imagetools inspect {CERT_BINS_IMAGE}:{s['sdk_sha']} --format '{{{{json .Image}}}}' | grep architecture")


def step_backend_pr(s: dict) -> None:
    """Bump the SDK pin and version in backend"""
    sha = s["sdk_sha"]
    th = s["th_version"]
    base = s["backend_branch"]
    say(
        f"""
        Open a PR on certification-tool-backend against {base} that updates:
          - {BACKEND_CONFIG}: SDK_DOCKER_TAG and SDK_SHA -> {sha}
          - .version_information -> {th}
        Previous example: "Release v2.16-beta3+winter2026: bump version and SDK pin (#405)".
        """
    )
    cmd(
        f"""
        cd backend
        git fetch origin && git checkout -b release/{th} origin/{base}
        sed -i -E 's/(SDK_DOCKER_TAG: str = ")[0-9a-f]+/\\1{sha}/; s/(SDK_SHA: str = ")[0-9a-f]+/\\1{sha}/' {BACKEND_CONFIG}
        echo '{th}' > .version_information
        git diff
        git commit -am 'Release {th}: bump version and SDK pin'
        git push -u <your-fork> release/{th}
        gh pr create -R project-chip/certification-tool-backend --base {base} --title 'Release {th}: bump version and SDK pin'
        cd ..
        """
    )
    note("Wait for review and merge before continuing.")


def step_submodule_shas(s: dict) -> None:
    """Record the submodule commits to pin"""
    say(
        f"""
        Each submodule ships from a different branch:
          - backend:  tip of {s['backend_branch']} (after the SDK pin PR merged)
          - cli:      tip of {s['cli_branch']}
          - frontend: tip of main
        """
    )
    cmd(
        f"""
        git ls-remote https://github.com/project-chip/certification-tool-backend refs/heads/{s['backend_branch']}
        git ls-remote https://github.com/project-chip/certification-tool-cli refs/heads/{s['cli_branch']}
        git ls-remote https://github.com/project-chip/certification-tool-frontend refs/heads/main
        """
    )
    ask(s, "backend_sha", "backend SHA")
    ask(s, "cli_sha", "cli SHA")
    ask(s, "frontend_sha", "frontend SHA")


def step_release_branch(s: dict) -> None:
    """Create the release branch in the main TH repo"""
    th, beta = s["th_version"], s["beta_branch"]
    say(
        f"""
        For an event/final release, only the main repo gets a release branch.
        Cut it from the beta branch ({beta}) and push it unchanged; the
        release changes go in through a PR against it in the next steps.
        """
    )
    cmd(
        f"""
        git fetch origin
        git push origin 'origin/{beta}:refs/heads/{th}'
        """
    )


def step_pin_submodules(s: dict) -> None:
    """Pin submodules and image tags on a PR branch"""
    th = s["th_version"]
    be, fe = short(s["backend_sha"]), short(s["frontend_sha"])
    say(
        f"""
        Create a working branch off the new release branch, pin the submodules,
        and set the backend/frontend image tags in docker-compose.yml by hand
        (images are tagged with the submodule's short SHA).
        """
    )
    cmd(
        f"""
        git fetch origin && git checkout -b {th}-release-prep origin/{th}
        git -C backend fetch origin && git -C backend checkout {s['backend_sha']}
        git -C cli fetch origin && git -C cli checkout {s['cli_sha']}
        git -C frontend fetch origin && git -C frontend checkout {s['frontend_sha']}
        sed -i -E 's#(csa-certification-tool-backend:)[^'"'"']+#\\1{be}#; s#(csa-certification-tool-frontend:)[^'"'"']+#\\1{fe}#' docker-compose.yml
        grep -n 'csa-certification-tool' docker-compose.yml
        git add backend cli frontend docker-compose.yml
        git commit -m 'Release {th}: pin submodules and images'
        """
    )
    say("Check whether the images already exist (e.g. built from a beta):")
    cmd(
        f"""
        docker buildx imagetools inspect {BACKEND_IMAGE}:{be} --format '{{{{json .Image}}}}' | grep architecture
        docker buildx imagetools inspect {FRONTEND_IMAGE}:{fe} --format '{{{{json .Image}}}}' | grep architecture
        """
    )
    note(
        "Missing images get built by the 'Build Docker Images' action when the PR "
        "merges into the release branch; they're verified after the merge."
    )


def step_update_docs(s: dict) -> None:
    """Update the TH User Guide"""
    th = s["th_version"]
    today = datetime.date.today().strftime("%d-%b-%Y")
    say(
        f"""
        On the same working branch, edit {USER_GUIDE}:

          1. Near line 20, set the version (no '-beta' for a final release):
        """
    )
    cmd(f":th-version: {th}")
    say(
        f"""
          2. In '== *Test-Harness Links*', on the Matter {s['matter_version']} row,
             set the 'SDK commit' column to {short(s['sdk_sha'])}. Fill in the
             Supporting Documentation link if one exists yet (otherwise TBD).

          3. Add a new row at the end of '== *Revision History*', e.g.:
        """
    )
    cmd(f"| <next #>    | {today}  | [<Company>]<Your Name>           | * Updated Test-Harness Links for {th} release.")


def step_generate_pdf(s: dict) -> None:
    """Regenerate the User Guide PDF and open the release PR"""
    th = s["th_version"]
    say("On an x86_64 machine, from the repo root:")
    cmd(
        f"""
        ./scripts/generate-pdf-user-guide.sh
        git add docs/Matter_TH_User_Guide/
        git commit -m 'Release {th}: update user guide'
        git push -u <your-fork> {th}-release-prep
        gh pr create -R {TH_REPO} --base '{th}' --title 'Release {th}'
        """
    )
    note("Open the PDF and spot-check the title page version and the Test-Harness Links table.")


def step_merge_release_pr(s: dict) -> None:
    """Merge the release PR and verify images"""
    th = s["th_version"]
    be, fe = short(s["backend_sha"]), short(s["frontend_sha"])
    say(
        f"""
        Once the release PR is approved and merged, the push to {th} triggers
        the 'Build Docker Images' action. Check it succeeded:
        """
    )
    cmd(f"gh run list -R {TH_REPO} --workflow build-docker-images.yml --branch '{th}' --limit 3")
    say("Then confirm both images exist:")
    cmd(
        f"""
        docker buildx imagetools inspect {BACKEND_IMAGE}:{be} --format '{{{{json .Image}}}}' | grep architecture
        docker buildx imagetools inspect {FRONTEND_IMAGE}:{fe} --format '{{{{json .Image}}}}' | grep architecture
        """
    )
    note(
        "The action commits 'Updating image labels in docker-compose' if the tags "
        "you set don't match the submodules. If that commit shows up on "
        f"{th}, recheck the pinned SHAs."
    )


def step_smoke_test(s: dict) -> None:
    """Smoke-test a fresh install of the release branch"""
    th = s["th_version"]
    say(
        f"""
        On a clean machine (or VM), install the TH from the release branch
        following the fresh install instructions, then run a quick test against
        a sample app:
        """
    )
    cmd(
        f"""
        git clone --recurse-submodules -b '{th}' https://github.com/{TH_REPO}.git
        cd certification-tool && ./scripts/ubuntu/auto-install.sh   # per the user guide
        th-cli test-runner-status
        # run-tests needs a project and a fresh install has none: create one and keep its ID
        PROJECT_ID=$(TH_CLI_NO_COLOR=1 th-cli project create --name release-smoke-test | sed -nE 's/.*created with ID ([0-9]+).*/\\1/p')
        ~/apps/chip-all-clusters-app --discriminator 3840 --passcode 20202021 --KVS /tmp/kvs &
        th-cli run-tests -t TC-DD-1.1 --project-id "$PROJECT_ID"
        rm /tmp/kvs
        """
    )
    note("Also check that the backend reports the expected version and SDK SHA in the UI About dialog.")


def step_version_policy(s: dict) -> None:
    """Review the TH version policy"""
    say(
        """
        Check with the team whether scripts/version-check/version_policy.conf
        (minimum_version / denylisted_version) should change for this release.
        If so, open a PR on main for it.
        """
    )
    cmd("cat scripts/version-check/version_policy.conf")


def step_tag(s: dict) -> None:
    """(Optional) Create the release tag"""
    th = s["th_version"]
    say(
        f"""
        Some past releases also have an annotated tag ('<version>-tag') recording
        the submodule and SDK SHAs. Skip this if the team no longer tags.
        """
    )
    cmd(
        f"""
        git checkout {th} && git pull
        ./scripts/create-release-tag.sh '{th}-tag' 'Release for Matter {s['matter_version']}'
        """
    )


def step_announce_release(s: dict) -> None:
    """Post the release announcement in Slack"""
    th, prev = s["th_version"], s["prev_th_version"]
    say("Gather fixes and new features since the previous release:")
    cmd(
        f"""
        git log --oneline origin/{prev}..origin/{th}
        for r in backend frontend cli; do
            echo "== $r"; git -C $r log --oneline $(git ls-tree origin/{prev} $r | awk '{{print $3}}')..$(git ls-tree origin/{th} $r | awk '{{print $3}}')
        done
        """
    )
    say(
        f"""
        Then post in {SLACK_CHANNEL}. Changelog bullets are one line each,
        ending with the sub-repo PR number(s) and the TH issue in parentheses,
        e.g. "... #415 (#1214)". Prefix CLI PRs with "CLI" and list frontend
        changes under their own heading. Copy the CC list from the previous
        announcement.
        """
    )
    print(
        textwrap.dedent(
            f"""\
            ----- 8< -----
            {th} version is available (Matter v{s['matter_version']})

            Installation steps for TH {th}
            :white_check_mark: Fresh installation:

            git clone -b {th} https://github.com/{TH_REPO}.git --recurse-submodules
            cd ~/certification-tool
            ./scripts/pi-setup/auto-install.sh
            At the end, select option 1 to restart the Raspberry Pi and wait about 10 minutes before proceeding.

            :white_check_mark: Update from previous versions:

            cd ~/certification-tool
            git fetch
            git checkout {th}
            git pull
            ./scripts/ubuntu/auto-update.sh {th}
            ./scripts/start.sh
            SDK SHA: {s['sdk_sha']}

            :new: What’s new / Bug fixes:

            :bug: Critical bug fixes

            • <fix description> #<backend PR> (#<TH issue>)
            :sparkles: Features

            • <feature description> #<backend PR>, CLI #<cli PR> (#<TH issue>)
            :computer: Frontend

            • <frontend change> #<frontend PR>

            CC: <same list as the previous announcement>
            ----- 8< -----
            """
        )
    )
    print()


def step_merge_back(s: dict) -> None:
    """Merge the release branch back into main"""
    th = s["th_version"]
    say(
        f"""
        Merge the docs/compose changes from the release branch back into main
        (previous example: "Merge v2.15+spring2026 into main (#1001)"):
        """
    )
    cmd(f"gh pr create -R {TH_REPO} --base main --head '{th}' --title 'Merge {th} into main'")
    note(
        "The release branch pins backend/cli to their develop branches. Check with "
        "the team whether main should take those submodule pins or only the docs changes."
    )


STEPS = [
    step_release_info,
    step_prereqs,
    step_wait_for_prs,
    step_pick_sha,
    step_announce_build,
    step_build_cert_bins,
    step_verify_cert_bins,
    step_backend_pr,
    step_submodule_shas,
    step_release_branch,
    step_pin_submodules,
    step_update_docs,
    step_generate_pdf,
    step_merge_release_pr,
    step_smoke_test,
    step_version_policy,
    step_tag,
    step_announce_release,
    step_merge_back,
]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--resume", action="store_true", help="continue from the last unfinished step")
    parser.add_argument("--step", type=int, help="start at step N (1-based)")
    parser.add_argument("--list", action="store_true", help="list the steps and exit")
    parser.add_argument("--reset", action="store_true", help=f"delete saved state ({STATE_FILE})")
    args = parser.parse_args()

    if args.list:
        for i, step in enumerate(STEPS, 1):
            print(f"{i:2}. {step.__doc__}")
        return

    if args.reset and STATE_FILE.exists():
        STATE_FILE.unlink()

    state = load_state()
    start = 1
    if args.step:
        start = args.step
    elif args.resume:
        start = state.get("next_step", 1)
    elif state:
        print(f"Found saved state in {STATE_FILE} (next step {state.get('next_step', 1)}).")
        print("Use --resume to continue, --step N to jump, or --reset to start over.")
        return

    # Steps past the first rely on the identifiers collected in step 1.
    if start > 1 and "th_version" not in state:
        print("No release info saved yet; starting at step 1.")
        start = 1

    for i in range(start, len(STEPS) + 1):
        step = STEPS[i - 1]
        print(f"{BOLD}=== Step {i}/{len(STEPS)}: {step.__doc__} ==={RESET}\n")
        try:
            step(state)
        except KeyError as missing:
            print(f"Missing value {missing}; rerun the step that collects it (see --list).")
            sys.exit(1)
        wait_done()
        state["next_step"] = i + 1
        save_state(state)

    print("Release checklist complete.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print(f"\nInterrupted. Progress saved to {STATE_FILE}.")
