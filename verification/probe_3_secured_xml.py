#!/usr/bin/env python3
"""Milestone 3: Secured XML loading pipeline prototype & empirical attack suite.

Implements the 5-stage secured SBML loading pipeline:
  Stage 1: Stream-read & size/bomb guard (<= 25 MiB compressed, bounded-chunk
           multi-member gzip decompression <= 100 MiB cumulative, or <= 100 MiB
           uncompressed)
  Stage 2: Encoding & BOM detection (UTF-32 4-byte BOMs checked before UTF-16
           2-byte BOMs, UTF-8 BOM, BOM-less UTF-32/UTF-16 heuristics), strict
           decode to str, XML prolog encoding normalization to UTF-8
  Stage 3: Case-insensitive lexical rejection of DOCTYPE, ENTITY, ELEMENT,
           ATTLIST, NOTATION, and parameter entity references
  Stage 4: Safe lxml parse check (resolve_entities=False, no_network=True,
           dtd_validation=False, load_dtd=False, huge_tree=False, recover=False)
  Stage 5: libsbml.readSBMLFromString (LIBSBML_SEV_ERROR == 0) ->
           cobra.io.sbml._sbml_to_model -> enforce rxns + mets <= 20,000
"""

from __future__ import annotations

import dataclasses
import gzip
import io
import os
import pathlib
import re
import sys
import tempfile
import time
import zlib
from typing import BinaryIO

import cobra
import cobra.io.sbml
import libsbml
import lxml.etree as etree

MAX_COMPRESSED_BYTES = 25 * 1024 * 1024  # 25 MiB (26,214,400 bytes)
MAX_DECOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MiB (104,857,600 bytes)
CHUNK_SIZE = 64 * 1024  # 64 KiB bounded read/decompress chunks
MAX_MODEL_ENTITIES = 20_000  # len(reactions) + len(metabolites) <= 20,000

GZIP_MAGIC = b"\x1f\x8b"
UTF32_LE_BOM = b"\xff\xfe\x00\x00"
UTF32_BE_BOM = b"\x00\x00\xfe\xff"
UTF16_LE_BOM = b"\xff\xfe"
UTF16_BE_BOM = b"\xfe\xff"
UTF8_BOM = b"\xef\xbb\xbf"

XML_PROLOG_ENCODING_RE = re.compile(
    r'^(\s*<\?xml\b[^?>]*?\bencoding\s*=\s*)(["\'])([^"\']*)\2',
    re.IGNORECASE,
)

FORBIDDEN_DTD_DECL_RE = re.compile(
    r"<!\s*(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST|NOTATION)\b",
    re.IGNORECASE,
)
FORBIDDEN_PARAM_ENTITY_RE = re.compile(r"%[A-Za-z_:][\w.:-]*;")


