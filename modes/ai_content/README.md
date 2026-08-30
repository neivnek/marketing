# AI Content Video — Retention Editor

This mode adds a video-first pipeline for long-form content:

`Topic → Angle → Source → ReferenceEditingProfile → Script → Visual Beats → Boring-Risk Audit → Local Repair → Render`

## Reference video contract

The reference file is always a `STYLE_REFERENCE`, never a factual source. The
classical analyzer measures reproducible signals directly from the real file:

- duration and shot boundaries;
- shot-duration distribution;
- first 30 seconds vs body cut frequency;
- 10-second pacing curve;
- visual-change density.

When `GEMINI_API_KEY` is configured, the real local video file is also sent to
the existing Gemini video path to estimate caption position/grouping/scale,
highlight behavior, still-vs-video and category ratios, transitions and visible
pattern interrupts. The same pass estimates narrator gender/age style, delivery
tone, speaking rate and grammatical point of view. Those observations guide the
closest available target-language voice and the newly written script; speaker
identity is never claimed or cloned. Without that pass these fields remain
unknown rather than being invented. Narrative facts and wording are never copied.
Classical cut detection can miss slow dissolves; this limitation is included in
every saved profile.

Rendering uses one continuous TTS pass for the full narration, real TTS word
timestamps for short captions, exact-duration CFR visual clips, and the dominant
transition measured from the reference. Missing B-roll reuses a softened version
of the previous shot instead of interrupting the edit with an empty black card.
Vietnamese/English use Noto Sans; Khmer uses Noto Sans Khmer.

## Plan-only example

```powershell
python main.py --mode ai_content `
  --topic "Chernobyl" `
  --angle "The mistakes that made the disaster possible" `
  --content-format history `
  --source-mode existing_script `
  --script "At 1:23 in the morning..." `
  --ref-video "D:\references\editing-style.mp4" `
  --target-language vietnamese `
  --plan-only `
  --output output
```

Remove `--plan-only` to source assets, synthesize narration, burn captions and
render MP4. The audited JSON plan is saved beside the video in both cases.

## Boring-risk diagnostics

The validator reports structured time ranges and actions for long visuals,
repeated assets, consecutive stock footage, low visual variety, generic/weak
semantic matches, identical duration patterns, too many stills, a sparse hook,
and long spans without retention events. Only affected beat IDs are repaired;
the whole video is not regenerated.
