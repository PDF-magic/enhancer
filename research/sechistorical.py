"""Read-only SEC Historical Society catalogue and transcript tools."""

import html
import json
import re
import subprocess
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SITE = "https://sechistorical.org"
LEGACY = "https://demo.sechistorical.org"
HOSTS = {"sechistorical.org", "www.sechistorical.org", "demo.sechistorical.org"}
CATALOGUES = {"digital-archive": "hosted_primary_source",
              "exhibition": "society_editorial", "posts": "society_editorial"}
INTERVIEW_INDEXES = ("a-d", "e-g", "h-k", "l-n", "o-r", "s-t", "u-z")
MAX_PAGE = 4 * 1024 * 1024
MAX_PDF = 16 * 1024 * 1024


def sourceUrl(url):
  p = urlsplit(url)
  if (p.scheme != "https" or p.hostname not in HOSTS or p.port not in (None, 443)
      or p.username is not None or p.password is not None or p.query):
    raise ValueError("Use a public HTTPS Society source URL without query parameters.")
  return p._replace(fragment="").geturl()


class SocietyRedirects(HTTPRedirectHandler):
  def redirect_request(self, request, fp, code, message, headers, newUrl):
    p = urlsplit(newUrl)
    if p.query or sourceUrl(newUrl) != newUrl:
      raise ValueError("Unexpected Society redirect.")
    return super().redirect_request(request, fp, code, message, headers, newUrl)


def download(url, limit=MAX_PAGE, *, catalogue=False):
  if catalogue:
    if not url.startswith(SITE + "/wp-json/wp/v2/"):
      raise ValueError("Invalid Society catalogue endpoint.")
  else:
    url = sourceUrl(url)
  opener = build_opener(SocietyRedirects())
  with opener.open(Request(url, headers={"User-Agent": "PDF-Magic-Enhancer/archival-research"}),
                   timeout=12) as result:
    data = result.read(limit + 1)
    if len(data) > limit:
      raise ValueError("Society source exceeds download limit.")
    return data, result.headers.get_content_type()


class PlainText(HTMLParser):
  def __init__(self):
    super().__init__(convert_charrefs=True)
    self.parts = []
    self.ignore = 0

  def handle_starttag(self, tag, attrs):
    if tag in ("script", "style"):
      self.ignore += 1
    elif tag in ("br", "p", "div", "li", "section", "h1", "h2", "h3"):
      self.parts.append(" ")

  def handle_endtag(self, tag):
    if tag in ("script", "style"):
      self.ignore = max(0, self.ignore - 1)

  def handle_data(self, data):
    if not self.ignore:
      self.parts.append(data)

  def text(self):
    return " ".join("".join(self.parts).split())


def plain(value):
  parser = PlainText()
  parser.feed(value or "")
  return parser.text()


def matches(record, query):
  return all(term in record.casefold() for term in query.casefold().split())


def interviews(raw, index):
  base = f"{LEGACY}/museum/oral-histories/{index}/"
  for match in re.finditer(r'<dt\b[^>]*\bid=["\']([^"\']+)["\'][^>]*>(.*?)</dt>\s*<dd\b[^>]*>(.*?)</dd>',
                           raw, re.I | re.S):
    nameTag = re.search(r"<h3\b[^>]*>(.*?)</h3>", match[2], re.I | re.S)
    if not nameTag:
      continue
    title = plain(nameTag[1])
    metadata = plain(match[2])
    parts = {}
    for link in re.findall(r'(?:href|src)=["\']([^"\']+)["\']', match[3], re.I):
      candidate = urljoin(base, html.unescape(link))
      path = urlsplit(candidate).path
      if not path.startswith("/collection/oral-histories/") or not path.endswith((".pdf", ".mp3")):
        continue
      try:
        parts.setdefault("transcript" if path.endswith(".pdf") else "audio", sourceUrl(candidate))
      except ValueError:
        continue
    yield {"id": f"sechs:oral-history:{match[1]}", "title": title, "metadata": metadata,
           "kind": "society_oral_history", "recordUrl": base + "#" + match[1],
           "provenance": "SEC Historical Society oral-history index", **parts}