class XMLSecurityError(Exception):
    """Raised when an XML/SBML payload violates a security or complexity rule."""

    def __init__(
        self,
        message: str,
        *,
        stage: int,
        code: str,
        metrics: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.code = code
        self.metrics = metrics or {}


@dataclasses.dataclass(frozen=True)
class LoadTrace:
    """Telemetry captured across the 5 pipeline stages."""

    is_gzip: bool
    compressed_bytes: int
    decompressed_bytes: int
    detected_encoding: str
    reactions: int
    metabolites: int
    elapsed_s: float


def _read_gzip_bounded(stream: BinaryIO) -> tuple[bytes, int, int]:
    """Stream-decompress single or multi-member gzip with hard byte caps."""
    total_compressed = 0
    total_decompressed = 0
    out_chunks: list[bytes] = []
    decomp: zlib.Decompressobj | None = None
    saw_any_member = False

    while True:
        raw_chunk = stream.read(CHUNK_SIZE)
        if not raw_chunk:
            break
        total_compressed += len(raw_chunk)
        if total_compressed > MAX_COMPRESSED_BYTES:
            raise XMLSecurityError(
                f"Compressed input exceeds {MAX_COMPRESSED_BYTES} bytes limit",
                stage=1,
                code="SECURITY_XML_COMPRESSED_CAP_EXCEEDED",
                metrics={
                    "compressed_bytes": total_compressed,
                    "decompressed_bytes": total_decompressed,
                },
            )

        pending = raw_chunk
        while pending:
            if decomp is None:
                decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                saw_any_member = True

            remaining_budget = (MAX_DECOMPRESSED_BYTES - total_decompressed) + 1
            step_limit = min(CHUNK_SIZE, remaining_budget)
            try:
                decompressed = decomp.decompress(pending, step_limit)
            except zlib.error as exc:
                raise XMLSecurityError(
                    f"Malformed gzip stream: {exc}",
                    stage=1,
                    code="SECURITY_XML_INVALID_GZIP",
                    metrics={
                        "compressed_bytes": total_compressed,
                        "decompressed_bytes": total_decompressed,
                    },
                ) from exc

            if decompressed:
                total_decompressed += len(decompressed)
                if total_decompressed > MAX_DECOMPRESSED_BYTES:
                    raise XMLSecurityError(
                        f"Decompressed stream aborted mid-stream at {total_decompressed} bytes "
                        f"(exceeds {MAX_DECOMPRESSED_BYTES} bytes cap)",
                        stage=1,
                        code="SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED",
                        metrics={
                            "compressed_bytes": total_compressed,
                            "decompressed_bytes": total_decompressed,
                        },
                    )
                out_chunks.append(decompressed)

            if decomp.eof:
                pending = decomp.unused_data
                decomp = None
            else:
                pending = decomp.unconsumed_tail

    if total_compressed == 0 or not saw_any_member:
        raise XMLSecurityError(
            "Empty gzip input",
            stage=1,
            code="SECURITY_XML_EMPTY_INPUT",
        )
    if decomp is not None and not decomp.eof:
        raise XMLSecurityError(
            "Truncated gzip stream (unexpected EOF before member trailer)",
            stage=1,
            code="SECURITY_XML_TRUNCATED_GZIP",
            metrics={
                "compressed_bytes": total_compressed,
                "decompressed_bytes": total_decompressed,
            },
        )

    return b"".join(out_chunks), total_compressed, total_decompressed


def _read_uncompressed_bounded(stream: BinaryIO) -> tuple[bytes, int, int]:
    """Stream-read uncompressed XML with 100 MiB hard cap."""
    total_bytes = 0
    chunks: list[bytes] = []
    while True:
        chunk = stream.read(CHUNK_SIZE)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > MAX_DECOMPRESSED_BYTES:
            raise XMLSecurityError(
                f"Uncompressed input aborted at {total_bytes} bytes "
                f"(exceeds {MAX_DECOMPRESSED_BYTES} bytes cap)",
                stage=1,
                code="SECURITY_XML_SIZE_CAP_EXCEEDED",
                metrics={"decompressed_bytes": total_bytes},
            )
        chunks.append(chunk)

    if total_bytes == 0:
        raise XMLSecurityError(
            "Empty XML input",
            stage=1,
            code="SECURITY_XML_EMPTY_INPUT",
        )
    return b"".join(chunks), 0, total_bytes


def stage1_stream_read_and_decompress(
    source: pathlib.Path | bytes,
) -> tuple[bytes, bool, int, int]:
    """Stage 1: Stream-read & size/bomb guard."""
    if isinstance(source, pathlib.Path):
        file_size = source.stat().st_size
        is_gz_ext = source.suffix.lower() == ".gz"
        with source.open("rb") as fh:
            head = fh.read(2)
            is_gzip = is_gz_ext or head == GZIP_MAGIC
            fh.seek(0)
            if is_gzip:
                if file_size > MAX_COMPRESSED_BYTES:
                    raise XMLSecurityError(
                        f"Compressed file size {file_size} exceeds "
                        f"{MAX_COMPRESSED_BYTES} bytes limit (rejected pre-decompression)",
                        stage=1,
                        code="SECURITY_XML_COMPRESSED_CAP_EXCEEDED",
                        metrics={"compressed_bytes": file_size, "decompressed_bytes": 0},
                    )
                raw, comp_bytes, decomp_bytes = _read_gzip_bounded(fh)
            else:
                if file_size > MAX_DECOMPRESSED_BYTES:
                    raise XMLSecurityError(
                        f"Uncompressed file size {file_size} exceeds "
                        f"{MAX_DECOMPRESSED_BYTES} bytes limit",
                        stage=1,
                        code="SECURITY_XML_SIZE_CAP_EXCEEDED",
                        metrics={"compressed_bytes": 0, "decompressed_bytes": file_size},
                    )
                raw, comp_bytes, decomp_bytes = _read_uncompressed_bounded(fh)
        return raw, is_gzip, comp_bytes, decomp_bytes

    if isinstance(source, (bytes, bytearray)):
        buf = bytes(source)
        is_gzip = buf.startswith(GZIP_MAGIC)
        if is_gzip:
            if len(buf) > MAX_COMPRESSED_BYTES:
                raise XMLSecurityError(
                    f"Compressed payload size {len(buf)} exceeds "
                    f"{MAX_COMPRESSED_BYTES} bytes limit",
                    stage=1,
                    code="SECURITY_XML_COMPRESSED_CAP_EXCEEDED",
                    metrics={"compressed_bytes": len(buf), "decompressed_bytes": 0},
                )
            raw, comp_bytes, decomp_bytes = _read_gzip_bounded(io.BytesIO(buf))
        else:
            if len(buf) > MAX_DECOMPRESSED_BYTES:
                raise XMLSecurityError(
                    f"Uncompressed payload size {len(buf)} exceeds "
                    f"{MAX_DECOMPRESSED_BYTES} bytes limit",
                    stage=1,
                    code="SECURITY_XML_SIZE_CAP_EXCEEDED",
                    metrics={"compressed_bytes": 0, "decompressed_bytes": len(buf)},
                )
            raw, comp_bytes, decomp_bytes = _read_uncompressed_bounded(io.BytesIO(buf))
        return raw, is_gzip, comp_bytes, decomp_bytes

    raise TypeError(f"Unsupported source type: {type(source)!r}")


def _detect_encoding_and_payload(raw_bytes: bytes) -> tuple[str, bytes]:
    """Detect BOM (4-byte UTF-32 before 2-byte UTF-16) or BOM-less UTF-16/32."""
    # 4-byte UTF-32 BOMs MUST be checked before 2-byte UTF-16 BOMs
    if raw_bytes.startswith(UTF32_LE_BOM):
        return "utf-32-le", raw_bytes[4:]
    if raw_bytes.startswith(UTF32_BE_BOM):
        return "utf-32-be", raw_bytes[4:]
    if raw_bytes.startswith(UTF16_LE_BOM):
        return "utf-16-le", raw_bytes[2:]
    if raw_bytes.startswith(UTF16_BE_BOM):
        return "utf-16-be", raw_bytes[2:]
    if raw_bytes.startswith(UTF8_BOM):
        return "utf-8", raw_bytes[3:]

    # BOM-less UTF-32 / UTF-16 heuristics
    if raw_bytes.startswith(b"\x00\x00\x00<"):
        return "utf-32-be", raw_bytes
    if raw_bytes.startswith(b"<\x00\x00\x00"):
        return "utf-32-le", raw_bytes
    if raw_bytes.startswith((b"\x00<\x00?", b"\x00<\x00s", b"\x00<\x00!")):
        return "utf-16-be", raw_bytes
    if raw_bytes.startswith((b"<\x00?\x00", b"<\x00s\x00", b"<\x00!\x00")):
        return "utf-16-le", raw_bytes

    sample = raw_bytes[:128]
    even_len = len(sample) - (len(sample) % 2)
    if even_len >= 4:
        even_bytes = sample[0:even_len:2]
        odd_bytes = sample[1:even_len:2]
        even_null_ratio = even_bytes.count(0) / len(even_bytes)
        odd_null_ratio = odd_bytes.count(0) / len(odd_bytes)
        if even_null_ratio >= 0.40 and odd_null_ratio <= 0.05:
            return "utf-16-be", raw_bytes
        if odd_null_ratio >= 0.40 and even_null_ratio <= 0.05:
            return "utf-16-le", raw_bytes

    # ASCII-compatible XML prolog check
    head_ascii = raw_bytes[:256].decode("latin-1", errors="ignore")
    m = XML_PROLOG_ENCODING_RE.match(head_ascii)
    if m:
        declared = m.group(3).strip()
        if declared:
            return declared, raw_bytes

    return "utf-8", raw_bytes


def stage2_decode_and_normalize(raw_bytes: bytes) -> tuple[str, bytes, str]:
    """Stage 2: Detect encoding/BOM, decode to str, normalize prolog to UTF-8."""
    encoding, payload = _detect_encoding_and_payload(raw_bytes)
    try:
        text = payload.decode(encoding, errors="strict")
    except (UnicodeDecodeError, LookupError) as exc:
        raise XMLSecurityError(
            f"Failed to decode XML payload as '{encoding}': {exc}",
            stage=2,
            code="SECURITY_XML_ENCODING_ERROR",
            metrics={"detected_encoding": encoding},
        ) from exc

    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")

    normalized_text = XML_PROLOG_ENCODING_RE.sub(r'\1"UTF-8"', text, count=1)
    normalized_utf8 = normalized_text.encode("utf-8")
    return normalized_text, normalized_utf8, encoding


def stage3_lexical_reject(xml_text: str) -> None:
    """Stage 3: Case-insensitive lexical rejection of DTD/entity constructs."""
    decl_match = FORBIDDEN_DTD_DECL_RE.search(xml_text)
    if decl_match:
        raise XMLSecurityError(
            f"Forbidden DTD/entity declaration detected: {decl_match.group(0)!r}",
            stage=3,
            code="SECURITY_XML_DTD_FORBIDDEN",
        )
    param_match = FORBIDDEN_PARAM_ENTITY_RE.search(xml_text)
    if param_match:
        raise XMLSecurityError(
            f"Forbidden parameter entity reference detected: {param_match.group(0)!r}",
            stage=3,
            code="SECURITY_XML_PARAM_ENTITY_FORBIDDEN",
        )


def stage4_lxml_safe_parse(xml_utf8_bytes: bytes) -> etree._ElementTree:
    """Stage 4: Safe lxml parse check with all entity/DTD/network features off."""
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        dtd_validation=False,
        load_dtd=False,
        huge_tree=False,
        recover=False,
    )
    try:
        tree = etree.parse(io.BytesIO(xml_utf8_bytes), parser=parser)
    except etree.XMLSyntaxError as exc:
        raise XMLSecurityError(
            f"Safe lxml XML parse rejected payload: {exc}",
            stage=4,
            code="SECURITY_XML_SYNTAX_ERROR",
        ) from exc

    if tree.docinfo.doctype:
        raise XMLSecurityError(
            f"Unexpected DOCTYPE node in parsed XML: {tree.docinfo.doctype!r}",
            stage=4,
            code="SECURITY_XML_DTD_FORBIDDEN",
        )

    for node in tree.iter():
        if node.tag is etree.Entity or isinstance(node, etree._Entity):
            raise XMLSecurityError(
                f"Unexpected XML Entity node detected: {node!r}",
                stage=4,
                code="SECURITY_XML_ENTITY_FORBIDDEN",
            )

    return tree


