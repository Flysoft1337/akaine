"""One-command Android arm64-v8a Arcaea 7.3.1 APK patcher and signer."""

from __future__ import annotations

from dataclasses import dataclass, field
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .android import MERGED_73, prepare_input
from .apk import ROOT, is_signature_metadata, sha256_file
from .dex_res import build_mod_assets, compile_notice_dex, compose_dex_smali, patch_manifest_axml, patch_resources_arsc
from .elf_tools import FeatureSpec, PortLock
from .phase_a import PhaseAResult, build_phase_a_core, validate_shared_api_url
from .phase_b import compile_native_modules_parallel, generate_abi_and_pins

PATCH_ROOT_73 = ROOT / "patches" / "arcaea-7.3.1-arm64"
STOCK_PACKAGE = "moe.low.arc"
STOCK_LABEL = "Arcaea"
STOCK_LINKPLAY_SHARE_URL = "http://link.arcaea.app/"
COPY_BUFFER = 4 * 1024 * 1024
PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")

DEFAULT_FEATURE_ORDER = (
    "android_identity",
    "catalogue_auth",
    "routes",
    "akfc",
    "packs",
    "downloads",
    "classic_fixes",
    "menu_fixes",
    "mod",
    "replay_skill",
    "wav_fmod",
    "video_af",
    "linkplay_unlock",
    "perf_120fps",
    "cli",
)


@dataclass
class BuildConfig:
    source: Path
    output: Path
    api_url: str
    ndk: Path
    build_tools: Path
    java: Path
    jadx: Path
    login_url: str | None = None
    linkplay_share_url: str | None = None
    package: str = "akai.arc.lmao"
    label: str = "Akaine"
    catalogue_key: Path | None = None
    generate_catalogue_key: bool = False
    keep_stock_catalogue_key: bool = False
    key_header: Path | None = None
    crypto_lib: Path | None = None
    without_akfc: bool = False
    with_cli: bool = False
    debuggable: bool = False
    songlist: Path | None = None
    bundle_urls: list[str] = field(default_factory=list)
    apkeditor: Path | None = None
    d8_jar: Path | None = None
    keystore: Path | None = None
    key_alias: str | None = None
    keep_work: bool = False


def _find_exe(directory: Path, stem: str) -> Path:
    candidates = [directory / f"{stem}.exe", directory / f"{stem}.cmd", directory / stem]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(f"Missing required tool {stem!r} inside {directory}")


def resolve_toolchain(cfg: BuildConfig) -> dict[str, Path]:
    """Locate NDK LLVM binaries, JDK java/javac, JADX, d8, zipalign, and apksigner."""
    ndk = Path(cfg.ndk).resolve()
    prebuilt_root = ndk / "toolchains" / "llvm" / "prebuilt"
    if not prebuilt_root.is_dir():
        raise FileNotFoundError(f"Invalid Android NDK path (missing toolchains/llvm/prebuilt): {ndk}")
    host_dirs = [p for p in sorted(prebuilt_root.iterdir()) if p.is_dir() and (p / "bin").is_dir()]
    if not host_dirs:
        raise FileNotFoundError(f"No LLVM prebuilt host bin directory found under {prebuilt_root}")
    llvm_bin = host_dirs[0] / "bin"

    build_tools = Path(cfg.build_tools).resolve()
    if not build_tools.is_dir():
        raise FileNotFoundError(f"Android Build-Tools directory not found: {build_tools}")
    zipalign = _find_exe(build_tools, "zipalign")
    apksigner = build_tools / "lib" / "apksigner.jar"
    if not apksigner.is_file():
        raise FileNotFoundError(f"Missing lib/apksigner.jar inside {build_tools}")

    d8 = Path(cfg.d8_jar).resolve() if cfg.d8_jar else (build_tools / "lib" / "d8.jar")
    if not d8.is_file():
        raise FileNotFoundError(
            f"Missing d8.jar (checked {d8}). Pass --d8 <path/to/d8.jar> or use Build-Tools 34+."
        )

    java = Path(cfg.java).resolve()
    if not java.is_file():
        raise FileNotFoundError(f"Java executable not found: {java}")
    jadx = Path(cfg.jadx).resolve()
    if not jadx.is_file():
        raise FileNotFoundError(f"jadx-*-all.jar not found: {jadx}")

    return {
        "clang": _find_exe(llvm_bin, "clang"),
        "clangxx": _find_exe(llvm_bin, "clang++"),
        "ld_lld": _find_exe(llvm_bin, "ld.lld"),
        "llvm_nm": _find_exe(llvm_bin, "llvm-nm"),
        "llvm_objcopy": _find_exe(llvm_bin, "llvm-objcopy"),
        "zipalign": zipalign,
        "apksigner": apksigner,
        "d8": d8,
        "java": java,
        "jadx": jadx,
    }


