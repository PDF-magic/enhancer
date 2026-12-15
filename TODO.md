# Historical scan validation

- [x] Collect independent per-word raster OCR scores and gate small spelling repairs on corroborating recognition.
- [x] Add comparative regression fixtures from earlier OCR PRs and the branch's recorded typo examples; provide a reference-based word-error comparison utility.
- [ ] Run an end-to-end comparison on the original 1973 scan (local Desktop file `1973 Reg of CAs and TAs.pdf`) and earlier PR scans using manually verified page transcriptions. Record page ranges, word errors, printed typo retention, genuine error repairs, runtime, and score coverage. The original 1973 file was not available during implementation; do not treat the fixture tests as validation of that file.
- [ ] Calibrate the conservative 0.95 raster-score threshold on those scans before relying on it in production.