def stage5_libsbml_and_cobra_load(normalized_text: str) -> cobra.Model:
    """Stage 5: libsbml parse -> cobra._sbml_to_model -> 20k entity complexity cap."""
    doc = libsbml.readSBMLFromString(normalized_text)
    if doc is None:
        raise XMLSecurityError(
            "libsbml.readSBMLFromString returned None",
            stage=5,
            code="VALIDATION_INVALID_SBML",
        )
    if doc.getNumErrors(libsbml.LIBSBML_SEV_ERROR) > 0:
        err_msg = doc.getErrorLog().toString().strip()
        if len(err_msg) > 1000:
            err_msg = err_msg[:1000] + "... [truncated]"
        raise XMLSecurityError(
            f"libsbml reported SBML error(s): {err_msg}",
            stage=5,
            code="VALIDATION_INVALID_SBML",
        )

    model = cobra.io.sbml._sbml_to_model(doc)
    entity_count = len(model.reactions) + len(model.metabolites)
    if entity_count > MAX_MODEL_ENTITIES:
        raise XMLSecurityError(
            f"Model entity count ({len(model.reactions)} rxns + "
            f"{len(model.metabolites)} mets = {entity_count}) exceeds cap "
            f"of {MAX_MODEL_ENTITIES}",
            stage=5,
            code="MODEL_COMPLEXITY_CAP_EXCEEDED",
            metrics={
                "reactions": len(model.reactions),
                "metabolites": len(model.metabolites),
                "total_entities": entity_count,
            },
        )
    return model


