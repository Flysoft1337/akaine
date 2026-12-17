import base64
import hashlib
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from akaine_build import android as stock
from akaine_build import apk
from akaine_build.builder73 import (
    DEFAULT_FEATURE_ORDER,
    PATCH_ROOT_73,
    BuildConfig,
    _repack_unsigned_apk,
    _validate_build_config,
    build_routes_dict,
    select_active_specs,
)
from akaine_build.elf_tools import FeatureSpec, PortLock, RevertManifest, apply_revert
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

            base: dict[str, Any] = {
                "source": source,
                "output": out_dir,
                "api_url": "https://api.example.com/",
                "ndk": root / "ndk",
                "build_tools": root / "bt",
                "java": root / "java",
                "jadx": root / "jadx.jar",
                "keep_stock_catalogue_key": True,
                "without_akfc": True,
            }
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

    def test_digest_cache_only_wraps_existing_files(self):
        spec = FeatureSpec.load_file(PATCH_ROOT_73 / "specs" / "mod.json")
        lock = PortLock.load(PATCH_ROOT_73 / "lock73.json")
        gates = [op for op in spec.patch_ops if op.entry_symbol == "mod_digest_gate"]
        self.assertEqual(len(gates), 3)
        self.assertTrue(all(op.link for op in gates))
        sites = {lock.symbols[op.site_symbol].va_int for op in gates}
        self.assertEqual(sites, {0xA42920, 0x1720348, 0x18C5CC8})
        self.assertNotIn(0x107A464, sites)  # A newly completed download always uses stock MD5.
        self.assertEqual(lock.symbols["mod.file_md5"].va_int, 0xC81330)

    def test_score_reward_gate(self):
        spec = FeatureSpec.load_file(PATCH_ROOT_73 / "specs" / "mod.json")
        lock = PortLock.load(PATCH_ROOT_73 / "lock73.json")
        gate, = [op for op in spec.patch_ops if op.entry_symbol == "mod_reward_gate"]
        self.assertTrue(gate.link)
        self.assertEqual(lock.symbols[gate.site_symbol].va_int, 0x7B195C)
        self.assertEqual(lock.symbols["mod.json_member"].va_int, 0xDDF2C0)
        self.assertGreaterEqual(spec.mailboxes[0].size, 48)

    def test_beyond_check_only_wraps_group_lookup(self):
        spec = FeatureSpec.load_file(PATCH_ROOT_73 / "specs" / "mod.json")
        lock = PortLock.load(PATCH_ROOT_73 / "lock73.json")
        gate, = [op for op in spec.patch_ops if op.entry_symbol == "mod_song_check_gate"]
        self.assertTrue(gate.link)
        self.assertEqual(lock.symbols[gate.site_symbol].va_int, 0xC4F108)
        self.assertEqual(lock.symbols["mod.song_lookup"].va_int, 0x9A4EA0)
        self.assertEqual(lock.symbols["mod.download_dir"].va_int, 0x849710)

    def test_video_af_intro_member_null_guard_is_wired(self):
        """video_af forces the April-Fools flag for every song (op_aprilfools_enable), so
        stock libcocos2dcpp.so+0x133F62C reaches the video BGA member `this+0x2d0` and
        loads its vtable with no null check -> SIGSEGV (fault addr 0x0) on the GL thread
        whenever no video media was resolved or created. Keep the guard wired."""
        lock = PortLock.load(PATCH_ROOT_73 / "lock73.json")
        self.assertIn("video_af.intro_member_hook", lock.symbols)
        self.assertEqual(lock.symbols["video_af.intro_member_hook"].va_int, 0x133F62C)

        spec = FeatureSpec.load_file(PATCH_ROOT_73 / "specs" / "video_af.json")
        ops = {op.id: op for op in spec.patch_ops}
        guard = ops["video_af.gate_guard_intro_member"]
        self.assertEqual(guard.kind, "va_gap_trampoline_branch")
        self.assertEqual(guard.site_symbol, "video_af.intro_member_hook")
        self.assertEqual(guard.entry_symbol, "guard_video_intro_member")
        self.assertEqual(guard.section_name, ".qa_video_bga")
        # ldr x0, [x26, #0x2d0] - must stay byte-identical to stock or the patch shifts
        self.assertEqual(guard.before_hex, "406b41f9")
        self.assertEqual(guard.extra["defsyms"]["video_intro_member_cont"], "0x133f63c")

        gate = (PATCH_ROOT_73 / "gates" / "video_bga_gates.S").read_text(encoding="utf-8")
        self.assertIn(".global guard_video_intro_member", gate)
        self.assertIn("b video_intro_member_cont", gate)
        # native_video_challenge_create must not publish a null member either
        self.assertIn("    bl native_video_challenge_create\n    cbz x0, 2f\n    str x0, [x23]", gate)

    def test_download_size_gate_fails_open_not_closed(self):
        """download_success_size_gate used to jump to native_download_digest_failure for
        ANY size mismatch, including the cases where its own FileUtils::getFileSize probe
        is meaningless (the bytes are still in the .tmp sibling, or the captured task
        pointer describes another transfer). That fabricated failure is what made the
        client discard a completed download and offer it again forever. The gate must now
        fall through to the stock path unless the file is measurably shorter. The probe
        also clobbers x0-x17 and x30, so every exit must restore them before the stock
        tail-jump (rc7 ABI fix)."""
        gate = (PATCH_ROOT_73 / "gates" / "download_gates.S").read_text(encoding="utf-8")
        body = gate.split("download_success_size_gate:", 1)[1].split(".Loriginal:", 1)[0]
        self.assertIn("cmp x0, #0", body)
        self.assertIn("b.le .Lstock", body)    # unmeasurable/absent -> stock
        self.assertIn("b.hs .Lstock", body)    # equal or larger      -> stock decides
        self.assertIn("cbz x0, .Lstock", body)  # no FileUtils singleton -> stock
        # only a strictly-shorter file may still force the digest failure
        self.assertEqual(body.count("b native_download_digest_failure"), 1)
        self.assertLess(body.index("b.hs .Lstock"), body.index("b native_download_digest_failure"))
        # ABI: the bl/blr probe destroys caller-saved regs and x30; both exits restore them
        self.assertIn("save_scratch", body)
        self.assertEqual(body.count("restore_scratch"), 2)
        self.assertIn("str x30, [sp, #144]", gate)
        self.assertIn("ldr x30, [sp, #144]", gate)

    def test_shared_route_xor_encodes_arbitrary_https_host_and_rejects_invalid(self):
        before_hex = "00" * 54
        encoded = bytes.fromhex(encode_shared_route_blob("https://api.example.com/", before_hex))
        self.assertEqual(len(encoded), 54)
        decoded = bytes(c ^ k for c, k in zip(encoded, _SHARED_ROUTE_KS32, strict=False)).split(b"\0", 1)[0]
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

    def test_gates_never_dereference_a_call_result_without_a_null_check(self):
        """Both native crashes found in this build were `bl <factory>` immediately
        followed by `ldr xN, [x0]` with no guard (the intro video member, and the
        FileUtils singleton inside the download/video gates). Keep that pattern out."""
        import re

        call_re = re.compile(r"^bl\s+\S+")
        guard_re = re.compile(r"^(cbz|cbnz|tbz|tbnz|cmp|cmn|b\.\w+|bnz|b)\b")
        deref_re = re.compile(r"^ldr\s+x\d+,\s*\[x0\]$")

        offenders = []
        for path in sorted((PATCH_ROOT_73 / "gates").glob("*.S")):
            lines = [raw.strip() for raw in path.read_text(encoding="utf-8").splitlines()]
            for i, line in enumerate(lines):
                if not call_re.match(line):
                    continue
                for j in range(i + 1, min(i + 5, len(lines))):
                    nxt = lines[j]
                    if not nxt or nxt.startswith("//"):
                        continue
                    if guard_re.match(nxt):
                        break
                    if deref_re.match(nxt):
                        offenders.append(f"{path.name}:{j + 1} after bl at line {i + 1}")
                        break
        self.assertEqual(offenders, [], f"unguarded dereference after bl: {offenders}")

    def test_texture_lru_can_always_find_a_victim(self):
        """Pinning bumps a texture's refcount (rc+1), so the rc<=2 victim filter can never
        select a texture that is actually in use: both eviction loops gave up and the
        field logs showed `pinned=959 bytes=824MB evictions=0` plus
        `Async prewarm stopped at 78% budget`. Dropping our own pin is safe regardless of
        other holders, so each loop must fall back to the oldest pin instead of breaking."""
        src = (PATCH_ROOT_73 / "native" / "perf" / "akaine_perf.cpp").read_text(encoding="utf-8")
        loops = [name for name in ("maintain_texture_cache_lru", "ensure_predictive_headroom")
                 if f"void {name}(" in src]
        self.assertEqual(len(loops), 2, loops)
        self.assertEqual(src.count("\n        if (victim == g_pin_count) break;"), 0,
                         "an eviction loop still gives up without a fallback")
        self.assertEqual(src.count("uint64_t oldest_any = UINT64_MAX;"), 2)
        # the rc<=2 preference must stay as the first choice
        self.assertEqual(src.count("if (rc <= 2u && g_pins[i].last_active_frame < oldest)"), 2)

    def test_added_dex_is_written_after_classes3(self):
        """PMS walks classes<N>.dex in order and stops at the first gap, so an added
        classes4.dex written before the deferred classes3.dex is never loaded."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.apk"
            with zipfile.ZipFile(src, "w") as z:
                z.writestr("AndroidManifest.xml", b"manifest")
                z.writestr("classes.dex", b"dex1")
                z.writestr("classes2.dex", b"dex2")
                z.writestr("classes3.dex", b"dex3")
                z.writestr("lib/arm64-v8a/libcocos2dcpp.so", b"lib")
            dex4 = root / "classes4.dex"
            dex4.write_bytes(b"dex4")
            out = root / "out.apk"
            _repack_unsigned_apk(src, {"classes4.dex": dex4}, out)
            with zipfile.ZipFile(out) as z:
                order = [n for n in z.namelist() if n.startswith("classes")]
            self.assertEqual(
                order, ["classes.dex", "classes2.dex", "classes3.dex", "classes4.dex"])

    def test_achievement_startup_keeps_callback_without_sign_in(self):
        from akaine_build.dex_res import _apply_replace_method_body, _is_dex1_target
        from akaine_build.elf_tools import SmaliHookSpec

        cls = "low/moe/AchievementManager"
        self.assertTrue(_is_dex1_target(cls))
        spec = json.loads((PATCH_ROOT_73 / "specs" / "mod.json").read_text(encoding="utf-8"))
        hook, = [SmaliHookSpec.from_dict(h) for h in spec["native_module"]["smali_hooks"]
                 if h["upstream_class"] == cls]
        manual = ".method public static ShowAchievements()V\n    return-void\n.end method"
        original = (".method public constructor <init>(Landroid/app/Activity;Z)V\n"
                    "    invoke-static {p1}, Llow/moe/AchievementManager;->SignIn(Z)V\n"
                    ".end method\n" + manual)
        patched = _apply_replace_method_body(original, hook)
        self.assertIn("->initComplete()V", patched)
        self.assertIn("->addOnActivityResultListener(", patched)
        self.assertNotIn("->SignIn(", patched)
        self.assertTrue(patched.endswith(manual))

    def test_playgames_provider_is_neutered_via_dex1_replace(self):
        """The GPGS init provider pops sign-in UI on every boot; its onCreate must be
        replaced wholesale, and the hook must route to classes.dex (not classes3)."""
        from akaine_build.dex_res import _apply_replace_method_body, _is_dex1_target
        from akaine_build.elf_tools import SmaliHookSpec

        cls = "com/google/android/gms/games/provider/PlayGamesInitProvider"
        self.assertTrue(_is_dex1_target(cls))
        spec = json.loads((PATCH_ROOT_73 / "specs" / "mod.json").read_text(encoding="utf-8"))
        hooks = [SmaliHookSpec.from_dict(h) for h in spec["native_module"]["smali_hooks"]
                 if h["upstream_class"] == cls]
        self.assertEqual(len(hooks), 1)
        hook = hooks[0]
        self.assertEqual(hook.mode, "replace_method_body")
        self.assertEqual(hook.upstream_method, "onCreate()Z")

        txt = (
            ".method public final onCreate()Z\n"
            "    .registers 4\n"
            "    invoke-virtual {p0}, Landroid/content/ContentProvider;->getContext()Landroid/content/Context;\n"
            "    move-result-object v0\n"
            "    invoke-static {v0}, Lcom/google/android/gms/games/Games;->initialize(Landroid/content/Context;)V\n"
            "    const/4 v0, 0x1\n"
            "    return v0\n"
            ".end method\n"
            "\n"
            ".method public query()V\n"
            "    return-void\n"
            ".end method\n"
        )
        out = _apply_replace_method_body(txt, hook)
        self.assertNotIn("Games;->initialize", out)
        self.assertIn("return v0", out)
        self.assertIn(".method public query()V", out)
        self.assertEqual(out.count(".end method"), 2)
        with self.assertRaises(ValueError):
            _apply_replace_method_body(".method public other()V\n.end method\n", hook)


if __name__ == "__main__":
    unittest.main()
