"""Check Playwright HTML report attachments in a folder or ZIP, offline."""
import argparse
import base64
import collections
from contextlib import ExitStack
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
import stat
import sys
import zipfile
import zlib


LIMIT = 64 * 1024 * 1024
MARKER = b'id="playwrightReportBase64">data:application/zip;base64,'
LEGACY = b'window.playwrightReportBase64 = "data:application/zip;base64,'


def ensure(condition):
    if not condition:
        raise ValueError


def read_limited(stream):
    data = stream.read(LIMIT + 1)
    ensure(len(data) <= LIMIT)
    return data


def safe_path(name):
    return (isinstance(name, str) and len(name) <= 4096 and
            all(re.fullmatch(r"[A-Za-z0-9_.+-]+", part) and not part.endswith(".")
                for part in name.split("/")))


def plain(info):
    kind = stat.S_IFMT(info.external_attr >> 16)
    return not info.is_dir() and kind in (0, stat.S_IFREG) and not info.flag_bits & 1


def unique(archive):
    entries = archive.infolist()
    ensure(len(entries) <= 100000)
    index = {info.filename: info for info in entries}
    ensure(len(index) == len(entries))
    return index


TYPES = {"trace": ("application/zip",), "screenshot": ("image/png", "image/jpeg"),
         "video": ("video/webm", "video/mp4")}


def unpack_report(html, required=()):
    ensure(html.count(MARKER) + html.count(LEGACY) == 1)
    marker, delimiter = (MARKER, b"<") if MARKER in html else (LEGACY, b'"')
    payload, end, _ = html.partition(marker)[2].partition(delimiter)
    ensure(end)
    raw = base64.b64decode(payload.strip(), validate=True)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        index = unique(archive)
        budget = LIMIT

        def load(key):
            nonlocal budget
            entry = index[key]
            ensure(plain(entry) and entry.file_size <= budget)
            with archive.open(entry) as stream:
                data = read_limited(stream)
            budget -= len(data)
            return json.loads(data.decode("utf-8"))

        summary = load("report.json")
        seen = set()
        for file_no, group in enumerate(array(summary, "files"), 1):
            ensure(isinstance(group, dict))
            key = group["fileId"]
            ensure(isinstance(key, str) and re.fullmatch("[a-zA-Z0-9_-]+", key) and key not in seen)
            seen.add(key)
            detail = load(key + ".json")
            ensure(isinstance(detail, dict) and detail["fileId"] == key)
            tests = array(detail, "tests")
            ensure(len(tests) == len(array(group, "tests")))
            for test_no, test in enumerate(tests, 1):
                for result_no, result in enumerate(array(test, "results"), 1):
                    attachments = array(result, "attachments")
                    if required:
                        status = result["status"]
                        ensure(status in ("passed", "failed", "timedOut", "skipped", "interrupted"))
                    if required and status in ("failed", "timedOut"):
                        missing = set(required)
                        for item in attachments:
                            ensure(isinstance(item, dict))
                            for kind in required:
                                if (item.get("path") and item.get("name") == kind
                                        and item.get("contentType") in TYPES[kind]):
                                    missing.discard(kind)
                        yield (file_no, test_no, result_no), None, sorted(missing)
                    for number, item in enumerate(attachments, 1):
                        ensure(isinstance(item, dict))
                        if "path" in item:
                            ensure(isinstance(item["path"], str))
                            is_trace = item.get("name") == "trace" and item.get("contentType") == "application/zip"
                            yield (file_no, test_no, result_no, number), item["path"], is_trace
                        else:
                            ensure("body" in item)


def array(obj, key):
    ensure(isinstance(obj, dict) and isinstance(obj[key], list))
    return obj[key]


def local_files(root):
    cache = {}

    def lookup(name):
        path = root
        for part in name.split("/"):
            if path not in cache:
                entries = {p.name for p in path.iterdir()}
                cache[path] = entries, {entry.casefold() for entry in entries}
            exact, folded = cache[path]
            if part not in exact:
                return "case" if part.casefold() in folded else "missing"
            path = path / part
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                return "link"
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                return "not-file"
            if not stat.S_ISDIR(info.st_mode) and path != root / name:
                return "not-directory"
        return None if stat.S_ISREG(info.st_mode) else "not-file"

    ensure(lookup("index.html") is None)
    with (root / "index.html").open("rb") as stream:
        return read_limited(stream), lookup