def load_sbml_secured(source: pathlib.Path | bytes) -> tuple[cobra.Model, LoadTrace]:
    """Execute the full 5-stage secured SBML loading pipeline."""
    t0 = time.perf_counter()
    raw_bytes, is_gzip, comp_bytes, decomp_bytes = stage1_stream_read_and_decompress(
        source
    )
    normalized_text, normalized_utf8, detected_enc = stage2_decode_and_normalize(
        raw_bytes
    )
    stage3_lexical_reject(normalized_text)
    stage4_lxml_safe_parse(normalized_utf8)
    model = stage5_libsbml_and_cobra_load(normalized_text)
    elapsed_s = time.perf_counter() - t0
    trace = LoadTrace(
        is_gzip=is_gzip,
        compressed_bytes=comp_bytes,
        decompressed_bytes=decomp_bytes,
        detected_encoding=detected_enc,
        reactions=len(model.reactions),
        metabolites=len(model.metabolites),
        elapsed_s=elapsed_s,
    )
    return model, trace


# ---------------------------------------------------------------------------
# Test Vector Suite
# ---------------------------------------------------------------------------


def _build_xxe_sbml(secret_uri: str, encoding_label: str = "UTF-8") -> str:
    return (
        f'<?xml version="1.0" encoding="{encoding_label}"?>\n'
        "<!DOCTYPE sbml [\n"
        f'  <!ENTITY xxe SYSTEM "{secret_uri}">\n'
        "]>\n"
        '<sbml xmlns="http://www.sbml.org/sbml/level3/version1/core" '
        'level="3" version="1">\n'
        '  <model id="xxe_probe">\n'
        "    <notes>\n"
        '      <body xmlns="http://www.w3.org/1999/xhtml">\n'
        "        <p>secret=&xxe;</p>\n"
        "      </body>\n"
        "    </notes>\n"
        "  </model>\n"
        "</sbml>\n"
    )


def _build_external_dtd_sbml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE sbml SYSTEM "http://127.0.0.1:9999/evil.dtd">\n'
        '<sbml xmlns="http://www.sbml.org/sbml/level3/version1/core" '
        'level="3" version="1">\n'
        '  <model id="ext_dtd_probe"/>\n'
        "</sbml>\n"
    )


