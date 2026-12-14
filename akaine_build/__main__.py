"""Unified CLI for preparing and building the Arcaea 7.3.1 Android arm64-v8a client."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import zipfile

from .android import prepare_input
from .apk import ROOT
from .builder73 import BuildConfig, build_apk_731


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m akaine_build",
        description="Prepare stock Arcaea 7.3.1 arm64 input or build a patched 7.3.1 Android APK in one command.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    prep = sub.add_parser("prepare", help="Verify and merge the stock Arcaea 7.3.1 arm64 XAPK.")
    prep.add_argument("--source", type=Path, required=True, help="Stock 7.3.1 ARM64 XAPK or verified merged APK")
    prep.add_argument("--java", type=Path, required=True, help="JDK 17+ java executable")
    prep.add_argument("--apkeditor", type=Path, required=True, help="APKEditor 1.4.9 JAR")
    prep.add_argument("--output", type=Path, required=True, help="Fresh output directory outside the repository")

    bld = sub.add_parser("build", help="Patch, compile, repackage, align, and optionally sign an Arcaea 7.3.1 APK.")
    bld.add_argument("--source", type=Path, required=True, help="Verified 7.3.1 merged APK (or XAPK with --apkeditor)")
    bld.add_argument("--output", type=Path, required=True, help="Output .apk path (or directory) outside the repository")
    bld.add_argument("--api-url", required=True, help="HTTPS API base URL ending in '/' (max 31 ASCII chars, e.g. https://api.example.com/)")
    bld.add_argument("--login-url", help="Optional separate HTTPS login URL (default: <api-url>auth/login)")
    bld.add_argument("--linkplay-share-url", help="Optional Link Play share base URL replacing http://link.arcaea.app/ (max 23 ASCII chars)")
    bld.add_argument("--package", default="akai.arc.lmao", help="Android applicationId (default: akai.arc.lmao)")
    bld.add_argument("--label", default="Akaine", help="Android launcher app label (default: Akaine)")

    cat = bld.add_argument_group("catalogue HMAC key")
    cat.add_argument("--catalogue-key", type=Path, help="Path to operator 64-byte catalogue HMAC key file (raw, hex, or base64)")
    cat.add_argument("--generate-catalogue-key", action="store_true", help="Generate a new 64-byte key at --catalogue-key if missing")
    cat.add_argument("--keep-stock-catalogue-key", action="store_true", help="Skip catalogue_auth patch and keep stock catalogue verification")

    akfc = bld.add_argument_group("AKFC encrypted fan-chart loader")
    akfc.add_argument("--key-header", type=Path, help="Operator embedded_key.h from scripts/generate_akfc_key_header.py")
    akfc.add_argument("--crypto", type=Path, help="ARM64 libakfc-crypto.a from scripts/build_boringssl_android.py")
    akfc.add_argument("--without-akfc", action="store_true", help="Build without libakfcloader.so (no encrypted .aff support)")

    opts = bld.add_argument_group("optional features")
    opts.add_argument("--songlist", type=Path, help="Optional songlist JSON to pre-populate custom WAV allowlist")
    opts.add_argument("--bundle-url", action="append", default=[], help="Optional content bundle part URL to allow in partial cache (repeatable)")
    opts.add_argument("--with-cli", action="store_true", help="Include libakaine_cli73.so QA automation module")
    opts.add_argument("--debuggable", action="store_true", help="Set android:debuggable=true (QA only; never for public release)")
    opts.add_argument("--keep-work", action="store_true", help="Keep temporary intermediate build artifacts")

    tools = bld.add_argument_group("Android workstation toolchain")
    tools.add_argument("--ndk", type=Path, required=True, help="Android NDK r27+ root directory")
    tools.add_argument("--build-tools", type=Path, required=True, help="Android SDK Build-Tools directory (with zipalign, apksigner.jar, d8.jar)")
    tools.add_argument("--java", type=Path, required=True, help="JDK 17+ java executable (with javac alongside it)")
    tools.add_argument("--jadx", type=Path, required=True, help="jadx-*-all.jar (provides dexlib2/smali/baksmali)")
    tools.add_argument("--apkeditor", type=Path, help="APKEditor 1.4.9 JAR (required only when --source is a .xapk)")
    tools.add_argument("--d8", type=Path, help="Optional d8.jar override (defaults to <build-tools>/lib/d8.jar)")

    sign = bld.add_argument_group("APK signing (optional)")
    sign.add_argument("--keystore", type=Path, help="Operator PKCS12/JKS keystore outside the repository")
    sign.add_argument("--key-alias", help="Signing key alias inside --keystore")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            if args.output.resolve().is_relative_to(ROOT.resolve()):
                raise ValueError("Output must remain outside the repository")
            apk = prepare_input(args.source, args.java, args.apkeditor, args.output)
            print(f"Verified original APK: {apk}")
            return 0

        cfg = BuildConfig(
            source=args.source,
            output=args.output,
            api_url=args.api_url,
            login_url=args.login_url,
            linkplay_share_url=args.linkplay_share_url,
            package=args.package,
            label=args.label,
            catalogue_key=args.catalogue_key,
            generate_catalogue_key=args.generate_catalogue_key,
            keep_stock_catalogue_key=args.keep_stock_catalogue_key,
            key_header=args.key_header,
            crypto_lib=args.crypto,
            without_akfc=args.without_akfc,
            with_cli=args.with_cli,
            debuggable=args.debuggable,
            songlist=args.songlist,
            bundle_urls=list(args.bundle_url),
            ndk=args.ndk,
            build_tools=args.build_tools,
            java=args.java,
            jadx=args.jadx,
            apkeditor=args.apkeditor,
            d8_jar=args.d8,
            keystore=args.keystore,
            key_alias=args.key_alias,
            keep_work=args.keep_work,
        )
        receipt = build_apk_731(cfg)
        print(json.dumps({
            "status": receipt["status"],
            "output_apk": receipt["output_apk"],
            "output_sha256": receipt["output_sha256"],
            "package": receipt["package"],
            "label": receipt["label"],
            "features": receipt["features"],
            "signer_sha256": receipt["signer_sha256"],
        }, indent=2))
        return 0
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
