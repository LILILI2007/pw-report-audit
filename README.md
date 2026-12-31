# PW Report Audit

Check the Playwright HTML report you are about to send. An index page
can open even when the screenshots it references never made it into the
ZIP. See [Playwright #43771](https://github.com/microsoft/playwright/issues/43771).

This offline CLI reads the embedded report metadata and compares each
file-backed result attachment with the actual folder or ZIP listing.
It does not execute report JavaScript, extract files, read attachment
contents by default or contact remote servers.

## Get started

Download and unpack the source ZIP from Releases. Use Python 3.9 or
newer. There are no pip packages to install. From the source directory,
replace the example paths with your report location.

```sh
python pw_report_audit.py ../playwright-report
python pw_report_audit.py ../report.zip
python pw_report_audit.py ../download.zip --prefix playwright-report/
```

The first command expects a directory containing `index.html`. The second
expects it at the ZIP root. For nested reports use the third form with
the exact directory prefix, including the final slash. To verify your
installation without a Playwright project, run `python -B -m unittest -v`.

## Read the result

For example, when one attachment has been left out, the CLI can print
the following JSON and exit 1.

```json
{"files":1,"issues":{"missing":1},"examples":[{"issue":"missing","position":[1,2,1,3]}]}
```

The position means file group 1, test 2, result 1, attachment 3. All
numbers start at one and include inline attachments in the ordering.
`files` counts distinct referenced path strings. Issue totals count
references, including repeated uses. The first 50 examples are shown.
Use `--show-paths` locally to include supported relative paths. Review
them for sensitive information before sharing.

* **missing** or **case** — restore the file and match the original
  spelling exactly, including directory names. Repackage the entire
  report, then rerun the check against the delivered ZIP.
* **nonportable** — check for custom attachment URLs or unsupported
  paths. Only relative slash-separated names using ASCII letters,
  digits, dots, underscores, plus and hyphen are checked. Paths over
  4096 characters and components ending in dots are rejected.
* **link**, **not-directory** or **not-file** — use ordinary files
  and directories. ZIP members marked as links or encrypted are not
  accepted as regular attachments.

Exit 0 means no detected issues, including reports with no file
references. Exit 2 means a usage, input or format error. For CI,
run after report generation and packaging, before sharing. A failing
test can still produce a complete report.

## Require evidence for failed attempts

Recording a video does not always attach it to the report
([Playwright #33720](https://github.com/microsoft/playwright/issues/33720)).
Use this optional policy when every failure should have evidence.

```sh
python pw_report_audit.py ../report.zip --require-on-failure screenshot --require-on-failure trace --traces
```

Repeat the flag for any combination of these exact attachment names and
media types. Each must have a nonempty file path.

* `screenshot` accepts image/png or image/jpeg
* `video` accepts video/webm or video/mp4
* `trace` accepts application/zip

The JSON adds `required` and `failed_attempts`. Each result with status
`failed` or `timedOut` counts, including expected failures and attempts
that pass on retry. Passed, skipped and interrupted attempts are excluded.
A missing or unknown status is an input error in this mode. If your policy
records only on the first retry, this check will flag other failures.

A missing reference produces `no-screenshot`, `no-video` or `no-trace` with
a three-number position (file group, test, attempt). A reference to a
missing file still produces `missing` with the attachment number as well.
Custom names and inline bodies do not satisfy this policy. This check does
not decode images or videos. Add `--traces` to inspect trace contents.

## Check traces that exist but have no events

A trace ZIP can contain only metadata after a recording failure. See
[Playwright #42423](https://github.com/microsoft/playwright/issues/42423).
Run the optional check locally on trusted reports.

```sh
python pw_report_audit.py ../playwright-report --traces
python pw_report_audit.py ../download.zip --prefix playwright-report/ --traces
```

This also reads attachments named `trace` with type `application/zip`.
It inspects each distinct accessible trace once (`traces_checked`).
Ordinary attachments keep their presence checks. No traces is allowed.

* **no-trace-events** means no `.trace` stream contains a typed JSON
  event beyond context-options. Re-record the affected test in a fresh
  context and check the downloaded report again.
* **invalid-trace** means the trace could not be read as a supported
  ZIP with newline-delimited JSON event objects. Compare with the
  original recording before publishing.
* **trace-limit** means the trace ZIP or its combined uncompressed
  event streams exceed 64 MiB. Inspect large traces separately.

A test-only stream can pass even when browser events are absent.
This cannot establish completeness, inspect network resources or
guarantee playback. Trace data can be sensitive. Keep it private.

## Require recorded frames in attached traces

```sh
python pw_report_audit.py report.zip --require-frames --require-on-failure trace
```

Use this when you expect a filmstrip. [Playwright #43591](https://github.com/microsoft/playwright/issues/43591)
illustrates a trace with no screencast frames. The flag includes --traces
and checks each attached trace independently. It does not require any
trace attachments by itself. Add --require-on-failure trace as above to
also catch failed attempts with no trace reference.

* **no-trace-frames** means events exist, but none is a screencast-frame.
  Check screenshot recording and whether the test opened a visible page.
  API-only tests and intentionally disabled screenshots can trigger this.
* **missing-trace-frame** means a referenced image is absent, empty or
  not a regular unencrypted entry. Compare the trace ZIP with the original.
  The issue counts affected attachment occurrences, not missing images.
* Missing or unsupported frame locators give **invalid-trace**.
  Tested with Chromium traces using Playwright Test 1.52.0 (resources/
  plus sha1) and 1.66.1 (file). This checks ZIP metadata only. It does
  not decode images, check every page has frames or verify continuity.

## Check recorded response files

```sh
python pw_report_audit.py report.zip --response-files
```

This includes --traces and reads the .network event streams within the
same combined 64 MiB limit. For resource-snapshot events it checks explicit
response.content references (_sha1 under resources/ or a direct _file).
A missing-response-file means a referenced member is absent, is not a
regular file or is empty despite a declared positive size. Compare with
the original trace before sharing a repackaged archive. Check the viewer
separately if the file exists but the response still fails to display.

Network activity is optional. Inline responses and responses without file
references are skipped. The check uses member metadata and does not read
response bodies, print URLs or compare encoded lengths. Each trace reports
one issue at a time. Frame findings take precedence over missing responses.

## Check a bundled trace viewer

A trace ZIP can be intact while the report is missing the JavaScript
that opens it. Before publishing a report with local trace viewing, run

```sh
python pw_report_audit.py ../report.zip --viewer --traces
```

The independent --viewer flag requires trace/index.html, trace/snapshot.html
and trace/sw.bundle.js even if no trace is attached. It reads the two HTML
pages (64 MiB each) and checks their direct script sources, stylesheets
and module preloads. Restore the full trace/ folder from the same run if
anything is missing. Generated filenames can change between versions.

viewer_checked counts distinct files checked, separate from attachments.
Viewer examples have no attachment position. Use --show-paths locally.
The viewer- prefix applies to file issues such as missing and case.
viewer-empty means zero bytes. viewer-invalid means an unreadable or
oversized HTML document, an index without an external script, or a reference
outside the supported simple relative path format. Use this for standard
local bundles only. The snapshot page reference to stall.js is ignored
because Playwright 1.52.0 emits it without a corresponding file.
Optional manifests, icons, module imports, service
worker behavior, HTTP routing and browser rendering are outside this check.

## Scope

Tested locally on Windows with HTML reports from Playwright Test
1.52.0 and 1.66.1. The reader recognizes the inline script assignment
and template forms of the Base64 report ZIP seen in those versions.
It follows the file IDs in report.json to the detailed result records.
Report internals can change. Inline bodies and unreferenced files are
ignored. The default checks attachment presence only. It cannot verify content,
rendering, remote URLs or archive extraction safety.

Use trusted reports on a quiet filesystem. Limits are 64 MiB for
index.html, 64 MiB total for the JSON entries read and 100,000 entries
per ZIP. Duplicate member names are rejected. Parsing and directory
indexes can require more memory than the compressed input size.

MIT licensed. Independent project.