def _build_billion_laughs_sbml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!DOCTYPE sbml [\n"
        '  <!ENTITY lol0 "lol">\n'
        '  <!ENTITY lol1 "&lol0;&lol0;&lol0;&lol0;&lol0;&lol0;&lol0;&lol0;&lol0;&lol0;">\n'
        '  <!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">\n'
        '  <!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">\n'
        '  <!ENTITY lol4 "&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;">\n'
        '  <!ENTITY lol5 "&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;">\n'
        '  <!ENTITY lol6 "&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;">\n'
        '  <!ENTITY lol7 "&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;">\n'
        '  <!ENTITY lol8 "&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;">\n'
        '  <!ENTITY lol9 "&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;">\n'
        "]>\n"
        '<sbml xmlns="http://www.sbml.org/sbml/level3/version1/core" '
        'level="3" version="1">\n'
        '  <model id="billion_laughs">\n'
        "    <notes>\n"
        '      <body xmlns="http://www.w3.org/1999/xhtml"><p>&lol9;</p></body>\n'
        "    </notes>\n"
        "  </model>\n"
        "</sbml>\n"
    )


def _write_streaming_gzip_zeros(path: pathlib.Path, total_plain_bytes: int) -> int:
    """Write a highly compressible single-member gzip file without holding plain bytes in RAM."""
    zero_block = b" " * (1024 * 1024)
    written = 0
    with gzip.open(path, "wb", compresslevel=6) as gz:
        while written < total_plain_bytes:
            n = min(len(zero_block), total_plain_bytes - written)
            gz.write(zero_block[:n])
            written += n
    return path.stat().st_size


def _build_synthetic_large_sbml(num_species: int, num_reactions: int) -> str:
    species_xml = "".join(
        f'<species id="M_m{i}" compartment="c" hasOnlySubstanceUnits="false" '
        f'boundaryCondition="false" constant="false"/>'
        for i in range(num_species)
    )
    rxn_xml = "".join(
        f'<reaction id="R_r{i}" reversible="false" fast="false" '
        f'fbc:lowerFluxBound="cobra_0_bound" fbc:upperFluxBound="cobra_default_ub">'
        f"<listOfReactants>"
        f'<speciesReference species="M_m{i}" stoichiometry="1" constant="true"/>'
        f"</listOfReactants>"
        f"<listOfProducts>"
        f'<speciesReference species="M_m{i + 1}" stoichiometry="1" constant="true"/>'
        f"</listOfProducts>"
        f"</reaction>"
        for i in range(num_reactions)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<sbml xmlns="http://www.sbml.org/sbml/level3/version1/core" '
        'xmlns:fbc="http://www.sbml.org/sbml/level3/version1/fbc/version2" '
        'level="3" version="1" fbc:required="false">\n'
        '  <model id="synthetic_complexity_cap" fbc:strict="true">\n'
        '    <listOfCompartments><compartment id="c" constant="true"/></listOfCompartments>\n'
        "    <listOfParameters>\n"
        '      <parameter id="cobra_0_bound" value="0" constant="true"/>\n'
        '      <parameter id="cobra_default_ub" value="1000" constant="true"/>\n'
        "    </listOfParameters>\n"
        f"    <listOfSpecies>{species_xml}</listOfSpecies>\n"
        f"    <listOfReactions>{rxn_xml}</listOfReactions>\n"
        '    <fbc:listOfObjectives fbc:activeObjective="obj">\n'
        '      <fbc:objective fbc:id="obj" fbc:type="maximize">\n'
        "        <fbc:listOfFluxObjectives>"
        '<fbc:fluxObjective fbc:reaction="R_r0" fbc:coefficient="1"/>'
        "</fbc:listOfFluxObjectives>\n"
        "      </fbc:objective>\n"
        "    </fbc:listOfObjectives>\n"
        "  </model>\n"
        "</sbml>\n"
    )


