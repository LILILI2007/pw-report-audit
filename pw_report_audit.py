"""Check Playwright HTML report attachments in a folder or ZIP, offline."""
import argparse
import base64
import collections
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


def unpack_report(html):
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
                    for number, item in enumerate(array(result, "attachments"), 1):
                        ensure(isinstance(item, dict))
                        if "path" in item:
                            ensure(isinstance(item["path"], str))
                            yield (file_no, test_no, result_no, number), item["path"]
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


def audit(path, prefix="", show_paths=False):
    ensure(not prefix or (prefix.endswith("/") and safe_path(prefix[:-1])))
    if path.is_dir():
        ensure(not prefix)
        html, lookup = local_files(path)
    else:
        html, lookup = zipped_files(path, prefix)
    counts = collections.Counter()
    checked = {}
    examples = []
    for position, name in unpack_report(html):
        if name not in checked:
            checked[name] = lookup(name) if safe_path(name) else "nonportable"
        issue = checked[name]
        if issue:
            counts[issue] += 1
            if len(examples) < 50:
                row = dict(issue=issue, position=position)
                if show_paths and issue != "nonportable":
                    row["path"] = name
                examples.append(row)
    return dict(files=len(checked), issues=counts, examples=examples)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("source", type=Path, help="report directory or ZIP archive")
    parser.add_argument("--prefix", default="", help="exact ZIP folder including trailing slash")
    parser.add_argument("--show-paths", action="store_true", help="include local paths in examples")
    args = parser.parse_args()
    try:
        result = audit(args.source, args.prefix, args.show_paths)
    except (OSError, ValueError, KeyError, RuntimeError, EOFError, zipfile.BadZipFile,
            OverflowError, zlib.error):
        print("Cannot inspect report. Check index.html, ZIP prefix, format and limits.", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["issues"]))


if __name__ == "__main__":
    sys.exit(main())
