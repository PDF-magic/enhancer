"""Plan and verify Wayback captures through an explicitly configured local MCP."""

import argparse
import asyncio
import datetime as dt
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import sys
from collections import deque
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

MAX_URLS = 100
MAX_HTML = 2 * 1024 * 1024
ARCHIVED = re.compile(r"(?m)^\s*(?:-\s*)?URL:\s*(https://web\.archive\.org/web/(\d{14})/(https://[^\s]+))\s*$")


def normalize(url):
  if not isinstance(url, str) or len(url) > 2048 or re.search(r"[\s\\]", url):
    raise ValueError("Invalid URL.")
  p = urlsplit(url)
  host = p.hostname
  if (p.scheme != "https" or not host or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host)
      or p.netloc.lower() not in (host, host + ":443")
      or p.query or "%" in p.path or any(part in (".", "..") for part in p.path.split("/"))
      or host.endswith((".local", ".localhost", ".internal", ".test", ".example"))):
    raise ValueError("Use a public HTTPS documentation URL with no credentials, alternate port, query, or encoded path.")
  try:
    ipaddress.ip_address(host)
  except ValueError:
    return p._replace(netloc=host, path=p.path or "/", fragment="").geturl()
  raise ValueError("Use a public hostname rather than an IP address.")


def publicAddresses(host):
  addresses = set(info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
  if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
    raise ValueError("The documentation hostname does not resolve exclusively to public addresses.")
  return sorted(addresses)


def readHtml(url):
  p = urlsplit(url)
  ips = publicAddresses(p.hostname)

  class PublicConnection(http.client.HTTPSConnection):
    def connect(self):
      last = None
      for ip in ips:
        try:
          sock = socket.create_connection((ip, 443), timeout=self.timeout)
          try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
          except Exception:
            sock.close()
            raise
          return
        except OSError as error:
          last = error
      raise last or OSError("Could not connect to the public host.")

  with PublicConnection(p.hostname, timeout=8, context=ssl.create_default_context()) as connection:
    connection.request("GET", p.path, headers={"Accept": "text/html", "User-Agent": "PDF-Magic archive planner"})
    with connection.getresponse() as response:
      if response.status != 200 or response.headers.get_content_type() != "text/html":
        raise ValueError(f"Expected a public HTML page, got HTTP {response.status}; redirects are not followed.")
      raw = response.read(MAX_HTML + 1)
      if len(raw) > MAX_HTML:
        raise ValueError("Page exceeds the discovery size limit.")
      return raw.decode("utf-8", errors="replace")


class Links(HTMLParser):
  def __init__(self):
    super().__init__()
    self.hrefs = []

  def handle_starttag(self, tag, attrs):
    if tag == "a":
      href = dict(attrs).get("href")
      if href:
        self.hrefs.append(href)


def within(url, scope):
  target = urlsplit(url)
  root = urlsplit(scope)
  return target.netloc == root.netloc and target.path.startswith(root.path)


def discover(start, scope=None, limit=MAX_URLS, read=readHtml, seeds=()):
  start = normalize(start)
  if scope is None:
    p = urlsplit(start)
    scope = p._replace(path=p.path.rsplit("/", 1)[0] + "/").geturl()
  scope = normalize(scope)
  if not urlsplit(scope).path.endswith("/") or not within(start, scope):
    raise ValueError("Scope must be a containing directory URL ending in a slash.")
  if type(limit) is not int or not 1 <= limit <= MAX_URLS:
    raise ValueError(f"Use a discovery limit between 1 and {MAX_URLS}.")
  initial = [start, *(normalize(seed) for seed in seeds)]
  if any(not within(seed, scope) for seed in initial):
    raise ValueError("Every seed must belong to the same documentation scope.")
  pending = deque(dict.fromkeys(initial))
  seen, urls, errors = set(pending), [], {}
  for _ in range(limit):
    if not pending:
      break
    current = pending.popleft()
    try:
      markup = read(current)
    except (OSError, ValueError, http.client.HTTPException) as error:
      errors[current] = str(error)
      continue
    urls.append(current)
    parser = Links()
    parser.feed(markup)
    for href in parser.hrefs:
      try:
        candidate = normalize(urljoin(current, href))
      except ValueError:
        continue
      path = urlsplit(candidate).path.rstrip("/").rsplit("/", 1)[-1]
      if (within(candidate, scope) and candidate not in seen
          and (candidate.endswith("/") or "." not in path or path.lower().endswith((".htm", ".html")))):
        seen.add(candidate)
        pending.append(candidate)
  return {"version": 1, "scope": scope, "urls": urls, "discoveryErrors": errors,
          "truncated": bool(pending)}


def readPlan(path):
  with open(path, "rb") as inputFile:
    raw = inputFile.read(512_001)
  if len(raw) > 512_000:
    raise ValueError("Plan exceeds the size limit.")
  plan = json.loads(raw)
  if not isinstance(plan, dict) or plan.get("version") != 1 or type(plan.get("urls")) is not list:
    raise ValueError("Expected a version 1 JSON capture plan.")
  scope = normalize(plan["scope"])
  urls = list(dict.fromkeys(normalize(url) for url in plan["urls"]))
  if (not 1 <= len(urls) <= MAX_URLS or not urlsplit(scope).path.endswith("/")
      or any(not within(url, scope) for url in urls)):
    raise ValueError("The reviewed plan must contain only URLs inside its directory scope.")
  return scope, urls


def verifiedCapture(response, url, since=""):
  for replay, stamp, original in sorted(ARCHIVED.findall(response), key=lambda x: x[1], reverse=True):
    try:
      dt.datetime.strptime(stamp, "%Y%m%d%H%M%S")
      if stamp >= since and normalize(original) == url:
        return {"archiveUrl": replay, "timestamp": stamp}
    except ValueError:
      continue
  return None


def redact(value):
  out = str(value)
  for key in ("WAYBACK_ACCESS_KEY", "WAYBACK_SECRET_KEY"):
    secret = os.environ.get(key)
    if secret:
      out = out.replace(secret, "[redacted]")
  return " ".join(out.split())[:350]


async def process(urls, call, *, reuse=False, screenshot=False, attempts=4,
                  sleep=asyncio.sleep, now=lambda: dt.datetime.now(dt.timezone.utc), progress=lambda text: None):
  results = []
  for index, url in enumerate(urls, start=1):
    row = {"url": url}
    progress(f"{index}/{len(urls)}: {url}")
    search = {"url": url, "matchType": "exact", "filter": ["statuscode:200"], "limit": 10}
    try:
      if reuse:
        found = verifiedCapture(await call("search_archives", search), url)
        if found:
          results.append({**row, "status": "already_archived", **found})
          continue
      start = now()
      since = start.strftime("%Y%m%d%H%M%S")
      token = await call("save_url", {"url": url, "captureScreenshot": screenshot,
                                      "captureOutlinks": False, "forceGet": True})
      job = re.search(r"(?m)^Job ID: ([\w-]{1,100})$", token)
      if job:
        row["jobId"] = job[1]
    except Exception as error:
      row.update(status="failed", reason=redact(error))
      results.append(row)
      continue
    row.update(status="unverified", reason="Submission accepted; no matching fresh CDX capture was verified.")
    for attempt in range(attempts):
      await sleep(5 * (2 ** attempt))
      try:
        found = verifiedCapture(await call("search_archives", {**search, "from": start.strftime("%Y%m%d")}),
                                url, since)
        if found:
          row.update(status="newly_archived", **found)
          del row["reason"]
          break
      except Exception as error:
        row["reason"] = "Not verified: " + redact(error)
    progress(row["status"])
    results.append(row)
  return results


async def capture(args):
  from mcp import ClientSession, StdioServerParameters
  from mcp.client.stdio import stdio_client
  scope, urls = readPlan(args.plan)
  publicAddresses(urlsplit(scope).hostname)
  if args.confirm_public != scope:
    raise ValueError("Supply --confirm-public with the plan's exact scope before sending URLs to Wayback.")
  executable = Path(args.mcp_program)
  if not executable.is_absolute() or not executable.is_file():
    raise ValueError("Supply the absolute path of the trusted, installed Wayback MCP executable.")
  env = {key: os.environ[key] for key in ("PATH", "HOME", "WAYBACK_ACCESS_KEY", "WAYBACK_SECRET_KEY")
         if key in os.environ}
  async with stdio_client(StdioServerParameters(command=str(executable), env=env)) as (reader, writer):
    async with ClientSession(reader, writer, read_timeout_seconds=dt.timedelta(seconds=100)) as client:
      await client.initialize()
      async def call(name, fields):
        output = await client.call_tool(name, fields)
        text = "\n".join(block.text for block in output.content if getattr(block, "type", None) == "text")
        if output.isError or not text:
          raise ValueError(redact(text) or "Wayback MCP returned no result.")
        return text
      return await process(urls, call, reuse=args.reuse_existing, screenshot=args.screenshot,
                           progress=lambda text: print(text, file=sys.stderr))


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  commands = parser.add_subparsers(dest="command", required=True)
  plan = commands.add_parser("plan", help="Read public HTML and propose a local capture list.")
  plan.add_argument("url")
  plan.add_argument("--scope")
  plan.add_argument("--seed", action="append", default=[])
  plan.add_argument("--limit", type=int, default=MAX_URLS)
  submit = commands.add_parser("capture", help="Archive the reviewed list through the configured MCP.")
  submit.add_argument("plan")
  submit.add_argument("--confirm-public", required=True)
  submit.add_argument("--mcp-program", required=True)
  submit.add_argument("--reuse-existing", action="store_true")
  submit.add_argument("--screenshot", action="store_true")
  args = parser.parse_args(argv)
  try:
    if args.command == "plan":
      result = discover(args.url, args.scope, args.limit, seeds=args.seed)
      print(json.dumps(result, indent=2))
      return 0 if result["urls"] and not result["discoveryErrors"] and not result["truncated"] else 1
    results = asyncio.run(capture(args))
    print(json.dumps({"results": results}, indent=2))
    return int(any(row["status"] not in ("newly_archived", "already_archived") for row in results))
  except (OSError, ValueError, ImportError, KeyError) as error:
    parser.exit(2, redact(error) + "\n")


if __name__ == "__main__":
  raise SystemExit(main())
