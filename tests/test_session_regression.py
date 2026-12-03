"""Reproduce the historical credential rollback using synthetic bytes only.

The old-policy evidence needs full Git history. The current-policy regression
always runs, including source archives and shallow checkouts. No game, registry,
real snapshot, account, or installed-game path is accessed by these scenarios.
"""
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import adl_guard


LEGACY_REVISION = "9cfe09b"
ROUND_SIZES = (1900, 1804, 2008, 1900)
OLD_SNAPSHOT = Path("synthetic_old_1600.json")
NEW_SNAPSHOT = Path("synthetic_new_1696.json")


def historical_policy():
    """Load the actual historical source, never a rewritten approximation."""
    try:
        source = subprocess.run(
            ["git", "show", LEGACY_REVISION + ":adl_guard.py"],
            cwd=Path(__file__).resolve().parents[1],
            check=True, capture_output=True, text=True, encoding="utf-8", timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise unittest.SkipTest("Old-policy evidence requires full Git history") from exc
    module = types.ModuleType("synthetic_legacy_adl_policy")
    module.__file__ = "synthetic_legacy_adl_policy.py"
    # The historical module imports winreg. Give it an object with no registry
    # API, so an accidentally unmocked registry access fails immediately.
    with patch.dict(sys.modules, {"winreg": types.SimpleNamespace()}):
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


def simulate_four_rounds(policy):
    """Replace every historical IO boundary before running either policy."""
    state = {}
    writes = []
    selected = []
    after = []
    synthetic_time = 5 * 86400
    candidates = [(OLD_SNAPSHOT, 1600, 0), (NEW_SNAPSHOT, 1696, 86400)]

    def values(size, marker=b"c"):
        return {policy.MAIN_VALUE: marker * size}

    def write(_game, payload):
        writes.append(len(payload[policy.MAIN_VALUE]))
        state.update(payload)

    replacements = {
        "read_all": Mock(side_effect=lambda _game: dict(state)),
        "write_all": Mock(side_effect=write),
        "delete_adl": Mock(side_effect=AssertionError("Unexpected credential deletion")),
        "save_snapshot": Mock(return_value=None),
        "backup_current": Mock(return_value=Path("synthetic_backup.json")),
    }
    if policy is not adl_guard:
        replacements.update({
            "_open": Mock(side_effect=AssertionError("Unexpected registry access")),
            "_snap_list": Mock(return_value=candidates),
            "load_snapshot": Mock(side_effect=lambda path: values(
                1600 if path == OLD_SNAPSHOT else 1696, b"s")),
            "time": types.SimpleNamespace(time=lambda: synthetic_time),
        })
    with patch.multiple(policy, **replacements):
        for size in ROUND_SIZES:
            state.clear()
            state.update(values(size))
            result = policy.check_and_repair("genshin")
            selected.append(result["snapshot"])
            after.append(len(state[policy.MAIN_VALUE]))
        if policy is adl_guard:
            replacements["delete_adl"].assert_not_called()
            replacements["save_snapshot"].assert_not_called()
            replacements["backup_current"].assert_not_called()
    return {"writes": writes, "selected": selected, "after": after}


class SessionRollbackRegressionTests(unittest.TestCase):
    def test_current_policy_preserves_all_four_inputs_without_writing(self):
        result = simulate_four_rounds(adl_guard)
        self.assertEqual(result["writes"], [])
        self.assertEqual(result["after"], list(ROUND_SIZES))
        self.assertEqual(result["selected"], [""] * 4)

    def test_historical_selector_repeatedly_prefers_old_small_snapshot(self):
        result = simulate_four_rounds(historical_policy())
        self.assertEqual(result["writes"], [1600] * 4)
        self.assertEqual(result["after"], [1600] * 4)
        self.assertEqual(result["selected"], [OLD_SNAPSHOT.name] * 4)

    @unittest.expectedFailure
    def test_historical_policy_violates_the_same_no_write_contract(self):
        # Expected failure is the red signal: the old source mutates all four
        # synthetic records. It does not claim a server rejected any token.
        result = simulate_four_rounds(historical_policy())
        self.assertEqual(result["writes"], [], result)


if __name__ == "__main__":
    unittest.main()
