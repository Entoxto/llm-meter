"""Exercise the installed module without the checkout on the import path."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class InstalledStudioTests(unittest.TestCase):
    def test_module_launch_from_another_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-m", "model_studio", "--demo",
                 "--data-dir", "data", "--capture", "preview.png"],
                cwd=folder, env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software"),
                capture_output=True, timeout=45,
            )
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
            self.assertTrue((Path(folder) / "preview.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
