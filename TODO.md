# Historical scan validation

- [x] Collect independent per-word raster OCR scores and gate small spelling repairs on corroborating recognition.
- [x] Add comparative regression fixtures from earlier OCR PRs and the branch's recorded typo examples; provide a reference-based word-error comparison utility.
- [x] Add an opt-in real-model stress harness with baseline versus AI review, phrase checks, and reference word-error reporting (see OCR.md).
- [ ] Run an end-to-end comparison on the original 1973 scan (local Desktop file `1973 Reg of CAs and TAs.pdf`) and earlier PR scans using manually verified page transcriptions. Record page ranges, word errors, printed typo retention, genuine error repairs, runtime, and score coverage. The original 1973 file was not available during implementation; do not treat the fixture tests as validation of that file.
- [ ] Calibrate the conservative 0.95 raster-score threshold on those scans before relying on it in production.


## Preliminary real-scan measurements (December 14, 2026)

The intended July 11–12, 1973 [clearing-agency hearing](https://www.govinfo.gov/app/details/CHRG-93shrg98978O) was located in GovInfo, but its PDF could not be downloaded into the execution environment. The earlier [STA petition](https://www.sec.gov/files/rules/other/2009/stapetition080409.pdf), printed p. 4, was visually rechecked: the image reads `self-regulatory`, unlike the embedded `self~regulatory` text.

An available Google Books scan of the same Senate committee's [Bicentennial Commemorative Coinage and Construction of New Mint Buildings](https://www.govinfo.gov/app/details/CHRG-93shrg97227O) (June 6, 1973), printed pp. 58–60, provided an independent historical sample. The source is a 1,765-page bound volume, PDF pp. 709–711 (SHA-256 `f8cfe38a5731ff93a3f7ef3f12816db19994d043ab981c98eb56c5041a087abd`). These are not pages from the intended clearing-agency hearing. No scan files are included in the repository.

Rendered with Poppler at 180 DPI in grayscale; Tesseract 5.5.0, English, default segmentation, TSV output. The PDF's existing text layer was the source for testing the branch's context alignment. Scores are recognizer scores, not measured accuracy.

| Printed page | Raw word rows | Raw rows ≥0.95 | Source alphabetic tokens | Aligned scored tokens | Aligned tokens ≥0.95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 58 | 696 | 600 | 674 | 560 | 510 |
| 59 | 654 | 448 | 649 | 559 | 398 |
| 60 | 728 | 386 | 664 | 389 | 222 |

On printed p. 59, visual inspection confirmed both `floundernig` and `through consideration` as printed. Tesseract read them at 0.92652145 and 0.96661385 respectively. The first context was ambiguous (the same surrounding words occurred twice), so the guard returned no aligned score and preserved the typo. The second was preserved despite the deliberately supplied normalization proposal `thorough`. An injected source error `throuqh` was repaired to the printed `through` when the supplied specialist transcript agreed, whereas the previous unconditional guard retained the error. Three regression tests replay the measured contexts and passed locally against hash-verified spelling and word-confidence modules.

This is a controlled real-raster replay with manually supplied specialist and reviewer inputs, not an end-to-end PaddleOCR/Ollama benchmark. No accuracy calibration or actual repair of an independently discovered OCR error is claimed. The large variation in coverage supports retaining the conservative fallback pending a larger hand-transcribed corpus.
