"""Phase A single-pass ELF64 mutation for Arcaea 7.3.1 (arm64-v8a)."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
import struct
import subprocess
from typing import Any
from urllib.parse import urlsplit

from .elf_tools import (
    AllocatedSection,
    AllocatorCapacityError,
    Elf64Image,
    FeatureSpec,
    MailboxPlan,
    PatchOpSpec,
    PhaseAConflictError,
    PortLock,
    RevertManifest,
    align_up,
    apply_revert,
    encode_branch,
    extend_elf_phdr1,
    inspect_relocatable_section,
    parse_int,
    plan_mailboxes,
    wipe_buffer,
)

# 32-byte keystream prefix for Arcaea 7.3.1's static XOR-obfuscated API base string (routes.shared_api).
# Pure XOR with zero block-chaining feedback: any ASCII https://<host>/ URL up to 31 bytes encodes cleanly.
_SHARED_ROUTE_KS32 = bytes.fromhex(
    "254238064b6e4b3b638543cde6dfbb6fb8975eadfcb7f0efe4b70e4f685d85b2"
)


@dataclass
class PhaseAResult:
    target_binary: str
    patched_bytes: bytes
    gate_symbols: dict[str, int]
    mailbox_vas: dict[str, int]
    revert_manifest: RevertManifest
    layout_summary: dict[str, Any] = field(default_factory=dict)


def validate_shared_api_url(url: str) -> str:
    """Validate an operator API base URL for routes.shared_api (pure 32-byte XOR slot)."""
    if not isinstance(url, str) or not url:
        raise ValueError("API base URL is required")
    if any(ch.isspace() for ch in url):
        raise ValueError("API base URL must not contain whitespace")
    try:
        raw = url.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("API base URL must be pure ASCII") from exc
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        raise ValueError("API base URL must start with https://<host>/")
    if parts.query or parts.fragment:
        raise ValueError("API base URL must not contain query parameters or fragments")
    if not url.endswith("/"):
        raise ValueError("API base URL must end with '/' (for example https://api.example.com/)")
    if len(raw) + 1 > len(_SHARED_ROUTE_KS32):
        raise ValueError(
            f"API base URL {url!r} is {len(raw)} bytes; maximum supported length is "
            f"{len(_SHARED_ROUTE_KS32) - 1} ASCII bytes (for example https://api.example.com/)"
        )
    return url


def encode_shared_route_blob(url: str, before_hex: str) -> str:
    """Encode any valid <=31-byte ASCII https:// base URL into the 54-byte shared_api slot."""
    validate_shared_api_url(url)
    before = bytes.fromhex(before_hex)
    plain = url.encode("ascii") + b"\0"
    if len(plain) > len(before):
        raise ValueError("Encoded shared route exceeds target slot length")
    encoded_prefix = bytes(p ^ k for p, k in zip(plain, _SHARED_ROUTE_KS32))
    return (encoded_prefix + before[len(encoded_prefix) :]).hex()


def decode_catalogue_key_bytes(raw: bytes) -> bytearray:
    """Parse a 64-byte catalogue HMAC key from raw binary, 128-char hex, or base64 text."""
    if len(raw) == 64:
        return bytearray(raw)
    text = raw.decode("ascii", errors="strict").strip()
    if len(text) == 128:
        try:
            decoded = bytes.fromhex(text)
            if len(decoded) == 64:
                return bytearray(decoded)
        except ValueError:
            pass
    try:
        decoded = base64.b64decode(text, validate=True)
        if len(decoded) == 64:
            return bytearray(decoded)
    except Exception:
        pass
    raise ValueError(
        "Catalogue key must be 64 raw bytes, 128 hex characters, or standard base64 encoding 64 bytes"
    )


