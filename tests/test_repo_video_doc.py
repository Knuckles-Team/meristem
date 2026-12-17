"""The onboarding video source states what the repository documents.

Static contract test: it reads the committed JSON sources and the documents
they echo, never the network. Every sentence names the document it echoes, so
the video cannot drift away from the repository's own words. The digest check
follows the scene content digest convention of PIPE-PAGES-R071: the SHA-256
of the canonical JSON of the two scene sources, hashed in name order.
"""

# spec: MERISTEM-VIDEO-R001.1
# spec: MERISTEM-VIDEO-R001.2

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "reference/video/script.json"
SCENE = ROOT / "reference/video/scene.json"
DIGEST = ROOT / "reference/video/digest.json"
README = ROOT / "README.md"
MAX_SENTENCES = 40
MAX_WORDS = 32
SPEED_RANGE = (80, 260)
SCENE_FILES = ("script.json", "scene.json")
PRIVATE_IPV4 = re.compile(
    r"\b(?:10(?:\.{1,3}){3}|192\.168(?:\.{1,3}){2}|"
    r"172\.(?:1[6-9]|2\d|3[01])(?:\.{1,3}){2})\b"
)
MACHINE_HOME = re.compile(r"(?i)/(?:home|Users)/[^/\s]+")
ENVIRONMENT_DNS = re.compile(r"(?i)\b(?:[A-Za-z0-9-]+\.)+(?:arpa|local)\b")


def _script() -> dict:
    return json.loads(SCRIPT.read_text(encoding="utf-8"))


def _canonical_digest() -> str:
    digest = hashlib.sha256()
    for name in SCENE_FILES:
        data = json.loads((ROOT / "reference/video" / name).read_text(encoding="utf-8"))
        digest.update(
            json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
    return digest.hexdigest()


def test_the_video_source_shape_is_valid() -> None:
    data = _script()
    assert isinstance(data["voice"], str) and data["voice"]
    assert SPEED_RANGE[0] <= data["speed"] <= SPEED_RANGE[1]
    assert 1 <= len(data["sentences"]) <= MAX_SENTENCES
    for index, sentence in enumerate(data["sentences"]):
        assert isinstance(sentence, dict), index
        assert isinstance(sentence.get("text"), str) and sentence["text"].strip(), index
        assert isinstance(sentence.get("source"), str), index
        if sentence.get("beat") is not None:
            assert isinstance(sentence["beat"], str), index
    scene = json.loads(SCENE.read_text(encoding="utf-8"))
    assert isinstance(scene["title"], str) and scene["title"].strip()
    for slot in ("bg1", "bg2", "accent", "subject", "text"):
        assert re.fullmatch(r"#[0-9a-fA-F]{6}", scene["palette"][slot]), slot


def test_the_video_source_stays_inside_the_sentence_ceiling() -> None:
    assert len(_script()["sentences"]) <= MAX_SENTENCES
    for sentence in _script()["sentences"]:
        assert len(sentence["text"].split()) <= MAX_WORDS, sentence["text"]


def test_the_video_source_names_its_grounding() -> None:
    for sentence in _script()["sentences"]:
        source = ROOT / sentence["source"]
        assert source.is_file(), sentence["source"]


def test_the_video_source_holds_no_private_content() -> None:
    for path in (SCRIPT, SCENE, DIGEST):
        text = path.read_text(encoding="utf-8")
        assert not PRIVATE_IPV4.search(text), path
        assert not MACHINE_HOME.search(text), path
        assert not ENVIRONMENT_DNS.search(text), path


def test_the_scene_content_digest_matches_the_sources() -> None:
    record = json.loads(DIGEST.read_text(encoding="utf-8"))
    assert record["digest"] == _canonical_digest()


def test_the_readme_video_block_never_links_an_unpublished_video() -> None:
    text = README.read_text(encoding="utf-8")
    assert "<!-- video:start -->" in text and "<!-- video:end -->" in text
    block = text.split("<!-- video:start -->")[1].split("<!-- video:end -->")[0]
    record = json.loads(DIGEST.read_text(encoding="utf-8"))
    if block.strip():
        assert f"releases/download/{record['release_tag']}/final.mp4" in block
