# SEC Historical Society research MCP

The optional read-only MCP process is separate from the PDF Enhancer server:
it does not inspect open documents, send local files, or change OCR output.

1. Install the [Python MCP SDK](https://github.com/modelcontextprotocol/python-sdk)
   (`python -m pip install 'mcp>=1.12,<2'`) in an isolated Python environment.
2. Install Poppler if you want PDF transcript search; `pdftotext` must be on PATH.
3. Register that environment's Python interpreter and the absolute path to
   `research/sechistorical.py` as a stdio MCP server in your client.

`search_society` queries the Society's public WordPress catalogues and legacy
oral-history index. It distinguishes interviews and editorial exhibitions/posts
from hosted primary-source catalogue records. First say
`search_society(query="William Dentzer", collection="oral-history")` to retrieve
the July 20, 2011 record, its edited transcript PDF, and original audio links.
The interview identifier is based on the archive's record anchor. WordPress
records use the collection and numeric record ID, not the mutable URL slug.

`search_society_source` searches bounded public HTML or PDF text, including an
existing OCR layer, on Society hosts only. Use the transcript URL from the search
response as `source_url` and a term such as `book-entry`. PDF hits provide a
1-based viewer-page link, not a printed page number. Scans without a text layer
need local OCR first; there is no whole-archive PDF index or automatic re-OCR.
A source failure is reported separately rather than interpreted as no matches.