def run_probe() -> int:
    results: list[tuple[str, str, str]] = []

    def record(name: str, status: str, detail: str) -> None:
        results.append((name, status, detail))

    cobra_data_dir = pathlib.Path(cobra.__file__).parent / "data"

    with tempfile.TemporaryDirectory(prefix="cobrapy_mcp_xml_probe_") as tmp:
        tmp_dir = pathlib.Path(tmp)
        secret_token = "COBRAPY_MCP_XXE_SECRET_TOKEN_7f3a9c"
        secret_file = tmp_dir / "secret.txt"
        secret_file.write_text(secret_token, encoding="utf-8")
        secret_uri = secret_file.as_uri()
        xxe_payload = _build_xxe_sbml(secret_uri)

        # 1. Positive Control: Unguarded XXE via lxml (+ empirical check of unguarded libsbml)
        unguarded_parser = etree.XMLParser(
            resolve_entities=True,
            load_dtd=True,
            no_network=False,
        )
        unguarded_root = etree.fromstring(
            xxe_payload.encode("utf-8"), parser=unguarded_parser
        )
        leaked_text = "".join(unguarded_root.itertext())
        assert secret_token in leaked_text, (
            f"Positive control failed: secret token not leaked by unguarded lxml: {leaked_text!r}"
        )
        unguarded_doc = libsbml.readSBMLFromString(xxe_payload)
        libsbml_errs = unguarded_doc.getNumErrors(libsbml.LIBSBML_SEV_ERROR)
        libsbml_notes = (
            unguarded_doc.getModel().getNotesString()
            if unguarded_doc.getModel()
            else ""
        )
        libsbml_leaked = secret_token in libsbml_notes
        record(
            "01_positive_control_unguarded_xxe",
            "PASS",
            f"unguarded lxml leaked token=True; unguarded libsbml errs={libsbml_errs}, leaked={libsbml_leaked}",
        )

        # 2. XXE Blocked by secured pipeline
        xxe_file = tmp_dir / "xxe.xml"
        xxe_file.write_text(xxe_payload, encoding="utf-8")
        try:
            load_sbml_secured(xxe_file)
            raise AssertionError("XXE payload was unexpectedly accepted")
        except XMLSecurityError as exc:
            assert exc.stage == 3 and exc.code == "SECURITY_XML_DTD_FORBIDDEN"
            record(
                "02_xxe_blocked",
                "PASS",
                f"blocked at stage={exc.stage} code={exc.code}",
            )

        # 3. External DTD Blocked
        ext_dtd_file = tmp_dir / "ext_dtd.xml"
        ext_dtd_file.write_text(_build_external_dtd_sbml(), encoding="utf-8")
        try:
            load_sbml_secured(ext_dtd_file)
            raise AssertionError("External DTD payload was unexpectedly accepted")
        except XMLSecurityError as exc:
            assert exc.stage == 3 and exc.code == "SECURITY_XML_DTD_FORBIDDEN"
            record(
                "03_external_dtd_blocked",
                "PASS",
                f"blocked at stage={exc.stage} code={exc.code}",
            )

        # 4. Billion Laughs Blocked
        bl_file = tmp_dir / "billion_laughs.xml"
        bl_file.write_text(_build_billion_laughs_sbml(), encoding="utf-8")
        try:
            load_sbml_secured(bl_file)
            raise AssertionError("Billion laughs payload was unexpectedly accepted")
        except XMLSecurityError as exc:
            assert exc.stage == 3 and exc.code == "SECURITY_XML_DTD_FORBIDDEN"
            record(
                "04_billion_laughs_blocked",
                "PASS",
                f"blocked at stage={exc.stage} code={exc.code}",
            )

        # 4b. Defense-in-depth: Stage 4 safe lxml parser directly rejects DTD if Stage 3 bypassed
        try:
            stage4_lxml_safe_parse(
                b'<?xml version="1.0"?><!DOCTYPE sbml><sbml level="3" version="1"/>'
            )
            raise AssertionError("Stage 4 did not reject DOCTYPE directly")
        except XMLSecurityError as exc:
            assert exc.stage == 4 and exc.code == "SECURITY_XML_DTD_FORBIDDEN"
            record(
                "04b_stage4_lxml_dtd_defense_in_depth",
                "PASS",
                f"direct stage4 rejection code={exc.code}",
            )

        # 5a. Single-member Gzip Bomb (>100 MiB decompressed from <1 MiB compressed)
        gz_bomb = tmp_dir / "bomb_110mib.xml.gz"
        gz_bomb_comp_size = _write_streaming_gzip_zeros(gz_bomb, 110 * 1024 * 1024)
        assert gz_bomb_comp_size < 1024 * 1024, (
            f"Expected <1 MiB compressed bomb, got {gz_bomb_comp_size}"
        )
        try:
            load_sbml_secured(gz_bomb)
            raise AssertionError("Single-member gzip bomb unexpectedly accepted")
        except XMLSecurityError as exc:
            assert exc.stage == 1 and exc.code == "SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED"
            aborted_at = exc.metrics["decompressed_bytes"]
            assert MAX_DECOMPRESSED_BYTES < aborted_at <= MAX_DECOMPRESSED_BYTES + CHUNK_SIZE
            record(
                "05a_gzip_bomb_single_member_aborted",
                "PASS",
                f"comp={gz_bomb_comp_size}B (<1MiB), aborted mid-stream at {aborted_at}B (cap={MAX_DECOMPRESSED_BYTES}B)",
            )

        # 5b. Multi-member Gzip Bomb (60 MiB + 60 MiB = 120 MiB cumulative > 100 MiB)
        member_a = tmp_dir / "member_60a.gz"
        member_b = tmp_dir / "member_60b.gz"
        _write_streaming_gzip_zeros(member_a, 60 * 1024 * 1024)
        _write_streaming_gzip_zeros(member_b, 60 * 1024 * 1024)
        multi_bomb = tmp_dir / "bomb_multi_60_plus_60.xml.gz"
        multi_bomb.write_bytes(member_a.read_bytes() + member_b.read_bytes())
        multi_comp_size = multi_bomb.stat().st_size
        assert multi_comp_size < 1024 * 1024
        try:
            load_sbml_secured(multi_bomb)
            raise AssertionError("Multi-member gzip bomb unexpectedly accepted")
        except XMLSecurityError as exc:
            assert exc.stage == 1 and exc.code == "SECURITY_XML_DECOMPRESSED_CAP_EXCEEDED"
            aborted_at = exc.metrics["decompressed_bytes"]
            assert MAX_DECOMPRESSED_BYTES < aborted_at <= MAX_DECOMPRESSED_BYTES + CHUNK_SIZE
            record(
                "05b_gzip_bomb_multi_member_aborted",
                "PASS",
                f"comp={multi_comp_size}B (<1MiB), cumulative aborted at {aborted_at}B (60+60 MiB > 100 MiB)",
            )

        # 5c. >25 MiB Compressed File Rejected Pre-Decompression
        oversized_gz = tmp_dir / "oversized_26mib.xml.gz"
        with oversized_gz.open("wb") as fh:
            fh.write(GZIP_MAGIC)
            fh.seek(MAX_COMPRESSED_BYTES + 1024 - 1)
            fh.write(b"\x00")
        assert oversized_gz.stat().st_size > MAX_COMPRESSED_BYTES
        try:
            load_sbml_secured(oversized_gz)
            raise AssertionError(">25 MiB compressed file unexpectedly accepted")
        except XMLSecurityError as exc:
            assert exc.stage == 1 and exc.code == "SECURITY_XML_COMPRESSED_CAP_EXCEEDED"
            record(
                "05c_gzip_over_25mib_compressed_rejected",
                "PASS",
                f"size={oversized_gz.stat().st_size}B rejected pre-decompression code={exc.code}",
            )

        # 6. Gzip XXE Blocked
        gz_xxe = tmp_dir / "xxe.xml.gz"
        gz_xxe.write_bytes(gzip.compress(xxe_payload.encode("utf-8")))
        try:
            load_sbml_secured(gz_xxe)
            raise AssertionError("Gzip XXE unexpectedly accepted")
        except XMLSecurityError as exc:
            assert exc.stage == 3 and exc.code == "SECURITY_XML_DTD_FORBIDDEN"
            record(
                "06_gzip_xxe_blocked",
                "PASS",
                f"blocked at stage={exc.stage} code={exc.code}",
            )

        # 7. UTF-16 LE BOM, UTF-16 BE BOM, BOM-less UTF-16 LE, and UTF-32 LE BOM XXE Blocked
        utf16_vectors = [
            (
                "07a_utf16_le_bom_xxe_blocked",
                UTF16_LE_BOM + _build_xxe_sbml(secret_uri, "UTF-16").encode("utf-16-le"),
                "utf-16-le",
            ),
            (
                "07b_utf16_be_bom_xxe_blocked",
                UTF16_BE_BOM + _build_xxe_sbml(secret_uri, "UTF-16").encode("utf-16-be"),
                "utf-16-be",
            ),
            (
                "07c_utf16_le_bomless_xxe_blocked",
                _build_xxe_sbml(secret_uri, "UTF-16").encode("utf-16-le"),
                "utf-16-le",
            ),
            (
                "07d_utf32_le_bom_xxe_blocked",
                UTF32_LE_BOM + _build_xxe_sbml(secret_uri, "UTF-32").encode("utf-32-le"),
                "utf-32-le",
            ),
        ]
        for v_name, raw_vec, expected_enc in utf16_vectors:
            # Verify Stage 2 detects exact encoding before Stage 3 rejects
            _, _, det_enc = stage2_decode_and_normalize(raw_vec)
            assert det_enc == expected_enc, f"{v_name}: expected {expected_enc}, got {det_enc}"
            vec_path = tmp_dir / f"{v_name}.xml"
            vec_path.write_bytes(raw_vec)
            try:
                load_sbml_secured(vec_path)
                raise AssertionError(f"{v_name} unexpectedly accepted")
            except XMLSecurityError as exc:
                assert exc.stage == 3 and exc.code == "SECURITY_XML_DTD_FORBIDDEN"
                record(
                    v_name,
                    "PASS",
                    f"detected={det_enc}, blocked at stage={exc.stage} code={exc.code}",
                )

        # 8a. Valid bundled textbook.xml.gz
        tb_model, tb_trace = load_sbml_secured(cobra_data_dir / "textbook.xml.gz")
        assert len(tb_model.reactions) == 95 and len(tb_model.metabolites) == 72
        record(
            "08a_valid_textbook_xml_gz",
            "PASS",
            f"id={tb_model.id} rxns={tb_trace.reactions} mets={tb_trace.metabolites} "
            f"comp={tb_trace.compressed_bytes}B decomp={tb_trace.decompressed_bytes}B "
            f"enc={tb_trace.detected_encoding} elapsed={tb_trace.elapsed_s:.3f}s",
        )

        # 8b. Valid bundled iJO1366.xml.gz
        ijo_model, ijo_trace = load_sbml_secured(cobra_data_dir / "iJO1366.xml.gz")
        assert len(ijo_model.reactions) == 2583 and len(ijo_model.metabolites) == 1805
        record(
            "08b_valid_iJO1366_xml_gz",
            "PASS",
            f"id={ijo_model.id} rxns={ijo_trace.reactions} mets={ijo_trace.metabolites} "
            f"comp={ijo_trace.compressed_bytes}B decomp={ijo_trace.decompressed_bytes}B "
            f"enc={ijo_trace.detected_encoding} elapsed={ijo_trace.elapsed_s:.3f}s",
        )

        # 8c. Valid uncompressed UTF-8 SBML exported from textbook
        tb_plain_path = tmp_dir / "textbook_plain_utf8.xml"
        cobra.io.sbml.write_sbml_model(tb_model, tb_plain_path)
        tb_plain_model, tb_plain_trace = load_sbml_secured(tb_plain_path)
        assert len(tb_plain_model.reactions) == 95 and len(tb_plain_model.metabolites) == 72
        record(
            "08c_valid_uncompressed_utf8_sbml",
            "PASS",
            f"id={tb_plain_model.id} rxns={tb_plain_trace.reactions} mets={tb_plain_trace.metabolites} "
            f"size={tb_plain_trace.decompressed_bytes}B enc={tb_plain_trace.detected_encoding} "
            f"elapsed={tb_plain_trace.elapsed_s:.3f}s",
        )

        # 8d. Valid UTF-16 LE SBML with BOM + encoding="UTF-16" prolog
        utf8_text = tb_plain_path.read_text(encoding="utf-8")
        utf16_prolog_text = XML_PROLOG_ENCODING_RE.sub(
            r'\1"UTF-16"', utf8_text, count=1
        )
        assert 'encoding="UTF-16"' in utf16_prolog_text
        utf16_valid_path = tmp_dir / "textbook_valid_utf16le.xml"
        utf16_valid_path.write_bytes(
            UTF16_LE_BOM + utf16_prolog_text.encode("utf-16-le")
        )
        tb_u16_model, tb_u16_trace = load_sbml_secured(utf16_valid_path)
        assert len(tb_u16_model.reactions) == 95 and len(tb_u16_model.metabolites) == 72
        assert tb_u16_trace.detected_encoding == "utf-16-le"
        record(
            "08d_valid_utf16_le_sbml_bom_prolog",
            "PASS",
            f"id={tb_u16_model.id} rxns={tb_u16_trace.reactions} mets={tb_u16_trace.metabolites} "
            f"enc={tb_u16_trace.detected_encoding} normalized->UTF-8 elapsed={tb_u16_trace.elapsed_s:.3f}s",
        )

        # 9. >20,000 rxns + mets Complexity Cap Rejected Cleanly
        big_sbml = _build_synthetic_large_sbml(num_species=10_001, num_reactions=10_000)
        big_path = tmp_dir / "over_20k_entities.xml"
        big_path.write_text(big_sbml, encoding="utf-8")
        try:
            load_sbml_secured(big_path)
            raise AssertionError(">20,000 entity model unexpectedly accepted")
        except XMLSecurityError as exc:
            assert exc.stage == 5 and exc.code == "MODEL_COMPLEXITY_CAP_EXCEEDED"
            assert exc.metrics["total_entities"] == 20_001
            record(
                "09_complexity_cap_over_20k_rejected",
                "PASS",
                f"blocked at stage={exc.stage} code={exc.code} "
                f"entities={exc.metrics['reactions']}rxns+{exc.metrics['metabolites']}mets="
                f"{exc.metrics['total_entities']} (> {MAX_MODEL_ENTITIES})",
            )

    print("=== Probe 3: Secured XML Loading Pipeline Verification ===")
    print(
        f"Environment: Python={sys.version.split()[0]} cobra={cobra.__version__} "
        f"lxml={etree.__version__} libsbml={libsbml.getLibSBMLDottedVersion()}"
    )
    print(
        f"Caps: compressed={MAX_COMPRESSED_BYTES}B (25 MiB) "
        f"decompressed={MAX_DECOMPRESSED_BYTES}B (100 MiB) "
        f"entities={MAX_MODEL_ENTITIES}"
    )
    print("-" * 100)
    print(f"{'Vector':<38} | {'Status':<6} | Detail")
    print("-" * 100)
    for name, status, detail in results:
        print(f"{name:<38} | {status:<6} | {detail}")
    print("-" * 100)
    print(f"TOTAL: {len(results)}/{len(results)} PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_probe())