def _validate_linkplay_share_url(url: str) -> tuple[str, str]:
    """Validate an in-place replacement URL for http://link.arcaea.app/ (<= 23 ASCII bytes)."""
    if not isinstance(url, str) or not url:
        raise ValueError("Link Play share URL must not be empty")
    if any(ch.isspace() for ch in url):
        raise ValueError("Link Play share URL must not contain whitespace")
    try:
        raw = url.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("Link Play share URL must be pure ASCII") from exc
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Link Play share URL must start with http:// or https://")
    if parts.query or parts.fragment:
        raise ValueError("Link Play share URL must not contain query parameters or fragments")
    if not url.endswith("/"):
        raise ValueError("Link Play share URL must end with '/'")
    if len(raw) > len(STOCK_LINKPLAY_SHARE_URL):
        raise ValueError(
            f"Link Play share URL {url!r} is {len(raw)} bytes; maximum supported length is "
            f"{len(STOCK_LINKPLAY_SHARE_URL)} ASCII bytes"
        )
    return url, parts.hostname


def _patch_linkplay_share_url(elf_bytes: bytes, url: str) -> bytes:
    """Replace the stock Link Play share URL C-string in-place without shifting ELF offsets."""
    _validate_linkplay_share_url(url)
    needle = STOCK_LINKPLAY_SHARE_URL.encode("ascii") + b"\x00"
    count = elf_bytes.count(needle)
    if count != 1:
        raise ValueError(f"Expected 1 occurrence of {STOCK_LINKPLAY_SHARE_URL!r} in libcocos2dcpp.so, found {count}")
    replacement = url.encode("ascii") + b"\x00" * (len(needle) - len(url))
    return elf_bytes.replace(needle, replacement, 1)


def build_routes_dict(api_url: str, login_url: str | None = None) -> dict[str, str]:
    """Derive login, aggregate, bundle, and shared route URLs from operator --api-url."""
    shared = validate_shared_api_url(api_url)
    login = login_url.strip() if login_url else f"{shared}auth/login"
    if not login.startswith("https://") or any(ch.isspace() for ch in login):
        raise ValueError(f"Invalid --login-url: {login!r} (must be an ASCII https:// URL)")
    login.encode("ascii")
    return {
        "shared": shared,
        "login": login,
        "aggregate": f"{shared}compose/aggregate?calls=",
        "bundle": f"{shared}game/content_bundle",
    }


def select_active_specs(cfg: BuildConfig, patch_root: Path = PATCH_ROOT_73) -> list[FeatureSpec]:
    """Load enabled Android 7.3.1 feature specs in dependency order."""
    specs_dir = patch_root / "specs"
    loaded = [FeatureSpec.load_file(path) for path in sorted(specs_dir.glob("*.json"))]
    all_specs = {spec.id: spec for spec in loaded}
    disabled: set[str] = set()
    if cfg.keep_stock_catalogue_key:
        disabled.add("catalogue_auth")
    if cfg.without_akfc:
        disabled.add("akfc")
    if not cfg.with_cli:
        disabled.add("cli")
    return [all_specs[fid] for fid in DEFAULT_FEATURE_ORDER if fid in all_specs and fid not in disabled]


