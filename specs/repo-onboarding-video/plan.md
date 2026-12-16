# MERISTEM-VIDEO — Implementation plan

Governing spec: [spec.md](spec.md). Rows: [requirements.md](requirements.md).

## Summary

This feature adds the repository onboarding video: the committed scene sources under `reference/video/`, the scene content digest record, the bound contract test and the README embed by release asset URL. The live caller is the README of this repository; the existing owners are the explainer-video production skill (the render) and the pipelines hosting decision (the hosting rule, open on its hosting PR). The reuse candidates found by searching the code first: the digest reference implementation and the hosting rule in pipelines, the scene-source contract test shape from the fleet pilots. Nothing is vendored; nothing renders here.

## Technical Context

- **Language/Version**: JSON sources; the bound test follows the repository's own test tooling.
- **Primary Dependencies**: none beyond the test tooling; the render is the explainer-video production skill's offline render.
- **Storage**: N/A — the sources are committed JSON documents.
- **Testing**: the repository's own suite runs the bound contract test; the rows name static shape, ceiling, grounding, privacy, digest and embed proofs.
- **Target Platform**: the repository's release assets and the repository's test suite.
- **Project Type**: documentation and onboarding asset inside an existing repository.
- **Performance Goals**: none beyond the suite's; the render cost is the production skill's concern.
- **Constraints**: narration stays inside 60-120 s and the sentence ceilings the success criteria of the spec name; no private content in public surfaces.
- **Scale/Scope**: one video per repository release line.

## Constitution Check

- No second owner of a capability: pass — the render and the hosting rule stay with the explainer-video skill and pipelines, cited, not copied.
- Every change bound to a spec row: pass — the family carries the rollup, the source row and the hosting row.
- Public text carries no internal host data: pass — the bound test scans all three committed files as public surfaces.

## Project Structure

```text
specs/repo-onboarding-video/            # new: the family (requirements, spec, plan, tasks, test-spec, research, checklists)
reference/video/script.json          # new: the narration source
reference/video/scene.json           # new: the title and palette
reference/video/digest.json          # new: the scene content digest record
tests/test_repo_video_doc.py   # new: the bound contract test
README.md                  # existing: the release-asset embed block
specs/README.md            # existing: the family index line
```

## Phase 0: Research

The unknowns and their resolutions are written to [research.md](research.md): the render ownership (the production skill's offline render, consumed by reference), the family placement (a new family, because no existing family owns the onboarding surface) and the hosting path (the release-asset rule, open on the pipelines hosting PR).

## Phase 1: Design

- Owner: this family owns the words, the palette, the digest record and the README embed; the render and the hosting rule stay with the explainer-video production skill and pipelines.
- Cohesion: one capability per family — the repository's onboarding video; no behaviour of any subsystem enters it.
- Dependency direction: one-way — this family cites the neighbours in prose; the neighbours never cite this family.
- Interface depth: none — no new abstraction, interface or port; the committed JSON shape is the whole interface.
- Special cases: a missing source, a stale digest and a private-content hit each refuse with the first defect named, never a half state.
- State: none held — the sources are committed documents and the digest is a pure function of them.
- Environment: the repository's own test tooling and release assets; no engine, no network, no credential.

The family owns the repository's onboarding video: the words (one sentence per beat, every sentence echoing this repository's README), the palette, the digest record and the README embed. The render and the hosting rule are the neighbours' and stay theirs. Failure modes: a missing source refuses with the source named; a stale digest refuses before any upload; a private-content hit fails the suite.

## Phase 2: Task approach

tasks.md generates one task per row: the source commit and the test binding run first (producer first), then the hosting row's release procedure and embed. The source and the test are one parallel pair; the hosting task depends on the source task.

## Complexity Tracking

none

## Build contract

The suite `uv run --frozen pytest tests -q` plus the repository's hooks; the bound test joins the suite. The change adds documentation and one test: no scanner gaming, no duplicate implementation, no new dependency.

## Production caller chain

README.md (the embed block) → the video release asset of the dedicated immutable video release (the owner's cut) → the explainer-video skill's offline render under the pipelines hosting rule. No obsolete paths to delete.

## Cross-repo seams

none

The hosting rule and the render are the neighbours': the rows and the research cite them in prose (pipelines' ecosystem-pages-parity family and the explainer-video production skill), and this family owns no wire shape, so it lists no seam and adds no contract document.
