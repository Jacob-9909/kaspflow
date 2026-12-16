import os
import fcntl
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class DailyExportTests(unittest.TestCase):
    def test_missing_backtest_never_publishes_incomplete_legacy_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            (source / "deploy").mkdir(parents=True)
            (source / ".venv/bin").mkdir(parents=True)
            for name in ("daily.sh", "locked.py"):
                shutil.copy(Path(__file__).resolve().parents[1] / "deploy" / name, source / "deploy")
            python = source / ".venv/bin/python"
            python.write_text('#!/bin/bash\necho "$*" >> "$PAPER_ROOT/calls"\n')
            python.chmod(0o755)
            (root / "site/backtest").mkdir(parents=True)
            (root / "site/backtest/index.html").write_text("old")
            env = {**os.environ, "PAPER_ROOT": str(root), "VERCEL_TOKEN": "unused"}
            result = subprocess.run(["bash", str(source / "deploy/daily.sh")], env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((root / "site/backtest/index.html").read_text(), "old")
            self.assertNotIn("publish.py", (root / "calls").read_text())

    def test_missing_backtest_ledger_keeps_existing_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "paper.db").touch()
            (root / "unified-site/old/backtest").mkdir(parents=True)
            (root / "unified-site/old/backtest/index.html").touch()
            (root / "unified-site/current").symlink_to("old")
            script = Path(__file__).resolve().parents[1] / "deploy/export-unified.sh"
            result = subprocess.run(["bash", str(script)], env={**os.environ, "PAPER_ROOT": str(root)}, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(os.readlink(root / "unified-site/current"), "old")

    def test_daily_lock_is_held_until_command_exits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lock"
            locked = Path(__file__).resolve().parents[1] / "deploy/locked.py"
            process = subprocess.Popen([sys.executable, str(locked), str(path), sys.executable, "-c",
                                        "import sys; print('ready', flush=True); sys.stdin.read()"],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(process.stdout.readline().strip(), "ready")
                with path.open("r") as lock:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                marker = Path(tmp) / "ran"
                subprocess.run([sys.executable, str(locked), "--try", str(path), sys.executable, "-c",
                                f"open({str(marker)!r}, 'w').close()"], check=True)
                self.assertFalse(marker.exists())
            finally:
                process.stdin.close()
                process.wait(timeout=5)
                process.stdout.close()

    def test_integrated_export_is_readable_and_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            (source / "deploy").mkdir(parents=True)
            (source / ".venv/bin").mkdir(parents=True)
            script = source / "deploy/export-unified.sh"
            shutil.copy(Path(__file__).resolve().parents[1] / "deploy/export-unified.sh", script)
            python = source / ".venv/bin/python"
            python.write_text('''#!/bin/bash
while [ "$#" -gt 0 ]; do
  if [ "$1" = --out ]; then mkdir -p "$2"; echo ok > "$2/index.html"; break; fi
  shift
done
''')
            python.chmod(0o755)
            (root / "paper.db").touch()
            (root / "backtest.db").touch()
            result = subprocess.run(["bash", str(script)], env={**os.environ, "PAPER_ROOT": str(root)}, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            current = root / "unified-site/current"
            self.assertTrue((current / "index.html").is_file())
            self.assertTrue((current / "backtest/index.html").is_file())
            self.assertEqual(current.stat().st_mode & 0o777, 0o755)

    def test_failed_integrated_backtest_keeps_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            (source / "deploy").mkdir(parents=True)
            (source / ".venv/bin").mkdir(parents=True)
            script = source / "deploy/daily.sh"
            shutil.copy(Path(__file__).resolve().parents[1] / "deploy/daily.sh", script)
            shutil.copy(Path(__file__).resolve().parents[1] / "deploy/export-unified.sh", source / "deploy")
            shutil.copy(Path(__file__).resolve().parents[1] / "deploy/locked.py", source / "deploy")
            python = source / ".venv/bin/python"
            python.write_text('''#!/bin/bash
args=" $* "
if [[ "$args" == *" --base /paper/backtest "* ]]; then exit 1; fi
while [ "$#" -gt 0 ]; do
  if [ "$1" = --out ]; then mkdir -p "$2"; echo ok > "$2/index.html"; break; fi
  shift
done
''')
            python.chmod(0o755)
            (root / "paper.db").touch()
            (root / "backtest.db").touch()
            (root / "unified-site/old").mkdir(parents=True)
            (root / "unified-site/current").symlink_to("old")
            env = {**os.environ, "PAPER_ROOT": str(root)}
            env.pop("VERCEL_TOKEN", None)
            result = subprocess.run(["bash", str(script)], env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(os.readlink(root / "unified-site/current"), "old")


if __name__ == "__main__":
    unittest.main()
