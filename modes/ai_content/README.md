# AI Video Editor — General Retention Engine

This mode is the shared editor for explainers, science, history, documentary,
technology, business, reviews, lifestyle, mystery, knowledge and storytelling:

`Topic/Source → Script → Hook Audit → Draft Semantic Beats → Visual Arcs → Shot-scale Storyboard → Natural TTS → Audio-aligned Timeline → Strict Asset Retrieval → Meaningful-event Audit → Local Repair → Render`

The central rule is: **narration decides the visual**. A beat is not filler; it
must SHOW, EXPLAIN, COMPARE, EMPHASIZE, SURPRISE or TRANSITION. One sentence may
produce multiple beats, and durations vary with information density and style.

The minimal UI inputs are Topic, Duration, Platform, Language and Editing Style.
AUTO resolves to a format-aware style; explicit styles are FAST, BALANCED,
CINEMATIC, DOCUMENTARY, EDUCATIONAL, STORY and
`DOCUMENTARY_EXPLAINER_REFERENCE`. Platform selects 16:9, 9:16 or 1:1.

Every beat saved to the plan includes structured editor decisions such as
`semantic_intent`, `visual_function`, `preferred_asset`, `queries`, `motion`,
`text_emphasis`, `visual_question`, `visual_answer`, `arc_id`, `visual_role`,
`shot_scale`, `representation`, `internal_events`, `asset_score` and
`retention_score`. Asset scoring combines
semantic match, quality, movement and diversity, then subtracts duplicate,
watermark and irrelevant-object penalties. Five-second retention windows combine
meaningful visual events, semantic match, motion, novelty, information density
and narration energy. Cut count is deliberately a minor signal.

## Documentary explainer reference preset

This preset plans visual arguments before any asset search. Each arc moves through
whole subject, evidence or scale, hidden mechanism/comparison, and consequence.
Long scenes reveal new information internally (camera push, structure highlight,
cutaway, flow animation or result) instead of creating activity with arbitrary cuts.
CGI-like local composites are reserved for mechanisms that real footage cannot show.

Stock queries are entity-led and are checked against provider metadata. Unrelated
generic B-roll is disabled for this preset; one deliberate subject callback is
allowed for continuity. Quantitative statements produce familiar-scale comparisons.
The local free renderer includes progressive maps, charts, timelines, comparisons,
and subject-aware circulation diagrams. Yellow phrase captions use a protected lower
safe zone when recomposed to 9:16.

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

Rendering uses the natural audio workflow shared with Translate & Dub: short TTS
groups, trimmed synthetic silence, stable formant-preserving tempo, 48 kHz stereo,
and -14.5 LUFS mastering. Speech timestamps drive phrase captions and the visual
timeline is fitted to the finished narration. Wikimedia Commons supplies licensed
archive/information media; Pexels/Pixabay cover moving footage; the local graphic
engine draws diagrams, map concepts, timelines, charts and comparisons. Social scraping is disabled. Optional local music
stays under the narration and uses ducking when track metadata supports it.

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

## Retention diagnostics

The validator reports structured time ranges and actions for long visuals without
internal progression,
repeated assets, consecutive stock footage, low visual variety, generic/weak
semantic matches, identical duration patterns, too many stills, a sparse hook,
long spans without retention events, repeated search intent, low asset scores,
weak visual arguments, missing scale progression, broken subject continuity,
misassigned mechanism footage, static abstract graphics, overediting and low
five-second meaningful-event scores. Only affected beat IDs are repaired; the whole
video is not regenerated.
