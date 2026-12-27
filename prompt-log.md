# Prompt / asset log — Lead Intake Automation

Diagram and cover are built with code (`docs/build_assets.py`, Pillow),
regenerated in this v4 copy on 2026-12-22 after removing internal
version jargon from the header text:
- tool: Python + Pillow, local execution
- prompt / negative prompt / seed / model: NOT APPLICABLE (no generation)
- inputs: box/arrow layout constants in the script; no reference images

The animated `docs/demo.mp4` (synthetic English voice-over, captions in
`demo.srt`/`demo.vtt`, narration text in `docs/demo-script.md`) was
produced in the earlier v3 build. Its exact TTS tool, voice name/ID,
speed, pitch and generation settings were **NOT FOUND** in the source
package and are not reconstructed here; the narration counts in the
video are historical and labeled as such in `docs/demo-script.md`.

| Output | Bytes | SHA-256 |
|---|---:|---|
| docs/architecture.png | 82555 | 3a8ae1640477c18941bfa9143def85b79e0101d70b0ee23a830782290043af89 |
| docs/architecture.svg | 4527 | a42aaa1aa57077e9c559a6819fc6fec57b2aba7e1fd93c183b884c2f94e269db |
| docs/cover.png | 77943 | 9c6ad899a21e09ccf986481269cd10f5db0362c60ddd41c9de370d1c8cad144d |
| docs/demo.mp4 | 2461223 | a954271c84467de3c8cccc7cdbce78fd604ea13efa1f85a35fdb20dc6562c5c9 |

## Regeneration 2026-12-22 (employer stage-3 audit fix)
- Reason: demo narration/captions cited a stale 59-test count and the
  word "importable"; diagram footer likewise. Fixed source text to
  65 tests / "n8n workflow JSON files (live import not yet tested)".
- Diagram+cover: `python3 docs/build_assets.py` (Pillow, code-drawn;
  prompt/seed/model NOT APPLICABLE).
- Demo video: `TTS_CLI=<platform tts> python3 docs/build_assets.py --video`
  - TTS exact input text: the 7 CAPTIONS strings in docs/build_assets.py
    (verbatim; scene 7 now "...sixty-five tests..."), also in demo.srt/vtt.
  - TTS tool: platform TTS CLI `speak`; language en; speed 118;
    voice: default (voice name/ID NOT RETURNED BY TOOL); pitch: NOT
    RETURNED BY TOOL (no pitch parameter set).
  - Video: 1280x720, 24 fps, H.264 yuv420p + AAC 160k 48kHz,
    loudnorm to -14 LUFS; duration 74.3 s.
- Outputs: docs/architecture.png 83031 B sha256 8d8d9303ed278eb036c149b48030e0643793236e5a2469a811f8f54a9785222d;
  docs/architecture.svg 4527 B sha256 05223b67e1befe3440bcb60aabfbf1452914f6d765b02fd037691d80778b7382;
  docs/cover.png 77943 B sha256 9c6ad899a21e09ccf986481269cd10f5db0362c60ddd41c9de370d1c8cad144d (unchanged);
  docs/demo.mp4 2298413 B sha256 7b3cd63647b27769c8fd2a78e7d80a3973320758773dc116feeba5fc4b7aedea.

## Regeneration 2026-12-26 (daily-publish staging label cleanup)
- Reason: stale "SPEC SAMPLE" cover header and "Mock-tested" footer
  replaced with "REFERENCE IMPLEMENTATION" / "Contract-tested"
  (evidence level unchanged: not live-tested, no client).
- Tool: `python3 docs/build_assets.py` (Pillow, code-drawn;
  prompt/seed/model NOT APPLICABLE; no TTS/video regenerated).
- Outputs: docs/cover.png 74050 B sha256 3d861f33a48d31f4d42d62bea12e920ada1b5e834ba5e9353c03237a4dc3ca0d (footer shortened so it fits the cover width; full Sheets-outage caveat stays in README);
  docs/architecture.png unchanged sha256 8d8d9303ed278eb036c149b48030e0643793236e5a2469a811f8f54a9785222d.
