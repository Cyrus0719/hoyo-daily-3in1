import unittest
from pathlib import Path
from unittest.mock import patch

import task_sched


class TaskSchedulerTests(unittest.TestCase):
    def test_script_path_is_quoted_and_single_quotes_escaped(self):
        result = type('Result', (), {'returncode': 0, 'stdout': 'OK', 'stderr': ''})()
        with patch.object(task_sched, 'BASE', Path("C:/Player's games/HoYo Daily")), \
                patch.object(task_sched, '_run', return_value=result) as run:
            ok, _ = task_sched.register_task('07:30')
        self.assertTrue(ok)
        command = run.call_args.args[0][-1]
        self.assertIn("Player''s games", command)
        self.assertIn('-Argument \'"', command)
        self.assertIn('$ErrorActionPreference', command)

    def test_powershell_error_cannot_report_success(self):
        result = type('Result', (), {'returncode': 1, 'stdout': 'OK', 'stderr': 'access denied'})()
        with patch.object(task_sched, '_run', return_value=result):
            ok, _ = task_sched.register_task('07:30')
        self.assertFalse(ok)

    def test_rejects_invalid_time_before_spawning_process(self):
        with patch.object(task_sched, '_run') as run:
            with self.assertRaises(ValueError):
                task_sched.register_task('24:30; Write-Output bad')
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