def search_society(query: str, collection: str = "all", limit: int = 10):
  """Find public SEC Historical Society records by words in catalogue metadata."""
  query = query.strip()
  if not query or len(query) > 120 or type(limit) is not int or not 1 <= limit <= 20:
    raise ValueError("Use a query of 1–120 characters and a limit of 1–20.")
  if collection not in {"all", "oral-history", *CATALOGUES}:
    raise ValueError("Unknown Society collection.")
  sources = ["oral-history", *CATALOGUES] if collection == "all" else [collection]
  results, errors = [], {}
  for kind in sources:
    try:
      if kind == "oral-history":
        for index in INTERVIEW_INDEXES:
          try:
            data, _ = download(f"{LEGACY}/museum/oral-histories/{index}/")
            hits = interviews(data.decode("utf-8", errors="replace"), index)
            results.extend(r for r in hits if matches(r["metadata"], query))
          except (OSError, ValueError) as error:
            errors[f"oral-history:{index}"] = str(error)
          if len(results) >= limit:
            break
      else:
        args = urlencode({"search": query, "per_page": limit, "_fields": "id,link,title,excerpt"})
        data, _ = download(f"{SITE}/wp-json/wp/v2/{kind}?{args}", catalogue=True)
        for row in json.loads(data):
          results.append({"id": f"sechs:{kind}:{row['id']}", "title": plain(row["title"]["rendered"]),
                          "kind": CATALOGUES[kind], "recordUrl": sourceUrl(row["link"]),
                          "summary": plain(row.get("excerpt", {}).get("rendered"))[:480],
                          "provenance": f"SEC Historical Society catalogue ({kind})"})
    except (OSError, ValueError, KeyError, TypeError) as error:
      errors[kind] = str(error)
    if len(results) >= limit:
      break
  return {"records": results[:limit], "sourceErrors": errors}


def readPdfText(data):
  if not data.startswith(b"%PDF-"):
    raise ValueError("The Society URL did not return a PDF.")
  try:
    result = subprocess.run(["pdftotext", "-layout", "-f", "1", "-l", "250", "-", "-"],
                            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=35, check=True)
  except FileNotFoundError as error:
    raise ValueError("Install Poppler's pdftotext to search PDF transcripts.") from error
  except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as error:
    raise ValueError("Could not extract text from the Society PDF.") from error
  text = result.stdout.decode("utf-8", errors="replace")
  return text.split("\f")


def search_society_source(source_url: str, query: str, limit: int = 10):
  """Search existing PDF/OCR text or public HTML at an official Society URL."""
  url = sourceUrl(source_url)
  query = query.strip()
  if not query or len(query) > 120 or type(limit) is not int or not 1 <= limit <= 20:
    raise ValueError("Use a query of 1–120 characters and a limit of 1–20.")
  urlIsPdf = urlsplit(url).path.lower().endswith(".pdf")
  data, mime = download(url, MAX_PDF if urlIsPdf else MAX_PAGE)
  if urlIsPdf:
    pages = readPdfText(data)
    if not any(page.strip() for page in pages):
      return {"source": url, "hits": [], "coverage": "No text layer. Run local OCR before searching this scan."}
  elif mime == "text/html":
    pages = [plain(data.decode("utf-8", errors="replace"))]
  else:
    raise ValueError("Only Society HTML pages and PDF transcripts are searchable.")
  hits = []
  for index, page in enumerate(pages, start=1):
    paragraphs = re.split(r"\n\s*\n", page) if urlIsPdf else re.split(r"(?<=[.!?])\s+", page)
    for part in paragraphs:
      snippet = " ".join(part.split())
      if matches(snippet, query):
        first = snippet.casefold().find(query.casefold().split()[0])
        start = max(0, first - 120)
        hits.append({"page": index if urlIsPdf else None,
                     "url": f"{url}#page={index}" if urlIsPdf else url,
                     "snippet": snippet[start:start + 350]})
        if len(hits) >= limit:
          break
    if len(hits) >= limit:
      break
  return {"source": url, "hits": hits, "coverage": "First 250 PDF viewer pages." if urlIsPdf else "Public HTML text."}


def main():
  from mcp.server.fastmcp import FastMCP
  server = FastMCP("SEC Historical Society")
  server.tool()(search_society)
  server.tool()(search_society_source)
  server.run(transport="stdio")


if __name__ == "__main__":
  main()
