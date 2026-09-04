# Science Explainer — Khám Phá Khoa Học

Pipeline:

`Topic/question → relevant free sources → source-bound script → claim ledger → English visual intents → licensed science media → natural voice timeline → free render`

The visual grammar was derived from the supplied reference at the level of editing ideas,
not copied content: an immediate scale/curiosity hook, frequent visual refreshes, mechanism
diagrams, number reveals, comparisons and a yellow lower caption box. The default canvas is
16:9, but 9:16 and 1:1 are supported.

## Free-only contract

- facts: Wikipedia Action API (no key), user URLs or pasted material;
- writing: a configured free-tier provider or local Ollama;
- visuals: Wikimedia Commons photos/diagrams/video with entity matching and license metadata,
  plus Pexels/Pixabay for real-world footage; social scraping is disabled;
- voice: Edge TTS split into natural groups, outer silence trimmed, one stable
  formant-preserving tempo, 48 kHz stereo and -14.5 LUFS mastering;
- sound bed: optional low-volume music from the bundled local royalty-free library;
- edit: local FFmpeg;
- no Replicate, ElevenLabs or paid image/video generation.

The saved `science_explainer_plan_*.json` includes every source URL, English visual-search
anchor, visual beats, Commons attribution, boring-risk diagnostics and a lexical claim ledger.
Each rendered video that uses Commons also receives a sibling `.credits.json` file. The ledger
is intentionally labelled as a review aid rather than proof that a claim is true.
