"""The controller (chip-tool) that plays the DUT in simulated tests.

In a simulated YAML test the TH runs the accessory (chip-app1) and the DUT is a *client*. The TH then asks the user to
commission the accessory with a controller and, at the end, to decommission it. The harness does what the user does by
hand:  chip-tool pairing code <node> <manual pairing code>  /  chip-tool onoff on <node> 1  /  chip-tool pairing unpair.

An action is attached to a prompt of th-cli (see prompts.py):
    {"match": "Please commission", "before": [["pairing", "code", "{node}", "@pairing_code"]],
     "after": [["onoff", "on", "{node}", "1"]], "after_delay_s": 3}
`before` runs when the prompt appears, then the prompt is answered by the usual prompt rules, then `after` runs.
In the arguments `{node}` is the controller's node id and `@pairing_code` the Manual Pairing Code the TH printed.
"""
import os
import re
import subprocess
from typing import Callable, List, Optional, Tuple

PAIRING_CODE = re.compile(r"Manual Pairing Code:\s*(\d+)")


def find_pairing_code(output: str) -> Optional[str]:
    """The last Manual Pairing Code th-cli printed ('CHIP Server Information' block), None if there is none yet."""
    found = PAIRING_CODE.findall(output)
    return found[-1] if found else None


class Controller:
    def __init__(self, binary: str, cwd: str, node_id: int = 1, timeout_s: int = 120,
                 runner: Callable = subprocess.run) -> None:
        self.binary, self.cwd, self.node_id, self.timeout_s = binary, cwd, node_id, timeout_s
        self.log_path: Optional[str] = None
        self._runner = runner

    def check(self) -> Optional[str]:
        """Why the controller cannot be used, None when it can. Checked before a run, so a missing binary is one clear
        failure and not a prompt that nobody answers."""
        if os.path.isdir(self.binary):
            return f"controller path is a directory, not an executable: {self.binary}"
        if not os.path.isfile(self.binary):
            return f"controller not found: {self.binary} (set \"controller\".\"binary\" in the manifest)"
        if not os.access(self.binary, os.X_OK):
            return f"controller is not executable: {self.binary} (chmod +x it)"
        return None

    def expand(self, args: List[str], pairing_code: Optional[str]) -> Optional[List[str]]:
        """Substitute {node} and @pairing_code; None when the pairing code is needed but unknown."""
        out = []
        for a in args:
            if a == "@pairing_code":
                if not pairing_code:
                    return None
                a = pairing_code
            out.append(a.replace("{node}", str(self.node_id)))
        return out

    def run(self, args: List[str]) -> Tuple[bool, str]:
        """Run one controller command. (True, output) when it exited 0. Everything is appended to the step's log."""
        cmd = [self.binary, *args]
        try:
            done = self._runner(cmd, cwd=self.cwd, capture_output=True, text=True, timeout=self.timeout_s)
            ok, text = done.returncode == 0, (done.stdout or "") + (done.stderr or "")
            tail = f"exit code: {done.returncode}\n"
        except subprocess.TimeoutExpired:
            ok, text, tail = False, "", f"timed out after {self.timeout_s}s\n"
        except OSError as e:
            ok, text, tail = False, "", f"could not start: {e}\n"
        if self.log_path:
            with open(self.log_path, "a", errors="replace") as f:
                f.write("$ " + " ".join(cmd) + "\n" + text + tail + "\n")
        return ok, (text if ok else (text[-600:] + tail))
