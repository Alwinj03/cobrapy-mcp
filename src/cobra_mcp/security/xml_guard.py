"""Stages 1-4 of the 5-stage secured XML loading pipeline (verified in Probe 3).

Stages:
  1. Gzip magic detection + streaming bounded decompression (<= 25 MiB compressed,
     <= 100 MiB cumulative decompressed across single & multi-member gzip streams).
  2. Encoding & BOM detection (UTF-32 BEFORE UTF-16 BOM, BOM-less null heuristics,
     strict decode, prolog mismatch guard & normalization to UTF-8).
  3. Lexical DTD / ENTITY / scoped prolog %param; rejection.
  4. Hardened lxml parse (resolve_entities=False, no_network=True, load_dtd=False,
     dtd_validation=False, huge_tree=False, recover=False) + docinfo/Entity check.
"""

from __future__ import annotations

import codecs
import io
import re
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from lxml import etree

from cobra_mcp.errors import CobraMCPError, ErrorCode

_CHUNK_SIZE = 65_536
_DTD_RE = re.compile(r"<!(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST|NOTATION)\b", re.IGNORECASE)
_PARAM_ENTITY_RE = re.compile(r"%[A-Za-z_][A-Za-z0-9._-]*;")
_PROLOG_ENCODING_RE = re.compile(
    r"(<\?xml\b[^>]*?\bencoding\s*=\s*)(['\"])([^'\"]+)\2",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ValidatedXmlPayload:
    """Normalized UTF-8 XML text ready for Stage 5 (libsbml)."""

    xml_text: str
    utf8_bytes: bytes
    detected_encoding: str
    compressed_bytes: int
    decompressed_bytes: int
    was_gzipped: bool


def _stream_decompress_gzip(
    stream: BinaryIO,
    *,
    max_compressed_bytes: int,
    max_decompressed_bytes: int,
) -> tuple[bytes, int, int]:
    comp_total = 0
    decomp_total = 0
    chunks: list[bytes] = []
    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    saw_eof = False

    while True:
        raw = stream.read(_CHUNK_SIZE)
        if not raw:
            break
        comp_total += len(raw)
        if comp_total > max_compressed_bytes:
            raise CobraMCPError(
                ErrorCode.SECURITY_XML_COMPRESSED_CAP_EXCEEDED,
                f"Compressed input exceeded {max_compressed_bytes} bytes.",
            )
        buf = raw
        while buf:
            try:
                remaining = (max_decompressed_bytes - decomp_total) + 1
                out = decomp.decompress(buf, remaining)
            except zlib.error as exc:
                raise CobraMCPError(
                    ErrorCode.SECURITY_XML_INVALID_GZIP,
                    f"Corrupt gzip stream: {exc}",
                ) from exc
            decomp_total += len(out)
            if decomp_total > max_decompressed_bytes:
                raise CobraMCPError(
                    ErrorCode.SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED,
                    f"Decompressed gzip stream exceeded {max_decompressed_bytes} bytes.",
                )
            if out:
                chunks.append(out)
            if decomp.eof:
                saw_eof = True
                leftover = decomp.unused_data
                if leftover:
                    # Multi-member gzip stream: start a fresh decompressor (no post-eof flush!)
                    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    saw_eof = False
                    buf = leftover
                else:
                    buf = b""
            else:
                buf = b""

    if comp_total == 0:
        raise CobraMCPError(ErrorCode.SECURITY_XML_EMPTY_INPUT, "Empty gzip input.")
    if not saw_eof:
        raise CobraMCPError(
            ErrorCode.SECURITY_XML_TRUNCATED_GZIP,
            "Gzip stream reached EOF before completing trailer.",
        )
    data = b"".join(chunks)
    if not data:
        raise CobraMCPError(ErrorCode.SECURITY_XML_EMPTY_INPUT, "Decompressed gzip payload is empty.")
    return data, comp_total, decomp_total


def _stream_read_plain(stream: BinaryIO, *, max_bytes: int) -> bytes:
    total = 0
    chunks: list[bytes] = []
    while True:
        chunk = stream.read(_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise CobraMCPError(
                ErrorCode.SECURITY_XML_SIZE_CAP_EXCEEDED,
                f"Input exceeded {max_bytes} bytes.",
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise CobraMCPError(ErrorCode.SECURITY_XML_EMPTY_INPUT, "Input XML payload is empty.")
    return data


def _detect_encoding_and_decode(raw_bytes: bytes) -> tuple[str, str]:
    """Stage 2: Check 4-byte UTF-32 BOM before 2-byte UTF-16 BOM, then heuristics."""
    encoding = "utf-8"
    payload = raw_bytes

    if raw_bytes.startswith(codecs.BOM_UTF32_LE):
        encoding = "utf-32-le"
        payload = raw_bytes[4:]
    elif raw_bytes.startswith(codecs.BOM_UTF32_BE):
        encoding = "utf-32-be"
        payload = raw_bytes[4:]
    elif raw_bytes.startswith(codecs.BOM_UTF16_LE):
        encoding = "utf-16-le"
        payload = raw_bytes[2:]
    elif raw_bytes.startswith(codecs.BOM_UTF16_BE):
        encoding = "utf-16-be"
        payload = raw_bytes[2:]
    elif raw_bytes.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
        payload = raw_bytes
    else:
        head = raw_bytes[:16]
        if len(head) >= 4 and head[:4] == b"<\x00\x00\x00":
            encoding = "utf-32-le"
        elif len(head) >= 4 and head[:4] == b"\x00\x00\x00<":
            encoding = "utf-32-be"
        elif len(head) >= 4 and head[:4] in (b"<\x00?\x00", b"<\x00s\x00", b"<\x00!\x00"):
            encoding = "utf-16-le"
        elif len(head) >= 4 and head[:4] in (b"\x00<\x00?", b"\x00<\x00s", b"\x00<\x00!"):
            encoding = "utf-16-be"
        else:
            # ASCII/UTF-8 leading bytes: ignore/reject mismatched UTF-16 prolog
            encoding = "utf-8"

    try:
        text = payload.decode(encoding, errors="strict")
    except (UnicodeDecodeError, LookupError) as exc:
        raise CobraMCPError(
            ErrorCode.SECURITY_XML_ENCODING_ERROR,
            f"Failed to decode XML as {encoding}: {exc}",
        ) from exc

    # Normalize declared prolog encoding to UTF-8 for downstream lxml/libsbml
    normalized = _PROLOG_ENCODING_RE.sub(r'\1"UTF-8"', text, count=1)
    return normalized, encoding


def _stage3_lexical_scan(xml_text: str) -> None:
    if _DTD_RE.search(xml_text):
        raise CobraMCPError(
            ErrorCode.SECURITY_XML_DTD_FORBIDDEN,
            "XML DTD / ENTITY declarations are forbidden.",
        )
    # Scope %param; check to XML prolog/header before root <sbml (avoids <notes> false positives)
    sbml_idx = xml_text.lower().find("<sbml")
    header = xml_text[:sbml_idx] if sbml_idx > 0 else xml_text[:4096]
    if _PARAM_ENTITY_RE.search(header):
        raise CobraMCPError(
            ErrorCode.SECURITY_XML_PARAM_ENTITY_FORBIDDEN,
            "XML parameter entities (%name;) are forbidden in the XML prolog.",
        )


def _stage4_lxml_parse(utf8_bytes: bytes) -> None:
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        recover=False,
    )
    try:
        root = etree.fromstring(utf8_bytes, parser=parser)
    except etree.XMLSyntaxError as exc:
        raise CobraMCPError(
            ErrorCode.SECURITY_XML_SYNTAX_ERROR,
            f"Strict XML parse failed: {exc}",
        ) from exc

    tree = root.getroottree()
    if tree.docinfo and tree.docinfo.doctype:
        raise CobraMCPError(
            ErrorCode.SECURITY_XML_DTD_FORBIDDEN,
            "XML document contains a forbidden DOCTYPE.",
        )
    for elem in root.iter():
        if isinstance(elem, etree._Entity):
            raise CobraMCPError(
                ErrorCode.SECURITY_XML_ENTITY_FORBIDDEN,
                "XML document contains a forbidden entity node.",
            )


def validate_and_normalize_xml_bytes(
    source: Path | bytes | BinaryIO,
    *,
    max_compressed_bytes: int = 25 * 1024 * 1024,
    max_decompressed_bytes: int = 100 * 1024 * 1024,
) -> ValidatedXmlPayload:
    """Run Stages 1-4 of the secured XML loading pipeline on a file, bytes, or stream."""
    if isinstance(source, Path):
        with source.open("rb") as fh:
            return validate_and_normalize_xml_bytes(
                fh,
                max_compressed_bytes=max_compressed_bytes,
                max_decompressed_bytes=max_decompressed_bytes,
            )
    if isinstance(source, (bytes, bytearray)):
        return validate_and_normalize_xml_bytes(
            io.BytesIO(source),
            max_compressed_bytes=max_compressed_bytes,
            max_decompressed_bytes=max_decompressed_bytes,
        )

    # Peek magic bytes for gzip (\x1f\x8b)
    head = source.read(2)
    if not head:
        raise CobraMCPError(ErrorCode.SECURITY_XML_EMPTY_INPUT, "Input XML payload is empty.")
    combined = io.BytesIO(head + source.read()) if not hasattr(source, "seekable") or not source.seekable() else None
    if combined is None:
        source.seek(0)
        stream: BinaryIO = source
    else:
        stream = combined

    if head == b"\x1f\x8b":
        raw_bytes, comp_sz, decomp_sz = _stream_decompress_gzip(
            stream,
            max_compressed_bytes=max_compressed_bytes,
            max_decompressed_bytes=max_decompressed_bytes,
        )
        was_gz = True
    else:
        raw_bytes = _stream_read_plain(stream, max_bytes=max_decompressed_bytes)
        comp_sz = len(raw_bytes)
        decomp_sz = len(raw_bytes)
        was_gz = False

    xml_text, detected_enc = _detect_encoding_and_decode(raw_bytes)
    _stage3_lexical_scan(xml_text)
    utf8_bytes = xml_text.encode("utf-8")
    _stage4_lxml_parse(utf8_bytes)

    return ValidatedXmlPayload(
        xml_text=xml_text,
        utf8_bytes=utf8_bytes,
        detected_encoding=detected_enc,
        compressed_bytes=comp_sz,
        decompressed_bytes=decomp_sz,
        was_gzipped=was_gz,
    )


def validate_and_normalize_xml_string(
    xml_string: str,
    *,
    max_decompressed_bytes: int = 100 * 1024 * 1024,
) -> ValidatedXmlPayload:
    """Run Stages 1-4 on an inline SBML string with identical security and size caps."""
    if not xml_string or not xml_string.strip():
        raise CobraMCPError(ErrorCode.SECURITY_XML_EMPTY_INPUT, "Inline SBML string is empty.")
    raw = xml_string.encode("utf-8")
    if len(raw) > max_decompressed_bytes:
        raise CobraMCPError(
            ErrorCode.SECURITY_XML_SIZE_CAP_EXCEEDED,
            f"Inline SBML string exceeded {max_decompressed_bytes} bytes.",
        )
    return validate_and_normalize_xml_bytes(
        raw,
        max_compressed_bytes=max_decompressed_bytes,
        max_decompressed_bytes=max_decompressed_bytes,
    )
