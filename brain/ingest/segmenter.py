"""Structure-aware segmentation for raw artifacts."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .normalizer import boilerplate_fraction, normalize_text, quoted_fraction
from .types import NormalizedSegment, RawArtifact, SegmentType


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
_TRANSCRIPT_RE = re.compile(r"^([A-Z][A-Za-z0-9_. -]{0,40}):\s+(.+)$")
_FENCE_RE = re.compile(r"^```([\w-]+)?\s*$")
_COMMAND_RE = re.compile(r"^\s*(\$|>|%|sudo\s+|python\s+|uv\s+run\s+|sb\s+)")
_CONFIG_RE = re.compile(r"^[A-Z0-9_.-]+\s*[:=]\s+\S+", re.IGNORECASE)
_DECISION_RE = re.compile(r"\b(decision|decided|agreed|resolved)\b", re.IGNORECASE)
_ACTION_RE = re.compile(r"^(\s*[-*]\s+\[[ xX]\]|\s*todo[:\s]|\s*action[:\s])", re.IGNORECASE)
_QA_RE = re.compile(r"^\s*(Q|Question)\s*:\s+", re.IGNORECASE)
_TABLE_RE = re.compile(r"\|")


@dataclass
class _Block:
    text: str
    start: int
    end: int
    segment_type: SegmentType
    heading_path: str | None = None
    speaker: str | None = None
    metadata: dict[str, object] | None = None


class Segmenter:
    """Split raw artifacts into semantic segments."""

    def segment(self, artifact: RawArtifact) -> list[NormalizedSegment]:
        text = normalize_text(artifact.body_text or "")
        if not text:
            return []
        repeated_lines = set(artifact.metadata_json.get("repeated_footer_lines", []))
        blocks = self._segment_blocks(text)
        segments: list[NormalizedSegment] = []
        for index, block in enumerate(blocks, start=1):
            normalized = normalize_text(block.text)
            if not normalized:
                continue
            segments.append(
                NormalizedSegment.create(
                    artifact_id=artifact.artifact_id,
                    segment_index=index,
                    segment_type=block.segment_type,
                    normalized_text=normalized,
                    raw_text=block.text,
                    heading_path=block.heading_path,
                    speaker=block.speaker,
                    start_offset=block.start,
                    end_offset=block.end,
                    language=artifact.language,
                    quoted_fraction=quoted_fraction(block.text),
                    boilerplate_fraction=boilerplate_fraction(block.text, repeated_lines),
                    metadata_json=block.metadata or {},
                )
            )
        return segments

    def _segment_blocks(self, text: str) -> list[_Block]:
        transcript_hits = sum(1 for line in text.splitlines() if _TRANSCRIPT_RE.match(line.strip()))
        if transcript_hits >= 2:
            return self._segment_transcript(text)
        return self._segment_document(text)

    def _segment_transcript(self, text: str) -> list[_Block]:
        blocks: list[_Block] = []
        offset = 0
        for line in text.splitlines():
            raw = line.strip()
            if not raw:
                offset += len(line) + 1
                continue
            match = _TRANSCRIPT_RE.match(raw)
            speaker = match.group(1) if match else None
            block_type = SegmentType.TRANSCRIPT_TURN
            if _ACTION_RE.search(raw):
                block_type = SegmentType.ACTION_ITEM
            elif _DECISION_RE.search(raw):
                block_type = SegmentType.DECISION_CANDIDATE
            blocks.append(
                _Block(
                    text=raw,
                    start=offset,
                    end=offset + len(line),
                    segment_type=block_type,
                    speaker=speaker,
                    metadata={"transcript": True},
                )
            )
            offset += len(line) + 1
        return blocks

    def _segment_document(self, text: str) -> list[_Block]:
        lines = text.splitlines()
        blocks: list[_Block] = []
        heading_stack: list[str] = []
        buffer: list[str] = []
        buffer_start = 0
        offset = 0
        in_fence = False
        fence_lang = ""
        fence_start = 0
        fence_lines: list[str] = []

        def flush_buffer(end_offset: int) -> None:
            nonlocal buffer, buffer_start
            if not buffer:
                return
            raw_block = "\n".join(buffer).strip()
            buffer = []
            if not raw_block:
                return
            block_type = self._classify_block(raw_block)
            blocks.append(
                _Block(
                    text=raw_block,
                    start=buffer_start,
                    end=end_offset,
                    segment_type=block_type,
                    heading_path=" / ".join(heading_stack) if heading_stack else None,
                )
            )

        for line in lines:
            stripped = line.strip()
            fence_match = _FENCE_RE.match(stripped)
            if fence_match:
                if in_fence:
                    fence_lines.append(line)
                    blocks.append(
                        _Block(
                            text="\n".join(fence_lines),
                            start=fence_start,
                            end=offset + len(line),
                            segment_type=self._classify_fence_block(
                                "\n".join(fence_lines), fence_lang
                            ),
                            heading_path=" / ".join(heading_stack) if heading_stack else None,
                            metadata={"fence_language": fence_lang} if fence_lang else {},
                        )
                    )
                    in_fence = False
                    fence_lang = ""
                    fence_lines = []
                else:
                    flush_buffer(offset)
                    in_fence = True
                    fence_lang = (fence_match.group(1) or "").lower()
                    fence_start = offset
                    fence_lines = [line]
                offset += len(line) + 1
                continue

            if in_fence:
                fence_lines.append(line)
                offset += len(line) + 1
                continue

            heading_match = _HEADING_RE.match(stripped)
            if heading_match:
                flush_buffer(offset)
                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                heading_stack[:] = heading_stack[: level - 1]
                heading_stack.append(title)
                blocks.append(
                    _Block(
                        text=stripped,
                        start=offset,
                        end=offset + len(line),
                        segment_type=SegmentType.HEADING_BLOCK,
                        heading_path=" / ".join(heading_stack),
                        metadata={"heading_level": level},
                    )
                )
                offset += len(line) + 1
                continue

            if not stripped:
                flush_buffer(offset)
                offset += len(line) + 1
                continue

            if not buffer:
                buffer_start = offset
            buffer.append(line)
            offset += len(line) + 1

        if in_fence and fence_lines:
            blocks.append(
                _Block(
                    text="\n".join(fence_lines),
                    start=fence_start,
                    end=offset,
                    segment_type=self._classify_fence_block("\n".join(fence_lines), fence_lang),
                    heading_path=" / ".join(heading_stack) if heading_stack else None,
                    metadata={"fence_language": fence_lang} if fence_lang else {},
                )
            )
        flush_buffer(offset)
        return blocks

    @staticmethod
    def _classify_fence_block(text: str, language: str) -> SegmentType:
        lowered = language.lower()
        if lowered in {"bash", "sh", "zsh", "shell"}:
            return SegmentType.COMMAND_BLOCK
        if lowered in {"json", "yaml", "yml", "toml", "ini", "env"}:
            return SegmentType.CONFIG_BLOCK
        return SegmentType.CODE_BLOCK

    @staticmethod
    def _classify_block(text: str) -> SegmentType:
        stripped = text.strip()
        lines = [line.strip() for line in stripped.splitlines() if line.strip()]
        if not lines:
            return SegmentType.PARAGRAPH
        if all(_ACTION_RE.search(line) for line in lines):
            return SegmentType.ACTION_ITEM
        if _QA_RE.match(lines[0]) and any(line.lower().startswith("a:") for line in lines[1:]):
            return SegmentType.QA_PAIR
        if all(line.startswith(("- ", "* ", "1. ")) for line in lines):
            return SegmentType.LIST_BLOCK
        if len(lines) >= 2 and sum(1 for line in lines if _TABLE_RE.search(line)) >= 2:
            return SegmentType.TABLE_BLOCK
        if all(_CONFIG_RE.match(line) for line in lines[: min(4, len(lines))]):
            return SegmentType.CONFIG_BLOCK
        if all(_COMMAND_RE.match(line) for line in lines[: min(3, len(lines))]):
            return SegmentType.COMMAND_BLOCK
        if _DECISION_RE.search(stripped):
            return SegmentType.DECISION_CANDIDATE
        if any(_ACTION_RE.search(line) for line in lines):
            return SegmentType.ACTION_ITEM
        if len(lines) == 1 and len(lines[0].split()) <= 10:
            return SegmentType.DOCUMENT_SECTION
        return SegmentType.PARAGRAPH
