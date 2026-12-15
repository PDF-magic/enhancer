import importlib.util
import json
from http.client import RemoteDisconnected
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ocr.punctuation import tilde_candidates, tilde_change_warning


def load_script(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[2] / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


STA_TEXT = ("DTC is subject to regulations adopted by the Commission, but as a "
            "self~regulatory organization it also may adopt its own rules and regulations")


def decision(text=STA_TEXT):
    return {"id": "p0001-b0001", "type": "body", "confidence": 0.99,
            "text": text.replace("self~regulatory", "self-regulatory"),
            "tilde_corrections": [{"offset": text.index("~"), "confidence": 0.99,
                "visual_evidence": "The scan shows a short straight horizontal hyphen after self."}]}


class PunctuationTests(unittest.TestCase):
    def test_ollama_retries_dropped_connections_and_server_restart(self):
        reviewer = load_script("punctuation_reviewer", "ocr/review.py")
        responses = [RemoteDisconnected(), URLError(ConnectionRefusedError()),
                     HTTPError("http://localhost/chat", 500, "Internal Server Error", {}, None),
                     BytesIO(b'{"message":{"content":"reviewed"}}')]
        with patch.object(reviewer.urllib.request, "urlopen", side_effect=responses) as send, \
             patch.object(reviewer, "review_cooldown", return_value=0) as cooldown, \
             patch.object(reviewer.time, "sleep") as wait:
            self.assertEqual(reviewer.ollama_chat("http://localhost/chat", "model", "prompt", b"image", ""), "reviewed")
        self.assertEqual(send.call_count, 4)
        cooldown.assert_called_once()
        self.assertEqual([call.args[0] for call in wait.call_args_list], [2, 5, 15])

    def test_ollama_reports_persistent_http_500_after_bounded_retries(self):
        reviewer = load_script("punctuation_reviewer", "ocr/review.py")
        error = HTTPError("http://localhost/chat", 500, "Internal Server Error", {}, None)
        with patch.object(reviewer.urllib.request, "urlopen", side_effect=error) as send, \
             patch.object(reviewer.time, "sleep") as wait:
            with self.assertRaisesRegex(reviewer.OllamaRequestError, "HTTP 500 for model"):
                reviewer.ollama_chat("http://localhost/chat", "model", "prompt", b"image", "")
        self.assertEqual(send.call_count, 5)
        self.assertEqual([call.args[0] for call in wait.call_args_list], [2, 5, 15, 30])

    def test_ollama_reports_an_http_model_error_without_retrying(self):
        reviewer = load_script("punctuation_reviewer", "ocr/review.py")
        error = HTTPError("http://localhost/chat", 404, "Not Found", {}, None)
        with patch.object(reviewer.urllib.request, "urlopen", side_effect=error) as send:
            with self.assertRaisesRegex(reviewer.OllamaRequestError, "HTTP 404 for model"):
                reviewer.ollama_chat("http://localhost/chat", "model", "prompt", b"image", "")
        send.assert_called_once()

    def test_resume_discards_only_an_interrupted_checkpoint_record(self):
        reviewer = load_script("punctuation_reviewer", "ocr/review.py")
        with tempfile.TemporaryDirectory() as folder:
            checkpoint = Path(folder) / "review.jsonl"
            saved = b'{"page":1}\n{"page":3}\n'
            checkpoint.write_bytes(saved + b'{"page":')
            self.assertEqual(reviewer.completed_pages(checkpoint), {1, 3})
            self.assertEqual(checkpoint.read_bytes(), saved)

    def test_sta_petition_verified_hyphen(self):
        reviewed = decision()
        self.assertEqual(tilde_candidates(STA_TEXT)[0]["offset"], STA_TEXT.index("~"))
        self.assertIsNone(tilde_change_warning(STA_TEXT, reviewed["text"], reviewed))

    def test_unsupported_or_ambiguous_corrections_are_rejected(self):
        for value in (None, [], [{"offset": 0, "confidence": 1, "visual_evidence": "hyphen"}],
                      [{"offset": STA_TEXT.index("~"), "confidence": 0.97, "visual_evidence": "blurry"}],
                      [{"offset": STA_TEXT.index("~"), "confidence": 1, "visual_evidence": ""}],
                      [{"offset": STA_TEXT.index("~"), "confidence": float("nan"), "visual_evidence": "hyphen"}]):
            with self.subTest(value=value):
                reviewed = decision()
                reviewed["tilde_corrections"] = value
                self.assertIsNotNone(tilde_change_warning(STA_TEXT, reviewed["text"], reviewed))

    def test_low_block_confidence_and_non_hyphen_replacements_are_rejected(self):
        reviewed = decision()
        reviewed["confidence"] = 0.97
        self.assertIsNotNone(tilde_change_warning(STA_TEXT, reviewed["text"], reviewed))
        reviewed["confidence"] = 0.99
        for replacement in ("", " ", "x"):
            self.assertIsNotNone(tilde_change_warning(STA_TEXT, STA_TEXT.replace("~", replacement), reviewed))

    def test_legitimate_tildes_and_correct_hyphens_survive(self):
        source = STA_TEXT + " x~y; ~10; https://example.org/~user; self-regulatory"
        reviewed = decision(source)
        self.assertIsNone(tilde_change_warning(source, reviewed["text"], reviewed))
        self.assertIsNotNone(tilde_change_warning(source, reviewed["text"].replace("x~y", "x-y"), reviewed))
        self.assertIsNone(tilde_change_warning(source, source, {}))

    def test_review_prompt_includes_candidates_and_evidence_contract(self):
        reviewer = load_script("punctuation_reviewer", "ocr/review.py")
        block = {"id": "p0001-b0001", "type": "body", "text": STA_TEXT,
                 "protected_tokens": [], "position": {}}
        with patch.object(reviewer, "ollama_chat", return_value=json.dumps({"decisions": [decision()]})) as chat:
            reviewer.review_page(SimpleNamespace(endpoint="unused", review_model="test",
                extract_model="test", skip_extractor=True), b"page-image", 5, [block], "")
        self.assertIn('"tilde_candidates"', chat.call_args.args[2])
        self.assertIn("tilde_corrections", chat.call_args.args[4]["properties"]["decisions"]["items"]["required"])

    def test_bad_page_review_keeps_valid_batches_and_preserves_unreviewed_ocr(self):
        reviewer = load_script("punctuation_reviewer", "ocr/review.py")
        args = SimpleNamespace(endpoint="unused", review_model="test", extract_model="test", skip_extractor=True)
        blocks = [
            {"id": f"p0001-b{index:04d}", "type": "body", "text": STA_TEXT,
             "protected_tokens": [], "position": {}}
            for index in (1, 2)
        ]
        valid = json.dumps({"decisions": [decision()]})
        responses = ["", f"```json\n{valid}\n```", '{"decisions": [false]}']
        with patch.object(reviewer, "ollama_chat", side_effect=responses) as chat:
            record = reviewer.review_page(args, b"page-image", 1, blocks, "")
        self.assertEqual(chat.call_count, 3)
        self.assertEqual(record["decisions"], [decision()])
        self.assertEqual(record["unreviewed_block_ids"], ["p0001-b0002"])

    def test_ollama_http_500_on_page_batch_retries_small_groups(self):
        reviewer = load_script("punctuation_reviewer", "ocr/review.py")
        args = SimpleNamespace(endpoint="http://localhost/chat", review_model="test",
                               extract_model="test", skip_extractor=True)
        reviewed = [dict(decision(), id=f"p0001-b{index:04d}") for index in (1, 2)]
        blocks = [
            {"id": result["id"], "type": "body", "text": STA_TEXT,
             "protected_tokens": [], "position": {}}
            for result in reviewed
        ]
        failures = [HTTPError(args.endpoint, 500, "Internal Server Error", {}, None) for _ in range(2)]
        successes = [
            BytesIO(json.dumps({"message": {"content": json.dumps({"decisions": [result]})}}).encode())
            for result in reviewed
        ]
        with patch.object(reviewer.urllib.request, "urlopen", side_effect=failures + successes) as send, \
             patch.object(reviewer, "review_cooldown", return_value=0) as cooldown, \
             patch.object(reviewer.time, "sleep") as wait:
            record = reviewer.review_page(args, b"page-image", 1, blocks, "")
        self.assertEqual(send.call_count, 4)
        self.assertEqual(cooldown.call_count, 2)
        wait.assert_called_once_with(2)
        self.assertEqual(record["decisions"], reviewed)
        self.assertEqual(record["unreviewed_block_ids"], [])

    def test_tagger_writes_corrected_actualtext_without_changing_drawing(self):
        import pikepdf
        tagger = load_script("punctuation_tagger", "ocr/tag.py")
        with tempfile.TemporaryDirectory() as folder:
            source, output, report = (Path(folder) / name for name in ("source.pdf", "output.pdf", "report.json"))
            text = "DTC is a self~regulatory organization."
            content = f"BT /F1 12 Tf 1 0 0 1 72 700 Tm ({text}) Tj ET".encode()
            with pikepdf.Pdf.new() as pdf:
                page = pdf.add_blank_page()
                page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pikepdf.Dictionary(
                    Subtype=pikepdf.Name.Type1, Encoding=pikepdf.Name.WinAnsiEncoding,
                    BaseFont=pikepdf.Name.Helvetica)))
                page.Contents = pdf.make_stream(content)
                pdf.save(source)
            original_bytes = source.read_bytes()
            for evidence in (True, False):
                reviewed = decision(text)
                if not evidence:
                    reviewed.pop("tilde_corrections")
                result = tagger.tag_pdf(source, output, report, decisions={reviewed["id"]: reviewed})
                expected = reviewed["text"] if evidence else text
                self.assertEqual(result["blocks"][0]["text"], expected)
                self.assertEqual(bool(result["review_warnings"]), not evidence)
                with pikepdf.open(output) as pdf:
                    instructions = list(pikepdf.parse_content_stream(pdf.pages[0]))
                    actual = [str(i.operands[1]["/ActualText"]) for i in instructions
                              if str(i.operator) == "BDC" and "/ActualText" in i.operands[1]]
                    self.assertEqual(actual, [expected])
                    drawing = [i for i in instructions if str(i.operator) not in {"BDC", "BMC", "EMC"}]
                    original = list(pikepdf.parse_content_stream(pikepdf.Stream(pdf, content)))
                    self.assertEqual(pikepdf.unparse_content_stream(drawing),
                                     pikepdf.unparse_content_stream(original))
                self.assertEqual(source.read_bytes(), original_bytes)
                output.unlink()
                report.unlink()


if __name__ == "__main__":
    unittest.main()
