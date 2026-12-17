# Plan and verify public Wayback captures

PDF Enhancer's optional archive utility uses the
[Mearman Wayback MCP server](https://github.com/Mearman/mcp-wayback-machine)
for Save Page Now submissions and CDX verification. It does not send an
open PDF, source file, OCR text, cookies, or sign-in credentials.

Install the Python MCP SDK (`mcp>=1.12,<2`) into an isolated environment
and install the reviewed Wayback MCP package (`mcp-wayback-machine@3.7.1`).
Use the executable's absolute path. Set `WAYBACK_ACCESS_KEY` and
`WAYBACK_SECRET_KEY` in the environment only if needed; do not put them
in an argument or commit them.

First generate a local plan from public HTML. For example:

```sh
scope='https://dtcclearning.com/helpfiles/dda/tokenization_service/Content/Topics/tokenization_srvc/'
python research/wayback.py plan "${scope}welcome.htm" --scope "$scope" > plan.json
```

Review the plan for scope, omissions, errors, and truncation before publishing.
Discovery follows same-origin directory links; redirects, query-bearing links,
linked files, and pages discoverable only through rendered JavaScript are not
followed. Add these pages explicitly as `--seed` inputs or edit the plan when
their public HTTPS URLs are confirmed. Plan never contacts the Wayback Machine.
Specify a larger containing directory only when those pages are meant to be in
the batch. The tool cannot prove that a navigation tree lists every topic.

Only after review and the user's permission to archive the listed URLs publicly:

```sh
python research/wayback.py capture plan.json \
  --mcp-program /absolute/path/to/mcp-wayback-machine \
  --confirm-public "$scope" > capture-report.json
```

The report contains every submitted page's state, a replay URL and 14-digit
timestamp when verified, and a reason otherwise. `--reuse-existing` can reuse
verified previous snapshots; by default, verify a CDX result for that exact URL
at or after the request. `--screenshot` additionally requests a screenshot.
Outlink crawling is disabled to preserve the approved scope.

A job ID means submitted, not successful. Unverified entries may be indexed
later; look up the job/URL before resubmitting. Verification uses bounded backoff,
and the MCP server handles HTTP Retry-After. Progress is printed to stderr, the
JSON report goes to stdout, and failed or unverified URLs produce a nonzero exit.
