"""Phase C surgical DEX/Smali patcher, AXML/ARSC identity editor, and Mod CSB generator."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import threading
from typing import Any, Callable
from zipfile import ZipFile

from .elf_tools import FeatureSpec, SmaliHookSpec, VALID_SMALI_PHASES

PHASE_ORDER = {name: idx for idx, name in enumerate(VALID_SMALI_PHASES)}
ANDROID_NS = "http://schemas.android.com/apk/res/android"
ATTR_DEBUGGABLE_RES_ID = 0x0101000F

_SURGICAL_DEX_JAVA = """import com.android.tools.smali.baksmali.Adaptors.ClassDefinition;
import com.android.tools.smali.baksmali.BaksmaliOptions;
import com.android.tools.smali.baksmali.formatter.BaksmaliWriter;
import com.android.tools.smali.dexlib2.DexFileFactory;
import com.android.tools.smali.dexlib2.Opcodes;
import com.android.tools.smali.dexlib2.iface.ClassDef;
import com.android.tools.smali.dexlib2.iface.DexFile;
import com.android.tools.smali.dexlib2.writer.io.FileDataStore;
import com.android.tools.smali.dexlib2.writer.pool.DexPool;
import com.android.tools.smali.smali.Smali;
import com.android.tools.smali.smali.SmaliOptions;
import java.io.BufferedWriter;
import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Set;

public final class SurgicalDexTool {
    private static String toRel(String typeDesc) {
        return typeDesc.substring(1, typeDesc.length() - 1) + ".smali";
    }

    private static void writeSmaliClass(BaksmaliOptions opts, ClassDef cd, File outRoot) throws Exception {
        File dest = new File(outRoot, toRel(cd.getType()));
        File parent = dest.getParentFile();
        if (parent != null) parent.mkdirs();
        try (BufferedWriter bw = new BufferedWriter(new OutputStreamWriter(
                new FileOutputStream(dest), StandardCharsets.UTF_8));
             BaksmaliWriter writer = new BaksmaliWriter(bw, null)) {
            new ClassDefinition(opts, cd).writeTo(writer);
            bw.flush();
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 4) {
            throw new IllegalArgumentException("extract|patch ...");
        }
        String mode = args[0];
        if ("extract".equals(mode)) {
            DexFile dex = DexFileFactory.loadDexFile(args[1], Opcodes.getDefault());
            File outRoot = new File(args[2]);
            outRoot.mkdirs();
            Set<String> wanted = new HashSet<>(Arrays.asList(args).subList(3, args.length));
            Set<String> found = new HashSet<>();
            BaksmaliOptions opts = new BaksmaliOptions();
            for (ClassDef cd : dex.getClasses()) {
                String rel = toRel(cd.getType());
                if (wanted.contains(rel)) {
                    writeSmaliClass(opts, cd, outRoot);
                    found.add(rel);
                }
            }
            if (!found.equals(wanted)) {
                wanted.removeAll(found);
                throw new IllegalStateException("Missing classes in DEX: " + wanted);
            }
        } else if ("patch".equals(mode)) {
            File origFile = new File(args[1]);
            File patchSmaliDir = new File(args[2]);
            File outDexFile = new File(args[3]);
            File readbackDir = new File(args[4]);
            File patchDexFile = new File(outDexFile.getParentFile(), outDexFile.getName() + ".patch.dex");
            patchDexFile.delete();

            SmaliOptions sOpts = new SmaliOptions();
            sOpts.jobs = 1;
            sOpts.apiLevel = 24;
            sOpts.outputDexFile = patchDexFile.getAbsolutePath();
            if (!Smali.assemble(sOpts, new String[]{patchSmaliDir.getAbsolutePath()})) {
                throw new IllegalStateException("Smali.assemble failed");
            }

            DexFile orig = DexFileFactory.loadDexFile(origFile.getAbsolutePath(), Opcodes.getDefault());
            DexFile patch = DexFileFactory.loadDexFile(patchDexFile.getAbsolutePath(), Opcodes.getDefault());

            Set<String> patchTypes = new HashSet<>();
            Set<String> origTypes = new HashSet<>();
            Opcodes outOpcodes = orig.getOpcodes();
            if (outOpcodes.api < 24) outOpcodes = Opcodes.forApi(24);
            DexPool pool = new DexPool(outOpcodes);

            for (ClassDef cd : patch.getClasses()) {
                patchTypes.add(cd.getType());
                pool.internClass(cd);
            }
            for (ClassDef cd : orig.getClasses()) {
                origTypes.add(cd.getType());
                if (!patchTypes.contains(cd.getType())) {
                    pool.internClass(cd);
                }
            }

            File tmpOut = new File(outDexFile.getParentFile(), outDexFile.getName() + ".tmp");
            tmpOut.delete();
            FileDataStore store = new FileDataStore(tmpOut);
            try {
                pool.writeTo(store);
            } finally {
                store.close();
            }
            patchDexFile.delete();
            if (outDexFile.exists()) outDexFile.delete();
            if (!tmpOut.renameTo(outDexFile)) {
                throw new IllegalStateException("Failed to rename " + tmpOut);
            }

            DexFile verify = DexFileFactory.loadDexFile(outDexFile.getAbsolutePath(), Opcodes.getDefault());
            Set<String> actualTypes = new HashSet<>();
            BaksmaliOptions bOpts = new BaksmaliOptions();
            readbackDir.mkdirs();
            for (ClassDef cd : verify.getClasses()) {
                actualTypes.add(cd.getType());
                if (patchTypes.contains(cd.getType())) {
                    writeSmaliClass(bOpts, cd, readbackDir);
                }
            }
            Set<String> expectedTypes = new HashSet<>(origTypes);
            expectedTypes.addAll(patchTypes);
            if (!actualTypes.equals(expectedTypes)) {
                throw new IllegalStateException("Merged DEX class set mismatch");
            }
        } else {
            throw new IllegalArgumentException(mode);
        }
    }
}
"""

_DEX_TOOL_LOCK = threading.RLock()


def _javac_for(java_exe: Path) -> Path:
    suffix = java_exe.suffix
    candidate = java_exe.with_name(f"javac{suffix}")
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"javac not found next to {java_exe}; a full JDK 17+ is required")


def _ensure_surgical_dex_tool(tools_dir: Path, tools: dict[str, Path]) -> str:
    java_src = tools_dir / "SurgicalDexTool.java"
    cls_file = tools_dir / "SurgicalDexTool.class"
    stamp = tools_dir / "SurgicalDexTool.sha256"
    want_sha = sha256(_SURGICAL_DEX_JAVA.encode("ascii")).hexdigest()
    javac = _javac_for(tools["java"])
    with _DEX_TOOL_LOCK:
        cur_sha = stamp.read_text(encoding="ascii").strip() if stamp.is_file() else ""
        if cur_sha != want_sha or not cls_file.is_file():
            tools_dir.mkdir(parents=True, exist_ok=True)
            for old_cls in tools_dir.glob("*.class"):
                old_cls.unlink()
            java_src.write_text(_SURGICAL_DEX_JAVA, encoding="ascii", newline="\n")
            res = subprocess.run(
                [str(javac), "-cp", str(tools["jadx"]), str(java_src)],
                cwd=tools_dir,
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                raise RuntimeError(f"javac failed on SurgicalDexTool.java:\n{res.stderr or res.stdout}")
            stamp.write_text(want_sha + "\n", encoding="ascii")
    return f"{tools['jadx']}{os.pathsep}{tools_dir}"


def _run_surgical_dex(args: list[str], tools_dir: Path, tools: dict[str, Path]) -> None:
    cp = _ensure_surgical_dex_tool(tools_dir, tools)
    res = subprocess.run(
        [str(tools["java"]), "-Xmx2g", "-cp", cp, "SurgicalDexTool", *args],
        cwd=tools_dir,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if res.returncode != 0:
        raise RuntimeError(f"SurgicalDexTool {args[0]} failed: {res.stderr or res.stdout}")


def _normalized_smali(text: str) -> str:
    for field_type, value in (
        ("Z", "false"),
        ("I", "0x0"),
        (r"(?:L[^;\n]+;|\[+(?:L[^;\n]+;|[BCDFIJSZ]))", "null"),
    ):
        text = re.sub(
            rf"(?m)^(\.field (?=[^\n]*\bstatic\b)[^\n]*:{field_type}) = {value}$",
            r"\1",
            text,
        )

    label_re = re.compile(r"(?<![\w/$]):([A-Za-z_][A-Za-z0-9_]*)")
    standalone_label_re = re.compile(r"^\s*:([A-Za-z_][A-Za-z0-9_]*)\s*$")
    headers: list[str] = []
    fields: list[str] = []
    methods: list[list[str]] = []
    cur_method: list[str] | None = None

    def finalize_method(raw_lines: list[str]) -> list[str]:
        aliases: dict[str, str] = {}
        deduped: list[str] = []
        pending_label: str | None = None
        for ln in raw_lines[1:-1]:
            m = standalone_label_re.match(ln)
            if m:
                tok = m.group(1)
                if pending_label is None:
                    pending_label = tok
                    aliases.setdefault(tok, tok)
                    deduped.append(ln)
                else:
                    aliases[tok] = aliases[pending_label]
            else:
                pending_label = None
                deduped.append(ln)
        lmap: dict[str, str] = {}

        def sub_lbl(m: re.Match[str]) -> str:
            tok = aliases.get(m.group(1), m.group(1))
            if tok not in lmap:
                lmap[tok] = f"L{len(lmap)}"
            return ":" + lmap[tok]

        return [raw_lines[0], *(label_re.sub(sub_lbl, ln) for ln in deduped), raw_lines[-1]]

    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(".line ") or stripped.startswith(".source "):
            continue
        if raw.startswith(".method "):
            cur_method = [raw]
            continue
        if cur_method is not None:
            cur_method.append(raw)
            if raw == ".end method":
                methods.append(finalize_method(cur_method))
                cur_method = None
            continue
        if raw.startswith(".field "):
            fields.append(raw)
        else:
            headers.append(raw)

    parts = headers + sorted(fields) + [line for block in sorted(methods, key=lambda b: b[0]) for line in block]
    return "\n".join(parts) + "\n"


def _patch_dex_surgical(
    raw_dex: bytes,
    extract_rels: list[str],
    out_dex_name: str,
    edit_fn: Callable[[Path], set[str]],
    work_dir: Path,
    tools_dir: Path,
    tools: dict[str, Path],
) -> Path:
    work_dir = Path(work_dir)
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    orig_dex = work_dir / "orig.dex"
    patch_dir = work_dir / "patch_smali"
    readback_dir = work_dir / "readback"
    out_dex = work_dir / out_dex_name
    orig_dex.write_bytes(raw_dex)
    patch_dir.mkdir(parents=True, exist_ok=True)

    if extract_rels:
        _run_surgical_dex(
            ["extract", str(orig_dex), str(patch_dir), *sorted(set(extract_rels))],
            tools_dir,
            tools,
        )

    touched_rels = edit_fn(patch_dir)
    if not touched_rels:
        return orig_dex

    _run_surgical_dex(
        ["patch", str(orig_dex), str(patch_dir), str(out_dex), str(readback_dir)],
        tools_dir,
        tools,
    )

    for rel in sorted(touched_rels):
        expected_file = patch_dir / rel
        actual_file = readback_dir / rel
        if not actual_file.is_file():
            raise ValueError(f"Missing {rel} in DEX readback")
        if _normalized_smali(expected_file.read_text(encoding="utf-8")) != _normalized_smali(
            actual_file.read_text(encoding="utf-8")
        ):
            raise ValueError(f"Smali round-trip mismatch in {out_dex_name}: {rel}")
    return out_dex


def _apply_perf_set_animation_interval(text: str, invoke_target: str) -> str:
    pattern = re.compile(
        r"^\.method public static setAnimationInterval\(F\)V\n.*?^\.end method$",
        re.M | re.S,
    )
    matches = pattern.findall(text)
    if len(matches) != 1:
        raise ValueError("Failed to locate unique Cocos2dxRenderer.setAnimationInterval(F)V")
    replacement = f""".method public static setAnimationInterval(F)V
    .registers 6

    const v0, 0x4e6e6b28    # 1.0E9f

    mul-float/2addr p0, v0

    float-to-long v0, p0

    const-wide/32 v2, 0xfe502c

    cmp-long v4, v0, v2

    if-nez v4, :cond_23

    :try_start_c
    invoke-static {{}}, Llow/moe/AppActivity;->getDisplayRefreshRate()F

    move-result v2
    :try_end_10
    .catch Ljava/lang/Exception; {{:try_start_c .. :try_end_10}} :catch_22

    const v3, 0x426ff5c3    # 59.99f

    cmpl-float v4, v2, v3

    if-ltz v4, :cond_23

    const v3, 0x42700a3d    # 60.01f

    cmpg-float v4, v2, v3

    if-gtz v4, :cond_23

    const-wide/32 v0, 0xfe502a

    goto :goto_23

    :catch_22
    move-exception v2

    :cond_23
    :goto_23
    sput-wide v0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->sAnimationInterval:J

    invoke-static {{v0, v1}}, {invoke_target}

    return-void
