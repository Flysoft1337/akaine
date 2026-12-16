.section .qa_video_bga,"ax",%progbits
.align 2

// int resolve_video_bga_and73(Song* x0, uint32_t low_res /* w1 */, std::string* out_opt /* x2 */)
// Android NDK libc++ 24-byte std::string SSO layout:
//   short: byte[0] bit 0 == 0
//   long:  byte[0] bit 0 == 1, heap ptr at [s + 0x10]
.global resolve_video_bga_and73
.type resolve_video_bga_and73,%function
resolve_video_bga_and73:
    sub sp, sp, #0x80
    stp x24, x23, [sp, #0x40]
    stp x22, x21, [sp, #0x50]
    stp x20, x19, [sp, #0x60]
    stp x29, x30, [sp, #0x70]
    add x29, sp, #0x70

    mov x19, x0
    mov w20, w1
    mov x21, x2
    mov w22, wzr
    cbz x19, .Lret_zero

.Lloop:
    cmp w22, #0
    b.ne .Lidx1
    tbz w20, #0, .Lpick_1080
    b .Lpick_720

.Lidx1:
    cmp w22, #1
    b.ne .Lpick_plain
    tbz w20, #0, .Lpick_720

.Lpick_1080:
    adr x1, .Lstr_v1080
    b .Lhave_cstr

.Lpick_720:
    adr x1, .Lstr_v720
    b .Lhave_cstr

.Lpick_plain:
    adr x1, .Lstr_vplain

.Lhave_cstr:
    // Zero-init std::string fname at [sp + 0x00..0x17] and assign cstr
    stp xzr, xzr, [sp]
    str xzr, [sp, #0x10]
    mov x0, sp
    bl native_string_assign_cstr

    // Song::getFilePath(song, fname, sret=&full_path [sp + 0x20])
    stp xzr, xzr, [sp, #0x20]
    str xzr, [sp, #0x30]
    mov x0, x19
    mov x1, sp
    add x8, sp, #0x20
    bl native_song_get_file_path

    // Free fname if long
    ldrb w8, [sp]
    tbz w8, #0, .Lskip_free_fname
    ldr x0, [sp, #0x10]
    bl native_operator_delete

.Lskip_free_fname:
    // FileUtils::getInstance()->isFileExist(full_path) (vtable +0x110)
    bl native_fileutils
    cbz x0, .Lnot_found              // no singleton -> treat as "no video media"
    ldr x8, [x0]
    ldr x8, [x8, #0x110]
    add x1, sp, #0x20
    blr x8
    tbz w0, #0, .Lnot_found

    // Found existing video file
    cbz x21, .Lfound_check_only

    // Free existing *out_opt if long
    ldrb w8, [x21]
    tbz w8, #0, .Lcopy_out
    ldr x0, [x21, #0x10]
    bl native_operator_delete

.Lcopy_out:
    // Transfer 24-byte ownership [sp + 0x20..0x37] -> [x21 + 0x00..0x17]
    ldp x8, x9, [sp, #0x20]
    ldr x10, [sp, #0x30]
    stp x8, x9, [x21]
    str x10, [x21, #0x10]
    b .Lret_one

.Lfound_check_only:
    ldrb w8, [sp, #0x20]
    tbz w8, #0, .Lret_one
    ldr x0, [sp, #0x30]
    bl native_operator_delete
    b .Lret_one

.Lnot_found:
    ldrb w8, [sp, #0x20]
    tbz w8, #0, .Lnext_iter
    ldr x0, [sp, #0x30]
    bl native_operator_delete

.Lnext_iter:
    add w22, w22, #1
    cmp w22, #3
    b.lo .Lloop

.Lret_zero:
    mov w0, wzr
    b .Lepilogue

.Lret_one:
    mov w0, #1

.Lepilogue:
    ldp x29, x30, [sp, #0x70]
    ldp x20, x19, [sp, #0x60]
    ldp x22, x21, [sp, #0x50]
    ldp x24, x23, [sp, #0x40]
    add sp, sp, #0x80
    ret

// Hooked at 0xA463D8 replacing `tbz w21, #0, #0xa45d58`
.global init_special_video_gate
.type init_special_video_gate,%function
init_special_video_gate:
    tbz w21, #0, 1f
    b init_special_ember_cont
1:  ldr x0, [x25]
    cbz x0, 2f
    mov w1, wzr
    mov x2, xzr
    bl resolve_video_bga_and73
    cbz w0, 2f
    ldr x0, [x25]
    mov w1, wzr
    bl native_video_challenge_create
    cbz x0, 2f
    str x0, [x23]
2:  b init_special_epilogue

// Hooked at 0xC80008 replacing `ldr x8, [x8, #0x70]`
.global load_video_bg_path_gate
.type load_video_bg_path_gate,%function
load_video_bg_path_gate:
    cbz x8, 3f
    ldr x9, [x8, #0x70]
    cbz x9, 3f
    ldrb w1, [x9, #0x1c]
    mov x0, x20
    add x2, sp, #0x60
    bl resolve_video_bga_and73
    cbz w0, 3f
    b load_video_found_cont
3:  ldr x8, [x23]
    ldr x8, [x8, #0x70]
    b load_video_stock_cont

// Guard the song-intro video member.
// Stock libcocos2dcpp.so+0x133F62C is:
//     ldr x0, [x26, #0x2d0]   ; this->video member
//     ldr x8, [x0]            ; <- dereferenced with NO null check
//     ldr x8, [x8, #0x608]
//     blr x8
// video_af forces the April-Fools flag for every song (op_aprilfools_enable), so this
// path is now reached even when no video media was ever resolved or created -> null
// pointer dereference (SIGSEGV, fault addr 0x0) on the GL thread.
// Displacing only the first instruction is enough: the gate returns past all four, so
// the three dead instructions never run. Skipping just the virtual call is safe because
// the next stock instruction (0x133F63C) reloads x8 from [x21] and does not consume
// x0/x8 produced here.
.global guard_video_intro_member
.type guard_video_intro_member,%function
guard_video_intro_member:
    ldr x0, [x26, #0x2d0]
    cbz x0, 1f
    ldr x8, [x0]
    ldr x8, [x8, #0x608]
    blr x8
1:  b video_intro_member_cont

.Lstr_v720:
    .asciz "video_720.mp4"
.Lstr_v1080:
    .asciz "video_1080.mp4"
.Lstr_vplain:
    .asciz "video.mp4"
.align 2
.section .note.GNU-stack,"",%progbits
