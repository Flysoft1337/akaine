import base64
import hashlib
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from akaine_build import android as stock
from akaine_build import apk
from akaine_build import phase_a
from akaine_build.builder73 import (
    DEFAULT_FEATURE_ORDER,
    PATCH_ROOT_73,
    BuildConfig,
    _repack_unsigned_apk,
    _validate_build_config,
    build_routes_dict,
    select_active_specs,
)
from akaine_build.elf_tools import FeatureSpec, MailboxPlan, PatchOpSpec, PortLock, RevertManifest, apply_revert
from akaine_build.phase_a import (
    _SHARED_ROUTE_KS32,
    decode_catalogue_key_bytes,
    encode_shared_route_blob,
    load_or_generate_catalogue_key,
    validate_shared_api_url,
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class AndroidClientBuilderTests(unittest.TestCase):
    def test_7_3_input_rejects_an_xapk_with_the_wrong_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "stock.xapk"
            editor = root / "editor.jar"
            java = root / "java.exe"
            editor.write_bytes(b"editor")
            java.write_bytes(b"java")
            modules = stock.MODULES_73
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "package_name": "moe.low.arc",
                            "version_name": "7.3.0",
                            "version_code": "1210500",
                            "split_apks": [{"file": name, "id": value} for name, value in modules.items()],
                            "split_configs": list(modules.values())[1:],
                        }
                    ),
                )
                for name in modules:
                    archive.writestr(name, b"test module")
            with patch.object(stock, "XAPK_73", (source.stat().st_size, digest(source))), patch.object(
                stock, "EDITOR", (editor.stat().st_size, digest(editor))
            ), patch.object(stock.subprocess, "run") as run:
                with self.assertRaisesRegex(ValueError, "package/version/split identity"):
                    stock.prepare_input(source, java, editor, root / "out")
                run.assert_not_called()
                self.assertFalse((root / "out").exists())

    def test_apk_helpers_strip_signatures_and_guard_paths(self):
        self.assertTrue(apk.is_signature_metadata("META-INF/MANIFEST.MF"))
        self.assertTrue(apk.is_signature_metadata("META-INF/OLD.SF"))
        self.assertTrue(apk.is_signature_metadata("META-INF/CERT.RSA"))
        self.assertTrue(apk.is_signature_metadata("stamp-cert-sha256"))
        self.assertFalse(apk.is_signature_metadata("AndroidManifest.xml"))
        self.assertFalse(apk.is_signature_metadata("META-INF/services/foo"))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sample = root / "payload.bin"
            sample.write_bytes(b"akaine-731")
            self.assertEqual(apk.sha256_file(sample), hashlib.sha256(b"akaine-731").hexdigest())
            self.assertEqual(apk.checked_path(sample), sample.resolve())
            with self.assertRaisesRegex(ValueError, "traversal"):
                apk.checked_path(root / ".." / "payload.bin")
            with self.assertRaisesRegex(ValueError, "regular input/tool file"):
                apk.checked_path(root / "missing.bin")
            with self.assertRaisesRegex(ValueError, "fresh output directory"):
                apk.checked_path(sample, fresh=True)

    def test_validate_build_config_enforces_package_output_and_key_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "stock.xapk"
            source.write_bytes(b"zip")
            out_dir = root / "dist"
            out_dir.mkdir()
            ks = root / "release.p12"
            ks.write_bytes(b"p12")

            base = dict(
                source=source,
                output=out_dir,
                api_url="https://api.example.com/",
                ndk=root / "ndk",
                build_tools=root / "bt",
                java=root / "java",
                jadx=root / "jadx.jar",
                keep_stock_catalogue_key=True,
                without_akfc=True,
            )
            resolved = _validate_build_config(BuildConfig(**base))
            self.assertEqual(resolved, out_dir.resolve() / "Akaine-7.3.1.apk")

            with self.assertRaisesRegex(ValueError, "Invalid Android package name"):
                _validate_build_config(BuildConfig(**{**base, "package": "bad package"}))

            with self.assertRaisesRegex(ValueError, "outside the repository"):
                _validate_build_config(BuildConfig(**{**base, "output": apk.ROOT / "out.apk"}))

            with self.assertRaisesRegex(ValueError, "--catalogue-key"):
                _validate_build_config(BuildConfig(**{**base, "keep_stock_catalogue_key": False}))

            with self.assertRaisesRegex(ValueError, "--key-header"):
                _validate_build_config(BuildConfig(**{**base, "without_akfc": False}))

            with self.assertRaisesRegex(ValueError, "--key-alias"):
                _validate_build_config(BuildConfig(**{**base, "keystore": ks}))

            with self.assertRaisesRegex(ValueError, "outside the repository"):
                _validate_build_config(
                    BuildConfig(
                        **{**base, "keystore": apk.ROOT / "README.md", "key_alias": "release"}
                    )
                )

    def test_repack_unsigned_apk_strips_signatures_and_defers_classes3_dex(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.apk"
            output = root / "unsigned.apk"
            new_so = root / "libcocos2dcpp.so"
            new_dex = root / "classes3.dex"
            extra_so = root / "libakaine_mod73.so"
            new_so.write_bytes(b"patched-core")
            new_dex.write_bytes(b"dex3-bytes")
            extra_so.write_bytes(b"mod73-bytes")

            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("AndroidManifest.xml", b"manifest")
                archive.writestr("classes3.dex", b"old-dex3")
                archive.writestr("lib/arm64-v8a/libcocos2dcpp.so", b"old-core")
                archive.writestr("META-INF/OLD.SF", b"old-sig")
                archive.writestr("stamp-cert-sha256", b"old-stamp")

            hashes = _repack_unsigned_apk(
                source,
                {
                    "lib/arm64-v8a/libcocos2dcpp.so": new_so,
                    "lib/arm64-v8a/libakaine_mod73.so": extra_so,
                    "classes3.dex": new_dex,
                },
                output,
            )

            self.assertEqual(hashes["classes3.dex"], digest(new_dex))
            with zipfile.ZipFile(output, "r") as archive:
                names = archive.namelist()
                self.assertNotIn("META-INF/OLD.SF", names)
                self.assertNotIn("stamp-cert-sha256", names)
                self.assertEqual(names[-1], "classes3.dex")
                self.assertEqual(archive.read("lib/arm64-v8a/libcocos2dcpp.so"), b"patched-core")
                self.assertEqual(archive.read("lib/arm64-v8a/libakaine_mod73.so"), b"mod73-bytes")
                self.assertEqual(archive.read("classes3.dex"), b"dex3-bytes")

    def test_lock73_and_all_feature_specs_parse_cleanly(self):
        lock = PortLock.load(PATCH_ROOT_73 / "lock73.json")
        self.assertEqual(lock.version_label, "7.3.1")
        self.assertIn("libcocos2dcpp.so", lock.binaries)
        self.assertGreater(len(lock.symbols), 0)

        spec_files = sorted((PATCH_ROOT_73 / "specs").glob("*.json"))
        loaded_ids = [FeatureSpec.load_file(path).id for path in spec_files]
        self.assertEqual(set(loaded_ids), set(DEFAULT_FEATURE_ORDER))

    def test_shared_route_xor_encodes_arbitrary_https_host_and_rejects_invalid(self):
        before_hex = "00" * 54
        encoded = bytes.fromhex(encode_shared_route_blob("https://api.example.com/", before_hex))
        self.assertEqual(len(encoded), 54)
        decoded = bytes(c ^ k for c, k in zip(encoded, _SHARED_ROUTE_KS32)).split(b"\0", 1)[0]
        self.assertEqual(decoded, b"https://api.example.com/")

        with self.assertRaisesRegex(ValueError, "https://"):
            validate_shared_api_url("http://api.example.com/")
        with self.assertRaisesRegex(ValueError, "end with '/'"):
            validate_shared_api_url("https://api.example.com")
        with self.assertRaisesRegex(ValueError, "maximum supported length"):
            validate_shared_api_url("https://very-long-api-subdomain.example.com/")

    def test_catalogue_key_loader_supports_generate_raw_hex_and_base64(self):
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory) / "catalogue.key"
            with self.assertRaises(FileNotFoundError):
                load_or_generate_catalogue_key(key_path, generate=False)
            generated = bytes(load_or_generate_catalogue_key(key_path, generate=True))
            self.assertEqual(len(generated), 64)
            self.assertEqual(bytes(load_or_generate_catalogue_key(key_path, generate=False)), generated)
            self.assertEqual(bytes(decode_catalogue_key_bytes(generated.hex().encode("ascii"))), generated)
            self.assertEqual(bytes(decode_catalogue_key_bytes(base64.b64encode(generated))), generated)
            with self.assertRaisesRegex(ValueError, "64 raw bytes"):
                decode_catalogue_key_bytes(b"too-short")

    def test_revert_manifest_round_trip_restores_exact_stock_bytes(self):
        stock_bytes = b"HEADER" + b"A" * 16 + b"TAIL"
        manifest = RevertManifest(
            target_binary="libtest.so",
            stock_sha256=hashlib.sha256(stock_bytes).hexdigest(),
            inserted_slices=[{"offset": 22, "length": 8}],
            pre_shift_header_edits=[{"stock_offset": 0, "original_hex": b"HEADER".hex()}],
            byte_patches=[{"stock_offset": 10, "original_hex": b"AAAA".hex()}],
        )
        buf = bytearray(stock_bytes)
        buf[10:14] = b"ZZZZ"
        buf[0:6] = b"HDR_ED"
        buf[22:22] = b"INSERTED"
        self.assertEqual(apply_revert(bytes(buf), manifest), stock_bytes)

    def test_builder73_routes_and_spec_selection(self):
        routes = build_routes_dict("https://api.example.com/")
        self.assertEqual(routes["login"], "https://api.example.com/auth/login")
        self.assertEqual(routes["aggregate"], "https://api.example.com/compose/aggregate?calls=")
        self.assertEqual(routes["bundle"], "https://api.example.com/game/content_bundle")
        routes_split = build_routes_dict("https://api.example.com/", "https://auth.example.com/auth/login")
        self.assertEqual(routes_split["login"], "https://auth.example.com/auth/login")

        cfg = BuildConfig(
            source=Path("dummy.apk"),
            output=Path("out.apk"),
            api_url="https://api.example.com/",
            ndk=Path("ndk"),
            build_tools=Path("bt"),
            java=Path("java"),
            jadx=Path("jadx.jar"),
            keep_stock_catalogue_key=True,
            without_akfc=True,
            with_cli=False,
        )
        ids = [s.id for s in select_active_specs(cfg)]
        self.assertNotIn("catalogue_auth", ids)
        self.assertNotIn("akfc", ids)
        self.assertNotIn("cli", ids)
        self.assertIn("routes", ids)
        self.assertIn("packs", ids)
        self.assertIn("video_af", ids)
        self.assertIn("perf_120fps", ids)

    def test_compile_all_gates_skips_defsym_for_gate_defined_symbols(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gate_src = root / "mod_gates.S"
            gate_src.write_text(".global mod_sidebar_gate\nmod_sidebar_gate:\n    ret\n", encoding="utf-8")
            work_dir = root / "work"
            tools = {
                "clang": root / "clang",
                "llvm_nm": root / "llvm-nm",
                "ld_lld": root / "ld.lld",
                "llvm_objcopy": root / "llvm-objcopy",
            }
            captured_ld_args: list[list[str]] = []

            def fake_run_tool(tool: Path, args: list[str], cwd: Path | None = None) -> bytes:
                if tool == tools["clang"]:
                    Path(args[args.index("-o") + 1]).write_bytes(b"ELF-OBJ")
                    return b""
                if tool == tools["llvm_nm"]:
                    target_path = Path(args[-1])
                    if target_path.name == "gates.elf":
                        return b"mod_sidebar_gate T 0000000001b16a40\n"
                    return b"mod_sidebar_gate T 0000000000000000\n"
                if tool == tools["ld_lld"]:
                    captured_ld_args.append(list(args))
                    Path(args[args.index("-o") + 1]).write_bytes(b"ELF-OUT")
                    return b""
                if tool == tools["llvm_objcopy"]:
                    Path(args[-1]).write_bytes(b"\x00" * 16)
                    return b""
                raise AssertionError(f"Unexpected tool call: {tool}")

            op = PatchOpSpec(
                id="mod.sidebar_trampoline",
                target_binary="libcocos2dcpp.so",
                kind="va_gap_trampoline_branch",
                site_symbol="mod.sidebar_gate",
                section_name=".mod_gates",
                trampoline_template=str(gate_src),
                entry_symbol="mod_sidebar_gate",
            )
            resolved = {"mod.sidebar_gate": 0x10A6890, "mod.helper": 0x10A0000}
            mbx_plan = MailboxPlan(vas={}, old_rw_memsz=0, new_rw_memsz=0, old_bss_size=0, new_bss_size=0)

            with patch.object(phase_a, "_run_tool", side_effect=fake_run_tool), patch.object(
                phase_a, "inspect_relocatable_section", return_value=(16, 4)
            ):
                _, gate_symbols = phase_a._compile_all_gates(
                    [op], 0x1B15000, 0x1B19690, resolved, mbx_plan, {}, root, work_dir, tools
                )

            self.assertEqual(gate_symbols["mod_sidebar_gate"], 0x1B16A40)
            self.assertEqual(len(captured_ld_args), 1)
            self.assertIn("--defsym=mod_helper=0x10a0000", captured_ld_args[0])
            self.assertFalse(any(a.startswith("--defsym=mod_sidebar_gate=") for a in captured_ld_args[0]))

            colliding_op = PatchOpSpec(
                id="mod.sidebar_trampoline",
                target_binary="libcocos2dcpp.so",
                kind="va_gap_trampoline_branch",
                site_symbol="mod.sidebar_gate",
                section_name=".mod_gates",
                trampoline_template=str(gate_src),
                entry_symbol="mod_sidebar_gate",
                extra={"defsyms": {"mod_sidebar_gate": 0x10A6890}},
            )
            with patch.object(phase_a, "_run_tool", side_effect=fake_run_tool), patch.object(
                phase_a, "inspect_relocatable_section", return_value=(16, 4)
            ):
                with self.assertRaisesRegex(ValueError, "collides with symbol defined in gate object"):
                    phase_a._compile_all_gates(
                        [colliding_op], 0x1B15000, 0x1B19690, resolved, mbx_plan, {}, root, work_dir, tools
                    )


if __name__ == "__main__":
    unittest.main()