def _validate_build_config(cfg: BuildConfig) -> Path:
    if not PACKAGE_RE.fullmatch(cfg.package):
        raise ValueError(f"Invalid Android package name: {cfg.package!r}")
    if not cfg.label or not cfg.label.strip():
        raise ValueError("App --label must be non-empty")
    if not cfg.source.is_file():
        raise FileNotFoundError(f"Source XAPK/APK not found: {cfg.source}")

    out_path = cfg.output.resolve()
    if out_path.is_relative_to(ROOT.resolve()):
        raise ValueError("Output path must remain outside the repository")
    if out_path.suffix.lower() != ".apk":
        out_path = out_path / f"{cfg.label}-7.3.1.apk"

    if not cfg.keep_stock_catalogue_key and cfg.catalogue_key is None:
        raise ValueError(
            "Provide --catalogue-key <path> (add --generate-catalogue-key on first run) "
            "or pass --keep-stock-catalogue-key"
        )
    if not cfg.without_akfc:
        if cfg.key_header is None or cfg.crypto_lib is None:
            raise ValueError(
                "AKFC requires --key-header <embedded_key.h> and --crypto <libakfc-crypto.a> "
                "(or pass --without-akfc to build without encrypted fan-chart support)"
            )
    if cfg.keystore is not None:
        ks = cfg.keystore.resolve()
        if not ks.is_file():
            raise FileNotFoundError(f"Keystore file not found: {ks}")
        if ks.is_relative_to(ROOT.resolve()):
            raise ValueError("Signing keystore must remain outside the repository")
        if not cfg.key_alias:
            raise ValueError("--key-alias is required when --keystore is provided")
    return out_path


def _repack_unsigned_apk(source_apk: Path, replacements: dict[str, Path], unsigned_apk: Path) -> dict[str, str]:
    written: set[str] = set()
    replaced_hashes = {name: sha256_file(path) for name, path in replacements.items()}
    deferred_dex3: ZipInfo | None = None
    # classes3.dex is intentionally emitted last among the stock dexes, so any dex the
    # build adds (classes4.dex) must come after it: PackageManagerService collects dex
    # files by walking classes<N>.dex in order and stops at the first gap, so writing
    # classes4 before classes3 leaves the new dex permanently unloaded.
    tail_dex = ("classes3.dex", "classes4.dex")

    with ZipFile(source_apk, "r") as src_zip, ZipFile(unsigned_apk, "w", allowZip64=True) as dst_zip:
        for info in src_zip.infolist():
            name = info.filename
            if info.is_dir():
                dst_zip.writestr(info, b"")
                continue
            if is_signature_metadata(name):
                continue
            if name == "classes3.dex":
                deferred_dex3 = info
                continue
            if name in replacements:
                new_info = ZipInfo(name)
                new_info.date_time = info.date_time
                new_info.compress_type = info.compress_type
                with replacements[name].open("rb") as f_in, dst_zip.open(new_info, "w") as f_out:
                    shutil.copyfileobj(f_in, f_out, COPY_BUFFER)
                written.add(name)
            else:
                with src_zip.open(info, "r") as f_in, dst_zip.open(info, "w") as f_out:
                    shutil.copyfileobj(f_in, f_out, COPY_BUFFER)

        default_so_compress = next(
            (i.compress_type for i in src_zip.infolist() if i.filename.startswith("lib/") and i.filename.endswith(".so")),
            ZIP_DEFLATED,
        )
        for name, src_file in replacements.items():
            if name in written or name in tail_dex:
                continue
            info = ZipInfo(name)
            info.compress_type = default_so_compress if name.endswith(".so") else ZIP_DEFLATED
            with src_file.open("rb") as f_in, dst_zip.open(info, "w") as f_out:
                shutil.copyfileobj(f_in, f_out, COPY_BUFFER)
            written.add(name)

        if "classes3.dex" in replacements:
            new_info = ZipInfo("classes3.dex")
            if deferred_dex3 is not None:
                new_info.date_time = deferred_dex3.date_time
                new_info.compress_type = deferred_dex3.compress_type
            else:
                new_info.compress_type = ZIP_DEFLATED
            with replacements["classes3.dex"].open("rb") as f_in, dst_zip.open(new_info, "w") as f_out:
                shutil.copyfileobj(f_in, f_out, COPY_BUFFER)
            written.add("classes3.dex")
        elif deferred_dex3 is not None:
            with src_zip.open(deferred_dex3, "r") as f_in, dst_zip.open(deferred_dex3, "w") as f_out:
                shutil.copyfileobj(f_in, f_out, COPY_BUFFER)

        for extra in tail_dex[1:]:
            if extra in replacements:
                info = ZipInfo(extra)
                info.compress_type = ZIP_DEFLATED
                with replacements[extra].open("rb") as f_in, dst_zip.open(info, "w") as f_out:
                    shutil.copyfileobj(f_in, f_out, COPY_BUFFER)
                written.add(extra)

    if written != set(replacements):
        raise RuntimeError(f"Unwritten replacements: {sorted(set(replacements) - written)}")
    return replaced_hashes