def zipped_files(path, prefix):
    with zipfile.ZipFile(path) as archive:
        index = unique(archive)
        entry = index[prefix + "index.html"]
        ensure(plain(entry) and entry.file_size <= LIMIT)
        with archive.open(entry) as stream:
            html = read_limited(stream)
    folded = {k.casefold() for k in index}

    def lookup(name):
        key = prefix + name
        if key not in index:
            return "case" if key.casefold() in folded else "missing"
        return None if plain(index[key]) else "not-file"

    return html, lookup


def resource_present(event, index, allow_empty=False):
    if "file" in event:
        key = event["file"]
    else:
        resource = event.get("sha1")
        ensure(isinstance(resource, str) and resource and "/" not in resource)
        key = "resources/" + resource
    ensure(isinstance(key, str) and 0 < len(key) <= 4096)
    ensure(all(part not in ("", ".", "..") for part in key.split("/")))
    ensure(not any(c in key for c in "\0\\:"))
    info = index.get(key)
    return bool(info and info.orig_filename == key and plain(info) and (allow_empty or info.file_size))


def response_present(event, index):
    snapshot = event.get("snapshot")
    ensure(isinstance(snapshot, dict))
    response = snapshot.get("response", {})
    ensure(isinstance(response, dict))
    content = response.get("content", {})
    ensure(isinstance(content, dict))
    refs = {key: content["_" + key] for key in ("file", "sha1") if "_" + key in content}
    if not refs:
        return True
    ensure(len(refs) == 1)
    size = content.get("size", -1)
    ensure(type(size) is int and size >= -1)
    return resource_present(refs, index, allow_empty=size <= 0)


