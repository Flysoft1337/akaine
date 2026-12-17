.section .mod_gates,"ax",%progbits
.p2align 4
.macro DISPATCH name, offset, stock
.global \name
\name:
    adrp x8, mod_mailbox
    add x8, x8, :lo12:mod_mailbox
    add x8, x8, #\offset
    ldar x8, [x8]
    cbz x8, 1f
    br x8
1:  b \stock
.endm

// x8 holds the indirect std::string result, so use x9 for dispatch.
.global mod_digest_gate
mod_digest_gate:
    adrp x9, mod_mailbox
    add x9, x9, :lo12:mod_mailbox
    add x9, x9, #24
    ldar x9, [x9]
    cbz x9, 1f
    br x9
1:  b native_file_md5

// Score response: x0=value, x1=user_rating key, x26=OnlineManager.
.global mod_reward_gate
mod_reward_gate:
    mov x2, x26
    b mod_reward_dispatch
DISPATCH mod_reward_dispatch, 40, native_json_member
DISPATCH mod_song_check_gate, 32, native_song_lookup
DISPATCH mod_sidebar_gate, 0, native_mod_sidebar_original
DISPATCH mod_heading_gate, 8, native_mod_heading_original
DISPATCH mod_layout_loader_gate, 16, native_load_csb

.global mod_swipe_guard_gate
mod_swipe_guard_gate:
    b.ls 2f
    cmp w21, #5
    b.ne 3f
    ldr x9, [x19, #0x2f0]
    ldr x10, [x19, #0x2e8]
    sub x9, x9, x10
    cmp x9, #24
    b.ne 3f
2:  b native_swipe_guard_pass
3:  b native_mod_swipe_continue

.global mod_pack_geometry_gate
mod_pack_geometry_gate:
    cmp w8, #5
    mov w8, #0x452a0000
    b.ne .Lpack_geometry_ready
    mov w8, #0x43870000
.Lpack_geometry_ready:
    b native_mod_pack_geometry_continue

.global mod_heading_geometry_gate
mod_heading_geometry_gate:
    cmp w8, #3
    mov w8, #0x452a0000
    b.ne .Lheading_geometry_ready
    mov w8, #0x43870000
.Lheading_geometry_ready:
    b native_mod_heading_geometry_continue

.global mod_title_gate
mod_title_gate:
    cmp w1, #8
    b.ne .Ltitle_native
    mov w9, #0x6f4d
    movk w9, #0x64, lsl #16
    mov w8, #6
    b native_mod_title_store
.Ltitle_native:
    mov w9, #0x3f3f
    b native_mod_title_continue

.global mod_end_dispatch_gate
mod_end_dispatch_gate:
    mov w1, #8
    cmp w10, #5
    mov w8, #2
    csel w1, w1, w8, eq
    b native_mod_scroll_dispatch

.global mod_swipe_gate
mod_swipe_gate:
    cbz x0, .Lswipe_section
    cset w8, ne
    ldr x9, [x0]
    add w8, w8, #4
    ldr x8, [x9, x8, lsl #3]
    blr x8
.Lswipe_section:
    sub w8, w21, #1
    cmp w8, #3
    b.hi .Lswipe_other_section
    adrp x9, native_mod_swipe_section_table
    add x9, x9, :lo12:native_mod_swipe_section_table
    ldr w1, [x9, w8, sxtw #2]
    b .Lswipe_select
.Lswipe_other_section:
    add w1, w21, w21, lsr #2
    add w1, w1, #2
.Lswipe_select:
    mov x0, x19
    bl native_mod_select_category
    b native_mod_swipe_continue
.section .note.GNU-stack,"",%progbits