def _sign_with_operator_keystore(
    aligned_apk: Path,
    signed_apk: Path,
    keystore: Path,
    key_alias: str,
    tools: dict[str, Path],
) -> str:
    store_pw = os.environ.get("AKAINE_KEYSTORE_PASS")
    key_pw = os.environ.get("AKAINE_KEY_PASS")
    if store_pw is None:
        store_pw = getpass.getpass("Keystore password: ")
        key_pw = getpass.getpass("Key password (Enter to reuse keystore password): ") or store_pw
    elif key_pw is None:
        key_pw = store_pw

    cmd = [
        str(tools["java"]),
        "-Dfile.encoding=UTF-8",
        "-jar",
        str(tools["apksigner"]),
        "sign",
        "--ks",
        str(keystore),
        "--ks-key-alias",
        key_alias,
        "--ks-pass",
        "stdin",
        "--key-pass",
        "stdin",
        "--min-sdk-version",
        "24",
        "--v1-signing-enabled",
        "false",
        "--v2-signing-enabled",
        "true",
        "--v3-signing-enabled",
        "true",
        "--v4-signing-enabled",
        "false",
        "--out",
        str(signed_apk),
        str(aligned_apk),
    ]
    try:
        res = subprocess.run(
            cmd,
            input=(store_pw + "\n" + key_pw + "\n").encode("utf-8"),
            capture_output=True,
            timeout=180,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"apksigner failed ({res.returncode}): "
                f"{res.stderr.decode('utf-8', errors='replace') or res.stdout.decode('utf-8', errors='replace')}"
            )
    finally:
        store_pw = ""
        key_pw = ""

    verify_res = subprocess.run(
        [
            str(tools["java"]),
            "-Dfile.encoding=UTF-8",
            "-jar",
            str(tools["apksigner"]),
            "verify",
            "--verbose",
            "--print-certs",
            str(signed_apk),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=180,
    )
    for line in verify_res.stdout.splitlines():
        if "SHA-256 digest:" in line:
            return line.split(":", 1)[1].strip().replace(":", "").lower()
    return ""


def _verify_apk_integrity(source_apk: Path, final_apk: Path, replaced_hashes: dict[str, str]) -> None:
    with ZipFile(source_apk, "r") as src_z, ZipFile(final_apk, "r") as dst_z:
        expected = {
            i.filename for i in src_z.infolist() if not i.is_dir() and not is_signature_metadata(i.filename)
        } | set(replaced_hashes)
        actual = {
            i.filename for i in dst_z.infolist() if not i.is_dir() and not is_signature_metadata(i.filename)
        }
        if actual != expected:
            raise ValueError("Final APK member set mismatch against stock + replacements")
        for name, want_sha in replaced_hashes.items():
            if hashlib.sha256(dst_z.read(name)).hexdigest() != want_sha:
                raise ValueError(f"Replaced APK member hash changed after packaging: {name}")


def build_apk_731(cfg: BuildConfig, patch_root: Path = PATCH_ROOT_73) -> dict[str, Any]:
    """Run all 4 phases (ELF gates, native .so modules, DEX/res/CSB, zipalign+sign) in one call."""
    out_apk = _validate_build_config(cfg)
    routes = build_routes_dict(cfg.api_url, cfg.login_url)
    share_url: str | None = None
    share_host: str | None = None
    if cfg.linkplay_share_url:
        share_url, share_host = _validate_linkplay_share_url(cfg.linkplay_share_url)
    tools = resolve_toolchain(cfg)
    lock = PortLock.load(patch_root / "lock73.json")
    active_specs = select_active_specs(cfg, patch_root)

    out_apk.parent.mkdir(parents=True, exist_ok=True)
    tmp_parent = out_apk.parent
    work_dir = Path(tempfile.mkdtemp(prefix="akaine_build73_", dir=tmp_parent))

    try:
        # Step 0: Resolve verified merged 7.3.1 stock APK
        source_path = cfg.source.resolve()
        if (source_path.stat().st_size, sha256_file(source_path)) == MERGED_73:
            merged_apk = source_path
        else:
            if cfg.apkeditor is None:
                raise ValueError(
                    "Input is not the verified merged 7.3.1 APK. Provide --apkeditor <APKEditor-1.4.9.jar> "
                    "to verify and merge the stock 7.3.1 XAPK automatically."
                )
            merged_apk = prepare_input(source_path, tools["java"], cfg.apkeditor, work_dir / "prepared")

        # Phase A: Single-pass ELF mutation on libcocos2dcpp.so & libfmodProvider.so
        phase_a_dir = work_dir / "phase_a"
        phase_a_dir.mkdir(parents=True, exist_ok=True)
        phase_a_results: dict[str, PhaseAResult] = {}
        replacements: dict[str, Path] = {}

        with ZipFile(merged_apk, "r") as zf:
            for bin_name, bin_meta in lock.binaries.items():
                arch_path = f"lib/arm64-v8a/{bin_name}"
                raw_bin = zf.read(arch_path)
                actual_sha = hashlib.sha256(raw_bin).hexdigest()
                if actual_sha != bin_meta["stock_sha256"]:
                    raise ValueError(
                        f"Stock SHA-256 mismatch for {bin_name}: expected {bin_meta['stock_sha256']}, got {actual_sha}"
                    )
                res = build_phase_a_core(
                    bin_name,
                    raw_bin,
                    active_specs,
                    lock,
                    routes=routes,
                    patch_root=patch_root,
                    work_dir=phase_a_dir / bin_name.replace(".", "_"),
                    tools=tools,
                    catalogue_key_path=cfg.catalogue_key,
                    generate_catalogue_key=cfg.generate_catalogue_key,
                )
                phase_a_results[bin_name] = res
                patched_bytes = res.patched_bytes
                if bin_name == "libcocos2dcpp.so" and share_url is not None:
                    patched_bytes = _patch_linkplay_share_url(patched_bytes, share_url)
                patched_path = phase_a_dir / bin_name
                patched_path.write_bytes(patched_bytes)
                replacements[arch_path] = patched_path

        # Phase B: Generate ABI/pin headers & compile native .so modules in parallel
        phase_b_params: dict[str, Any] = {
            "environment": "production",
            "package": cfg.package,
            "version_label": lock.version_label,
            "enable_child_reposition": True,
            "enable_news_owned": True,
            "key_header_path": cfg.key_header,
            "crypto_lib_path": cfg.crypto_lib,
            "songlist_path": cfg.songlist,
            "bundle_urls": list(cfg.bundle_urls),
        }
        gen_dir = generate_abi_and_pins(
            phase_a_results,
            active_specs,
            lock,
            patch_root,
            work_dir / "phase_b_gen",
            params=phase_b_params,
        )
        compiled_mods = compile_native_modules_parallel(
            active_specs,
            patch_root,
            gen_dir,
            work_dir / "phase_b_so",
            tools,
            params=phase_b_params,
        )
        for so_name, so_path in compiled_mods.items():
            replacements[f"lib/arm64-v8a/{so_name}"] = so_path

        # Phase C: DEX/Smali surgical composition + AndroidManifest/resources.arsc + Mod CSBs
        dex_out = compose_dex_smali(
            merged_apk,
            active_specs,
            old_pkg=STOCK_PACKAGE,
            new_pkg=cfg.package,
            patch_root=patch_root,
            work_dir=work_dir / "phase_c_dex",
            tools=tools,
            params=phase_b_params,
        )
        replacements.update(dex_out)

        # JNI FindClass and the AkainePerf73 bridge use the engine namespace.
        notice_dex = compile_notice_dex(
            "org.cocos2dx.lib", patch_root, work_dir / "phase_c_notice", tools
        )
        if notice_dex is not None:
            replacements["classes4.dex"] = notice_dex

        res_dir = work_dir / "phase_c_res"
        res_dir.mkdir(parents=True, exist_ok=True)
        with ZipFile(merged_apk, "r") as zf:
            manifest_out = res_dir / "AndroidManifest.xml"
            manifest_out.write_bytes(
                patch_manifest_axml(
                    zf.read("AndroidManifest.xml"),
                    old_pkg=STOCK_PACKAGE,
                    new_pkg=cfg.package,
                    debuggable=cfg.debuggable,
                    linkplay_share_host=share_host,
                )
            )
            replacements["AndroidManifest.xml"] = manifest_out

            arsc_out = res_dir / "resources.arsc"
            arsc_out.write_bytes(
                patch_resources_arsc(
                    zf.read("resources.arsc"),
                    old_pkg=STOCK_PACKAGE,
                    old_label=STOCK_LABEL,
                    new_pkg=cfg.package,
                    new_label=cfg.label,
                )
            )
            replacements["resources.arsc"] = arsc_out

        mod_assets = build_mod_assets(merged_apk, patch_root, work_dir / "phase_c_mod_assets")
        replacements.update(mod_assets)

        # Phase D: Seal APK, zipalign -P 16 4, sign (if keystore supplied), and verify
        pack_dir = work_dir / "phase_d"
        pack_dir.mkdir(parents=True, exist_ok=True)
        unsigned_apk = pack_dir / "unsigned.apk"
        aligned_apk = pack_dir / "aligned.apk"
        tmp_final = pack_dir / "final.tmp.apk"

        replaced_hashes = _repack_unsigned_apk(merged_apk, replacements, unsigned_apk)
        subprocess.run(
            [str(tools["zipalign"]), "-P", "16", "-f", "4", str(unsigned_apk), str(aligned_apk)],
            check=True,
            capture_output=True,
        )

        signer_sha = ""
        if cfg.keystore is not None:
            assert cfg.key_alias is not None
            signer_sha = _sign_with_operator_keystore(
                aligned_apk, tmp_final, cfg.keystore.resolve(), cfg.key_alias, tools
            )
            status = "signed-built"
        else:
            shutil.copy2(aligned_apk, tmp_final)
            status = "unsigned-aligned"

        subprocess.run(
            [str(tools["zipalign"]), "-c", "-P", "16", "4", str(tmp_final)],
            check=True,
            capture_output=True,
        )
        _verify_apk_integrity(merged_apk, tmp_final, replaced_hashes)
        os.replace(tmp_final, out_apk)

        receipt = {
            "schema": "akaine.client-build.7.3.1.v1",
            "status": status,
            "app_version": lock.version_label,
            "version_code": 1210500,
            "package": cfg.package,
            "label": cfg.label,
            "routes": routes,
            **({"linkplay_share_url": share_url} if share_url is not None else {}),
            "features": [s.id for s in active_specs],
            "output_apk": out_apk.name,
            "output_sha256": sha256_file(out_apk),
            "output_bytes": out_apk.stat().st_size,
            "signer_sha256": signer_sha,
            "source_apk_sha256": sha256_file(merged_apk),
            "phase_a_layout": {k: v.layout_summary for k, v in phase_a_results.items()},
            "replaced_members": replaced_hashes,
        }
        receipt_path = out_apk.with_suffix(out_apk.suffix + ".receipt.json")
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8", newline="\n")
        return receipt
    finally:
        if not cfg.keep_work:
            shutil.rmtree(work_dir, ignore_errors=True)
