import unittest
from unittest.mock import patch

from research import sechistorical as sec


class SocietyTests(unittest.TestCase):
  def test_interview_provenance_and_direct_urls(self):
    fixture = """<dt id="Dentzer"><div>20 July 2011</div><h3>William Dentzer</h3></dt>
    <dd><a href="/collection/oral-histories/20110720_Dentzer_William_T.pdf">Transcript</a>
    <source src="/collection/oral-histories/20110720_Dentzer_William.mp3">
    <a href="https://other.example/collection/oral-histories/example.pdf">Bad</a></dd>"""
    (record,) = list(sec.interviews(fixture, "a-d"))
    self.assertEqual(record["kind"], "society_oral_history")
    self.assertIn("20 July 2011", record["metadata"])
    self.assertEqual(record["id"], "sechs:oral-history:Dentzer")
    self.assertTrue(record["transcript"].startswith(sec.LEGACY))
    self.assertTrue(record["recordUrl"].endswith("#Dentzer"))

  def test_catalogue_provenance_does_not_confuse_primary_and_editorial(self):
    fixture = b'[{"id":2,"link":"https://sechistorical.org/digital-archive/example/","title":{"rendered":"Example"}}]'
    with patch.object(sec, "download", return_value=(fixture, "application/json")):
      records = sec.search_society("example", "digital-archive")["records"]
    self.assertEqual(records[0]["kind"], "hosted_primary_source")

  def test_pdf_pinpoints_and_non_pdf_rejection(self):
    url = sec.LEGACY + "/collection/oral-histories/transcript.pdf"
    with patch.object(sec, "download", return_value=(b"%PDF-test", "application/pdf")), \
        patch.object(sec, "readPdfText", return_value=["intro", "Discussion of book-entry settlement."]):
      report = sec.search_society_source(url, "book-entry settlement")
    self.assertEqual(report["hits"][0]["url"], url + "#page=2")
    with self.assertRaises(ValueError):
      sec.readPdfText(b"<html>not a PDF</html>")

  def test_non_society_url_or_query_is_rejected(self):
    for url in ("https://sechistorical.org.evil.example/a", "http://sechistorical.org/a",
                "https://user@sechistorical.org/a", "https://sechistorical.org/a?token=secret"):
      with self.assertRaises(ValueError):
        sec.sourceUrl(url)


if __name__ == "__main__":
  unittest.main()
