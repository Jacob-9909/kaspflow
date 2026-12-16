import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class SyncTests(unittest.TestCase):
    def test_sync_waits_for_deployed_version_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, store, bin_dir = root / "repo", root / "store", root / "bin"
            (repo / "paper-trading/deploy").mkdir(parents=True)
            store.mkdir()
            bin_dir.mkdir()
            script = repo / "paper-trading/deploy/sync.sh"
            shutil.copy(Path(__file__).resolve().parents[1] / "deploy/sync.sh", script)
            shutil.copy(Path(__file__).resolve().parents[1] / "deploy/locked.py", script.parent)
            receiver = repo / "paper-trading/deploy/receive.sh"
            receiver.write_text('''#!/bin/bash
cat >/dev/null
echo deployed >> "$PAPER_ROOT/calls"
mkdir -p "$PAPER_ROOT/src/deploy"
printf '%s\\n' 'mkdir -p "$PAPER_ROOT/unified-site/current"' 'touch "$PAPER_ROOT/unified-site/current/index.html"' > "$PAPER_ROOT/src/deploy/export-unified.sh"
''')
            for name, body in {"python3": f'if [ "$1" = "-c" ]; then printf "%s\\n" "$TEST_RUNNING"; else exec "{sys.executable}" "$@"; fi', "systemctl": "exit 3"}.items():
                path = bin_dir / name
                path.write_text("#!/bin/bash\n" + body + "\n")
                path.chmod(0o755)
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
            git("init", "-q")
            git("add", ".")
            git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "test")
            env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
                   "KASPFLOW_REPO": str(repo), "PAPER_ROOT": str(store), "TEST_RUNNING": "old"}
            subprocess.run(["bash", str(script)], env=env, check=True)
            self.assertFalse((store / "calls").exists())
            env["TEST_RUNNING"] = git("rev-parse", "--short=7", "HEAD")
            subprocess.run(["bash", str(script)], env=env, check=True)
            subprocess.run(["bash", str(script)], env=env, check=True)
            self.assertEqual((store / "calls").read_text().splitlines(), ["deployed"])
            self.assertEqual((store / ".kaspflow-paper-tree").read_text().strip(), git("rev-parse", "HEAD:paper-trading"))


if __name__ == "__main__":
    unittest.main()
