import base64
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

import pw_report_audit as audit


def html(*paths, detail=True):
    buf = io.BytesIO()
    items = [dict(body="PRIVATE")] + [dict(path=p) for p in paths]
    group = dict(fileId="unit", tests=[dict(results=[dict(attachments=items)])])
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("report.json", json.dumps(dict(files=[group])))
        if detail:
            z.writestr("unit.json", json.dumps(group))
    return b"<template " + audit.MARKER + base64.b64encode(buf.getvalue()) + b"</template>"


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.index = self.folder / "index.html"
        self.archive = self.folder / "PRIVATE.zip"
        self.data = self.folder / "data"
        self.data.mkdir()

    def cli(self, status, *args):
        tool = Path(audit.__file__).resolve()
        p = subprocess.run([sys.executable, "-I", tool, *args], capture_output=True)
        self.assertEqual(p.returncode, status, p.stderr)
        self.assertNotIn(b"PRIVATE", p.stdout + p.stderr)
        if status != 2:
            return json.loads(p.stdout)

    def test_inline(self):
        self.index.write_bytes(html())
        self.assertEqual(self.cli(0, self.folder)["files"], 0)

    def test_legacy(self):
        payload = html("data/x").partition(audit.MARKER)[2].partition(b"<")[0]
        self.index.write_bytes(b"<script>" + audit.LEGACY + payload + b'";</script>')
        self.assertEqual(self.cli(1, self.folder)["issues"], {"missing": 1})

    def test_exact_case(self):
        (self.data / "pic.png").touch()
        self.index.write_bytes(html("data/pic.png", "data/Pic.png", "Data/pic.png"))
        result = self.cli(1, self.folder, "--show-paths")
        self.assertEqual(result["issues"], {"case": 2})
        self.assertEqual(result["examples"][0]["path"], "data/Pic.png")

    def test_missing(self):
        self.index.write_bytes(html(*(["data/PRIVATE"] * 70)))
        result = self.cli(1, self.folder)
        self.assertEqual(result["files"], 1)
        self.assertEqual(result["issues"], {"missing": 70})
        self.assertEqual(len(result["examples"]), 50)
        self.assertEqual(result["examples"][0]["position"], [1, 1, 1, 2])

    def test_paths(self):
        paths = ["../PRIVATE", "/PRIVATE", "https://PRIVATE", "C:/PRIVATE",
                 "data//PRIVATE", "data/./PRIVATE", "data/a%20b", ""]
        self.index.write_bytes(html(*paths))
        self.assertEqual(self.cli(1, self.folder, "--show-paths")["issues"],
                         {"nonportable": len(paths)})

    def test_types(self):
        (self.data / "file").touch()
        self.index.write_bytes(html("data", "data/file/sub"))
        self.assertEqual(self.cli(1, self.folder)["issues"], {"not-file": 1, "not-directory": 1})

    def test_zip(self):
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("r/index.html", html("data/x"))
            z.writestr("r/data/x", b"ok")
        self.cli(2, self.archive)
        self.cli(2, self.archive, "--prefix", "../")
        self.assertEqual(self.cli(0, self.archive, "--prefix", "r/")["files"], 1)

    def test_zip_link(self):
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("index.html", html("data/x", "data/y", "data/Z"))
            info = zipfile.ZipInfo("data/x")
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            z.writestr(info, b"PRIVATE")
            z.writestr("data/z", b"")
        self.assertEqual(self.cli(1, self.archive)["issues"],
                         {"not-file": 1, "missing": 1, "case": 1})

    def test_errors(self):
        for raw in [b"", html(detail=False), html() * 2, audit.MARKER + b"PRIVATE!<",
                    audit.MARKER + base64.b64encode(b"PRIVATE") + b"<"]:
            self.index.write_bytes(raw)
            self.cli(2, self.folder)
        self.archive.write_bytes(b"PRIVATE")
        self.cli(2, self.archive)


if __name__ == "__main__":
    unittest.main()