def load_or_generate_catalogue_key(path: Path, *, generate: bool = False) -> bytearray:
    """Load an operator's 64-byte catalogue HMAC key, optionally generating one if absent."""
    path = Path(path)
    if path.is_file():
        return decode_catalogue_key_bytes(path.read_bytes())
    if not generate:
        raise FileNotFoundError(
            f"Catalogue key file not found: {path}. Pass --generate-catalogue-key to create a "
            "new 64-byte key, or --keep-stock-catalogue-key to leave the stock verifier untouched."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    key = bytearray(os.urandom(64))
    path.write_bytes(bytes(key))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


def _run_tool(exe: Path, args: list[str], cwd: Path) -> bytes:
    res = subprocess.run([str(exe), *args], cwd=cwd, capture_output=True)
    if res.returncode != 0:
        msg = res.stderr.decode("utf-8", errors="replace") or res.stdout.decode("utf-8", errors="replace")
        raise RuntimeError(f"{exe.name} failed ({res.returncode}): {msg}")
    return res.stdout


def _resolve_symbols(lock: PortLock, target_binary: str, active_specs: list[FeatureSpec]) -> dict[str, int]:
    required_ids: set[str] = {
        s.id for sp in active_specs for s in sp.symbols if s.target_binary == target_binary
    }
    optional_ids: set[str] = set()
    for sp in active_specs:
        for op in sp.patch_ops:
            if op.target_binary != target_binary:
                continue
            if op.site_symbol:
                required_ids.add(op.site_symbol)
            if op.target_symbol:
                optional_ids.add(op.target_symbol)
            for val in op.extra.values():
                if isinstance(val, str) and val in lock.symbols:
                    optional_ids.add(val)
    resolved: dict[str, int] = {}
    for sym_id in required_ids:
        entry = lock.symbols.get(sym_id)
        if entry is None:
            raise PhaseAConflictError(f"Symbol {sym_id!r} missing from lock73.json")
        if entry.target_binary == target_binary:
            resolved[sym_id] = entry.va_int
    for sym_id in optional_ids:
        entry = lock.symbols.get(sym_id)
        if entry is not None and entry.target_binary == target_binary:
            resolved[sym_id] = entry.va_int
    return resolved


def _patch_span_va(op: PatchOpSpec, resolved: dict[str, int], routes: dict[str, str]) -> tuple[int, int]:
    if op.site_symbol is None:
        raise ValueError(f"PatchOp {op.id} missing site_symbol")
    va = resolved[op.site_symbol]
    if op.kind in ("va_gap_trampoline_branch", "branch_to_symbol"):
        return va, 4
    if op.kind in ("direct_bytes", "mov_ret"):
        raw = bytes.fromhex(op.after_hex or op.before_hex or "")
        return va, len(raw)
    if op.kind == "pointer_u64":
        return va, 8
    if op.kind == "xor_blob":
        if not op.before_hex:
            raise ValueError(f"PatchOp {op.id} missing before_hex")
        blob_hex = encode_shared_route_blob(routes["shared"], op.before_hex)
        return va, len(bytes.fromhex(blob_hex))
    if op.kind == "catalogue_initializer":
        return va, int(op.extra.get("expected_bytes", 112))
    raise ValueError(f"Unsupported Phase A PatchOp kind {op.kind!r} in {op.id}")


def _validate_conflicts_and_relro(
    stock_elf: Elf64Image,
    target_binary: str,
    active_specs: list[FeatureSpec],
    ops: list[PatchOpSpec],
    resolved: dict[str, int],
    routes: dict[str, str],
) -> None:
    relro = stock_elf.relro_bounds()
    relro_groups: dict[str, list[tuple[str, int]]] = {}
    for spec in active_specs:
        for sym in spec.symbols:
            if sym.target_binary != target_binary:
                continue
            grp = sym.invariants.get("require_same_16k_relro_page_group")
            if grp and sym.id in resolved:
                relro_groups.setdefault(str(grp), []).append((sym.id, resolved[sym.id]))
    for grp, items in relro_groups.items():
        if relro is None:
            raise PhaseAConflictError(f"RELRO bounds missing for {grp}")
        pages = {va & ~0x3FFF for _, va in items}
        if len(pages) != 1:
            raise PhaseAConflictError(f"16KB RELRO page split across {grp}: {[hex(p) for p in pages]}")
        page = next(iter(pages))
        if page < relro[0] or page + 0x4000 > relro[1]:
            raise PhaseAConflictError(f"16KB page {page:#x} exceeds RELRO [{relro[0]:#x}, {relro[1]:#x})")

    occupied_offsets: dict[int, str] = {}
    for op in ops:
        va, length = _patch_span_va(op, resolved, routes)
        if length <= 0:
            raise ValueError(f"Empty span in patch op {op.id}")
        off = stock_elf.va_to_offset(va, length)
        for pos in range(off, off + length):
            if pos in occupied_offsets:
                raise PhaseAConflictError(
                    f"Phase A byte overlap between {occupied_offsets[pos]} and {op.id} at offset {pos:#x}"
                )
            occupied_offsets[pos] = op.id

    for spec in active_specs:
        for pw in spec.pin_windows:
            if pw.target_binary != target_binary or not pw.forbid_patch_inside or not pw.anchor_symbol:
                continue
            anchor_va = resolved[pw.anchor_symbol]
            win_off = stock_elf.va_to_offset(anchor_va + pw.rel_start, pw.length)
            for pos in range(win_off, win_off + pw.length):
                if pos in occupied_offsets:
                    raise PhaseAConflictError(
                        f"Patch {occupied_offsets[pos]} modifies forbidden pin window {pw.id} at {pos:#x}"
                    )


def _compile_all_gates(
    trampoline_ops: list[PatchOpSpec],
    rx_end: int,
    next_load_va: int,
    resolved: dict[str, int],
    mailbox_plan: MailboxPlan,
    routes: dict[str, str],
    patch_root: Path,
    work_dir: Path,
    tools: dict[str, Path],
) -> tuple[list[AllocatedSection], dict[str, int]]:
    if not trampoline_ops:
        return [], {}

    asm_dir = work_dir / "phase_a_asm"
    asm_dir.mkdir(parents=True, exist_ok=True)

    present_route_keys = [k for k in ("login", "aggregate", "bundle") if k in routes]
    if present_route_keys:
        inc_lines = "\n".join(f'route_{k}_uri: .asciz "{routes[k]}"' for k in present_route_keys)
        (asm_dir / "route_strings.inc").write_text(inc_lines + "\n", encoding="ascii", newline="\n")

    objs: list[Path] = []
    compiled_units: dict[tuple[Path, str], Path] = {}
    sec_specs: list[tuple[str, int | None]] = []
    seen_sections: set[str] = set()

    for idx, op in enumerate(trampoline_ops):
        sec_name = op.section_name or f".gate_{idx}"
        if not op.trampoline_template:
            raise ValueError(f"Trampoline op {op.id} missing trampoline_template")
        src_path = Path(op.trampoline_template)
        if not src_path.is_absolute():
            src_path = patch_root / src_path
        src_key = (src_path.resolve(), sec_name)
        if src_key not in compiled_units:
            unit_idx = len(compiled_units)
            rendered = asm_dir / f"unit_{unit_idx}.S"
            rendered.write_text(src_path.read_text(encoding="utf-8"), encoding="ascii", newline="\n")
            obj = asm_dir / f"unit_{unit_idx}.o"
            _run_tool(
                tools["clang"],
                ["--target=aarch64-linux-android24", "-I", str(asm_dir), "-c", str(rendered), "-o", str(obj)],
                cwd=asm_dir,
            )
            compiled_units[src_key] = obj
            objs.append(obj)
        if sec_name not in seen_sections:
            seen_sections.add(sec_name)
            rel_off = op.extra.get("section_offset")
            sec_specs.append((sec_name, parse_int(rel_off) if rel_off is not None else None))

    sec_sizes: dict[str, tuple[int, int]] = {}
    for obj in objs:
        obj_bytes = obj.read_bytes()
        for sec_name, _ in sec_specs:
            if sec_name in sec_sizes:
                continue
            try:
                sec_sizes[sec_name] = inspect_relocatable_section(obj_bytes, sec_name)
            except ValueError:
                pass

    sec_starts: dict[str, int] = {}
    cursor = rx_end
    for sec_name, fixed_off in sec_specs:
        if sec_name not in sec_sizes:
            raise ValueError(f"Compiled objects missing section {sec_name!r}")
        sz, align = sec_sizes[sec_name]
        va = (rx_end + fixed_off) if fixed_off is not None else align_up(cursor, align)
        sec_starts[sec_name] = va
        cursor = max(cursor, va + sz)

    needed_space = align_up(max(1, cursor - rx_end), 0x4000)
    avail = next_load_va - rx_end
    if needed_space > avail:
        raise AllocatorCapacityError(
            f"PHDR[1] VA-gap capacity exceeded: needed {needed_space:#x}, available {avail:#x}"
        )

    obj_defined_symbols: set[str] = {
        op.entry_symbol for op in trampoline_ops if op.entry_symbol
    }
    for obj in objs:
        obj_nm = _run_tool(
            tools["llvm_nm"], ["--defined-only", "--format=posix", str(obj)], cwd=asm_dir
        ).decode("ascii", errors="replace")
        for line in obj_nm.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1].isupper():
                obj_defined_symbols.add(parts[0])

    defsyms: dict[str, int] = {}
    for sym_id, va in resolved.items():
        alias = sym_id.replace(".", "_")
        if alias not in obj_defined_symbols:
            defsyms[alias] = va
    for mbx_id, va in mailbox_plan.vas.items():
        alias = mbx_id.replace(".", "_")
        if alias not in obj_defined_symbols:
            defsyms[alias] = va
    for op in trampoline_ops:
        if op.binds_mailbox and "mailbox_symbol" in op.extra:
            defsyms[str(op.extra["mailbox_symbol"])] = mailbox_plan.vas[op.binds_mailbox]
        if "resume_symbol" in op.extra and "asm_resume_name" in op.extra:
            defsyms[str(op.extra["asm_resume_name"])] = resolved[str(op.extra["resume_symbol"])]
        for k, v in op.extra.get("defsyms", {}).items():
            if k in obj_defined_symbols:
                raise ValueError(f"Explicit defsym {k!r} collides with symbol defined in gate object")
            defsyms[k] = resolved[v] if isinstance(v, str) and v in resolved else parse_int(v)

    entry = trampoline_ops[0].entry_symbol
    if not entry:
        raise ValueError(f"Trampoline op {trampoline_ops[0].id} missing entry_symbol")

    gates_elf = asm_dir / "gates.elf"
    ld_args = [
        f"--entry={entry}",
        *[f"--section-start={name}={va:#x}" for name, va in sec_starts.items()],
        *[f"--defsym={name}={val:#x}" for name, val in sorted(defsyms.items())],
        *[str(o) for o in objs],
        "-o",
        str(gates_elf),
    ]
    _run_tool(tools["ld_lld"], ld_args, cwd=asm_dir)

    gate_symbols: dict[str, int] = {}
    nm_out = _run_tool(
        tools["llvm_nm"], ["--defined-only", "--format=posix", str(gates_elf)], cwd=asm_dir
    ).decode("ascii", errors="replace")
    for line in nm_out.splitlines():
        m = re.fullmatch(r"(\S+)\s+\S\s+([0-9a-fA-F]+)(?:\s+[0-9a-fA-F]+)?", line.strip())
        if m:
            gate_symbols[m.group(1)] = int(m.group(2), 16)

    compiled_sections: list[AllocatedSection] = []
    for sec_name, va in sec_starts.items():
        bin_path = asm_dir / (sec_name.strip(".").replace(".", "_") + ".bin")
        _run_tool(
            tools["llvm_objcopy"],
            ["-O", "binary", f"--only-section={sec_name}", str(gates_elf), str(bin_path)],
            cwd=asm_dir,
        )
        raw_sec = bin_path.read_bytes()
        compiled_sections.append(AllocatedSection(name=sec_name, va=va, data=raw_sec))
        sec_key = sec_name.strip(".").replace(".", "_")
        gate_symbols[f"__sec_{sec_key}_va"] = va
        gate_symbols[f"__sec_{sec_key}_size"] = len(raw_sec)
    return compiled_sections, gate_symbols


