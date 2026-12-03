"""What `th-cli --version` says about the TH under test, and whether the run's label matches it."""
import re
from typing import Dict


def parse_versions(text: str) -> Dict[str, str]:
    """Pick the fields out of `th-cli --version` output:

        Version: 0.1.0              <- the CLI
        CLI SHA: d53ca722
        version: v2.16-beta3+winter2026   <- the backend (TH under test)
        sha: 4606147-local
        sdk_sha: 5741ad7
    """
    fields = {}
    for key, pattern in (("cli", r"^Version:\s*(\S+)"), ("cli_sha", r"^CLI SHA:\s*(\S+)"), ("th", r"^version:\s*(\S+)"),
                         ("th_sha", r"^sha:\s*(\S+)"), ("sdk_sha", r"^sdk_sha:\s*(\S+)")):
        m = re.search(pattern, text, re.M)
        if m:
            fields[key] = m.group(1)
    return fields


def describe(versions: Dict[str, str]) -> str:
    if "th" not in versions:
        return "unknown (th-cli --version did not report the TH version)"
    extra = ", ".join(f"{label} {versions[k]}" for k, label in (("th_sha", "sha"), ("sdk_sha", "SDK")) if k in versions)
    return versions["th"] + (f" ({extra})" if extra else "")


def _split(version: str) -> tuple:
    """('2.17-beta1', 'spring2027') for 'v2.17-beta1+spring2027'; the build part is '' when there is none."""
    core, _, build = version.strip().lower().lstrip("v").partition("+")
    return core, build


def label_matches(label: str, th_version: str) -> bool:
    """Does the label name the TH build? Whole components are compared, never substrings:
    'v2.17-beta1' matches 'v2.17-beta1+spring2027' (the +build part may be left out of a label) but not
    'v2.17-beta10+x', 'v2.1' or 'v2.16-beta3+winter2026'. A label that has a +build part must match it too."""
    (lc, lb), (tc, tb) = _split(label), _split(th_version)
    return bool(lc) and lc == tc and (not lb or lb == tb)
