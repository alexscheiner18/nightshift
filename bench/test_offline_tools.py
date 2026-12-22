"""Offline adapter tests. Run with python bench/test_offline_tools.py on Windows or Linux."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
with patch.dict(sys.modules, {"resource": Mock(), "r2pipe": Mock()}):
    import tools_impl as tools


class OfflineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.work, self.out = root / "work", root / "out"
        self.work.mkdir()
        self.out.mkdir()
        self.enterContext(patch.object(tools, "DATA", root))
        self.enterContext(patch.object(tools, "filetype", return_value="data"))
        self.project = root / "1"
        self.project.mkdir()
        self.name = "input,extra=1"
        (self.project / self.name).write_bytes(b"sample")

    def boot(self, **options):
        return tools.t_run(1, dict(path=self.name, system="aarch64", **options), self.out, self.work)

    @patch.object(Path, "symlink_to")
    def test_boot(self, link):
        def fake(cmd, **kwargs):
            self.assertEqual(cmd[0], "qemu-system-aarch64")
            self.assertEqual(cmd[cmd.index("-nic") + 1], "none")
            self.assertIn("file=disk,format=raw,if=virtio,readonly=on", cmd)
            self.assertNotIn(self.name, " ".join(cmd))
            self.assertEqual(kwargs["timeout"], 90)
            kwargs["stdout"].write(b"Linux started")
            raise subprocess.TimeoutExpired(cmd, 90)
        with patch.object(subprocess, "run", fake):
            output = self.boot(initrd=self.name, disk=self.name, timeout=500)
        self.assertEqual(link.call_count, 3)
        self.assertIn("Linux started", output)
        self.assertIn("90s limit", output)

    @patch.object(Path, "symlink_to")
    def test_invalid_options(self, link):
        for options in (dict(args=["bad"]), dict(disk="../work"), dict(initrd=".")):
            with self.assertRaises(tools.ToolError):
                self.boot(**options)
        with self.assertRaises(tools.ToolError):
            tools.t_run(1, dict(path=self.name, system="unknown"), self.out, self.work)

    def extract(self, method, fake):
        with patch.object(tools, "run", fake):
            return tools.t_extract(1, dict(method=method, path=self.name), self.out, self.work)

    def test_kernel(self):
        def fake(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"\x7fELFtest")
            return 0, "", ""
        self.assertIn("vmlinux.elf", self.extract("vmlinux-to-elf", fake))

    def test_bad_elf(self):
        def fake(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"invalid")
            return 0, "", ""
        with self.assertRaises(tools.ToolError):
            self.extract("vmlinux-to-elf", fake)
        self.assertFalse(any(p.is_file() for p in self.out.rglob("*")))

    def test_unblob(self):
        def fake(cmd, **kwargs):
            self.assertEqual(cmd[1:5], ["-p", "1", "-d", "3"])
            (Path(cmd[cmd.index("-e") + 1]) / "payload").write_bytes(b"ok")
            return 0, "", ""
        self.assertIn("unblob/payload", self.extract("unblob", fake))

    def test_failure(self):
        with self.assertRaisesRegex(tools.ToolError, "failed"):
            self.extract("unblob", lambda *args, **kwargs: (1, "", "failed"))


if __name__ == "__main__":
    unittest.main()
