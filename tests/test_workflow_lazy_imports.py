"""Check first-use dependencies in a fresh interpreter, independent of test order."""
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


class WorkflowLazyImportTests(unittest.TestCase):
    def test_catalog_dependencies(self):
        script = textwrap.dedent("""
            import sys
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from ui_qt.quick.organizer_bridge import OrganizerBridge
            from ui_qt.quick.organizer_workflow import scan_catalog

            with TemporaryDirectory() as folder:
                assert scan_catalog(folder) == ([], 0)
                assert 'numpy' not in sys.modules
                from core.data_io import inspect_power_sweep_csv
                path = Path(folder, 'sweep.csv')
                path.write_text('Power_uW,Stage_pos,1.4,1.5\\n', encoding='utf-8')
                assert inspect_power_sweep_csv(folder, path.name)
                blocked = {'core.processing_run', 'matplotlib.pyplot', 'scipy.signal'}
                assert not blocked.intersection(sys.modules), blocked.intersection(sys.modules)
        """)
        result = subprocess.run([sys.executable, "-c", script], capture_output=True,
                                cwd=Path(__file__).resolve().parents[1], text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_power_column_matching_agrees_with_processing(self):
        from core.data_io import _find_table_column
        from core.processing_run import _find_col_by_priority

        for columns in (["Power", " Power_uW ", "Power-uW"], ["power (uW)", "power"],
                        ["STAGE/pos", "stage position"], [r"stage\pos"], ["unrelated"]):
            for candidates in (["power_uw", "power"], ["stage_pos", "stage position"]):
                with self.subTest(columns=columns, candidates=candidates):
                    self.assertEqual(_find_table_column(columns, candidates),
                                     _find_col_by_priority(columns, candidates))
