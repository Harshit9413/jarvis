"""Runs the JavaScript unit tests for Hologram Mode (gesture logic, model-file validator) with Node's built-in runner,
so `python -m unittest` covers them too. Skipped when Node isn't installed."""
import shutil
import subprocess
import unittest
from pathlib import Path

HERE = Path(__file__).parent / "holo"
FILES = sorted(HERE.glob("*.test.mjs"))


@unittest.skipUnless(shutil.which("node") and FILES, "needs Node and tests/holo/*.test.mjs")
class HologramJavaScript(unittest.TestCase):
    def test_node_tests_pass(self):
        run = subprocess.run(["node", "--test", *map(str, FILES)], capture_output=True, text=True, timeout=120)
        tail = "\n".join((run.stdout + run.stderr).splitlines()[-25:])
        self.assertEqual(run.returncode, 0, f"node --test failed:\n{tail}")


if __name__ == "__main__":
    unittest.main()
