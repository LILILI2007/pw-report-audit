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


def html(*paths, detail=True, trace=False, results=None):
    buf = io.BytesIO()
    items = [dict(body="PRIVATE")] + [dict(path=p) for p in paths]
    if trace:
        for item in items[1:]:
            item.update(name="trace", contentType="application/zip")
    group = dict(fileId="unit", tests=[dict(results=results or [dict(attachments=items)])])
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

    def viewer(self, markup):
        self.index.write_bytes(html())
        viewer = self.folder / "trace"
        viewer.mkdir()
        (viewer / "index.html").write_text(markup)
        (viewer / "snapshot.html").write_text("<script>inline()</script>")
        (viewer / "sw.bundle.js").write_text("worker")
        return viewer

    def test_viewer_assets(self):
        viewer = self.viewer('<script src="./PRIVATE.js"></script><link rel="stylesheet" href="a.css">'
                             '<link rel="modulepreload" href="./PRIVATE.js"><link rel="manifest" href="x">')
        (viewer / "a.css").touch()
        self.cli(0, self.folder)
        result = self.cli(1, self.folder, "--viewer")
        self.assertEqual(result["issues"], {"viewer-missing": 1, "viewer-empty": 1})
        self.assertEqual(result["viewer_checked"], 5)
        self.assertEqual(result["files"], 0)

    def test_viewer_invalid(self):
        self.viewer('<script src="../PRIVATE"></script><link rel="stylesheet" href="https://example.org">')
        result = self.cli(1, self.folder, "--viewer", "--show-paths")
        self.assertEqual(result["examples"], [dict(issue="viewer-invalid", path="trace/index.html")])

    def test_viewer_worker(self):
        viewer = self.viewer('<script src="app.js"></script>')
        (viewer / "app.js").write_text("app")
        (viewer / "sw.bundle.js").unlink()
        result = self.cli(1, self.folder, "--viewer", "--show-paths")
        self.assertEqual(result["examples"], [dict(issue="viewer-missing", path="trace/sw.bundle.js")])

    def test_legacy_snapshot(self):
        viewer = self.viewer('<script src="app.js"></script>')
        (viewer / "app.js").write_text("app")
        (viewer / "snapshot.html").write_text('<script src="stall.js"></script><script src="other.js"></script>')
        result = self.cli(1, self.folder, "--viewer", "--show-paths")
        self.assertEqual(result["examples"], [dict(issue="viewer-missing", path="trace/other.js")])

    def test_viewer_missing_script(self):
        self.viewer("<html>incomplete</html>")
        self.assertEqual(self.cli(1, self.folder, "--viewer")["issues"], {"viewer-invalid": 1})

    def response_trace(self, content, body=None, events=True):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            if events:
                z.writestr("0.trace", json.dumps(dict(type="before")))
            event = dict(type="resource-snapshot", snapshot=dict(response=dict(content=content)))
            z.writestr("0.network", json.dumps(event))
            if body is not None:
                z.writestr("resources/test", body)
        return data.getvalue()

    def test_response_missing(self):
        for ref in [dict(_sha1="test"), dict(_file="resources/test")]:
            raw = self.response_trace(ref)
            self.assertIsNone(audit.trace_issue(raw))
            self.assertEqual(audit.trace_issue(raw, response_files=True), "missing-response-file")
            self.assertIsNone(audit.trace_issue(self.response_trace(ref, b"x"), response_files=True))

    def test_response_size(self):
        for size, expected in [(0, None), (-1, None), (4, "missing-response-file")]:
            data = self.response_trace(dict(_sha1="test", size=size), b"")
            self.assertEqual(audit.trace_issue(data, response_files=True), expected)

    def test_network_only(self):
        data = self.response_trace({}, events=False)
        self.assertEqual(audit.trace_issue(data, response_files=True), "no-trace-events")
        self.assertIsNone(audit.trace_issue(self.response_trace({"text": "inline"}), response_files=True))

    def test_response_bad_reference(self):
        for ref in [dict(_sha1="../x"), dict(_file="a", _sha1="b"), dict(_file=None),
                    dict(_sha1="test", size="unknown")]:
            with self.assertRaises(ValueError):
                audit.trace_issue(self.response_trace(ref), response_files=True)

    def test_retries(self):
        results = [dict(status=s, attachments=[]) for s in
                   ("failed", "passed", "skipped", "timedOut", "interrupted")]
        self.index.write_bytes(html(results=results))
        out = self.cli(1, self.folder, "--require-on-failure", "trace",
                       "--require-on-failure", "trace", "--show-paths")
        self.assertEqual(out["failed_attempts"], 2)
        self.assertEqual(out["issues"], {"no-trace": 2})
        self.assertEqual([r["position"] for r in out["examples"]], [[1, 1, 1], [1, 1, 4]])
        self.assertNotIn("path", out["examples"][0])
        self.assertNotIn("failed_attempts", self.cli(0, self.folder))

    def test_reference_and_file_are_distinct(self):
        items = [dict(name="video", contentType="video/webm", path="data/absent"),
                 dict(name="screenshot", contentType="image/png", body="PRIVATE"),
                 dict(name="trace", contentType="text/plain", path="data/x")]
        self.index.write_bytes(html(results=[dict(status="failed", attachments=items)]))
        out = self.cli(1, self.folder, "--require-on-failure", "video",
                       "--require-on-failure", "screenshot", "--require-on-failure", "trace")
        self.assertEqual(out["issues"], {"missing": 2, "no-screenshot": 1, "no-trace": 1})

    def test_status_required(self):
        self.index.write_bytes(html())
        self.cli(2, self.folder, "--require-on-failure", "video")
        self.cli(2, self.folder, "--require-on-failure", "other")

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

    def frames(self, events, files=()):
        name = "data/PRIVATE.zip"
        self.index.write_bytes(html(name, trace=True))
        with zipfile.ZipFile(self.folder / name, "w") as z:
            z.writestr("0.trace", "\n".join(json.dumps(e) for e in events))
            for key, data in files:
                z.writestr(key, data)

    def test_no_frames(self):
        self.frames([dict(type="before")])
        self.cli(0, self.folder, "--traces")
        output = self.cli(1, self.folder, "--require-frames")
        self.assertEqual(output["issues"], {"no-trace-frames": 1})

    def test_frame_formats(self):
        self.frames([dict(type="screencast-frame", sha1="page@old.jpeg"),
                     dict(type="screencast-frame", file="screencast/page@new.jpeg")],
                    [("resources/page@old.jpeg", b"x"), ("screencast/page@new.jpeg", b"x")])
        self.assertEqual(self.cli(0, self.folder, "--require-frames")["traces_checked"], 1)

    def test_missing_frame(self):
        self.frames([dict(type="screencast-frame", file="PRIVATE"),
                     dict(type="screencast-frame", sha1="a"),
                     dict(type="screencast-frame", sha1="b")],
                    [("resources/a", b"x"), ("resources/b", b"")])
        output = self.cli(1, self.folder, "--require-frames")
        self.assertEqual(output["issues"], {"missing-trace-frame": 1})

    def test_frame_invalid(self):
        for value in (None, "../x", [1], "/a", "a\\b"):
            self.frames([dict(type="screencast-frame", file=value)])
            self.assertEqual(self.cli(1, self.folder, "--require-frames")["issues"],
                             {"invalid-trace": 1})

    def test_frame_no_events(self):
        self.frames([dict(type="context-options")])
        self.assertEqual(self.cli(1, self.folder, "--require-frames")["issues"],
                         {"no-trace-events": 1})

    def test_traces(self):
        name = "data/PRIVATE.zip"
        self.index.write_bytes(html(name, name, trace=True))
        trace = self.folder / name
        self.assertEqual(self.cli(1, self.folder, "--traces")["traces_checked"], 0)
        trace.write_bytes(b"PRIVATE")
        self.cli(0, self.folder)
        self.assertEqual(self.cli(1, self.folder, "--traces")["issues"], {"invalid-trace": 2})
        for member, content, issue in [
            ("trace.stacks", b"PRIVATE", "no-trace-events"),
            ("0.trace", b'{"type":"context-options"}\n', "no-trace-events"),
            ("test.trace", b'{"type":"before"}\nPRIVATE', "invalid-trace"),
            ("test.trace", b'{"type":"before"}\n', None)
        ]:
            with zipfile.ZipFile(trace, "w") as z:
                z.writestr(member, content)
            result = self.cli(int(bool(issue)), self.folder, "--traces")
            self.assertEqual(result["traces_checked"], 1)
            self.assertEqual(result["issues"], {issue: 2} if issue else {})

    def test_nested_trace(self):
        name = "data/archive.zip"
        for enabled in (True, False):
            with zipfile.ZipFile(self.archive, "w") as z:
                z.writestr("r/index.html", html(name, trace=enabled))
                z.writestr("r/" + name, b"PRIVATE")
            result = self.cli(int(enabled), self.archive, "--prefix", "r/", "--traces")
            self.assertEqual(result["traces_checked"], int(enabled))

    def test_errors(self):
        for raw in [b"", html(detail=False), html() * 2, audit.MARKER + b"PRIVATE!<",
                    audit.MARKER + base64.b64encode(b"PRIVATE") + b"<"]:
            self.index.write_bytes(raw)
            self.cli(2, self.folder)
        self.archive.write_bytes(b"PRIVATE")
        self.cli(2, self.archive)


if __name__ == "__main__":
    unittest.main()