def _compile_catalogue_initializer(
    op: PatchOpSpec,
    catalogue_key_path: Path,
    generate_key: bool,
    work_dir: Path,
    tools: dict[str, Path],
) -> bytearray:
    """Compile the 48-byte loader stub and embed the operator's 64-byte catalogue HMAC key."""
    asm_dir = work_dir / "cat_init"
    asm_dir.mkdir(parents=True, exist_ok=True)
    asm_path = asm_dir / f"{op.id.replace('.', '_')}.S"
    obj_path = asm_dir / f"{op.id.replace('.', '_')}.o"
    bin_path = asm_dir / f"{op.id.replace('.', '_')}.bin"
    asm_path.write_text(
        ".text\n.balign 4\n.global akaine_cat_init\nakaine_cat_init:\n"
        "    adr x8, key_bytes\n"
        "    ldp q0, q1, [x8]\n"
        "    ldp q2, q3, [x8, #32]\n"
        "    stur q0, [x0, #1]\n"
        "    stur q1, [x0, #17]\n"
        "    stur q2, [x0, #33]\n"
        "    stur q3, [x0, #49]\n"
        "    mov w8, #1\n"
        "    strb w8, [x0]\n"
        "    ret\n"
        ".balign 16\nkey_bytes:\n    .zero 64\n",
        encoding="ascii",
        newline="\n",
    )
    _run_tool(tools["clang"], ["--target=aarch64-linux-android24", "-c", str(asm_path), "-o", str(obj_path)], cwd=asm_dir)
    _run_tool(tools["llvm_objcopy"], ["-O", "binary", "--only-section=.text", str(obj_path), str(bin_path)], cwd=asm_dir)
    stub = bytearray(bin_path.read_bytes())
    if len(stub) != 112 or stub[-64:] != bytes(64):
        raise ValueError("Unexpected catalogue initializer stub layout")
    key_buf = load_or_generate_catalogue_key(catalogue_key_path, generate=generate_key)
    try:
        stub[-64:] = key_buf
        return stub
    finally:
        wipe_buffer(key_buf)


