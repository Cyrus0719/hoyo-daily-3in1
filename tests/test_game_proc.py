import unittest
from unittest.mock import patch

import game_proc


class ProcessRegressionTests(unittest.TestCase):
    def test_unknown_process_age_is_never_closed(self):
        with patch.object(game_proc, "running", return_value=True), \
                patch.object(game_proc, "ages", return_value=[None]), \
                patch.object(game_proc, "_run") as run:
            self.assertFalse(game_proc.close("StarRail.exe", min_age_s=60, max_wait_s=0))
            run.assert_not_called()

    def test_min_age_wait_timeout_does_not_close_young_game(self):
        with patch.object(game_proc, "running", return_value=True), \
                patch.object(game_proc, "ages", return_value=[10]), \
                patch.object(game_proc, "_run") as run:
            self.assertFalse(game_proc.close("StarRail.exe", min_age_s=60, max_wait_s=0))
            run.assert_not_called()

    def test_one_unknown_age_prevents_force_killing_all_instances(self):
        with patch.object(game_proc, "running", return_value=True), \
                patch.object(game_proc, "ages", return_value=[1000, None]), \
                patch.object(game_proc, "wait_gone", return_value=False), \
                patch.object(game_proc, "_run") as run:
            self.assertFalse(game_proc.close("StarRail.exe", min_age_s=0, max_wait_s=0))
            self.assertFalse(any("/F" in call.args[0] for call in run.call_args_list))


if __name__ == "__main__":
    unittest.main()
