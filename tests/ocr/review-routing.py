"""Deterministic adaptive review routing without real model calls."""
import argparse
import json
import os
import urllib.error
from io import BytesIO
import pytest
import importlib.util
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("review", Path(__file__).resolve().parents[2] / "ocr" / "review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


def args():
    return argparse.Namespace(review_model="standard", advanced_review_model="advanced", review_similarity=0.97)


def block(text="The total is $100.", kind="body"):
    return {"id": "a", "text": text, "type": kind, "protected_tokens": ["$100"], "position": {}}


def result(model, text="The total is $100.", confidence=1.0):
    return {"review_model": model, "decisions": [{
        "id": "a", "type": "body", "text": text, "confidence": confidence,
        "notes": "", "sensitive_change_evidence": "", "tilde_corrections": [],
    }], "unreviewed_block_ids": []}


def test_matching_page_uses_standard():
    with patch.object(review, "review_page", return_value=result("standard")) as run:
        record = review.route_review(args(), b"", 1, [block()], "The total is $100.")
    assert record["review_route"] == "standard"
    assert record["review_attempts"] == ["standard"]
    run.assert_called_once()


def test_protected_disagreement_goes_directly_to_advanced():
    with patch.object(review, "review_page", return_value=result("advanced")) as run:
        record = review.route_review(args(), b"", 1, [block()], "The total is $900.")
    assert record["review_model"] == "advanced"
    assert "protected-token-disagreement" in record["review_reasons"]
    assert run.call_args.args[0].review_model == "advanced"
    run.assert_called_once()


def test_tables_and_missing_transcripts_are_hard():
    assert "table-layout" in review.difficulty_reasons([block(kind="table")], "The total is $100.", 0.97)
    assert "missing-transcript" in review.difficulty_reasons([block()], "", 0.97)


def test_fast_review_protected_change_is_discarded():
    with patch.object(review, "review_page", side_effect=[result("standard", "The total is $900."), result("advanced")]) as run:
        record = review.route_review(args(), b"", 1, [block()], "The total is $100.")
    assert record["review_attempts"] == ["standard", "advanced"]
    assert record["decisions"][0]["text"] == "The total is $100."
    assert "proposed-protected-change" in record["review_reasons"]
    assert run.call_count == 2


def test_low_confidence_and_incomplete_review_escalate():
    for provisional in (result("standard", confidence=0.5), {
        "review_model": "standard", "decisions": [], "unreviewed_block_ids": ["a"],
    }):
        with patch.object(review, "review_page", side_effect=[provisional, result("advanced")]):
            record = review.route_review(args(), b"", 1, [block()], "The total is $100.")
        assert record["review_route"] == "advanced"


def test_single_model_retains_existing_record_shape():
    config = argparse.Namespace(review_model="single")
    expected = result("single")
    with patch.object(review, "review_page", return_value=expected) as run:
        assert review.route_review(config, b"", 1, [block()], "") == expected
    run.assert_called_once()


def test_missing_visual_evidence_gets_one_focused_retry():
    source = block("Introduction. Invented text dated 1949.", "heading1")
    source["protected_tokens"] = ["1949"]
    previous = result("advanced", "Introduction", confidence=0.99)
    previous["decisions"][0]["type"] = "heading1"
    confirmed = {**previous["decisions"][0], "sensitive_change_evidence":
                 "The heading shows only Introduction; the area below is blank."}
    with patch.object(review, "review_page", return_value=previous), patch.object(
        review, "review_blocks", return_value=[confirmed]
    ) as second:
        record = review.route_review(args(), b"scan", 11, [source], "")
    assert record["review_model"] == "advanced"
    assert record["protected_evidence_retry"] == {"confirmed": ["a"], "unresolved": []}
    second.assert_called_once()
    assert second.call_args.args[1:4] == (b"scan", 11, [source])
    assert second.call_args.kwargs == {"verify_protected_changes": True}
    assert record["decisions"][0]["sensitive_change_evidence"] == confirmed["sensitive_change_evidence"]


@pytest.mark.parametrize("response", [None, "different text", "empty evidence", "unavailable"])
def test_unconfirmed_protected_changes_stay_unresolved(response):
    previous = result("single", "Unchanged heading", confidence=0.99)
    config = argparse.Namespace(review_model="single")
    candidate = {**previous["decisions"][0], "sensitive_change_evidence": "Visible scan detail."}
    if response == "different text":
        candidate["text"] = "Something else"
    if response == "empty evidence":
        candidate["sensitive_change_evidence"] = ""
    with patch.object(review, "review_page", return_value=previous), patch.object(
        review, "review_blocks", return_value=None if response is None else [candidate],
        side_effect=review.OllamaRequestError("Unavailable") if response == "unavailable" else None,
    ) as second:
        record = review.route_review(config, b"scan", 11, [block()], "")
    second.assert_called_once()
    assert record["protected_evidence_retry"] == {"confirmed": [], "unresolved": ["a"]}
    assert not record["decisions"][0]["sensitive_change_evidence"]


BASE = ["review.py", "scan.pdf", "tags.json", "review.jsonl"]
EXISTING = [{"name": "custom:latest"}]


def test_default_cli_discovers_two_installed_reviewers():
    with patch("sys.argv", BASE), patch.object(review, "model_catalog", return_value=EXISTING), patch.object(
        review, "installed_vision_models", return_value=["small:latest", "large:latest"]
    ):
        config = review.parse_args()
    assert config.adaptive_review
    assert (config.review_model, config.advanced_review_model) == ("small:latest", "large:latest")
    assert config.extract_model == review.PADDLEOCR_MODEL


def test_single_installed_model_needs_no_second_model():
    with patch("sys.argv", BASE), patch.object(review, "model_catalog", return_value=EXISTING), patch.object(
        review, "installed_vision_models", return_value=["custom:latest"]
    ):
        config = review.parse_args()
    assert config.review_model == "custom:latest"
    assert config.extract_model == review.PADDLEOCR_MODEL
    assert not config.adaptive_review
    assert config.advanced_review_model is None


def test_incompatible_nonempty_catalog_does_not_download(capsys):
    with patch("sys.argv", BASE), patch.object(review, "model_api", side_effect=[
        {"models": [{"name": "text-only"}]}, {"capabilities": ["completion"]},
    ]) as api:
        with pytest.raises(SystemExit) as error:
            review.parse_args()
    assert error.value.code == 2
    assert "No suitable installed vision reviewer" in capsys.readouterr().err
    assert [call.args[1] for call in api.call_args_list] == ["tags", "show"]


def test_empty_catalog_downloads_only_the_recommended_default():
    with patch("sys.argv", BASE), patch.object(review, "model_api", side_effect=[
        {"models": []}, {"models": []}, {"status": "success"},
        {"models": [{"name": review.DEFAULT_REVIEW_MODEL}]},
        {"capabilities": ["vision"]},
    ]) as api:
        config = review.parse_args()
    assert config.review_model == review.DEFAULT_REVIEW_MODEL
    assert config.extract_model == review.PADDLEOCR_MODEL
    assert config.advanced_review_model is None
    assert [call.args[1] for call in api.call_args_list] == ["tags", "tags", "pull", "tags", "show"]
    assert api.call_args_list[2].args[2] == {"model": review.DEFAULT_REVIEW_MODEL, "stream": False}


def test_catalog_changed_before_bootstrap_does_not_download():
    with patch.object(review, "model_api", return_value={"models": EXISTING}) as api:
        assert review.bootstrap_empty_catalog("http://localhost/api/chat", []) == EXISTING
    assert [call.args[1] for call in api.call_args_list] == ["tags"]


@pytest.mark.parametrize("catalog", [{}, {"models": None}, {"models": [{}]}])
def test_malformed_catalog_never_triggers_default(catalog, capsys):
    with patch("sys.argv", BASE), patch.object(review, "model_api", return_value=catalog) as api:
        with pytest.raises(SystemExit):
            review.parse_args()
    assert "invalid model catalog" in capsys.readouterr().err
    assert [call.args[1] for call in api.call_args_list] == ["tags"]


def test_unreachable_local_ollama_reports_install_and_start_instructions(capsys):
    with patch("sys.argv", BASE + ["--review-model", "custom"]), patch.dict(
        os.environ, {"OLLAMA_HOST": "127.0.0.1:11434"}
    ), patch.object(review.urllib.request, "urlopen", side_effect=urllib.error.URLError("Connection refused")):
        with pytest.raises(SystemExit):
            review.parse_args()
    message = capsys.readouterr().err
    assert "https://ollama.com/download" in message
    assert "ollama serve" in message


def test_existing_remote_server_needs_no_local_cli(capsys):
    with patch.object(review, "model_api", side_effect=[
        {"models": EXISTING}, {"capabilities": ["vision"]},
    ]) as api:
        assert review.ollama_setup_command(["--setup-ollama", "--endpoint", "http://remote:1234/api/chat"]) == 0
    assert [call.args[1] for call in api.call_args_list] == ["tags", "show"]
    assert "custom:latest" in capsys.readouterr().out


def test_explicit_model_on_empty_server_is_not_replaced():
    with patch("sys.argv", BASE + ["--review-model", "custom"]), patch.object(
        review, "model_api", return_value={"models": []}
    ) as api:
        assert review.parse_args().review_model == "custom"
    assert [call.args[1] for call in api.call_args_list] == ["tags"]


def test_cli_can_override_or_disable_adaptive_review():
    with patch("sys.argv", BASE + ["--review-model", "custom", "--advanced-review-model", "hard"]), patch.object(review, "model_catalog", return_value=EXISTING):
        config = review.parse_args()
    assert (config.review_model, config.advanced_review_model) == ("custom", "hard")
    with patch("sys.argv", BASE + ["--review-model", "custom", "--no-adaptive-review"]), patch.object(review, "model_catalog", return_value=EXISTING):
        config = review.parse_args()
    assert config.review_model == "custom"
    assert config.advanced_review_model is None


def test_explicit_model_never_implicitly_selects_another():
    with patch("sys.argv", BASE + ["--review-model", "custom:latest"]), patch.object(review, "model_catalog", return_value=EXISTING), patch.object(
        review, "installed_vision_models"
    ) as discover:
        config = review.parse_args()
    assert config.review_model == "custom:latest"
    assert config.extract_model == review.PADDLEOCR_MODEL
    assert not config.adaptive_review
    discover.assert_not_called()


def test_explicit_adaptive_mode_discovers_second_model():
    with patch("sys.argv", BASE + ["--review-model", "custom", "--adaptive-review"]), patch.object(review, "model_catalog", return_value=EXISTING), patch.object(
        review, "installed_vision_models", return_value=["custom", "alternative"]
    ):
        config = review.parse_args()
    assert config.advanced_review_model == "alternative"


def test_endpoint_respects_environment_and_explicit_override():
    with patch.dict(os.environ, {"OLLAMA_HOST": "ollama.local:12345"}), patch.object(review, "model_catalog", return_value=EXISTING):
        with patch("sys.argv", BASE + ["--review-model", "custom"]):
            assert review.parse_args().endpoint == "http://ollama.local:12345/api/chat"
        with patch("sys.argv", BASE + ["--review-model", "custom", "--endpoint", "https://other/api/chat"]):
            assert review.parse_args().endpoint == "https://other/api/chat"


def test_discovery_filters_text_and_cloud_models_and_uses_configured_endpoint():
    tags = {"models": [
        {"name": "large", "size": 20},
        {"name": "text-only", "size": 1},
        {"name": "remote:cloud", "size": 1},
        {"name": "small", "size": 10},
    ]}
    replies = iter([tags, {"capabilities": ["vision"]}, {"capabilities": ["completion"]},
                    {"capabilities": ["completion", "vision"]}])
    def respond(request, timeout):
        return BytesIO(json.dumps(next(replies)).encode())
    with patch.object(review.urllib.request, "urlopen", side_effect=respond) as send:
        assert review.installed_vision_models("http://custom:8000/api/chat") == ["small", "large"]
    assert [call.args[0].full_url for call in send.call_args_list] == [
        "http://custom:8000/api/tags", "http://custom:8000/api/show",
        "http://custom:8000/api/show", "http://custom:8000/api/show",
    ]
    assert json.loads(send.call_args_list[1].args[0].data) == {"model": "large"}

def test_primary_extraction_routes_normal_page_without_second_transcript():
    config = args()
    config.primary_extraction = True
    with patch.object(review, "review_page", return_value=result("standard")) as run:
        record = review.route_review(config, b"", 1, [block()], "")
    assert record["review_route"] == "standard"
    run.assert_called_once()