.end method"""
    return text.replace(matches[0], replacement, 1)


def _apply_perf_cap60_draw_frame(text: str, pace_method: str) -> str:
    pattern = re.compile(
        r"^\.method public onDrawFrame\(Ljavax/microedition/khronos/opengles/GL10;\)V\n.*?^\.end method$",
        re.M | re.S,
    )
    matches = pattern.findall(text)
    if len(matches) != 1:
        raise ValueError("Failed to locate unique Cocos2dxRenderer.onDrawFrame")
    replacement = f""".method public onDrawFrame(Ljavax/microedition/khronos/opengles/GL10;)V
    .registers 8

    sget-wide v0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->sAnimationInterval:J

    const-wide/32 v2, 0xfe502c

    cmp-long v4, v0, v2

    if-eqz v4, :cap60_pacing

    long-to-double v0, v0

    const-wide v2, 0x416fca0555555555L    # 1.6666666666666666E7

    cmpg-double p1, v0, v2

    if-gtz p1, :cond_19

    invoke-static {{}}, Lorg/cocos2dx/lib/Cocos2dxRenderer;->nativeRender()V

    iget p1, p0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->videoFrameCount:I

    add-int/lit8 p1, p1, 0x1

    iput p1, p0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->videoFrameCount:I

    goto :goto_34

    :cond_19
    invoke-static {{}}, Ljava/lang/System;->nanoTime()J

    move-result-wide v0

    iget-wide v2, p0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->mLastTickInNanoSeconds:J

    sub-long/2addr v0, v2

    sget-wide v2, Lorg/cocos2dx/lib/Cocos2dxRenderer;->sAnimationInterval:J

    cmp-long p1, v0, v2

    if-gez p1, :cond_2b

    sub-long/2addr v2, v0

    const-wide/32 v0, 0xf4240

    :try_start_27
    div-long/2addr v2, v0

    invoke-static {{v2, v3}}, Ljava/lang/Thread;->sleep(J)V
    :try_end_2b
    .catch Ljava/lang/Exception; {{:try_start_27 .. :try_end_2b}} :catch_2b

    :catch_2b
    :cond_2b
    invoke-static {{}}, Ljava/lang/System;->nanoTime()J

    move-result-wide v0

    iput-wide v0, p0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->mLastTickInNanoSeconds:J

    invoke-static {{}}, Lorg/cocos2dx/lib/Cocos2dxRenderer;->nativeRender()V

    goto :goto_34

    :cap60_pacing
    iget-wide v2, p0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->mLastTickInNanoSeconds:J

    const-wide/32 v4, 0xfe502c

    add-long/2addr v2, v4

    invoke-static {{v2, v3}}, {pace_method}

    move-result-wide v2

    iput-wide v2, p0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->mLastTickInNanoSeconds:J

    invoke-static {{}}, Lorg/cocos2dx/lib/Cocos2dxRenderer;->nativeRender()V

    :goto_34
    iget-boolean p1, p0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->videoSurfaceHasUpdate:Z

    if-eqz p1, :cond_40

    const/4 p1, 0x0

    iput-boolean p1, p0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->videoSurfaceHasUpdate:Z

    iget-object p1, p0, Lorg/cocos2dx/lib/Cocos2dxRenderer;->videoSurfaceTexture:Landroid/graphics/SurfaceTexture;

    invoke-virtual {{p1}}, Landroid/graphics/SurfaceTexture;->updateTexImage()V

    :cond_40
    return-void
