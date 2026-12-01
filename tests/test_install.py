import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv


class InstallTest(unittest.TestCase):
    def test_terminal_installers_pin_the_same_source_archive(self):
        root = Path(__file__).resolve().parents[1]
        pins = []
        for script, commit_var, digest_var in [('install.sh', 'route_commit', 'route_digest'),
                                               ('install.ps1', '$routeCommit', '$routeDigest')]:
            source = (root / script).read_text()
            commit = re.search(rf"^\s*{re.escape(commit_var)}\s*=\s*'([0-9a-f]{{40}})'$", source, re.M)
            digest = re.search(rf"^\s*{re.escape(digest_var)}\s*=\s*'([0-9a-f]{{64}})'$", source, re.M)
            self.assertIsNotNone(commit, script)
            self.assertIsNotNone(digest, script)
            self.assertNotIn('ROUTE_INSTALL_REF', source)
            pins.append((commit[1], digest[1]))
        self.assertEqual(pins[0], pins[1])

    def test_retry_seeds_missing_pip_before_bundling(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = root / '.venv'
            venv.create(env, with_pip=False, symlinks=os.name != 'nt')
            tools = root / 'tools'
            tools.mkdir()
            installer = tools / 'install.py'
            shutil.copyfile(Path(__file__).resolve().parents[1] / 'tools/install.py', installer)
            # The bundle step runs in the target venv. Stop there to avoid any network or setup.
            (tools / 'bundle.py').write_text(
                'import pip, sys\nfrom pathlib import Path\n'
                'assert Path(pip.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())\n'
                'sys.exit(39)\n'
            )
            for needs_pip in (True, False):
                result = subprocess.run([sys.executable, str(installer)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 39, result.stderr)
                self.assertEqual('Setting up pip' in result.stdout, needs_pip)