def build_phase_a_core(
    target_binary: str,
    stock_bytes: bytes,
    active_specs: list[FeatureSpec],
    lock: PortLock,
    *,
    routes: dict[str, str],
    patch_root: Path,
    work_dir: Path,
    tools: dict[str, Path],
    catalogue_key_path: Path | None = None,
    generate_catalogue_key: bool = False,
) -> PhaseAResult:
    """Apply all Phase A mutations to one core ELF64 binary in a single pass with revert verification."""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    stock_elf = Elf64Image(stock_bytes)
    resolved = _resolve_symbols(lock, target_binary, active_specs)

    mailboxes = [m for s in active_specs for m in s.mailboxes if m.target_binary == target_binary]
    ops = [op for s in active_specs for op in s.patch_ops if op.target_binary == target_binary]

    _validate_conflicts_and_relro(stock_elf, target_binary, active_specs, ops, resolved, routes)

    trampolines = [op for op in ops if op.kind == "va_gap_trampoline_branch"]
    mbx_plan = plan_mailboxes(stock_elf, mailboxes) if mailboxes else MailboxPlan({}, 0, 0, 0, 0)
    rx = stock_elf.rx_segment()
    nxt = stock_elf.next_load_after_rx() if trampolines else rx

    compiled_secs, gate_symbols = _compile_all_gates(
        trampolines,
        rx.p_filesz,
        nxt.p_vaddr,
        resolved,
        mbx_plan,
        routes,
        patch_root,
        work_dir,
        tools,
    )

    shifted_bytes, revert = extend_elf_phdr1(
        stock_bytes,
        compiled_secs,
        mbx_plan if mailboxes else None,
    )
    revert.target_binary = target_binary
    buf = bytearray(shifted_bytes)
    patched_elf = Elf64Image(buf)

    for op in ops:
        assert op.site_symbol is not None
        site_va = resolved[op.site_symbol]
        if op.kind == "va_gap_trampoline_branch":
            assert op.entry_symbol is not None
            target_va = gate_symbols[op.entry_symbol]
            if target_va == site_va or target_va < rx.p_filesz:
                raise ValueError(
                    f"Trampoline {op.id} entry {op.entry_symbol!r} resolved to {target_va:#x} "
                    f"(site={site_va:#x}, expected >= {rx.p_filesz:#x})"
                )
            new_bytes: bytes | bytearray = encode_branch(site_va, target_va, link=op.link)
        elif op.kind in ("direct_bytes", "mov_ret"):
            assert op.after_hex is not None
            new_bytes = bytes.fromhex(op.after_hex)
        elif op.kind == "branch_to_symbol":
            assert op.target_symbol is not None
            target_va = gate_symbols.get(op.target_symbol) or resolved[op.target_symbol]
            new_bytes = encode_branch(site_va, target_va, link=op.link)
        elif op.kind == "pointer_u64":
            assert op.target_symbol is not None
            target_va = gate_symbols.get(op.target_symbol) or resolved[op.target_symbol]
            new_bytes = struct.pack("<Q", target_va)
        elif op.kind == "xor_blob":
            assert op.before_hex is not None
            new_bytes = bytes.fromhex(encode_shared_route_blob(routes["shared"], op.before_hex))
        elif op.kind == "catalogue_initializer":
            if catalogue_key_path is None:
                raise ValueError("catalogue_auth enabled without catalogue_key_path")
            new_bytes = _compile_catalogue_initializer(
                op, catalogue_key_path, generate_catalogue_key, work_dir, tools
            )
        else:
            raise ValueError(f"Unsupported Phase A op kind: {op.kind}")

        n = len(new_bytes)
        stock_off = stock_elf.va_to_offset(site_va, n)
        orig_bytes = stock_bytes[stock_off : stock_off + n]
        if op.before_hex and orig_bytes != bytes.fromhex(op.before_hex):
            raise ValueError(
                f"Preimage mismatch for {op.id} at {site_va:#x}: "
                f"expected {op.before_hex}, got {orig_bytes.hex()}"
            )
        patched_off = patched_elf.va_to_offset(site_va, n)
        buf[patched_off : patched_off + n] = new_bytes
        if isinstance(new_bytes, bytearray):
            wipe_buffer(new_bytes)
        revert.byte_patches.append(
            {
                "id": op.id,
                "va": hex(site_va),
                "stock_offset": stock_off,
                "original_hex": orig_bytes.hex(),
            }
        )

    final_bytes = bytes(buf)
    wipe_buffer(buf)
    revert.patched_sha256 = hashlib.sha256(final_bytes).hexdigest()

    final_elf = Elf64Image(final_bytes)
    for sec_name in (".eh_frame", ".eh_frame_hdr"):
        old_sec = stock_elf.section(sec_name)
        new_sec = final_elf.section(sec_name)
        if old_sec and new_sec and stock_elf.section_data(old_sec) != final_elf.section_data(new_sec):
            raise ValueError(f"Unwind section {sec_name} altered unexpectedly")

    if apply_revert(final_bytes, revert) != stock_bytes:
        raise AssertionError(f"Bit-exact revert check failed for {target_binary}")

    rx_final = final_elf.rx_segment()
    rw_final = final_elf.rw_segment()
    relro = final_elf.relro_bounds()
    note = final_elf.gnu_build_id()
    summary = {
        "format": "elf64",
        "rx_end": rx_final.p_filesz,
        "rw_va": rw_final.p_vaddr,
        "rw_filesz": rw_final.p_filesz,
        "rw_memsz": rw_final.p_memsz,
        "relro_start": relro[0] if relro else 0,
        "relro_end": relro[1] if relro else 0,
        "note_va": note[0] if note else 0,
        "inserted_space": sum(int(s["length"]) for s in revert.inserted_slices),
    }
    return PhaseAResult(
        target_binary=target_binary,
        patched_bytes=final_bytes,
        gate_symbols=gate_symbols,
        mailbox_vas=mbx_plan.vas,
        revert_manifest=revert,
        layout_summary=summary,
    )