.end method"""
    return text.replace(matches[0], replacement, 1)


def _is_dex1_target(rel_or_class: str) -> bool:
    # PlayGamesInitProvider lives in classes.dex; without this prefix its hooks would be
    # routed to the classes3.dex pass and fail to find the class.
    return rel_or_class.startswith(("low/", "moe/", "com/google/android/gms/games/provider/"))


def _apply_replace_method_body(txt: str, hook: SmaliHookSpec) -> str:
    """Swap a whole method for hook.invoke (which must be a complete .method block)."""
    pat = re.compile(rf"(?ms)^\.method [^\n]*{re.escape(hook.upstream_method)}\n.*?^\.end method$")
    m = pat.search(txt)
    if not m:
        raise ValueError(f"Method {hook.upstream_method} not found for replace_method_body")
    if not hook.invoke.lstrip().startswith(".method ") or ".end method" not in hook.invoke:
        raise ValueError("replace_method_body invoke must be a complete .method block")
    return txt[: m.start()] + hook.invoke + txt[m.end():]


def _render_string_array_init(field_name: str, values: list[str]) -> list[str]:
    count_op = f"const/16 v0, {len(values):#x}" if len(values) < 0x8000 else f"const v0, {len(values):#x}"
    lines = [
        f"    {count_op}",
        "    new-array v1, v0, [Ljava/lang/String;",
    ]
    for idx, val in enumerate(values):
        idx_op = f"const/16 v2, {idx:#x}" if idx < 0x8000 else f"const v2, {idx:#x}"
        lines.append(f"    {idx_op}")
        lines.append(f"    const-string v3, {json.dumps(val, ensure_ascii=True)}")
        lines.append("    aput-object v3, v1, v2")
    lines.append(f"    sput-object v1, Lorg/cocos2dx/lib/AkaineBundlePartialCache;->{field_name}:[Ljava/lang/String;")
    return lines


def _render_partial_cache_clinit(bundle_urls: list[str], bundle_destinations: list[str] | None) -> str:
    dests = list(bundle_destinations) if bundle_destinations is not None else []
    lines = [
        ".method static constructor <clinit>()V",
        "    .registers 4",
        "",
        *_render_string_array_init("ALLOWED_URLS", bundle_urls),
        "",
        *_render_string_array_init("DESTINATIONS", dests),
        "",
        "    new-instance v0, Ljava/util/HashSet;",
        "    invoke-direct {v0}, Ljava/util/HashSet;-><init>()V",
        "    sput-object v0, Lorg/cocos2dx/lib/AkaineBundlePartialCache;->ACTIVE:Ljava/util/Set;",
        "    return-void",
        ".end method",
    ]
    return "\n".join(lines)


def compile_notice_dex(
    new_pkg: str,
    patch_root: Path,
    work_dir: Path,
    tools: dict[str, Path],
) -> Path | None:
    """Compile smali/notice/AkaineNotice73.java.in into a standalone dex.

    Returns the dex path (packed as classes4.dex) or None when the source is absent, so
    builds without the notice feature keep working. ART native multidex picks up the extra
    classes*.dex automatically on minSdk 24+, and _verify_apk_integrity allows members
    that come from replacements.
    """
    notice_dir = patch_root / "smali" / "notice"
    java_in = notice_dir / "AkaineNotice73.java.in"
    if not java_in.is_file():
        return None
    d8_jar = tools.get("d8")
    if d8_jar is None or not d8_jar.is_file():
        raise FileNotFoundError("d8.jar not found (checked --d8 and <build-tools>/lib/d8.jar)")

    work_dir.mkdir(parents=True, exist_ok=True)
    src_dir = work_dir / "java"
    cls_dir = work_dir / "classes"
    dex_dir = work_dir / "dex"
    for d in (src_dir, cls_dir, dex_dir):
        d.mkdir(exist_ok=True)

    rendered = java_in.read_text(encoding="utf-8").replace("__PACKAGE__", new_pkg)
    java_path = src_dir / "AkaineNotice73.java"
    java_path.write_text(rendered, encoding="utf-8", newline="\n")
    # AkaineNotice73 references AkainePerf73, which lives in the app's own dex, so it is
    # compiled against a stub that is deliberately excluded from the d8 inputs below.
    stub_dir = notice_dir / "compile-stubs"
    stub_paths = []
    for s in sorted(p for p in stub_dir.rglob("*.java") if p.is_file()):
        out_stub = src_dir / s.name
        out_stub.write_text(
            s.read_text(encoding="utf-8").replace("__PACKAGE__", new_pkg),
            encoding="utf-8", newline="\n",
        )
        stub_paths.append(out_stub)

    javac = _javac_for(tools["java"])
    res = subprocess.run(
        [str(javac), "--release", "8", "-encoding", "UTF-8", "-nowarn", "-d", str(cls_dir),
         *(str(p) for p in [java_path, *stub_paths])],
        cwd=work_dir,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"javac failed on AkaineNotice73:\n{res.stderr or res.stdout}")

    classes = sorted(p for p in cls_dir.rglob("*.class")
                     if p.name.startswith("AkaineNotice73"))
    if not classes:
        raise RuntimeError("javac produced no AkaineNotice73 classes")
    res2 = subprocess.run(
        [
            str(tools["java"]),
            "-cp",
            str(d8_jar),
            "com.android.tools.r8.D8",
            "--min-api",
            "24",
            "--classpath",
            str(cls_dir),
            "--output",
            str(dex_dir),
            *(str(p) for p in classes),
        ],
        cwd=work_dir,
        capture_output=True,
        text=True,
    )
    if res2.returncode != 0:
        raise RuntimeError(f"d8 failed on AkaineNotice73:\n{res2.stderr or res2.stdout}")
    out = dex_dir / "classes.dex"
    if not out.is_file():
        raise RuntimeError("d8 produced no classes.dex for the notice helper")
    return out


def _compile_partial_cache_smali(
    new_pkg: str,
    bundle_urls: list[str],
    bundle_destinations: list[str] | None,
    patch_root: Path,
    work_dir: Path,
    tools_dir: Path,
    tools: dict[str, Path],
) -> str:
    d8_jar = tools.get("d8")
    if d8_jar is None or not d8_jar.is_file():
        raise FileNotFoundError("d8.jar not found (checked --d8 and <build-tools>/lib/d8.jar)")
    bp_dir = patch_root / "smali" / "bundle_partials"
    java_in = (bp_dir / "AkaineBundlePartialCache.java.in").read_text(encoding="utf-8")
    req_dest = "true" if bundle_destinations is not None else "false"

    java_src = (
        java_in.replace("__PACKAGE__", new_pkg)
        .replace("__ALLOWED_URLS__", "")
        .replace("__DESTINATIONS__", "")
        .replace("__REQUIRE_DEST__", req_dest)
    )
    work_dir.mkdir(parents=True, exist_ok=True)
    src_dir = work_dir / "java"
    cls_dir = work_dir / "classes"
    dex_dir = work_dir / "dex"
    smali_dir = work_dir / "smali"
    for d in (src_dir, cls_dir, dex_dir):
        d.mkdir(exist_ok=True)

    helper_java = src_dir / "AkaineBundlePartialCache.java"
    helper_java.write_text(java_src, encoding="utf-8", newline="\n")
    all_java = [helper_java, *sorted((bp_dir / "compile-stubs").rglob("*.java"))]
    javac = _javac_for(tools["java"])
    res = subprocess.run(
        [str(javac), "--release", "8", "-encoding", "UTF-8", "-d", str(cls_dir), *(str(p) for p in all_java)],
        cwd=work_dir,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"javac failed on AkaineBundlePartialCache:\n{res.stderr or res.stdout}")

    helper_cls = cls_dir / "org" / "cocos2dx" / "lib" / "AkaineBundlePartialCache.class"
    res2 = subprocess.run(
        [
            str(tools["java"]),
            "-cp",
            str(d8_jar),
            "com.android.tools.r8.D8",
            "--min-api",
            "24",
            "--classpath",
            str(cls_dir),
            "--output",
            str(dex_dir),
            str(helper_cls),
        ],
        cwd=work_dir,
        capture_output=True,
        text=True,
    )
    if res2.returncode != 0:
        raise RuntimeError(f"d8 failed on AkaineBundlePartialCache:\n{res2.stderr or res2.stdout}")

    rel = "org/cocos2dx/lib/AkaineBundlePartialCache.smali"
    _run_surgical_dex(["extract", str(dex_dir / "classes.dex"), str(smali_dir), rel], tools_dir, tools)
    base_smali = (smali_dir / rel).read_text(encoding="utf-8")

    clinit_pat = re.compile(r"\.method static constructor <clinit>\(\)V[\s\S]*?\.end method")
    if not clinit_pat.search(base_smali):
        raise RuntimeError("Missing <clinit> in base AkaineBundlePartialCache.smali")
    clinit_block = _render_partial_cache_clinit(bundle_urls, bundle_destinations)
    return clinit_pat.sub(lambda _: clinit_block, base_smali, count=1)


def _apply_bundle_partial_cache(
    patch_dir: Path,
    new_pkg: str,
    params: dict[str, Any],
    patch_root: Path,
    cache_work: Path,
    tools_dir: Path,
    tools: dict[str, Path],
) -> set[str]:
    caller_rel = "org/cocos2dx/lib/Cocos2dxDownloader$3.smali"
    handler_rel = "org/cocos2dx/lib/FileTaskHandler.smali"
    helper_rel = "org/cocos2dx/lib/AkaineBundlePartialCache.smali"

    caller_path = patch_dir / caller_rel
    handler_path = patch_dir / handler_rel
    caller = caller_path.read_text(encoding="utf-8")
    handler = handler_path.read_text(encoding="utf-8")
    if "AkaineBundlePartialCache" in caller or "AkaineBundlePartialCache" in handler:
        raise ValueError("Bundle partial cache hooks already present")

    guard = (patch_root / "smali" / "bundle_partials" / "FileTaskHandler_response_guard.smali").read_text(
        encoding="utf-8"
    )
    select_code = (
        "    iget-object v3, p0, Lorg/cocos2dx/lib/Cocos2dxDownloader$3;->val$url:Ljava/lang/String;\n\n"
        "    invoke-static {v1, v3, v2}, Lorg/cocos2dx/lib/AkaineBundlePartialCache;->select(Ljava/io/File;Ljava/lang/String;Ljava/io/File;)Ljava/io/File;\n\n"
        "    move-result-object v1\n\n"
    )
    anchor_caller = "    new-instance v3, Lorg/cocos2dx/lib/FileTaskHandler;"
    if caller.count(anchor_caller) != 1:
        raise ValueError("Unique FileTaskHandler allocation missing in Cocos2dxDownloader$3.smali")
    caller = caller.replace(anchor_caller, select_code + anchor_caller, 1)

    handler = handler.replace("# virtual methods\n", "# virtual methods\n" + guard + "\n", 1)
    fields = (
        ".field _akaineCacheManaged:Z\n"
        ".field _akaineCacheCancelled:Z\n\n"
        ".field _akaineCacheWriting:Z\n\n"
        ".field _akaineCacheReleased:Z\n\n"
    )
    if handler.count("# instance fields\n") != 1:
        raise ValueError("Unexpected instance fields header in FileTaskHandler.smali")
    handler = handler.replace("# instance fields\n", "# instance fields\n" + fields, 1)

    ctor_pat = re.compile(
        r"(?ms)^\.method public constructor <init>\(Lorg/cocos2dx/lib/Cocos2dxDownloader;ILjava/io/File;Ljava/io/File;\)V\n.*?^\.end method$"
    )
    ctor_m = ctor_pat.search(handler)
    if not ctor_m:
        raise ValueError("FileTaskHandler constructor missing")
    attach_stmt = "    invoke-static {p0}, Lorg/cocos2dx/lib/AkaineBundlePartialCache;->attached(Lorg/cocos2dx/lib/FileTaskHandler;)V\n\n    return-void\n"
    ctor_body = ctor_m.group(0).replace("    return-void\n", attach_stmt, 1)
    handler = ctor_pat.sub(lambda _: ctor_body, handler, count=1)

    finish_pat = re.compile(r"(?ms)^(\.method public onFinish\(\)V\n\s+\.registers 2\n)")
    if not finish_pat.search(handler):
        raise ValueError("FileTaskHandler.onFinish signature differs")
    handler = finish_pat.sub(
        r"\1\n    invoke-static {p0}, Lorg/cocos2dx/lib/AkaineBundlePartialCache;->finished(Lorg/cocos2dx/lib/FileTaskHandler;)V\n",
        handler,
        count=1,
    )

    fail_pat = re.compile(
        r"(?ms)^(\.method public onFailure\(I\[Lcz/msebera/android/httpclient/Header;Ljava/lang/Throwable;Ljava/io/File;\)V\n\s+\.registers 7\n)"
    )
    if not fail_pat.search(handler):
        raise ValueError("FileTaskHandler.onFailure signature differs")
    handler = fail_pat.sub(
        r"\1\n    invoke-static {p1, p0}, Lorg/cocos2dx/lib/AkaineBundlePartialCache;->failedOwned(ILorg/cocos2dx/lib/FileTaskHandler;)V\n",
        handler,
        count=1,
    )

    cancel_method = (
        ".method public onCancel()V\n"
        "    .registers 1\n\n"
        "    invoke-static {p0}, Lorg/cocos2dx/lib/AkaineBundlePartialCache;->cancelled(Lorg/cocos2dx/lib/FileTaskHandler;)V\n\n"
        "    invoke-super {p0}, Lcom/loopj/android/http/FileAsyncHttpResponseHandler;->onCancel()V\n\n"
        "    return-void\n"
        ".end method\n\n"
    )
    handler = handler.replace("# virtual methods\n", "# virtual methods\n" + cancel_method, 1)

    bundle_urls = list(params.get("bundle_urls", []))
    bundle_dests = params.get("bundle_destinations")
    helper_smali = _compile_partial_cache_smali(
        new_pkg,
        bundle_urls,
        list(bundle_dests) if bundle_dests is not None else None,
        patch_root,
        cache_work,
        tools_dir,
        tools,
    )
    caller_path.write_text(caller, encoding="utf-8", newline="\n")
    handler_path.write_text(handler, encoding="utf-8", newline="\n")
    (patch_dir / helper_rel).write_text(helper_smali, encoding="utf-8", newline="\n")
    return {caller_rel, handler_rel, helper_rel}


def _process_dex1(
    raw_dex1: bytes,
    active_specs: list[FeatureSpec],
    old_pkg: str,
    new_pkg: str,
    patch_root: Path,
    dex1_work: Path,
    tools_dir: Path,
    tools: dict[str, Path],
) -> Path:
    active_ids = {s.id for s in active_specs}
    rename_pkg = "android_identity" in active_ids and old_pkg != new_pkg
    edits1 = (
        {
            "low/moe/AppActivity.smali": (f'"{old_pkg}.provider"', f'"{new_pkg}.provider"'),
            "moe/low/arcdev/BuildConfig.smali": (
                f'APPLICATION_ID:Ljava/lang/String; = "{old_pkg}"',
                f'APPLICATION_ID:Ljava/lang/String; = "{new_pkg}"',
            ),
        }
        if rename_pkg
        else {}
    )
    dex1_templates: list[tuple[Path, str]] = []
    dex1_hooks: list[SmaliHookSpec] = []
    for spec in active_specs:
        mod = spec.native_module
        if mod and mod.smali_template:
            dest_rel = mod.smali_dest_rel or f"org/cocos2dx/lib/{Path(mod.smali_template).name}"
            if _is_dex1_target(dest_rel):
                tpl = Path(mod.smali_template)
                dex1_templates.append((tpl if tpl.is_absolute() else (patch_root / tpl), dest_rel))
        if mod and mod.smali_hooks:
            for h in mod.smali_hooks:
                if _is_dex1_target(h.upstream_class):
                    dex1_hooks.append(h)

    extract_rels = sorted(set(edits1) | {f"{h.upstream_class}.smali" for h in dex1_hooks})
    dex1_hooks.sort(key=lambda h: (PHASE_ORDER[h.phase], h.priority))

    def edit_fn(patch_dir: Path) -> set[str]:
        touched: set[str] = set()
        for rel, (old_s, new_s) in edits1.items():
            p = patch_dir / rel
            txt = p.read_text(encoding="utf-8")
            if txt.count(old_s) != 1:
                raise ValueError(f"Missing expected {old_s!r} in {rel}")
            p.write_text(txt.replace(old_s, new_s, 1), encoding="utf-8", newline="\n")
            touched.add(rel)

        for tpl_path, dest_rel in dex1_templates:
            dest = patch_dir / dest_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(tpl_path.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
            touched.add(dest_rel)

        for hook in dex1_hooks:
            cls_rel = f"{hook.upstream_class}.smali"
            p = patch_dir / cls_rel
            txt = p.read_text(encoding="utf-8")
            if hook.mode == "insert_before_anchor":
                assert hook.anchor_pattern is not None
                if hook.anchor_pattern not in txt:
                    raise ValueError(f"Anchor {hook.anchor_pattern!r} not found in {cls_rel}")
                txt = txt.replace(hook.anchor_pattern, hook.invoke + "\n\n" + hook.anchor_pattern, 1)
            elif hook.mode == "relinker_try_end_21":
                pat = re.compile(
                    r"(?m)^(\s*:try_end_21\s*\n+\s*\.catch Lcom/getkeepsafe/relinker/MissingLibraryException;)"
                )
                if not pat.search(txt):
                    raise ValueError(f"Missing :try_end_21 ReLinker catch in {cls_rel}")
                txt = pat.sub(hook.invoke + "\n\n" + r"\1", txt, count=1)
            elif hook.mode == "insert_before_method_return":
                pat = re.compile(rf"(?ms)^\.method [^\n]*{re.escape(hook.upstream_method)}\n.*?^\.end method$")
                m = pat.search(txt)
                if not m:
                    raise ValueError(f"Method {hook.upstream_method} not found in {cls_rel}")
                body = m.group(0)
                if body.count("    return-void") != 1:
                    raise ValueError(f"Expected unique return-void in {hook.upstream_method}")
                body_new = body.replace("    return-void", hook.invoke + "\n\n    return-void", 1)
                txt = txt.replace(body, body_new, 1)
            elif hook.mode == "replace_method_body":
                txt = _apply_replace_method_body(txt, hook)
            else:
                raise ValueError(f"Unsupported dex1 hook mode: {hook.mode!r}")
            p.write_text(txt, encoding="utf-8", newline="\n")
            touched.add(cls_rel)
        return touched

    return _patch_dex_surgical(raw_dex1, extract_rels, "classes.dex", edit_fn, dex1_work, tools_dir, tools)


def _process_dex3(
    raw_dex3: bytes,
    active_specs: list[FeatureSpec],
    new_pkg: str,
    params: dict[str, Any],
    patch_root: Path,
    dex3_work: Path,
    tools_dir: Path,
    tools: dict[str, Path],
) -> Path:
    all_hooks: list[SmaliHookSpec] = []
    templates: list[tuple[Path, str]] = []
    has_partial_cache = any(
        op.get("kind") == "bundle_partial_cache" for s in active_specs for op in s.smali_ops
    )
    for spec in active_specs:
        mod = spec.native_module
        if mod and mod.smali_template:
            dest_rel = mod.smali_dest_rel or f"org/cocos2dx/lib/{Path(mod.smali_template).name}"
            if not _is_dex1_target(dest_rel):
                tpl = Path(mod.smali_template)
                templates.append((tpl if tpl.is_absolute() else (patch_root / tpl), dest_rel))
        if spec.id == "perf_120fps":
            for extra in sorted((patch_root / "smali").glob("AkaineLinkPlayChat73*.smali")):
                templates.append((extra, f"org/cocos2dx/lib/{extra.name}"))
        if mod and mod.smali_hooks:
            for h in mod.smali_hooks:
                if not _is_dex1_target(h.upstream_class):
                    all_hooks.append(h)

    extract_rels_set = {f"{h.upstream_class}.smali" for h in all_hooks}
    if has_partial_cache:
        extract_rels_set |= {
            "org/cocos2dx/lib/Cocos2dxDownloader$3.smali",
            "org/cocos2dx/lib/FileTaskHandler.smali",
        }
    extract_rels = sorted(extract_rels_set)
    all_hooks.sort(key=lambda h: (PHASE_ORDER[h.phase], h.priority))

    def edit_fn(patch_dir: Path) -> set[str]:
        touched: set[str] = set()
        for tpl, dest_rel in templates:
            dest = patch_dir / dest_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(tpl.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
            touched.add(dest_rel)

        for hook in all_hooks:
            cls_rel = f"{hook.upstream_class}.smali"
            target_file = patch_dir / cls_rel
            txt = target_file.read_text(encoding="utf-8")
            if hook.mode == "perf_set_animation_interval":
                txt = _apply_perf_set_animation_interval(txt, hook.invoke)
            elif hook.mode == "perf_cap60_draw_frame":
                txt = _apply_perf_cap60_draw_frame(txt, hook.invoke)
            elif hook.mode == "insert_before_anchor":
                assert hook.anchor_pattern is not None
                if hook.anchor_pattern not in txt:
                    raise ValueError(f"Anchor {hook.anchor_pattern!r} not found in {cls_rel}")
                txt = txt.replace(hook.anchor_pattern, hook.invoke + "\n\n" + hook.anchor_pattern, 1)
            elif hook.mode == "insert_after_anchor":
                assert hook.anchor_pattern is not None
                if hook.anchor_pattern not in txt:
                    raise ValueError(f"Anchor {hook.anchor_pattern!r} not found in {cls_rel}")
                txt = txt.replace(hook.anchor_pattern, hook.anchor_pattern + "\n\n" + hook.invoke, 1)
            elif hook.mode == "insert_after_all_anchors":
                assert hook.anchor_pattern is not None
                if hook.anchor_pattern not in txt:
                    raise ValueError(f"Anchor {hook.anchor_pattern!r} not found in {cls_rel}")
                txt = txt.replace(hook.anchor_pattern, hook.anchor_pattern + "\n\n" + hook.invoke)
            else:
                raise ValueError(f"Unsupported smali hook mode: {hook.mode!r}")
            target_file.write_text(txt, encoding="utf-8", newline="\n")
            touched.add(cls_rel)

        if has_partial_cache:
            touched |= _apply_bundle_partial_cache(
                patch_dir,
                new_pkg,
                params,
                patch_root,
                dex3_work.parent / "cache_compile",
                tools_dir,
                tools,
            )
        return touched

    return _patch_dex_surgical(raw_dex3, extract_rels, "classes3.dex", edit_fn, dex3_work, tools_dir, tools)


def compose_dex_smali(
    source_apk: Path,
    active_specs: list[FeatureSpec],
    *,
    old_pkg: str,
    new_pkg: str,
    patch_root: Path,
    work_dir: Path,
    tools: dict[str, Path],
    params: dict[str, Any] | None = None,
) -> dict[str, Path]:
    """Surgically patch only touched classes in classes.dex and classes3.dex via DexPool."""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    tools_dir = work_dir / "dex_tools"
    active_ids = {s.id for s in active_specs}
    ctx = params or {}

    need_dex1 = ("android_identity" in active_ids and old_pkg != new_pkg) or any(
        s.native_module
        and (
            (s.native_module.smali_template and _is_dex1_target(s.native_module.smali_dest_rel or ""))
            or any(_is_dex1_target(h.upstream_class) for h in s.native_module.smali_hooks)
        )
        for s in active_specs
    )
    need_dex3 = any(
        s.native_module
        and (
            (s.native_module.smali_template and not _is_dex1_target(s.native_module.smali_dest_rel or ""))
            or any(not _is_dex1_target(h.upstream_class) for h in s.native_module.smali_hooks)
        )
        for s in active_specs
    ) or bool(any(s.smali_ops for s in active_specs))

    with ZipFile(source_apk, "r") as zf:
        raw_dex1 = zf.read("classes.dex") if need_dex1 else None
        raw_dex3 = zf.read("classes3.dex") if need_dex3 else None

    _ensure_surgical_dex_tool(tools_dir, tools)
    outputs: dict[str, Path] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = {}
        if raw_dex1 is not None:
            futs["classes.dex"] = pool.submit(
                _process_dex1, raw_dex1, active_specs, old_pkg, new_pkg, patch_root, work_dir / "dex1", tools_dir, tools
            )
        if raw_dex3 is not None:
            futs["classes3.dex"] = pool.submit(
                _process_dex3, raw_dex3, active_specs, new_pkg, ctx, patch_root, work_dir / "dex3", tools_dir, tools
            )
        for name, fut in futs.items():
            outputs[name] = fut.result()
    return outputs


# --- Binary AndroidManifest.xml (AXML) and resources.arsc editor ---


def _chunks(blob: bytes, expected_kind: int) -> list[tuple[int, bytes]]:
    kind, header, total = struct.unpack_from("<HHI", blob)
    if kind != expected_kind or header < 8 or total != len(blob):
        raise ValueError(f"Resource root header differs (kind={kind:#x}, expected={expected_kind:#x})")
    rows: list[tuple[int, bytes]] = []
    at = header
    while at < total:
        ckind, csize_hdr, csize = struct.unpack_from("<HHI", blob, at)
        if csize_hdr < 8 or csize < csize_hdr or at + csize > total:
            raise ValueError("Resource chunk bounds differ")
        rows.append((ckind, blob[at : at + csize]))
        at += csize
    if at != total:
        raise ValueError("Resource chunks do not cover root")
    return rows


def _read_pool(data: bytes) -> tuple[list[str], int]:
    kind, header, total, count, styles, flags, start, style_start = struct.unpack_from("<HHI5I", data)
    if kind != 1 or header != 28 or total != len(data) or styles != 0 or style_start != 0:
        raise ValueError("Unstyled standard string pool required")
    if start != header + count * 4:
        raise ValueError("String pool offset table differs")
    values: list[str] = []
    for index in range(count):
        at = start + struct.unpack_from("<I", data, header + index * 4)[0]
        if at >= total:
            raise ValueError("String pool item outside chunk")
        if flags & 0x100:
            def read_len(off: int) -> tuple[int, int]:
                v = data[off]
                return (((v & 127) << 8) | data[off + 1], off + 2) if (v & 128) else (v, off + 1)

            units, at = read_len(at)
            size, at = read_len(at)
            value = data[at : at + size].decode("utf-8")
            if data[at + size] != 0 or len(value.encode("utf-16le")) // 2 != units:
                raise ValueError("UTF-8 string terminator/length differs")
        else:
            size = struct.unpack_from("<H", data, at)[0]
            if size >= 0x8000:
                raise ValueError("Extended UTF-16 string unsupported")
            value = data[at + 2 : at + 2 + size * 2].decode("utf-16le")
            if data[at + 2 + size * 2 : at + 4 + size * 2] != b"\0\0":
                raise ValueError("UTF-16 terminator differs")
        values.append(value)
    return values, flags


def _write_pool(values: list[str], flags: int) -> bytes:
    encoded = bytearray()
    offsets: list[int] = []

    def enc_len(v: int) -> bytes:
        if v >= 0x8000:
            raise ValueError("String too long for string pool")
        return bytes((0x80 | (v >> 8), v & 255)) if v >= 128 else bytes((v,))

    for value in values:
        offsets.append(len(encoded))
        units = len(value.encode("utf-16le")) // 2
        if flags & 0x100:
            raw = value.encode("utf-8")
            encoded += enc_len(units) + enc_len(len(raw)) + raw + b"\0"
        else:
            if units >= 0x8000:
                raise ValueError("UTF-16 string too long for string pool")
            encoded += struct.pack("<H", units) + value.encode("utf-16le") + b"\0\0"
    encoded += bytes((-len(encoded)) % 4)
    start = 28 + 4 * len(values)
    header = struct.pack("<HHI5I", 1, 28, start + len(encoded), len(values), 0, flags, start, 0)
    return header + struct.pack(f"<{len(offsets)}I", *offsets) + encoded


def patch_manifest_axml(
    blob: bytes,
    *,
    old_pkg: str,
    new_pkg: str,
    debuggable: bool = False,
    linkplay_share_host: str | None = None,
) -> bytes:
    """Rewrite package prefix entries in AndroidManifest.xml and enforce debuggable policy."""
    rows = _chunks(blob, 3)
    values, flags = _read_pool(next(d for k, d in rows if k == 1))
    rewritten: list[str] = []
    changed_count = 0
    share_host_count = 0
    for val in values:
        new_val = val
        if val == old_pkg or val.startswith(old_pkg + "."):
            new_val = new_pkg + val[len(old_pkg) :]
        elif val == "cct." + old_pkg:
            new_val = "cct." + new_pkg
        elif linkplay_share_host and val == "link.arcaea.app":
            new_val = linkplay_share_host
            share_host_count += 1
        if new_val != val:
            changed_count += 1
        rewritten.append(new_val)
    if old_pkg != new_pkg and changed_count < 1:
        raise ValueError(f"Expected package {old_pkg!r} entries inside AndroidManifest.xml")
    if linkplay_share_host and share_host_count < 1:
        raise ValueError("Expected 'link.arcaea.app' entry inside AndroidManifest.xml")

    res_chunk = next(d for k, d in rows if k == 0x180)
    ids = list(struct.unpack_from(f"<{(len(res_chunk) - 8) // 4}I", res_chunk, 8))
    has_debug_attr = ATTR_DEBUGGABLE_RES_ID in ids
    debug_index = ids.index(ATTR_DEBUGGABLE_RES_ID) if has_debug_attr else -1

    need_insert_debug = debuggable and not has_debug_attr
    if need_insert_debug:
        debug_index = len(rewritten)
        rewritten.append("debuggable")
        ids += [0] * (debug_index - len(ids)) + [ATTR_DEBUGGABLE_RES_ID]
        res_chunk = struct.pack("<HHI", 0x180, 8, 8 + len(ids) * 4) + struct.pack(f"<{len(ids)}I", *ids)

    ns_idx = values.index(ANDROID_NS)
    result: list[bytes] = []
    for k, data in rows:
        if k == 1:
            data = _write_pool(rewritten, flags)
        elif k == 0x180:
            data = res_chunk
        elif k == 0x102:
            _, name_idx = struct.unpack_from("<II", data, 16)
            attr_start, attr_size, count, *_ = struct.unpack_from("<6H", data, 24)
            start = 16 + attr_start
            if values[name_idx] == "application":
                attrs = [data[start + attr_size * i : start + attr_size * (i + 1)] for i in range(count)]
                existing_pos = next(
                    (i for i, attr in enumerate(attrs) if struct.unpack_from("<I", attr, 4)[0] == debug_index),
                    None,
                )
                if existing_pos is not None:
                    an, anm, raw, sz, r0, atype, _ = struct.unpack("<IIIHBBI", attrs[existing_pos])
                    attrs[existing_pos] = struct.pack(
                        "<IIIHBBI", an, anm, raw, sz, r0, atype, 0xFFFFFFFF if debuggable else 0
                    )
                elif need_insert_debug:
                    res_ids = [
                        ids[struct.unpack_from("<I", attr, 4)[0]]
                        if struct.unpack_from("<I", attr, 4)[0] < len(ids)
                        else 0
                        for attr in attrs
                    ]
                    pos = next((i for i, v in enumerate(res_ids) if v > ATTR_DEBUGGABLE_RES_ID), len(attrs))
                    attrs.insert(
                        pos,
                        struct.pack("<IIIHBBI", ns_idx, debug_index, 0xFFFFFFFF, 8, 0, 0x12, 0xFFFFFFFF),
                    )
                changed = bytearray(data[:start] + b"".join(attrs) + data[start + count * attr_size :])
                struct.pack_into("<I", changed, 4, len(changed))
                struct.pack_into("<H", changed, 28, len(attrs))
                data = bytes(changed)
        result.append(data)

    return struct.pack("<HHI", 3, 8, 8 + sum(len(x) for x in result)) + b"".join(result)


def patch_resources_arsc(
    blob: bytes,
    *,
    old_pkg: str,
    old_label: str,
    new_pkg: str,
    new_label: str,
) -> bytes:
    """Update app label in resources.arsc string pool and package name in package table."""
    rows = _chunks(blob, 2)
    if len(rows) != 2 or [k for k, _ in rows] != [1, 0x200]:
        raise ValueError("Expected single-package resources.arsc layout")
    values, flags = _read_pool(rows[0][1])
    if values.count(old_label) != 1:
        raise ValueError(f"Expected unique label {old_label!r} in resources.arsc")
    values[values.index(old_label)] = new_label
    pool = _write_pool(values, flags)

    package = bytearray(rows[1][1])
    existing_pkg = package[12:268].decode("utf-16le").rstrip("\0")
    if existing_pkg != old_pkg:
        raise ValueError(f"Resource package differs: expected {old_pkg!r}, got {existing_pkg!r}")
    encoded_pkg = new_pkg.encode("utf-16le")
    if len(encoded_pkg) > 254:
        raise ValueError("Package name too long for resources.arsc package slot")
    package[12:268] = encoded_pkg.ljust(256, b"\0")
    header = bytearray(blob[:12])
    struct.pack_into("<I", header, 4, 12 + len(pool) + len(package))
    return bytes(header) + pool + bytes(package)


# --- Cocos Studio FlatBuffers Mod UI CSB generator ---


class _CsbReader:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def unpack(self, fmt: str, offset: int):
        assert 0 <= offset <= len(self.data) - struct.calcsize(fmt)
        return struct.unpack_from(fmt, self.data, offset)[0]

    def u16(self, p: int) -> int:
        return self.unpack("<H", p)

    def u32(self, p: int) -> int:
        return self.unpack("<I", p)

    def i32(self, p: int) -> int:
        return self.unpack("<i", p)

    def field(self, table: int, index: int) -> int:
        if not table:
            return 0
        vt = table - self.i32(table)
        size = self.u16(vt)
        at = 4 + index * 2
        return table + self.u16(vt + at) if at < size and self.u16(vt + at) else 0

    def pointer(self, table: int, index: int) -> int:
        p = self.field(table, index)
        return p + self.u32(p) if p else 0

    def string_at(self, p: int) -> str:
        if not p:
            return ""
        n = self.u32(p)
        assert p + 4 + n < len(self.data) and self.data[p + 4 + n] == 0
        return self.data[p + 4 : p + 4 + n].decode("utf-8")

    def string(self, table: int, index: int) -> str:
        return self.string_at(self.pointer(table, index))

    def vector(self, table: int, index: int) -> list[int]:
        p = self.pointer(table, index)
        if not p:
            return []
        return [p + 4 + i * 4 + self.u32(p + 4 + i * 4) for i in range(self.u32(p))]

    def pair(self, table: int, index: int):
        p = self.field(table, index)
        return tuple(struct.unpack_from("<ff", self.data, p)) if p else None

    def scalar(self, table: int, index: int, fmt: str, default):
        p = self.field(table, index)
        return self.unpack(fmt, p) if p else default

    def nodes(self) -> dict[str, dict]:
        result: dict[str, dict] = {}

        def visit(node: int, parent: str) -> None:
            kind = self.string(node, 0)
            data = self.pointer(self.pointer(node, 2), 0)
            widget = data if kind == "Node" else self.pointer(data, 0)
            name = self.string(widget, 0)
            path = f"{parent}/{name}"
            assert path not in result
            row = {
                "node": node,
                "data": data,
                "widget": widget,
                "kind": kind,
                "name": name,
                "position": self.pair(widget, 7),
                "scale": self.pair(widget, 8),
                "anchor": self.pair(widget, 9),
                "size": self.pair(widget, 11),
                "actionTag": self.scalar(widget, 1, "<i", 0),
                "tag": self.scalar(widget, 6, "<i", 0),
            }
            if kind == "Text":
                row["text"] = self.string(data, 4)
            if kind == "Button":
                row["normal"] = self.string(self.pointer(data, 1), 0)
                row["pressed"] = self.string(self.pointer(data, 2), 0)
            result[path] = row
            for child in self.vector(node, 1):
                visit(child, path)

        visit(self.pointer(self.u32(0), 3), "")
        return result


def build_pack_list_mod_menu_csb(source: bytes) -> bytes:
    """Transform stock PackListSidebar.csb into PackListModMenu.csb with the 6th 'Mod' button."""
    old = _CsbReader(source)
    nodes = old.nodes()
    root = old.u32(0)
    root_node = old.pointer(root, 3)
    bar = nodes["/Node/barButtons"]["node"]
    button5 = nodes["/Node/barButtons/button5"]
    accent = nodes["/Node/barButtons/accentBottom"]
    root_children = old.vector(root_node, 1)
    bar_children = old.vector(bar, 1)
    assert len(bar_children) == 10

    prefix = bytearray(4)

    def align(n: int) -> None:
        while len(prefix) % n:
            prefix.append(0)

    def clone_table(table: int) -> int:
        vt = table - old.i32(table)
        vsize, osize = old.u16(vt), old.u16(vt + 2)
        align(2)
        new_vt = len(prefix)
        prefix.extend(source[vt : vt + vsize])
        align(4)
        new_table = len(prefix)
        prefix.extend(source[table : table + osize])
        struct.pack_into("<i", prefix, new_table, new_table - new_vt)
        return new_table

    def vector_placeholder(count: int) -> int:
        align(4)
        at = len(prefix)
        prefix.extend(struct.pack("<I", count) + bytes(4 * count))
        return at

    new_root = clone_table(root)
    new_root_node = clone_table(root_node)
    new_root_children = vector_placeholder(len(root_children))
    new_bar = clone_table(bar)
    new_bar_children = vector_placeholder(len(bar_children) + 1)
    align(4)
    original_base = len(prefix)
    clone_base = original_base + len(source)

    def reference(field: int, target: int) -> None:
        assert target > field and target - field < 2**32
        struct.pack_into("<I", prefix, field, target - field)

    def table_references(old_table: int, new_table: int, count: int, replacements: dict[int, int]) -> None:
        for index in range(count):
            old_field = old.field(old_table, index)
            if not old_field:
                continue
            new_field = new_table + old_field - old_table
            reference(new_field, replacements.get(index, original_base + old.pointer(old_table, index)))

    table_references(root, new_root, 6, {3: new_root_node})
    table_references(root_node, new_root_node, 4, {1: new_root_children})
    table_references(bar, new_bar, 4, {1: new_bar_children})
    for i, child in enumerate(root_children):
        reference(new_root_children + 4 + i * 4, new_bar if child == bar else original_base + child)
    for i, child in enumerate(bar_children):
        reference(new_bar_children + 4 + i * 4, original_base + child)
    reference(new_bar_children + 4 + len(bar_children) * 4, clone_base + button5["node"])
    struct.pack_into("<I", prefix, 0, new_root)
    result = prefix + source + source

    def patch(at: int, data: bytes) -> None:
        result[at : at + len(data)] = data

    patch(original_base + old.field(accent["widget"], 7) + 4, struct.pack("<f", -830))
    name_at = old.pointer(button5["widget"], 0)
    assert old.string_at(name_at) == "button5"
    patch(clone_base + name_at + 4, b"button6")
    patch(
        clone_base + old.field(button5["widget"], 7) + 4,
        struct.pack("<f", button5["position"][1] - 95),
    )
    text = nodes["/Node/barButtons/button5/text"]
    text_at = old.pointer(text["data"], 4)
    assert old.string_at(text_at) == "Side Story"
    patch(clone_base + text_at, struct.pack("<I", 3) + b"Mod\0")
    marker = nodes["/Node/barButtons/button5/new"]
    patch(clone_base + old.field(marker["widget"], 8), struct.pack("<ff", 0, 0))
    used_actions = {row["actionTag"] for row in nodes.values()}
    used_tags = {row["tag"] for row in nodes.values()}
    for i, row in enumerate([button5, text, marker]):
        action = 0x70000000 + i
        tag = 700000 + i
        assert action not in used_actions and tag not in used_tags
        patch(clone_base + old.field(row["widget"], 1), struct.pack("<i", action))
        patch(clone_base + old.field(row["widget"], 6), struct.pack("<i", tag))

    new = _CsbReader(result)
    after = new.nodes()
    for number in range(2, 7):
        row = after[f"/Node/barButtons/button{number}"]
        at = new.field(row["widget"], 7)
        struct.pack_into("<f", result, at + 4, -270.0 - 85.0 * (number - 1))
    return bytes(result)


def build_mod_divider_csb(source: bytes) -> bytes:
    """Transform stock PackListSidebar.csb into ModDividerNativeFrame.csb."""
    old = _CsbReader(source)
    nodes = old.nodes()
    source_root = old.u32(0)
    root = nodes["/Node"]
    button = nodes["/Node/barButtons/button5"]
    label = nodes["/Node/barButtons/button5/text"]
    prefix = bytearray(4)

    def align(n: int) -> None:
        while len(prefix) % n:
            prefix.append(0)

    def clone(table: int) -> int:
        vt = table - old.i32(table)
        vsize, osize = old.u16(vt), old.u16(vt + 2)
        align(2)
        new_vt = len(prefix)
        prefix.extend(source[vt : vt + vsize])
        align(4)
        result = len(prefix)
        prefix.extend(source[table : table + osize])
        struct.pack_into("<i", prefix, result, result - new_vt)
        return result

    def string(text: str) -> int:
        align(4)
        result = len(prefix)
        raw = text.encode("utf-8")
        prefix.extend(struct.pack("<I", len(raw)) + raw + b"\0")
        return result

    file_root = clone(source_root)
    cloned: dict[str, dict] = {}
    vector = 0
    for key, row in [("root", root), ("backing", button), ("label", label)]:
        options = old.pointer(row["node"], 2)
        new_node, new_options = clone(row["node"]), clone(options)
        data = row["data"]
        new_data = clone(data)
        new_widget = new_data if row["kind"] == "Node" else clone(row["widget"])
        cloned[key] = {
            "node": new_node,
            "options": new_options,
            "data": new_data,
            "widget": new_widget,
            "old_options": options,
            "old": row,
        }
        if key == "root":
            align(4)
            vector = len(prefix)
            prefix.extend(struct.pack("<III", 2, 0, 0))
    align(4)
    empty_vector = len(prefix)
    prefix.extend(struct.pack("<I", 0))
    names = {
        name: string(value)
        for name, value in [
            ("root", "ModDividerNativeFrame"),
            ("backing", "mod_backing"),
            ("label", "mod_label"),
        ]
    }
    art_resource = clone(old.pointer(button["data"], 2))
    text = string("")
    art_path = string("img/1080/divider_mod_v8.png")
    align(4)
    source_base = len(prefix)

    def ref(field: int, target: int) -> None:
        assert target > field
        struct.pack_into("<I", prefix, field, target - field)

    def refs(old_table: int, new_table: int, fields, replacements=None) -> None:
        for index in fields:
            field = old.field(old_table, index)
            if field:
                ref(
                    new_table + field - old_table,
                    (replacements or {}).get(index, source_base + old.pointer(old_table, index)),
                )

    def omit(table: int, index: int) -> None:
        vt = table - struct.unpack_from("<i", prefix, table)[0]
        if 4 + 2 * index < struct.unpack_from("<H", prefix, vt)[0]:
            struct.pack_into("<H", prefix, vt + 4 + 2 * index, 0)

    def put(row: dict, index: int, fmt: str, *values) -> None:
        at = old.field(row["old"]["widget"], index)
        assert at
        struct.pack_into(fmt, prefix, row["widget"] + at - row["old"]["widget"], *values)

    refs(old.pointer(button["data"], 2), art_resource, [0, 1], {0: art_path})
    refs(source_root, file_root, range(6), {3: cloned["root"]["node"]})
    for key, row in cloned.items():
        prior = row["old"]
        refs(prior["node"], row["node"], range(4), {1: vector if key == "root" else empty_vector, 2: row["options"]})
        refs(row["old_options"], row["options"], [0], {0: row["data"]})
        if key == "backing":
            pressed = art_resource
            empty_title = source_base + old.pointer(prior["data"], 6)
            assert old.string(prior["data"], 6) == ""
            refs(
                prior["data"],
                row["data"],
                range(7),
                {0: row["widget"], 1: pressed, 2: pressed, 3: pressed, 5: empty_title},
            )
        elif key == "label":
            refs(prior["data"], row["data"], [0, 1, 2, 4], {0: row["widget"], 4: text})
            at = old.field(prior["data"], 3)
            struct.pack_into("<i", prefix, row["data"] + at - prior["data"], 26)
        refs(prior["widget"], row["widget"], [0, 16, 17, 18, 19, 20], {0: names[key]})
        omit(row["widget"], 20)
        omit(row["widget"], 15)
        put(row, 8, "<ff", 1, 1)
        put(row, 9, "<ff", 0.5, 0.5)
    put(cloned["root"], 7, "<ff", 0, 0)
    put(cloned["root"], 11, "<ff", 110, 457)
    for key in ("backing", "label"):
        put(cloned[key], 7, "<ff", 55, 228.5)
        put(cloned[key], 2, "<ff", 0, 0)
    put(cloned["backing"], 11, "<ff", 725, 2170)
    put(cloned["backing"], 8, "<ff", 110 / 480, 457 / 2068)
    put(
        cloned["backing"],
        7,
        "<ff",
        55 + (725 / 2 - 374) * 110 / 480,
        228.5 - (2170 / 2 - 1034) * 457 / 2068,
    )
    backing = cloned["backing"]
    for index, fmt, values in [(11, "<B", (0,)), (10, "<ff", (725, 2170))]:
        at = old.field(backing["old"]["data"], index)
        assert at
        struct.pack_into(fmt, prefix, backing["data"] + at - backing["old"]["data"], *values)
    ref(vector + 4, cloned["backing"]["node"])
    ref(vector + 8, cloned["label"]["node"])
    struct.pack_into("<I", prefix, 0, file_root)
    return bytes(prefix) + source


def build_mod_assets(source_apk: Path, patch_root: Path, out_dir: Path) -> dict[str, Path]:
    """Generate PackListModMenu.csb, ModDividerNativeFrame.csb, and divider_mod_v8.png."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with ZipFile(source_apk, "r") as zf:
        sidebar_src = zf.read("assets/layouts/songselect/PackListSidebar.csb")

    artwork_src = patch_root / "assets" / "mod-divider.png"
    if not artwork_src.is_file():
        raise FileNotFoundError(f"Missing Mod divider artwork at {artwork_src}")

    outputs = {
        "assets/layouts/songselect/PackListModMenu.csb": out_dir / "PackListModMenu.csb",
        "assets/layouts/songselect/ModDividerNativeFrame.csb": out_dir / "ModDividerNativeFrame.csb",
        "assets/img/1080/divider_mod_v8.png": out_dir / "divider_mod_v8.png",
    }
    outputs["assets/layouts/songselect/PackListModMenu.csb"].write_bytes(build_pack_list_mod_menu_csb(sidebar_src))
    outputs["assets/layouts/songselect/ModDividerNativeFrame.csb"].write_bytes(build_mod_divider_csb(sidebar_src))
    shutil.copyfile(artwork_src, outputs["assets/img/1080/divider_mod_v8.png"])
    return outputs
