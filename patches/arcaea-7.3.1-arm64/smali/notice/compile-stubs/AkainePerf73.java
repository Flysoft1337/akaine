package __PACKAGE__;

/**
 * Compile-time stub only. The real class ships in the app's own dex and implements these
 * two natives in libakaine_perf73.so. This file is never packaged into the APK:
 * compile_notice_dex() feeds d8 only the AkaineNotice73 classes.
 */
public final class AkainePerf73 {
    public static native String nativeNoticeApiOrigin();

    public static native void nativeSetNotice(int ver, String title, String body);
}
