"""Phase B ABI/pin header generator and parallel NDK C++ builder for Arcaea 7.3.1."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from struct import unpack_from
import subprocess
from typing import Any, Callable

from .elf_tools import Elf64Image, FeatureSpec, PortLock, decode_branch_target
from .phase_a import PhaseAResult


def _resolve_va(sym_id: str, lock: PortLock) -> int:
    return lock.symbols[sym_id].va_int


def _format_pin_table(
    lines: list[str],
    table_name: str,
    entry_type: str,
    entry_decl: str,
    elf: Elf64Image,
    windows: list[tuple[int, bytes]],
    *,
    prefix: str,
) -> None:
    entries: list[str] = []
    for idx, (va, data) in enumerate(windows):
        actual = elf.read_va(va, len(data))
        if actual != data:
            raise AssertionError(f"Post-Phase-A bytes mismatch at {va:#x} for {prefix}_{idx}")
        arr_name = f"{prefix}_{idx}"
        hex_bytes = ", ".join(f"{b:#04x}" for b in actual)
        lines.append(f"inline constexpr unsigned char {arr_name}[] = {{{hex_bytes}}};")
        entries.append(f"    {{{va:#x}, {arr_name}, sizeof({arr_name})}},")
    lines.append(entry_decl)
    lines.append(f"inline constexpr {entry_type} {table_name}[] = {{")
    lines.extend(entries)
    lines.append("};")


def _render_replacements(template: Path, replacements: dict[str, str], dest: Path) -> None:
    text = template.read_text(encoding="ascii")
    for before, after in replacements.items():
        if before not in text:
            raise ValueError(f"Expected {before!r} in {template.name}")
        text = text.replace(before, after)
    dest.write_text(text, encoding="ascii", newline="\n")


def _emit_packs_headers(
    spec: FeatureSpec,
    phase_a: dict[str, PhaseAResult],
    lock: PortLock,
    patch_root: Path,
    gen_dir: Path,
    params: dict[str, Any],
) -> None:
    core_pa = phase_a["libcocos2dcpp.so"]
    layout = core_pa.layout_summary
    mbx = core_pa.mailbox_vas["packs.mbx_owned"]
    header_append = _resolve_va("packs.header_append_string", lock)
    specs_by_id: dict[str, FeatureSpec] = params.get("_active_specs", {})
    menu_spec = specs_by_id.get("menu_fixes")
    want_child = bool(params.get("enable_child_reposition", True)) and menu_spec is not None
    want_news = bool(params.get("enable_news_owned", True)) and menu_spec is not None

    abi_lines = [
        "#pragma once",
        "#include <cstdint>",
        "",
        f"constexpr uintptr_t OWNED_RX_END = {layout['rx_end']:#x};",
        f"constexpr uintptr_t OWNED_MAILBOX = {mbx:#x};",
        f"constexpr uintptr_t OWNED_RW_VA = {layout['rw_va']:#x};",
        f"constexpr uintptr_t OWNED_RW_FILE_SIZE = {layout['rw_filesz']:#x};",
        f"constexpr uintptr_t OWNED_RW_MEMORY_SIZE = {layout['rw_memsz']:#x};",
        f"constexpr uintptr_t HEADER_APPEND = {header_append:#x};",
    ]
    if want_child and "menu_fixes.child_order_sort_fn" in lock.symbols:
        abi_lines.append(
            f"constexpr uintptr_t CHILD_ORDER_SORT_FN = {_resolve_va('menu_fixes.child_order_sort_fn', lock):#x};"
        )
    (gen_dir / "packs_abi.h").write_text("\n".join(abi_lines) + "\n", encoding="ascii", newline="\n")

    native_packs_dir = patch_root / "native" / "packs"
    if want_news:
        sampler = (native_packs_dir / "sampler_read_probe.h").read_text(encoding="ascii")
        (gen_dir / "sampler_read_probe.h").write_text(sampler, encoding="ascii", newline="\n")
        _render_replacements(
            native_packs_dir / "news_owned.h.in",
            {
                "../native/sampler_read_probe.h": "sampler_read_probe.h",
                "MAILBOX = 0x1c031c0": f"MAILBOX = {mbx:#x}",
                "0x1b95f58": f"{_resolve_va('menu_fixes.news_manager_slot', lock):#x}",
                "0x1bf23c0": f"{_resolve_va('menu_fixes.news_manager_global', lock):#x}",
                "0xac15c8": f"{_resolve_va('menu_fixes.native_news_sort', lock):#x}",
            },
            gen_dir / "news_owned.h",
        )
    if want_child:
        _render_replacements(
            native_packs_dir / "child_reposition.h.in",
            {
                "0x109062c": f"{_resolve_va('menu_fixes.child_first_caller_return', lock):#x}",
                "0x9fd7b4": f"{_resolve_va('menu_fixes.child_second_caller_return', lock):#x}",
                "0x1a993f0": f"{_resolve_va('menu_fixes.song_group_cell', lock):#x}",
                "0xc4d284": f"{_resolve_va('menu_fixes.child_comparator', lock):#x}",
                "0x1924a58": f"{_resolve_va('menu_fixes.z_order_getter', lock):#x}",
            },
            gen_dir / "child_reposition.h",
        )

    elf = Elf64Image(core_pa.patched_bytes)
    windows: list[tuple[int, bytes]] = []
    if "__sec_owned_gates_va" in core_pa.gate_symbols:
        sec_va = core_pa.gate_symbols["__sec_owned_gates_va"]
        sec_sz = core_pa.gate_symbols["__sec_owned_gates_size"]
        windows.append((sec_va, elf.read_va(sec_va, sec_sz)))
    for pw in spec.pin_windows:
        assert pw.anchor_symbol is not None
        va = _resolve_va(pw.anchor_symbol, lock) + pw.rel_start
        windows.append((va, elf.read_va(va, pw.length)))
    if menu_spec is not None:
        if want_news and "__sec_news_gates_va" in core_pa.gate_symbols:
            sec_va = core_pa.gate_symbols["__sec_news_gates_va"]
            sec_sz = core_pa.gate_symbols["__sec_news_gates_size"]
            windows.append((sec_va, elf.read_va(sec_va, sec_sz)))
        if want_child and "__sec_menu_perf_gates_va" in core_pa.gate_symbols:
            sec_va = core_pa.gate_symbols["__sec_menu_perf_gates_va"]
            sec_sz = core_pa.gate_symbols["__sec_menu_perf_gates_size"]
            windows.append((sec_va, elf.read_va(sec_va, sec_sz)))
        for pw in menu_spec.pin_windows:
            if pw.id.startswith("NEWS_") and not want_news:
                continue
            if pw.id.startswith("MENU_") and not want_child:
                continue
            assert pw.anchor_symbol is not None
            va = _resolve_va(pw.anchor_symbol, lock) + pw.rel_start
            windows.append((va, elf.read_va(va, pw.length)))

    pin_lines = ["#pragma once", "#include <cstddef>", "#include <cstdint>", ""]
    _format_pin_table(
        pin_lines,
        "OWNED_CORE_PINS",
        "OwnedCorePin",
        "struct OwnedCorePin { uintptr_t address; const unsigned char* bytes; size_t size; };",
        elf,
        windows,
        prefix="packs_pin",
    )
    (gen_dir / "packs_pins.h").write_text("\n".join(pin_lines) + "\n", encoding="ascii", newline="\n")


def _emit_akfc_headers(
    spec: FeatureSpec,
    phase_a: dict[str, PhaseAResult],
    lock: PortLock,
    patch_root: Path,
    gen_dir: Path,
    params: dict[str, Any],
) -> None:
    core_pa = phase_a["libcocos2dcpp.so"]
    layout = core_pa.layout_summary
    elf = Elf64Image(core_pa.patched_bytes)
    note = elf.gnu_build_id()
    if note is None:
        raise ValueError(".note.gnu.build-id missing from libcocos2dcpp.so")
    note_va, note_bytes = note
    slots = [
        _resolve_va("akfc.got_fopen", lock),
        _resolve_va("akfc.got_open", lock),
        _resolve_va("akfc.got_open_2", lock),
        _resolve_va("akfc.got_stat", lock),
    ]
    note_hex = ", ".join(f"{b:#04x}" for b in note_bytes)
    slots_hex = ", ".join(f"{s:#x}" for s in slots)
    lines = [
        "#pragma once",
        "#include <cstddef>",
        "#include <cstdint>",
        "",
        f"inline constexpr uintptr_t akfc_rx_end = {layout['rx_end']:#x};",
        f"inline constexpr uintptr_t akfc_rw_start = {layout['rw_va']:#x};",
        f"inline constexpr uintptr_t akfc_rw_file_size = {layout['rw_filesz']:#x};",
        f"inline constexpr uintptr_t akfc_rw_memory_size = {layout['rw_memsz']:#x};",
        f"inline constexpr uintptr_t akfc_relro_start = {layout['relro_start']:#x};",
        f"inline constexpr uintptr_t akfc_relro_end = {layout['relro_end']:#x};",
        f"inline constexpr uintptr_t akfc_note_va = {note_va:#x};",
        f"inline constexpr unsigned char akfc_note[] = {{{note_hex}}};",
        f"inline constexpr uintptr_t akfc_slots[4] = {{{slots_hex}}};",
    ]
    (gen_dir / "akfc_core73_pins.h").write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")
    (gen_dir / "akfc_pins.h").write_text("#pragma once\n", encoding="ascii", newline="\n")


def _emit_mod_headers(
    spec: FeatureSpec,
    phase_a: dict[str, PhaseAResult],
    lock: PortLock,
    patch_root: Path,
    gen_dir: Path,
    params: dict[str, Any],
) -> None:
    core_pa = phase_a["libcocos2dcpp.so"]
    layout = core_pa.layout_summary
    mbx = core_pa.mailbox_vas["mod.mbx"]
    elf = Elf64Image(core_pa.patched_bytes)

    constants = {
        "rx_end": layout["rx_end"],
        "mailbox": mbx,
        "rw_va": layout["rw_va"],
        "rw_file_size": layout["rw_filesz"],
        "rw_mem_size": layout["rw_memsz"],
        "stock_sidebar": _resolve_va("mod.native_sidebar_original", lock),
        "json_member": _resolve_va("mod.json_member", lock),
        "song_lookup": _resolve_va("mod.song_lookup", lock),
        "download_dir": _resolve_va("mod.download_dir", lock),
        "file_md5": _resolve_va("mod.file_md5", lock),
        "stock_heading": _resolve_va("mod.native_heading_original", lock),
        "load_csb": _resolve_va("mod.native_load_csb", lock),
        "manager_slot": _resolve_va("mod.manager_slot", lock),
        "manager_global": _resolve_va("mod.manager_global", lock),
        "find_pack": _resolve_va("mod.find_pack", lock),
        "find_button": _resolve_va("mod.find_button", lock),
        "register_section": _resolve_va("mod.register_section", lock),
        "rebalance": _resolve_va("mod.rebalance", lock),
        "allocate": _resolve_va("mod.allocate", lock),
        "deallocate": _resolve_va("mod.deallocate", lock),
        "set_anchor": _resolve_va("mod.set_anchor", lock),
        "set_scale": _resolve_va("mod.set_scale", lock),
        "set_position": _resolve_va("mod.set_position", lock),
        "add_child": _resolve_va("mod.add_child", lock),
        "set_sprite_visible": _resolve_va("mod.set_sprite_visible", lock),
        "scroll_vtable": _resolve_va("mod.scroll_vtable", lock),
        "heading_vtable": _resolve_va("mod.heading_vtable", lock),
        "node_vtable": _resolve_va("mod.node_vtable", lock),
        "sprite_vtable": _resolve_va("mod.sprite_vtable", lock),
    }

    windows: list[tuple[int, bytes]] = []
    if "__sec_mod_gates_va" in core_pa.gate_symbols:
        sec_va = core_pa.gate_symbols["__sec_mod_gates_va"]
        sec_sz = core_pa.gate_symbols["__sec_mod_gates_size"]
        windows.append((sec_va, elf.read_va(sec_va, sec_sz)))
    seen_vas: set[int] = set()
    for op in spec.patch_ops:
        if op.target_binary != "libcocos2dcpp.so" or op.site_symbol is None:
            continue
        va = _resolve_va(op.site_symbol, lock)
        sz = 4 if op.kind == "va_gap_trampoline_branch" else len(bytes.fromhex(op.after_hex or ""))
        if va not in seen_vas and sz > 0:
            seen_vas.add(va)
            windows.append((va, elf.read_va(va, sz)))
    for sym_name in (
        "stock_sidebar",
        "song_lookup",
        "download_dir",
        "file_md5",
        "stock_heading",
        "load_csb",
        "find_pack",
        "find_button",
        "register_section",
        "rebalance",
        "allocate",
        "deallocate",
        "set_anchor",
        "set_scale",
        "set_position",
        "add_child",
        "set_sprite_visible",
    ):
        va = constants[sym_name]
        if va not in seen_vas:
            seen_vas.add(va)
            windows.append((va, elf.read_va(va, 16)))

    lines = ["#pragma once", "#include <cstddef>", "#include <cstdint>", ""]
    for name, val in constants.items():
        lines.append(f"constexpr uintptr_t {name} = {val:#x};")
    lines.append("")
    _format_pin_table(
        lines,
        "mod_pins",
        "ModPin",
        "struct ModPin { uintptr_t address; const unsigned char* bytes; size_t length; };",
        elf,
        windows,
        prefix="mod_pin",
    )
    (gen_dir / "mod_abi73.h").write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")
    (gen_dir / "mod_pins.h").write_text("#pragma once\n", encoding="ascii", newline="\n")


def _emit_replay_headers(
    spec: FeatureSpec,
    phase_a: dict[str, PhaseAResult],
    lock: PortLock,
    patch_root: Path,
    gen_dir: Path,
    params: dict[str, Any],
) -> None:
    core_pa = phase_a["libcocos2dcpp.so"]
    layout = core_pa.layout_summary
    mbx = core_pa.mailbox_vas["replay.mbx_toggle"]
    elf = Elf64Image(core_pa.patched_bytes)

    constants = {
        "rx_end": layout["rx_end"],
        "toggle_mailbox": mbx,
        "rw_start": layout["rw_va"],
        "rw_file_size": layout["rw_filesz"],
        "rw_mem_size": layout["rw_memsz"],
        "user_default": _resolve_va("replay.user_default", lock),
        "get_instance": _resolve_va("replay.get_instance", lock),
        "get_bool": _resolve_va("replay.get_bool", lock),
        "set_bool": _resolve_va("replay.set_bool", lock),
    }

    windows: list[tuple[int, bytes]] = []
    if "__sec_replay_gates_va" in core_pa.gate_symbols:
        sec_va = core_pa.gate_symbols["__sec_replay_gates_va"]
        sec_sz = core_pa.gate_symbols["__sec_replay_gates_size"]
        windows.append((sec_va, elf.read_va(sec_va, sec_sz)))
    for sym_id, sz in (
        ("replay.pref_desc", 48),
        ("replay.pref_title", 20),
        ("replay.pref_two_choice_ui", 4),
        ("replay.get_instance", 76),
        ("replay.get_bool", 32),
        ("replay.set_bool", 32),
    ):
        va = _resolve_va(sym_id, lock)
        windows.append((va, elf.read_va(va, sz)))

    lines = ["#pragma once", "#include <cstddef>", "#include <cstdint>", ""]
    for name, val in constants.items():
        lines.append(f"constexpr uintptr_t {name} = {val:#x};")
    lines.append("")
    _format_pin_table(
        lines,
        "replay_pins",
        "ReplayPin",
        "struct ReplayPin { uintptr_t va; const unsigned char* bytes; size_t length; };",
        elf,
        windows,
        prefix="replay_pin",
    )
    (gen_dir / "replay_abi73.h").write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")
    (gen_dir / "replay_pins.h").write_text("#pragma once\n", encoding="ascii", newline="\n")

    native_replay_dir = patch_root / "native" / "replay"
    code_tmpl = (native_replay_dir / "official_code73.h.in").read_text(encoding="ascii")
    repls = {
        "{{GAME_SCENE_VTABLE}}": f"{_resolve_va('replay.game_scene_vtable', lock):#x}",
        "{{MOD_MANAGER_GLOBAL}}": f"{_resolve_va('replay.mod_manager_global', lock):#x}",
        "{{OFFICIAL_FACTORY_NATIVE}}": f"{_resolve_va('replay.official_factory_native', lock):#x}",
        "{{FIND_SONG}}": f"{_resolve_va('replay.find_song', lock):#x}",
        "{{DM_SONG_STATUS}}": f"{_resolve_va('replay.dm_song_status', lock):#x}",
    }
    for k, v in repls.items():
        code_tmpl = code_tmpl.replace(k, v)
    (gen_dir / "official_code73.h").write_text(code_tmpl, encoding="ascii", newline="\n")


def _extract_songlist_waves(songlist_path: Path | None) -> list[list[str]]:
    if songlist_path is None or not songlist_path.is_file():
        return []
    doc = json.loads(songlist_path.read_text(encoding="utf-8"))
    songs = doc.get("songs", []) if isinstance(doc, dict) else []
    waves: list[list[str]] = []
    seen: set[tuple[str, str]] = set()
    for song in songs:
        if not isinstance(song, dict):
            continue
        song_id = str(song.get("id") or "").strip()
        if not song_id:
            continue
        for key in ("sfx_files", "wav_files"):
            entries = song.get(key)
            if isinstance(entries, list):
                for item in entries:
                    fname = str(item).strip()
                    if fname.endswith(".wav") and (song_id, fname) not in seen:
                        seen.add((song_id, fname))
                        waves.append([song_id, fname])
    return waves


def _emit_wav_headers(
    spec: FeatureSpec,
    phase_a: dict[str, PhaseAResult],
    lock: PortLock,
    patch_root: Path,
    gen_dir: Path,
    params: dict[str, Any],
) -> None:
    prov_pa = phase_a["libfmodProvider.so"]
    layout = prov_pa.layout_summary
    elf = Elf64Image(prov_pa.patched_bytes)

    waves: list[list[str]] = _extract_songlist_waves(params.get("songlist_path"))
    if not waves:
        sfx_json = patch_root / "assets" / "sfx_files.json"
        if sfx_json.is_file():
            waves = json.loads(sfx_json.read_text(encoding="utf-8"))

    file_lines = [
        "#pragma once",
        '#include "sfx_cache_path.h"',
        "inline constexpr akaine_sfx71::WaveFile AKAINE_SFX_FILES[] = {",
    ]
    if waves:
        for song, fname in waves:
            file_lines.append(f"    {{{json.dumps(song)}, {json.dumps(fname)}}},")
    else:
        # Dynamic parse_any_dl_wave() intercepts all dl_<song>/*.wav at runtime; sentinel keeps ISO C++ array non-empty.
        file_lines.append("    {nullptr, nullptr},")
    file_lines.append("};")
    (gen_dir / "sfx_files.h").write_text("\n".join(file_lines) + "\n", encoding="ascii", newline="\n")

    create_sound_got = _resolve_va("wav_fmod.create_sound_got", lock)
    relro_start = layout["relro_start"]
    relro_size = layout["relro_end"] - relro_start
    spans = (
        ("wav_fmod.span_0", 544),
        ("wav_fmod.span_1", 376),
        ("wav_fmod.span_2", 676),
        ("wav_fmod.span_3", 1628),
        ("wav_fmod.span_4_plt", 16),
    )
    windows = [
        (va, elf.read_va(va, sz))
        for va, sz in ((_resolve_va(sym_id, lock), sz) for sym_id, sz in spans)
    ]
    pin_lines = [
        "#pragma once",
        "#include <cstddef>",
        "#include <cstdint>",
        "",
        f"inline constexpr std::uintptr_t AKAINE_SFX_PROVIDER_CREATE_SOUND_GOT_VA = {create_sound_got:#x};",
        f"inline constexpr std::uintptr_t AKAINE_SFX_PROVIDER_RELRO_START = {relro_start:#x};",
        f"inline constexpr std::uintptr_t AKAINE_SFX_PROVIDER_RELRO_SIZE = {relro_size:#x};",
        "",
    ]
    _format_pin_table(
        pin_lines,
        "AKAINE_SFX_PROVIDER_PINS",
        "AkaineSfxPin",
        "struct AkaineSfxPin { std::uintptr_t address; const unsigned char* bytes; std::size_t size; };",
        elf,
        windows,
        prefix="AKAINE_SFX_PROVIDER",
    )
    (gen_dir / "sfx_provider_pins.h").write_text("\n".join(pin_lines) + "\n", encoding="ascii", newline="\n")


def _emit_perf_headers(
    spec: FeatureSpec,
    phase_a: dict[str, PhaseAResult],
    lock: PortLock,
    patch_root: Path,
    gen_dir: Path,
    params: dict[str, Any],
) -> None:
    layout = phase_a["libcocos2dcpp.so"].layout_summary
    env = str(params.get("environment", "production"))
    mapping = {
        "kRxEnd": layout["rx_end"],
        "kRwVa": layout["rw_va"],
        "kRelroStart": layout["relro_start"],
        "kRelroEnd": layout["relro_end"],
        "kVtDisplayLinkDirector": _resolve_va("perf.vt_display_link_director", lock),
        "kVtPackSelectionCell": _resolve_va("perf.vt_pack_selection_cell", lock),
        "kVtSongGroupCell": _resolve_va("perf.vt_song_group_cell", lock),
        "kVtSongSelectionCell": _resolve_va("perf.vt_song_selection_cell", lock),
        "kVtSongListLayer": _resolve_va("perf.vt_song_list_layer", lock),
        "kFnSongListInnerPos": _resolve_va("perf.fn_song_list_inner_pos", lock),
        "kFnLayoutVisit": _resolve_va("perf.fn_layout_visit", lock),
        "kGotBindBuffer": _resolve_va("perf.got_gl_bind_buffer", lock),
        "kGotBufferData": _resolve_va("perf.got_gl_buffer_data", lock),
        "kGotDeleteBuffers": _resolve_va("perf.got_gl_delete_buffers", lock),
        "kGotBufferSubData": _resolve_va("perf.got_gl_buffer_sub_data", lock),
    }
    is_731 = 1 if int(layout["relro_start"]) == 0x1B19690 else 0
    lines = [
        "#pragma once",
        "#include <cstdint>",
        "",
        f'#define AKAINE_PERF_MODE "{env}"',
        f"#define AKAINE_PERF_IS_731 {is_731}",
        "",
    ]
    for name, val in mapping.items():
        lines.append(f"constexpr uintptr_t {name} = {val:#x};")
    (gen_dir / "perf_abi.h").write_text("\n".join(lines) + "\n", encoding="ascii", newline="\n")
    (gen_dir / "perf_pins.h").write_text("#pragma once\n", encoding="ascii", newline="\n")


def _decode_adr_va(elf: Elf64Image, insn_va: int) -> int:
    word = unpack_from("<I", elf.read_va(insn_va, 4), 0)[0]
    if (word & 0x9F000000) != 0x10000000:
        raise ValueError(f"Expected ADR instruction at {insn_va:#x}, got {word:#x}")
    immlo = (word >> 29) & 0x3
    immhi = (word >> 5) & 0x7FFFF
    imm = (immhi << 2) | immlo
    if imm & (1 << 20):
        imm -= 1 << 21
    return insn_va + imm


def _emit_cli_pin_header(
    dest: Path,
    tables: list[dict[str, Any]],
    elf: Elf64Image,
    *,
    preamble: list[str] | None = None,
    extra_scalars: dict[str, int] | None = None,
) -> None:
    lines: list[str] = ["#pragma once", "#include <cstddef>", "#include <cstdint>", ""]
    if preamble:
        lines.extend(preamble)
        lines.append("")
    if extra_scalars:
        for name, val in extra_scalars.items():
            lines.append(f"inline constexpr uintptr_t {name} = {val:#x};")
        lines.append("")
    for tbl in tables:
        decl = tbl["decl"]
        name = tbl["name"]
        rows = tbl["rows"]
        entries: list[str] = []
        for va, arr_name, sz in rows:
            actual = elf.read_va(int(va), int(sz))
            hex_bytes = ", ".join(f"{b:#04x}" for b in actual)
            lines.append(f"inline constexpr unsigned char {arr_name}[] = {{{hex_bytes}}};")
            entries.append(f"    {{{int(va):#x}, {arr_name}, sizeof({arr_name})}},")
        lines.append(f"inline constexpr {decl} {name}[] = {{")
        lines.extend(entries)
        lines.append("};")
        lines.append("")
    dest.write_text("\n".join(lines), encoding="ascii", newline="\n")


def _emit_cli_headers(
    spec: FeatureSpec,
    phase_a: dict[str, PhaseAResult],
    lock: PortLock,
    patch_root: Path,
    gen_dir: Path,
    params: dict[str, Any],
) -> None:
    core_pa = phase_a["libcocos2dcpp.so"]
    layout = core_pa.layout_summary
    elf = Elf64Image(core_pa.patched_bytes)

    pkg = str(params.get("package", "akai.arc.lmao"))
    cli_env = str(params.get("environment", "production"))
    ver = str(params.get("version_label", lock.version_label))
    cfg_lines = [
        "#pragma once",
        f"#define AKAINE_CLI_PACKAGE {json.dumps(pkg)}",
        f"#define AKAINE_CLI_ENV {json.dumps(cli_env)}",
        f"#define AKAINE_CLI_VERSION {json.dumps(ver)}",
    ]
    (gen_dir / "cli_build_config.h").write_text("\n".join(cfg_lines) + "\n", encoding="ascii", newline="\n")

    pin_tables = json.loads((patch_root / "native" / "cli" / "cli_pin_tables.json").read_text(encoding="utf-8"))
    tables = pin_tables["tables"]

    _emit_cli_pin_header(gen_dir / "customize_pins73.h", tables["customize_pins73.h"], elf)
    _emit_cli_pin_header(gen_dir / "cloudsync_pins.h", tables["cloudsync_pins.h"], elf)
    _emit_cli_pin_header(
        gen_dir / "highfps_pins.h",
        tables["highfps_pins.h"],
        elf,
        preamble=["struct HighFpsPin { Address address; const unsigned char* bytes; Size size; };"],
    )
    _emit_cli_pin_header(gen_dir / "cli_song_pins.h", tables["cli_song_pins.h"], elf)

    scalars: dict[str, int] = {k: int(v) for k, v in pin_tables["scalars"].items()}
    scalars.update(
        {
            "director_get": _resolve_va("cli.director_get", lock),
            "director_type": _resolve_va("cli.director_type", lock),
            "pack_type": _resolve_va("cli.pack_type", lock),
            "scroll_vtable": _resolve_va("cli.scroll_vtable", lock),
            "song_scene_type": _resolve_va("cli.song_scene_type", lock),
            "game_type": _resolve_va("cli.game_type", lock),
            "category_select": _resolve_va("cli.category_select", lock),
            "settings_scene_type": _resolve_va("cli.settings_scene_type", lock),
            "speed_layer_type": _resolve_va("cli.speed_layer_type", lock),
            "rx_size": int(layout["rx_end"]),
            "replay_mailbox": int(core_pa.mailbox_vas["replay.mbx_toggle"]),
            "replay_setter_gate": int(core_pa.gate_symbols["replay_setting_setter_gate"]),
            "replay_user_default": _resolve_va("replay.user_default", lock),
            "replay_get_instance": _resolve_va("replay.get_instance", lock),
            "replay_get_bool": _resolve_va("replay.get_bool", lock),
        }
    )

    login_site = _resolve_va("routes.login_site", lock)
    agg_site = _resolve_va("routes.aggregate_site", lock)
    bundle_site = _resolve_va("routes.bundle_site", lock)
    login_gate = core_pa.gate_symbols.get("route_login_gate") or decode_branch_target(
        unpack_from("<I", elf.read_va(login_site, 4), 0)[0], login_site
    )
    agg_gate = core_pa.gate_symbols.get("route_aggregate_gate") or decode_branch_target(
        unpack_from("<I", elf.read_va(agg_site, 4), 0)[0], agg_site
    )
    bundle_gate = core_pa.gate_symbols.get("route_bundle_gate") or decode_branch_target(
        unpack_from("<I", elf.read_va(bundle_site, 4), 0)[0], bundle_site
    )
    assert login_gate is not None and agg_gate is not None and bundle_gate is not None

    login_uri_va = _decode_adr_va(elf, login_gate + 12)
    agg_uri_va = _decode_adr_va(elf, agg_gate + 12)
    bundle_uri_va = _decode_adr_va(elf, bundle_gate + 12)
    login_uri_len = len(elf.read_cstring_va(login_uri_va, max_len=256) or "") + 1
    agg_uri_len = len(elf.read_cstring_va(agg_uri_va, max_len=256) or "") + 1
    bundle_uri_len = len(elf.read_cstring_va(bundle_uri_va, max_len=256) or "") + 1

    cli73_rows = [
        [_resolve_va("cli.director_get", lock), "cli_pin_0", 88],
        [_resolve_va("cli.pin_1", lock), "cli_pin_1", 8],
        [_resolve_va("cli.category_select", lock), "cli_pin_2", 128],
        [bundle_site, "cli_pin_3", 4],
        [agg_site, "cli_pin_4", 4],
        [_resolve_va("cli.pin_5", lock), "cli_pin_5", 8],
        [login_site, "cli_pin_6", 4],
        [login_gate, "cli_pin_7", 20],
        [agg_gate, "cli_pin_8", 20],
        [bundle_gate, "cli_pin_9", 20],
        [login_uri_va, "cli_pin_10", login_uri_len],
        [agg_uri_va, "cli_pin_11", agg_uri_len],
        [bundle_uri_va, "cli_pin_12", bundle_uri_len],
        [_resolve_va("routes.shared_api", lock), "cli_pin_13", 54],
    ]
    replay_cli_rows = [
        [int(core_pa.gate_symbols["replay_setting_getter_gate"]), "replay_cli_pin_0", 28],
        [int(core_pa.gate_symbols["replay_setting_setter_gate"]), "replay_cli_pin_1", 20],
        [_resolve_va("replay.get_instance", lock), "replay_cli_pin_2", 76],
        [_resolve_va("replay.get_bool", lock), "replay_cli_pin_3", 32],
    ]
    cli73_tables = [
        {**tables["cli73_pins.h"][0], "rows": cli73_rows},
        tables["cli73_pins.h"][1],
        {**tables["cli73_pins.h"][2], "rows": replay_cli_rows},
    ]
    _emit_cli_pin_header(gen_dir / "cli73_pins.h", cli73_tables, elf, extra_scalars=scalars)


_EMITTERS: dict[
    str, Callable[[FeatureSpec, dict[str, PhaseAResult], PortLock, Path, Path, dict[str, Any]], None]
] = {
    "packs": _emit_packs_headers,
    "akfc": _emit_akfc_headers,
    "mod": _emit_mod_headers,
    "replay_skill": _emit_replay_headers,
    "wav_fmod": _emit_wav_headers,
    "perf_120fps": _emit_perf_headers,
    "cli": _emit_cli_headers,
}


def generate_abi_and_pins(
    phase_a_binaries: dict[str, PhaseAResult],
    active_specs: list[FeatureSpec],
    lock: PortLock,
    patch_root: Path,
    gen_dir: Path,
    params: dict[str, Any] | None = None,
) -> Path:
    """Emit generated ABI and post-Phase-A pin headers for all enabled native modules."""
    gen_dir = Path(gen_dir)
    gen_dir.mkdir(parents=True, exist_ok=True)
    ctx = {**(params or {}), "_active_specs": {s.id: s for s in active_specs}}
    for spec in active_specs:
        if spec.native_module is None:
            continue
        emitter = _EMITTERS.get(spec.id)
        if emitter is None:
            raise KeyError(f"No Phase B ABI/Pin emitter registered for module {spec.id!r}")
        emitter(spec, phase_a_binaries, lock, patch_root, gen_dir, ctx)
    return gen_dir


def _resolve_external_ref(ref: str, patch_root: Path, params: dict[str, Any]) -> Path:
    if ref == "@embedded_key_dir":
        hdr = params.get("key_header_path")
        if not hdr or not Path(hdr).is_file():
            raise FileNotFoundError(
                "AKFC requires --key-header <embedded_key.h> (generate via scripts/generate_akfc_key_header.py), "
                "or pass --without-akfc"
            )
        return Path(hdr).resolve().parent
    if ref == "@libakfc_crypto_a":
        lib = params.get("crypto_lib_path")
        if not lib or not Path(lib).is_file():
            raise FileNotFoundError(
                "AKFC requires --crypto <libakfc-crypto.a> (build via scripts/build_boringssl_android.py), "
                "or pass --without-akfc"
            )
        return Path(lib).resolve()
    p = Path(ref)
    return p if p.is_absolute() else (patch_root / p)


def _verify_compiled_so(so_path: Path, expected_exports: list[str], llvm_nm: Path) -> None:
    elf = Elf64Image(so_path.read_bytes())
    for ph in elf.phdrs():
        if ph.p_type == Elf64Image.PT_LOAD:
            if ph.p_align != 0x4000:
                raise ValueError(f"{so_path.name} PT_LOAD[{ph.index}] alignment {ph.p_align:#x} != 0x4000")
            if (ph.p_offset % ph.p_align) != (ph.p_vaddr % ph.p_align):
                raise ValueError(f"{so_path.name} PT_LOAD[{ph.index}] offset/vaddr congruence broken")
            if (ph.p_flags & (Elf64Image.PF_W | Elf64Image.PF_X)) == (Elf64Image.PF_W | Elf64Image.PF_X):
                raise ValueError(f"{so_path.name} PT_LOAD[{ph.index}] W^X violation")

    if b"libc++_shared.so" in elf.section_data(".dynstr"):
        raise ValueError(f"{so_path.name} forbidden dependency on libc++_shared.so")

    if expected_exports:
        nm = subprocess.run(
            [str(llvm_nm), "--dynamic", "--defined-only", "--extern-only", str(so_path)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        syms = {line.split()[-1] for line in nm.splitlines() if line.strip()}
        missing = [e for e in expected_exports if e not in syms]
        if missing:
            raise ValueError(f"{so_path.name} missing expected JNI exports: {missing}")


def _compile_single_module(
    spec: FeatureSpec,
    patch_root: Path,
    gen_dir: Path,
    out_dir: Path,
    tools: dict[str, Path],
    params: dict[str, Any],
) -> tuple[str, Path]:
    mod = spec.native_module
    assert mod is not None
    src_paths = [Path(s) if Path(s).is_absolute() else (patch_root / s) for s in mod.sources]
    out_so = out_dir / mod.name
    stl_flag = "-nostdlib++" if mod.stl == "none" else "-static-libstdc++"

    args: list[str] = [
        str(tools["clangxx"]),
        "--target=aarch64-linux-android24",
        "-shared",
        "-std=c++20",
        "-O2",
        "-fPIC",
        "-fvisibility=hidden",
        stl_flag,
        "-Wall",
        "-Wextra",
        "-Werror",
        "-I",
        str(gen_dir),
    ]
    if mod.stl == "none":
        args.extend(["-fno-exceptions", "-fno-rtti"])

    for raw_inc in mod.include_dirs:
        args.extend(["-I", str(_resolve_external_ref(raw_inc, patch_root, params))])

    for define in mod.defines:
        args.append(f"-D{define}")
    args.extend(mod.cflags)
    if spec.id == "packs":
        if params.get("enable_child_reposition", True):
            args.append("-DAKAINE_HAVE_CHILD_REPOSITION=1")
        if params.get("enable_news_owned", True):
            args.append("-DAKAINE_HAVE_NEWS_OWNED=1")

    args.extend(str(p) for p in src_paths)
    for raw_lib in mod.static_libs:
        args.append(str(_resolve_external_ref(raw_lib, patch_root, params)))

    args.extend(
        [
            "-Wl,-z,relro,-z,now,-z,max-page-size=16384,--no-undefined,--exclude-libs,ALL",
            f"-Wl,-soname,{mod.name}",
            "-ldl",
            "-llog",
            "-o",
            str(out_so),
        ]
    )

    res = subprocess.run(args, capture_output=True, text=True, cwd=patch_root)
    if res.returncode != 0:
        raise RuntimeError(f"NDK compile failed for {mod.name}:\n{res.stderr or res.stdout}")

    _verify_compiled_so(out_so, mod.expected_jni_exports, tools["llvm_nm"])
    return mod.name, out_so


def compile_native_modules_parallel(
    active_specs: list[FeatureSpec],
    patch_root: Path,
    gen_dir: Path,
    out_dir: Path,
    tools: dict[str, Path],
    params: dict[str, Any] | None = None,
    *,
    max_workers: int = 4,
) -> dict[str, Path]:
    """Compile all enabled native .so modules concurrently with 16KB and W^X verification."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ctx = params or {}
    native_specs = [s for s in active_specs if s.native_module is not None]
    if not native_specs:
        return {}
    results: dict[str, Path] = {}
    with ThreadPoolExecutor(max_workers=min(max_workers, len(native_specs))) as pool:
        futs = [
            pool.submit(_compile_single_module, spec, patch_root, gen_dir, out_dir, tools, ctx)
            for spec in native_specs
        ]
        for fut in futs:
            name, path = fut.result()
            results[name] = path
    return results
