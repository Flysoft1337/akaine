.class public final Lorg/cocos2dx/lib/AkainePerf73;
.super Ljava/lang/Object;
.source "AkainePerf73.java"


# static fields
.field private static lastRate:F

.field private static loaded:Z


# direct methods
.method public constructor <init>()V
    .registers 1

    .line 10
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V

    return-void
.end method

.method public static applyFrameRate(J)V
    .registers 5

    .line 60
    :try_start_0
    sget v0, Landroid/os/Build$VERSION;->SDK_INT:I

    const/16 v1, 0x1e

    if-lt v0, v1, :cond_33

    .line 61
    invoke-static {}, Lorg/cocos2dx/lib/Cocos2dxGLSurfaceView;->getInstance()Lorg/cocos2dx/lib/Cocos2dxGLSurfaceView;

    move-result-object v0

    .line 62
    if-nez v0, :cond_d

    .line 63
    return-void

    .line 65
    :cond_d
    const-wide/32 v1, 0xfe502c

    cmp-long p0, p0, v1

    if-nez p0, :cond_17

    const/high16 p0, 0x42700000    # 60.0f

    goto :goto_1b

    :cond_17
    invoke-static {v0}, Lorg/cocos2dx/lib/AkainePerf73;->resolvePeakRefreshRate(Lorg/cocos2dx/lib/Cocos2dxGLSurfaceView;)F

    move-result p0

    .line 66
    :goto_1b
    sget p1, Lorg/cocos2dx/lib/AkainePerf73;->lastRate:F

    cmpl-float p1, p1, p0

    if-eqz p1, :cond_33

    .line 67
    invoke-virtual {v0}, Lorg/cocos2dx/lib/Cocos2dxGLSurfaceView;->getHolder()Landroid/view/SurfaceHolder;

    move-result-object p1

    .line 68
    if-eqz p1, :cond_33

    .line 69
    invoke-interface {p1}, Landroid/view/SurfaceHolder;->getSurface()Landroid/view/Surface;

    move-result-object p1

    .line 70
    if-eqz p1, :cond_33

    .line 71
    const/4 v0, 0x1

    invoke-virtual {p1, p0, v0}, Landroid/view/Surface;->setFrameRate(FI)V

    .line 72
    sput p0, Lorg/cocos2dx/lib/AkainePerf73;->lastRate:F
    :try_end_33
    .catchall {:try_start_0 .. :try_end_33} :catchall_34

    .line 78
    :cond_33
    goto :goto_35

    .line 77
    :catchall_34
    move-exception p0

    .line 79
    :goto_35
    return-void
.end method

.method public static native paceCap60(J)J
.end method

.method public static prepare()V
    .registers 1

    .line 16
    const/4 v0, 0x0

    :try_start_1
    sput v0, Lorg/cocos2dx/lib/AkainePerf73;->lastRate:F

    .line 17
    sget-boolean v0, Lorg/cocos2dx/lib/AkainePerf73;->loaded:Z

    if-nez v0, :cond_f

    .line 18
    const-string v0, "akaine_perf73"

    invoke-static {v0}, Ljava/lang/System;->loadLibrary(Ljava/lang/String;)V

    .line 19
    const/4 v0, 0x1

    sput-boolean v0, Lorg/cocos2dx/lib/AkainePerf73;->loaded:Z

    .line 21
    :cond_f
    invoke-static {}, Lorg/cocos2dx/lib/AkainePerf73;->prepareNative()Z
    :try_end_12
    .catch Ljava/lang/LinkageError; {:try_start_1 .. :try_end_12} :catch_15
    .catch Ljava/lang/RuntimeException; {:try_start_1 .. :try_end_12} :catch_13

    .line 23
    goto :goto_16

    .line 22
    :catch_13
    move-exception v0

    goto :goto_16

    :catch_15
    move-exception v0

    .line 24
    :goto_16
    return-void
.end method

.method private static native prepareNative()Z
.end method

.method public static native nativeRewardChanged()V
.end method

.method public static native nativeNoticeApiOrigin()Ljava/lang/String;
.end method

.method public static native nativeSetNotice(ILjava/lang/String;Ljava/lang/String;)V
.end method

.method private static resolvePeakRefreshRate(Lorg/cocos2dx/lib/Cocos2dxGLSurfaceView;)F
    .registers 5

    .line 27
    nop

    .line 29
    const/high16 v0, 0x42f00000    # 120.0f

    :try_start_3
    invoke-virtual {p0}, Lorg/cocos2dx/lib/Cocos2dxGLSurfaceView;->getDisplay()Landroid/view/Display;

    move-result-object v1

    .line 30
    if-nez v1, :cond_1f

    .line 31
    invoke-virtual {p0}, Lorg/cocos2dx/lib/Cocos2dxGLSurfaceView;->getContext()Landroid/content/Context;

    move-result-object p0

    .line 32
    if-eqz p0, :cond_1f

    .line 33
    const-string v2, "window"

    invoke-virtual {p0, v2}, Landroid/content/Context;->getSystemService(Ljava/lang/String;)Ljava/lang/Object;

    move-result-object p0

    .line 34
    instance-of v2, p0, Landroid/view/WindowManager;

    if-eqz v2, :cond_1f

    .line 35
    check-cast p0, Landroid/view/WindowManager;

    invoke-interface {p0}, Landroid/view/WindowManager;->getDefaultDisplay()Landroid/view/Display;

    move-result-object v1

    .line 39
    :cond_1f
    if-eqz v1, :cond_41

    .line 40
    invoke-virtual {v1}, Landroid/view/Display;->getSupportedModes()[Landroid/view/Display$Mode;

    move-result-object p0

    .line 41
    if-eqz p0, :cond_41

    .line 42
    const/4 v1, 0x0

    :goto_28
    array-length v2, p0

    if-ge v1, v2, :cond_41

    .line 43
    aget-object v2, p0, v1

    .line 44
    if-eqz v2, :cond_3e

    .line 45
    invoke-virtual {v2}, Landroid/view/Display$Mode;->getRefreshRate()F

    move-result v2
    :try_end_33
    .catchall {:try_start_3 .. :try_end_33} :catchall_42

    .line 46
    cmpl-float v3, v2, v0

    if-lez v3, :cond_3e

    const/high16 v3, 0x43700000    # 240.0f

    cmpg-float v3, v2, v3

    if-gtz v3, :cond_3e

    .line 47
    move v0, v2

    .line 42
    :cond_3e
    add-int/lit8 v1, v1, 0x1

    goto :goto_28

    .line 54
    :cond_41
    goto :goto_43

    .line 53
    :catchall_42
    move-exception p0

    .line 55
    :goto_43
    return v0
.end method
