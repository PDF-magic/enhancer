import { command, optionalFlag, positiveInteger, requireValue, shellQuote } from "../lib/command.js";

export const aiReview = {
  id: "ai-review",
  step: "03",
  accent: "plum",
  eyebrow: "Local vision review",
  title: "AI OCR review",
  summary: "Review OCR blocks against page images with Ollama. If no server is running, install Ollama from ollama.com/download or configure an existing server.",
  fields: [
    { name: "pdf", label: "OCR PDF", type: "file", accept: ".pdf", required: true },
    { name: "report", label: "Tagging report", type: "file", accept: ".json", required: true },
    { name: "output", label: "Review output", required: true, placeholder: "review-v1.jsonl", wide: true },
    { name: "pages", label: "Pages", placeholder: "1-10,14,20", help: "Leave blank to review every page." },
    { name: "dpi", label: "Render DPI", type: "number", min: 1, placeholder: "180" },
    { name: "extractModel", label: "Extraction model", placeholder: "Selected reviewer" },
    { name: "reviewModel", label: "Standard reviewer", placeholder: "Auto-detect installed vision model", help: "The recommended default is downloaded only when the server has no models." },
    { name: "advancedReviewModel", label: "Advanced reviewer", placeholder: "Optional second reviewer" },
    { name: "endpoint", label: "Ollama endpoint", placeholder: "Use OLLAMA_HOST" },
    { name: "singleReviewer", label: "Disable adaptive review (single reviewer)", type: "checkbox" },
    { name: "resume", label: "Resume existing review", type: "checkbox" },
    { name: "skipExtractor", label: "Skip extractor model", type: "checkbox" },
  ],
  build(values) {
    const parts = [
      "python3",
      "ocr/review.py",
      shellQuote(requireValue(values, "pdf", "OCR PDF")),
      shellQuote(requireValue(values, "report", "Tagging report")),
      shellQuote(requireValue(values, "output", "Review output")),
    ];
    optionalFlag(parts, "--pages", values.pages);
    const dpi = positiveInteger(values.dpi, "Render DPI");
    if (dpi != null) parts.push("--dpi", String(dpi));
    optionalFlag(parts, "--extract-model", values.extractModel);
    optionalFlag(parts, "--review-model", values.reviewModel);
    optionalFlag(parts, "--advanced-review-model", values.advancedReviewModel);
    optionalFlag(parts, "--endpoint", values.endpoint);
    if (values.singleReviewer && values.advancedReviewModel?.trim()) throw new Error("Advanced reviewer requires adaptive review");
    if (values.singleReviewer) parts.push("--no-adaptive-review");
    else if (values.adaptiveReview) parts.push("--adaptive-review");
    if (values.resume) parts.push("--resume");
    if (values.skipExtractor) parts.push("--skip-extractor");
    return command(parts);
  },
};
