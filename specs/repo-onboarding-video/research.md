# MERISTEM-VIDEO — Research: repo onboarding video

Governing spec: [spec.md](spec.md). Rows: [requirements.md](requirements.md).

## Grounding

- The narration words come only from this repository's README and the bound test holds the grounding (MERISTEM-VIDEO-R001.1).
- The hosting rule and the digest reference implementation are owned in pipelines (MERISTEM-VIDEO-R001.2 consumes PIPE-PAGES-R071).
- The render is the explainer-video production skill's offline render and its gates are the skill's (MERISTEM-VIDEO-R001.1).

## Assumptions

- A-1: the video renders fully offline without engine code. Status: decided D-1. Decision: the render is the explainer-video production skill's (offline, deterministic, gated), consumed by reference; this repository commits sources and the digest record only.
- A-2: a narrated video is a new capability no existing family of this repository owns. Status: decided D-2. Decision: a new family, because the existing families own subsystem behaviour and none owns the repository's onboarding surface.

## Gap sweep

- crud: n/a: the sources are static documents; the suite only reads them.
- consumers: MERISTEM-VIDEO-R001.2 is the caller side of the hosting seam; the provider hosting rule and the digest reference implementation are owned in pipelines.
- config: n/a: no configuration surface; the JSON shape is documented in spec.md.
- docs: MERISTEM-VIDEO-R001.1 covers the sources themselves; the README link is MERISTEM-VIDEO-R001.2.
- observability: n/a: the render log is the production skill's; this repository adds no metric.
- security-privacy: MERISTEM-VIDEO-R001.1 scans all three committed files as public surfaces; the bound test refuses private content.
- performance: MERISTEM-VIDEO-R001.1 bounds the narration (SC-002); the renderer's ceiling is owned by the production skill.
- deploy: MERISTEM-VIDEO-R001.2 is the release seam; a missing source refuses with VIDEO_SOURCE_MISSING (pipelines' contract).
- non-goals: n/a: no encoder, voice model or cache in this repository; no rendered artifact committed.

## Contradictions

- same-repo: no contradiction; the onboarding video is new state this repository did not hold before.
- cross-repo-index: no contradiction; the hosting citation names the pipelines row that owns the hosting rule.
- constitution: no contradiction; the change adds documentation and one test, no runtime authority.
- ecosystem-boundaries: no contradiction; the render and the hosting stay with their owners (the explainer-video skill and pipelines), and this repository owns only its sources, its digest record and its README embed.

## Alternatives

- Alternative: video inside the Pages artifact. Rejected: that path re-uploads the whole
  artifact on every deploy, so the video weight rides every deploy forever; the
  release-asset path costs nothing per deploy (PIPE-PAGES-R071).
- Alternative: vendor the explainer-video scripts into this repository. Rejected: a vendored
  copy would drift from the skill that owns encoding; the render stays consumed by reference.
- Alternative: a second video per feature family. Rejected: one video per repository is the
  explainer-video skill's model and keeps the onboarding surface single.

## Review

- Author: the explainer-video lane
- Reviewer: spec-readiness reviewer agent MERISTEM-VIDEO-R
- R-1: The first draft carried the narration through the Pages artifact render path, which every deploy re-uploads; the hosting row now names the release-asset rule and the Pages deploy carries zero video bytes. Closed by: MERISTEM-VIDEO-R001.2
- R-2: The README embed pointed at the Pages video URL, which dies when the Pages video input is removed; the embed now resolves by release asset URL at the video release cut. Closed by: MERISTEM-VIDEO-R001.2

## Decisions

- D-1: consume the explainer-video production skill and pipelines' hosting rule by reference instead of vendoring the render. Reason: a vendored copy would drift from the skill and the pipeline that own encoding and hosting.
- D-2: one new family (`repo-onboarding-video`, id `MERISTEM-VIDEO`) instead of a child row in an existing family. Reason: the existing families own subsystem behaviour; narration words and their hosting are not part of any of them.
