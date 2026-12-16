.section .download_gates,"ax",%progbits
.p2align 4

// The probe below calls out to C++ (bl) and through a vtable (blr). Both destroy every
// caller-saved register AND x30, which the tail-jump to native_download_skiphash_dispatch
// still needs to hold the original caller's return address. Saving the whole scratch set
// is what makes falling through to the stock path actually mean "as if we were never here".
.macro save_scratch
    sub sp, sp, #160
    stp x0, x1, [sp, #0]
    stp x2, x3, [sp, #16]
    stp x4, x5, [sp, #32]
    stp x6, x7, [sp, #48]
    stp x8, x9, [sp, #64]
    stp x10, x11, [sp, #80]
    stp x12, x13, [sp, #96]
    stp x14, x15, [sp, #112]
    stp x16, x17, [sp, #128]
    str x30, [sp, #144]
.endm
.macro restore_scratch
    ldp x0, x1, [sp, #0]
    ldp x2, x3, [sp, #16]
    ldp x4, x5, [sp, #32]
    ldp x6, x7, [sp, #48]
    ldp x8, x9, [sp, #64]
    ldp x10, x11, [sp, #80]
    ldp x12, x13, [sp, #96]
    ldp x14, x15, [sp, #112]
    ldp x16, x17, [sp, #128]
    ldr x30, [sp, #144]
    add sp, sp, #160
.endm

.global download_success_size_gate
.type download_success_size_gate,%function
download_success_size_gate:
    // x25 is the callback-id map task; capture x20 can refer to another transfer.
    ldr x8, [x25, #0x18]
    cmp x8, #1
    b.lt .Loriginal               // nothing clobbered yet: go straight to stock
    save_scratch
    bl native_fileutils_singleton
    cbz x0, .Lstock               // FileUtils singleton unavailable -> stock path
    ldr x8, [x0]
    ldr x8, [x8, #0x158]
    sub x1, x29, #0x70
    blr x8
    // x0 = size measured on disk. This probe can legitimately come back useless: the
    // transfer may still be living in the .tmp sibling of the final path, and the
    // captured task pointer can describe a different transfer (see header comment).
    // Treating either case as a digest failure made the client discard a good download
    // and offer it again forever - the size/digest download loop this gate exists to
    // prevent. Only fail when the file is measurably SHORTER than expected.
    cmp x0, #0
    b.le .Lstock
    ldr x9, [x25, #0x18]
    cmp x0, x9
    b.hs .Lstock
    restore_scratch
    // Failure cleanup expects an empty digest at FP-0x58.
    stp xzr, xzr, [x29, #-0x58]
    stur xzr, [x29, #-0x48]
    b native_download_digest_failure
.Lstock:
    restore_scratch
.Loriginal:
    ldrb w8, [x20, #0x70]
    b native_download_skiphash_dispatch
.size download_success_size_gate, .-download_success_size_gate

.p2align 4
.global download_run_once_gate
.type download_run_once_gate,%function
download_run_once_gate:
    // Cached completion can reenter the queue before the initial launch loop resumes.
    ldr x8, [x0, #0xe0]
    cbnz x8, .Lalready_started
    ldrb w8, [x0, #0xe8]
    cbnz w8, .Lalready_started
    sub sp, sp, #0x110
    b native_download_run_body
.Lalready_started:
    ret
.size download_run_once_gate, .-download_run_once_gate
.section .note.GNU-stack,"",%progbits
