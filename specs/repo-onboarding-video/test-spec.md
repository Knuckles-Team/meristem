# MERISTEM-VIDEO — Test specification

Governing spec: [spec.md](spec.md).

## Row test entries

- `MERISTEM-VIDEO-R001.1`: `tests/test_repo_video_doc.py::test_the_video_source_shape_is_valid`, `::test_the_video_source_stays_inside_the_sentence_ceiling`, `::test_the_video_source_names_its_grounding`, `::test_the_video_source_holds_no_private_content`. The committed source validates against its shape, stays inside the sentence ceiling, names the document each sentence echoes, and holds no private content.
- `MERISTEM-VIDEO-R001.2`: `tests/test_repo_video_doc.py::test_the_scene_content_digest_matches_the_sources`, `::test_the_readme_links_the_video_by_release_asset_url`. The recorded scene content digest matches the committed scene sources, and the README links the video by release asset URL.

## Failure modes

| Row | Invalid input | Missing dependency | Concurrency or race | Partial failure | Retry and idempotency | Timeout or limit | Authz boundary | Upgrade, migration, rollback |
|---|---|---|---|---|---|---|---|---|
| `MERISTEM-VIDEO-R001.1` | `MERISTEM-VIDEO-R001.1` (an empty sentence or a broken palette color refuses by index or slot, caught by ``::test_the_video_source_shape_is_valid``) | n/a: the source is committed JSON; the bound test reads no external service | n/a: one test process reads the files | n/a: validation is whole-file; nothing is written half-way | n/a: rerunning revalidates from the committed bytes | `MERISTEM-VIDEO-R001.1` (40 sentences and 32 words per sentence, bounded by ``::test_the_video_source_stays_inside_the_sentence_ceiling``) | n/a: the files hold no credential; ``::test_the_video_source_holds_no_private_content`` refuses private content | n/a: editing the source is an ordinary docs commit |
| `MERISTEM-VIDEO-R001.2` | `MERISTEM-VIDEO-R001.2` (a stale or missing digest record refuses ``::test_the_scene_content_digest_matches_the_sources``) | `MERISTEM-VIDEO-R001.1` — the digest hashes the two scene sources that row commits | n/a: the digest is a pure function of the committed bytes; two runs agree | n/a: one release cut per tag; the tag is immutable | `MERISTEM-VIDEO-R001.2` — the cut re-runs; an immutable tag is never rewritten | n/a: hashing two small JSON files; the render ceiling belongs to the production skill | n/a: the cut runs with the repository's release permissions; no new credential | `MERISTEM-VIDEO-R001.2` — a scene edit changes the digest; the next cut carries the new digest and the old release asset stays resolvable |