def trace_issue(data, require_frames=False, response_files=False):
    """Read only event streams inside a bounded in-memory archive."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        index = unique(archive)
        streams = [entry for name, entry in index.items() if name.endswith(".trace")]
        if response_files:
            streams.extend(entry for name, entry in index.items() if name.endswith(".network"))
        if sum(entry.file_size for entry in streams) > LIMIT:
            return "trace-limit"
        events = False
        missing_response = False
        frames = False
        missing = False
        for entry in streams:
            ensure(plain(entry))
            with archive.open(entry) as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    event = json.loads(line.decode("utf-8"))
                    ensure(isinstance(event, dict) and isinstance(event.get("type"), str))
                    if entry.filename.endswith(".network"):
                        if event["type"] == "resource-snapshot" and not response_present(event, index):
                            missing_response = True
                        continue
                    if event["type"] and event["type"] != "context-options":
                        events = True
                    if require_frames and event["type"] == "screencast-frame":
                        frames = True
                        if not resource_present(event, index):
                            missing = True
        if not events:
            return "no-trace-events"
        if require_frames and not frames:
            return "no-trace-frames"
        if missing:
            return "missing-trace-frame"
        return "missing-response-file" if missing_response else None


def check_trace(path, prefix, name, archive, require_frames=False, response_files=False):
    try:
        if archive is None:
            target = path / name
            if target.stat().st_size > LIMIT:
                return "trace-limit"
            with target.open("rb") as stream:
                return trace_issue(read_limited(stream), require_frames, response_files)
        member = archive.getinfo(prefix + name)
        if member.file_size > LIMIT:
            return "trace-limit"
        with archive.open(member) as stream:
            return trace_issue(read_limited(stream), require_frames, response_files)
    except (OSError, ValueError, KeyError, RuntimeError, EOFError, zipfile.BadZipFile,
            OverflowError, zlib.error):
        return "invalid-trace"


class ViewerPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = set()
        self.script = False
        self.invalid = False

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "script" and "src" in fields:
            self.script = True
            ref = fields["src"]
        elif tag == "link" and {"stylesheet", "modulepreload"}.intersection(
                (fields.get("rel") or "").lower().split()):
            ref = fields.get("href")
        else:
            return
        ref = (ref or "").removeprefix("./")
        if safe_path(ref):
            self.refs.add("trace/" + ref)
        else:
            self.invalid = True


def check_viewer(result, lookup, path, prefix, archive, show_paths):
    pages = ("trace/index.html", "trace/snapshot.html")
    assets = {"trace/sw.bundle.js"}
    result["viewer_checked"] = 0

    def record(name, reason):
        issue = "viewer-" + reason
        result["issues"][issue] += 1
        if len(result["examples"]) < 50:
            row = dict(issue=issue)
            if show_paths:
                row["path"] = name
            result["examples"].append(row)

    def present(name):
        result["viewer_checked"] += 1
        issue = lookup(name)
        if not issue:
            size = archive.getinfo(prefix + name).file_size if archive else (path / name).stat().st_size
            if not size:
                issue = "empty"
        if issue:
            record(name, issue)
        return not issue

    for name in pages:
        if not present(name):
            continue
        parser = ViewerPage()
        try:
            with (archive.open(prefix + name) if archive else (path / name).open("rb")) as stream:
                parser.feed(read_limited(stream).decode("utf-8-sig"))
            parser.close()
        except (ValueError, AssertionError):
            record(name, "invalid")
            continue
        if parser.invalid or (name == pages[0] and not parser.script):
            record(name, "invalid")
        if name == "trace/snapshot.html":
            # Playwright 1.52 emits this reference without shipping a file.
            parser.refs.discard("trace/stall.js")
        assets.update(parser.refs)
    for name in sorted(assets.difference(pages)):
        present(name)


def audit(path, prefix="", show_paths=False, traces=False, required=(), require_frames=False,
          viewer=False, response_files=False):
    traces = traces or require_frames or response_files
    ensure(not prefix or (prefix.endswith("/") and safe_path(prefix[:-1])))
    if path.is_dir():
        ensure(not prefix)
        html, lookup = local_files(path)
    else:
        html, lookup = zipped_files(path, prefix)
    with ExitStack() as stack:
        archive = None
        if (traces or viewer) and not path.is_dir():
            archive = stack.enter_context(zipfile.ZipFile(path))
        result = inspect_results(html, lookup, path, prefix, show_paths, traces, archive,
                                 required, require_frames, response_files)
        if viewer:
            check_viewer(result, lookup, path, prefix, archive, show_paths)
        return result


def inspect_results(html, lookup, path, prefix, show_paths, traces, archive, required, require_frames, response_files):
    counts = collections.Counter()
    checked = {}
    examples = []
    trace_results = {}
    failed = 0
    for position, name, detail in unpack_report(html, required):
        if name is None:
            failed += 1
            for kind in detail:
                issue = "no-" + kind
                counts[issue] += 1
                if len(examples) < 50:
                    examples.append(dict(issue=issue, position=position))
            continue
        is_trace = detail
        if name not in checked:
            checked[name] = lookup(name) if safe_path(name) else "nonportable"
        issue = checked[name]
        if traces and is_trace and not issue:
            if name not in trace_results:
                trace_results[name] = check_trace(path, prefix, name, archive, require_frames, response_files)
            issue = trace_results[name]
        if issue:
            counts[issue] += 1
            if len(examples) < 50:
                row = dict(issue=issue, position=position)
                if show_paths and issue != "nonportable":
                    row["path"] = name
                examples.append(row)
    result = dict(files=len(checked), issues=counts, examples=examples)
    if required:
        result["failed_attempts"] = failed
        result["required"] = sorted(set(required))
    if traces:
        result["traces_checked"] = len(trace_results)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("source", type=Path, help="report directory or ZIP archive")
    parser.add_argument("--prefix", default="", help="exact ZIP folder including trailing slash")
    parser.add_argument("--show-paths", action="store_true", help="include local paths in examples")
    parser.add_argument("--require-frames", action="store_true",
                        help="include --traces and require screencast frames with files per attached trace")
    parser.add_argument("--response-files", action="store_true",
                        help="include --traces and check files referenced by network responses")
    parser.add_argument("--viewer", action="store_true",
                        help="check the packaged trace viewer pages and direct local dependencies")
    parser.add_argument("--traces", action="store_true", help="check attached trace ZIP event streams")
    parser.add_argument("--require-on-failure", choices=sorted(TYPES), action="append", default=[],
                        help="require a file reference on each failed or timed out attempt (repeatable)")
    args = parser.parse_args()
    try:
        result = audit(args.source, args.prefix, args.show_paths, args.traces,
                       set(args.require_on_failure), args.require_frames, args.viewer, args.response_files)
    except (OSError, ValueError, KeyError, RuntimeError, EOFError, zipfile.BadZipFile,
            OverflowError, zlib.error):
        print("Cannot inspect report. Check index.html, ZIP prefix, format and limits.", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["issues"]))


if __name__ == "__main__":
    sys.exit(main())
