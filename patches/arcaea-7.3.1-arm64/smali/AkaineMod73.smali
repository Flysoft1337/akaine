.class final Lorg/cocos2dx/lib/AkaineMod73;
.super Ljava/lang/Object;
.implements Ljava/lang/Runnable;

.field private amount:I

.method private constructor <init>(I)V
    .registers 2
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput p1, p0, Lorg/cocos2dx/lib/AkaineMod73;->amount:I
    return-void
.end method

.method private static showReward(I)V
    .registers 3
    invoke-static {}, Lorg/cocos2dx/lib/Cocos2dxHelper;->getActivity()Landroid/app/Activity;
    move-result-object v0
    if-eqz v0, :done
    new-instance v1, Lorg/cocos2dx/lib/AkaineMod73;
    invoke-direct {v1, p0}, Lorg/cocos2dx/lib/AkaineMod73;-><init>(I)V
    invoke-virtual {v0, v1}, Landroid/app/Activity;->runOnUiThread(Ljava/lang/Runnable;)V
    invoke-static {}, Lorg/cocos2dx/lib/AkainePerf73;->nativeRewardChanged()V
    :done
    return-void
.end method

.method public run()V
    .registers 4
    invoke-static {}, Lorg/cocos2dx/lib/Cocos2dxHelper;->getActivity()Landroid/app/Activity;
    move-result-object v0
    if-eqz v0, :done
    new-instance v1, Ljava/lang/StringBuilder;
    const-string v2, "Memories +"
    invoke-direct {v1, v2}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    iget v2, p0, Lorg/cocos2dx/lib/AkaineMod73;->amount:I
    invoke-virtual {v1, v2}, Ljava/lang/StringBuilder;->append(I)Ljava/lang/StringBuilder;
    invoke-virtual {v1}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v1
    const/4 v2, 0x0
    invoke-static {v0, v1, v2}, Landroid/widget/Toast;->makeText(Landroid/content/Context;Ljava/lang/CharSequence;I)Landroid/widget/Toast;
    move-result-object v0
    invoke-virtual {v0}, Landroid/widget/Toast;->show()V
    :done
    return-void
.end method

.method private static native prepareNative()V
.end method

.method static prepare()V
    .registers 1

    :try_start
    const-string v0, "akaine_mod73"
    invoke-static {v0}, Ljava/lang/System;->loadLibrary(Ljava/lang/String;)V
    invoke-static {}, Lorg/cocos2dx/lib/AkaineMod73;->prepareNative()V
    :try_end
    .catch Ljava/lang/LinkageError; {:try_start .. :try_end} :failed
    return-void

    :failed
    move-exception v0
    return-void
.end method
