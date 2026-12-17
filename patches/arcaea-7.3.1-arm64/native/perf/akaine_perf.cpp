#include "perf_abi.h"
#ifndef AKAINE_PERF_IS_731
#define AKAINE_PERF_IS_731 1
#endif
#include <android/log.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <jni.h>
#include <link.h>
#include <pthread.h>
#include <sched.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/system_properties.h>
#include <time.h>
#include <unistd.h>

#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#if AKAINE_PERF_IS_731

namespace {

using Addr = uintptr_t;

constexpr const char* TAG = "AkainePerf73";

// Post-Phase-A layout (kRxEnd/kRwVa/kRelroEnd), core vtables, and GLES GOT slots come from perf_abi.h.

// Verified vtables (unpinned by all existing Akaine modules)
constexpr Addr kVtSongSelectScene = 0x1b73dd0;
constexpr Addr kVtStartScene = 0x1b79ec8;
constexpr Addr kVtMainMenuScene = 0x1b8f858;
constexpr Addr kVtGameScene = 0x1bf4d50;
constexpr Addr kVtSelectedSongLayer = 0x1c03f40;
constexpr Addr kVtDiffClosure = 0x1ba9358;
constexpr Addr kVtSongDelegate = 0x1b74518;
constexpr Addr kVtResult = 0x1bb0cc0;       // Result vtable (+0x10 = Result::init)
constexpr Addr kVtTexture2D = 0x1be3328;    // cocos2d::Texture2D vtable
constexpr Addr kVtCharacter = 0x1b458b8;    // Character model entry vtable
constexpr Addr kVtDialogLayer = 0x1b7e2d0;  // 11DialogLayer vtable
constexpr Addr kVtDialogLayerV2 = 0x1bcd838;
constexpr Addr kVtSettingsLayerV2 = 0x1c20a20;
constexpr Addr kVtLinkPlayResult = 0x1ba86c8;
constexpr Addr kVtParallelLinkPlayResult = 0x1bfa7c8;
constexpr Addr kVtLobbyLayer = 0x1c05220;
constexpr Addr kVtVotingLayer = 0x1b8cc80;
constexpr Addr kVtReadyUpLayer = 0x1b70698;
constexpr Addr kVtStickerTray = 0x1bdfc20;
constexpr Addr kVtAfGetClosure = 0x1c0cd68; // Stamina Notification getter -> April Fools getter (+0x30)
constexpr Addr kVtAfSetClosure = 0x1b64960; // Stamina Notification setter -> April Fools setter (+0x30)

// Expected original targets for fail-closed vtable verification
constexpr Addr kOrigWidgetVisit = 0xb00754;
constexpr Addr kOrigDiffClosureInvoke = 0x803320;
constexpr Addr kOrigSongSelectedThunk = 0x16a1780;
constexpr Addr kOrigResultInit = 0x96a630;
constexpr Addr kOrigAfGet = 0x197b4bc;
constexpr Addr kOrigAfSet = 0x157f9e0;

// Verified direct helpers & PLT routines inside libcocos2dcpp.so
constexpr Addr kGlobalContextSlot = 0x1c33348;
constexpr Addr kGlobalCurSongIdSlot = 0x1c33508;
constexpr Addr kGlobalCurDiffSlot = 0x1c33538;
constexpr Addr kGlobalCharMgrSlot = 0x1c92968;
constexpr Addr kPinCharMgrAddr0 = 0xb0d6a0;
constexpr uint32_t kPinCharMgrWord0 = 0xf944b508u;  // ldr x8, [x8, #0x968]
constexpr Addr kPinCharMgrAddr8 = 0xb0d6a8;
constexpr uint32_t kPinCharMgrWord8 = 0xf9403d08u;  // ldr x8, [x8, #0x78]

constexpr Addr kFnSongHighlight = 0x9af578;
constexpr Addr kFnGetJacketPath = 0xa41038;
constexpr uint32_t kPinJacket0 = 0xd10303ffu;   // sub sp, sp, #0xc0
constexpr uint32_t kPinJacket28 = 0xaa0803f3u;  // mov x19, x8
constexpr Addr kFnNeedsDownload = 0xc94bfc;
constexpr Addr kFnPlaySfx = 0xc5c460;
constexpr Addr kFnRefRelease = 0x10c1aa0;
constexpr Addr kFnAddImageAsync = 0xe0b21c;
constexpr Addr kFnDirectorGetInstance = 0x7f8224;
constexpr Addr kFnFileUtilsGetInstance = 0x8c5dd0;
constexpr uint32_t kPinFileUtils0 = 0xa9be7bfdu;   // @ 0x8c5dd0: stp x29, x30, [sp, #-0x20]!
constexpr uint32_t kPinFileUtils10 = 0xf9417294u;  // @ 0x8c5de0: ldr x20, [x20, #0x2e0]
constexpr Addr kFnUserDefaultGetInstance = 0x119ae6c;
constexpr Addr kFnUserDefaultGetBool = 0x17ac0dc;
constexpr Addr kFnUserDefaultSetBool = 0x1131468;
constexpr Addr kFnDialogLayerCreate = 0xacff48;
constexpr Addr kFnDialogLayerClose = 0x16279d4;
constexpr Addr kFnSongFactory = 0x1458d7c;
constexpr Addr kFnSongMgrGetById = 0xc9ccd4;
constexpr Addr kFnSongMapEmplace = 0xb0eedc;
constexpr uint32_t kPinSongMgrGet0 = 0x91006000u;   // @ 0xc9cce4: add x0, x0, #0x18
constexpr uint32_t kPinSongMgrGet1 = 0xf9401c00u;   // @ 0xc9ccf8: ldr x0, [x0, #0x38]
constexpr uint32_t kPinSongMapEmp0 = 0xd10143ffu;   // @ 0xb0eedc: sub sp, sp, #0x50
constexpr uint32_t kPinSongMapEmp1 = 0xf9400ec8u;   // @ 0xb0ef40: ldr x8, [x22, #0x18]
constexpr Addr kFnStopPreviewBgm = 0xdc2370;
constexpr Addr kFnGameSceneCtor = 0xc3adc8;
constexpr Addr kFnCreateGameTransition = 0x96ede8;
constexpr Addr kFnDirectorReplaceScene = 0x125ed18;
constexpr Addr kFnNodeCreate = 0x16734f0;
constexpr Addr kFnSpriteCreate = 0xba2924;
constexpr Addr kFnScale9Create = 0x13f9850;
constexpr Addr kFnLabelCreate = 0x12e52d4;
constexpr Addr kFnLabelCreateWithTTF = 0xcd23cc;
constexpr Addr kFnUiTextSetString = 0x11ce308;
constexpr Addr kFnLabelSetString = 0x1aa7b2c;
constexpr Addr kFnLabelSetSystemFontName = 0x84f35c;
constexpr Addr kFnLabelSetSystemFontSize = 0xb9fdec;
constexpr Addr kFnLabelSetMaxLineWidth = 0x10445e4;
constexpr Addr kFnTouchListenerCreate = 0x824838;
constexpr Addr kFnTouchListenerSetSwallow = 0x960fa0;
constexpr Addr kFnAddEventListenerSgp = 0xa41584;
constexpr Addr kFnTouchGetLocation = 0x12415bc;
constexpr Addr kTypeInfoVoid = 0x1bc1900;
constexpr Addr kApiComposeAggregateUrl = 0x1b15721;
constexpr Addr kPltOperatorNew = 0x1b05b60;
constexpr Addr kPltStringAssignCstr = 0x1b05d40;
constexpr Addr kPltOperatorDelete = 0x1b05b80;

// Exact return addresses in Renderer::drawBatchedTriangles after BL glBufferData
constexpr Addr kRetBatchVboUpload = 0x12814e0;
constexpr Addr kRetBatchIboUpload = 0x1281568;

// GLES .got.plt relocations
constexpr Addr kGotGenBuffers = 0x1c36b48;
constexpr Addr kGotGetIntegerv = 0x1c36b98;
constexpr Addr kGotPixelStorei = 0x1c36cc0;
constexpr Addr kGotTexImage2D = 0x1c370b8;

constexpr uint32_t kGlArrayBuffer = 0x8892u;
constexpr uint32_t kGlElementArrayBuffer = 0x8893u;
constexpr uint32_t kGlDynamicDraw = 0x88e8u;

// ABI-exact 24-byte libc++ std::__ndk1::basic_string<char> layout (little-endian LP64)
struct LibcxxString {
    uint8_t tag = 0;
    uint8_t pad[7]{};
    size_t size = 0;
    char* ptr = nullptr;
};
static_assert(sizeof(LibcxxString) == 24, "LibcxxString must be 24 bytes");

// ABI-exact 48-byte empty libc++ std::function<void(Texture2D*)> (offset +0x20 == nullptr)
struct EmptyStdFunction48 {
    uint64_t words[6]{};
};
static_assert(sizeof(EmptyStdFunction48) == 48, "EmptyStdFunction48 must be 48 bytes");

// Size-bucketed VBO/IBO ring pool for Renderer::drawBatchedTriangles.
struct RingBucket {
    intptr_t cap;
    uint32_t count;
    uint32_t cursor;
    uint32_t* bufs;
    uint8_t* allocd;
};

struct TargetRing {
    uint32_t b0_bufs[256]{};
    uint8_t b0_alloc[256]{};
    uint32_t b1_bufs[96]{};
    uint8_t b1_alloc[96]{};
    uint32_t b2_bufs[24]{};
    uint8_t b2_alloc[24]{};
    uint32_t b3_bufs[8]{};
    uint8_t b3_alloc[8]{};
    RingBucket buckets[4] = {
        {4096, 256, 0, b0_bufs, b0_alloc},
        {32768, 96, 0, b1_bufs, b1_alloc},
        {262144, 24, 0, b2_bufs, b2_alloc},
        {2097152, 8, 0, b3_bufs, b3_alloc},
    };

    void reset_handles() {
        for (auto& b : buckets) {
            b.cursor = 0;
            std::memset(b.bufs, 0, static_cast<size_t>(b.count) * sizeof(uint32_t));
            std::memset(b.allocd, 0, static_cast<size_t>(b.count));
        }
    }
};

// Bounded 3-tier priority LRU pin table for cocos2d::TextureCache::_textures with O(1) hash lookup.
constexpr size_t kMaxPinnedTex = 3584;
constexpr size_t kHashSize = 8192;
constexpr uint16_t kHashEmpty = 0xffffu;

struct PinnedTex {
    Addr tex = 0;
    uint64_t bytes = 0;
    uint64_t last_active_frame = 0;
    uint32_t seen_gen = 0;
    uint8_t priority = 0;  // 2 = core UI/HUD/Pack/Partner, 1 = Stage BG, 0 = per-song jacket/other
};

// Universal engine-driven addImageAsync pre-warmer + predictive song/partner preloader.
constexpr size_t kMaxPrewarmPaths = 1600;
constexpr size_t kMaxLearnedSave = 512;
constexpr size_t kMaxPathLen = 224;
constexpr size_t kPredictRingCap = 48;

#include "prewarm_seed.h"

std::atomic<Addr> g_base{0};
std::atomic<bool> g_installed{false};
std::atomic<pthread_t> g_owner_thread{0};
char g_files_dir[512] = {};

float g_win_w = 1280.0f;
float g_win_h = 720.0f;
uint64_t g_frame_count = 0;
bool g_jacket_helper_ok = false;
bool g_char_mgr_ok = false;
bool g_chat_ui_pins_ok = false;
bool g_file_utils_ok = false;

void* (*fn_eglGetCurrentContext)() = nullptr;
void* g_last_egl_ctx = nullptr;
int32_t g_gl_max_tex_size = 0;
int32_t g_forced_max_tex_size = 0;
uint32_t g_tex_downscale_logs = 0;

TargetRing g_vbo_ring{};
TargetRing g_ibo_ring{};
bool g_logged_vbo_ring = false;
bool g_logged_ibo_ring = false;

PinnedTex g_pins[kMaxPinnedTex]{};
uint16_t g_pin_hash[kHashSize]{};
size_t g_pin_count = 0;
uint64_t g_pinned_bytes = 0;
uint64_t g_base_budget_bytes = 288ull * 1024ull * 1024ull;
uint64_t g_tex_budget_bytes = 288ull * 1024ull * 1024ull;
uint64_t g_init_avail_mb = 0;
char g_mem_tier = 'B';
uint32_t g_static_stop_pct = 76u;
uint32_t g_tex_scan_gen = 0;
uint64_t g_tex_evictions = 0;
uint64_t g_last_logged_mb = 0;

// Pre-warmer state (strictly owned by GLThread)
char g_prewarm_paths[kMaxPrewarmPaths][kMaxPathLen]{};
uint64_t g_prewarm_hashes[kMaxPrewarmPaths]{};
uint8_t g_prewarm_from_seed[kMaxPrewarmPaths]{};
size_t g_prewarm_count = 0;
size_t g_prewarm_cursor = 0;
size_t g_prewarm_queued = 0;
bool g_static_prewarm_enabled = false;
bool g_predictive_enabled = false;
bool g_prewarm_loaded = false;
bool g_prewarm_done_logged = false;
bool g_prewarm_dirty = false;
uint64_t g_prewarm_last_save_frame = 0;

// Predictive on-highlight song & equipped partner queue (strictly owned by GLThread)
constexpr int64_t kScrollIdleGateNs = 200000000ll;   // 200 ms scroll-idle gate (60/120/144/165 Hz invariant)
constexpr int64_t kPredictDebounceNs = 240000000ll;  // 240 ms highlight settle before predictive preload
constexpr int64_t kSceneLruSettleNs = 450000000ll;   // 450 ms post-transition settle before LRU scan
// The static prewarmer used to submit one texture every frame. On the field device that
// measured 139MB -> 783MB of pinned textures in ~11 s right after the first frame, which
// is exactly the "hangs when connecting to the server" the player feels: the GL thread is
// busy uploading while the menu still wants to animate. Drip instead of flood, and only
// once the current scene has been idle long enough that the transition itself is over.
constexpr int64_t kPrewarmSceneSettleNs = 2500000000ll;  // 2.5 s in a settled menu
constexpr int64_t kPrewarmMinIntervalNs = 110000000ll;   // ~9 uploads/s (was 1/frame)

char g_predict_ring[kPredictRingCap][kMaxPathLen]{};
size_t g_predict_head = 0;
size_t g_predict_tail = 0;
Addr g_last_pred_song = 0;
uint32_t g_last_pred_diff = 0xffffffffu;
Addr g_cand_pred_song = 0;
uint32_t g_cand_pred_diff = 0xffffffffu;
int64_t g_cand_pred_since_ns = 0;
int32_t g_last_equipped_char_id = -1;
uint64_t g_predict_queued = 0;
bool g_predict_pending_pin = false;

// Scroll-Idle Gate & scene-settle LRU state (protects SongSelect/PackSelect across 60–165 Hz)
uint64_t g_pack_scroll_frame = 0;
float g_last_pack_scroll_x = 0.0f;
float g_last_pack_scroll_y = 0.0f;
uint64_t g_song_scroll_frame = 0;
float g_last_song_scroll_x = 0.0f;
float g_last_song_scroll_y = 0.0f;
uint64_t g_song_group_scroll_frame = 0;
float g_last_song_group_scroll_x = 0.0f;
float g_last_song_group_scroll_y = 0.0f;
int64_t g_last_scroll_active_ns = 0;
Addr g_lru_last_scene = 0;
int64_t g_lru_scene_enter_ns = 0;
int64_t g_prewarm_next_ns = 0;
bool g_prewarm_start_logged = false;

// April Fools Mode state
struct AfEntry {
    const char* parent_id;
    const char* af_id;
    const char* title;
    const char* artist;
    const char* bpm;
    float base_bpm;
    const char* bg;
    int32_t side;
    const char* charter;
    int32_t preview_start;
    int32_t preview_end;
};

constexpr size_t kAfCount = 9;
constexpr AfEntry kAfEntries[kAfCount] = {
    {"ignotus", "ignotusafterburn", "Ignotus Afterburn", "Arcaea Sound Team", "170", 170.0f, "base_conflict", 1, "Nitro", 0, 15000},
    {"redandblue", "redandblueandgreen", "Red and Blue and Green", "fn(ArcaeaSoundTeam)", "160", 160.0f, "base_conflict", 1, "Nitro", 0, 15000},
    {"singularity", "singularityvvvip", "Singularity VVVIP", "Arcaea Sound Team against. ETIA.", "175", 175.0f, "nijuusei-conflict-b", 1, "Nitro", 0, 15000},
    {"dropdead", "overdead", "overdead.", "fn", "500", 500.0f, "base_conflict", 1, "Nitro", 0, 15000},
    {"maliciousmischance", "mismal", "Mistempered Malignance", "s-don vs. nitro (lowiro)", "155", 155.0f, "vs_conflict", 1, "Nitro", 0, 15000},
    {"ifi", "ifirmx", "0xe0e1ccull", "f\xe2\x86\x92" "n", "216", 216.0f, "vs_conflict", 1, "Nitro", 0, 15000},
    {"hivemind", "hivemindrmx", "HIVEMIND INTERLINKED", "\xe3\x81\x8b\xe3\x81\x9f\xe3\x81\x8e\xe3\x82\x8a", "252", 252.0f, "observer_conflict", 1, "Nitro", 0, 15000},
    {"livefastdieyoung", "lfdyrmx", "Live Faster Die Younger", "Dustvoxx", "200", 200.0f, "nijuusei2_conflict", 1, "Nitro", 0, 15000},
    {"unknownlevels", "unknownrmx", "UNUSED LEVELS", "\xe3\x81\xb1\xe3\x82\x89\xe3\x81\xa9\xe3\x81\xa3\xe3\x81\xa8", "128-200", 200.0f, "nijuusei2_conflict", 1, "Nitro", 0, 15000},
};

std::atomic<bool> g_april_fools_enabled{false};
bool g_april_fools_loaded = false;
Addr g_af_songs[kAfCount]{};
Addr g_af_active_song = 0;

// Link Play Chat JNI + Cocos2d-x overlay state
struct Vec2 { float x; float y; };
struct Size { float width; float height; };
struct Rect { float x; float y; float width; float height; };
static_assert(sizeof(Rect) == 16, "Rect must be 16 bytes");
struct Color3B { uint8_t r; uint8_t g; uint8_t b; };

struct ChatMsg {
    int32_t seq = 0;
    int32_t player_index = 0;
    char name[48]{};
    char text[256]{};
};

constexpr size_t kChatCap = 32;
constexpr size_t kChatPanelRows = 5;

JavaVM* g_jvm = nullptr;
jclass g_chat_cls = nullptr;
jmethodID g_mid_syncSession = nullptr;
jmethodID g_mid_enqueueSend = nullptr;
jmethodID g_mid_openInputDialog = nullptr;
char g_api_origin[128]{};

pthread_mutex_t g_chat_mu = PTHREAD_MUTEX_INITIALIZER;
ChatMsg g_chat_msgs[kChatCap]{};
size_t g_chat_count = 0;
int32_t g_chat_last_seq = 0;
int32_t g_chat_unread = 0;
char g_chat_room_code[16]{};
uint64_t g_chat_synced_token = 0;
bool g_chat_synced_active = false;
bool g_chat_panel_open = false;
bool g_chat_ui_dirty = false;
char g_chat_bubble_text[320]{};
int64_t g_chat_bubble_expire_ns = 0;
char g_chat_notice[64]{};
int64_t g_chat_notice_expire_ns = 0;

// Active scene overlay node pointers (owned by g_chat_ui_scene, GLThread-only)
Addr g_chat_ui_scene = 0;
Addr g_chat_root = 0;
Addr g_chat_pill_bg = 0;
Addr g_chat_pill_norm = 0;
Addr g_chat_pill_press = 0;
Addr g_chat_pill_label = 0;
Addr g_chat_bubble_bg = 0;
Addr g_chat_bubble_label = 0;
Addr g_chat_panel_bg = 0;
Addr g_chat_panel_tray_s9 = 0;
Addr g_chat_panel_title = 0;
Addr g_chat_row_labels[kChatPanelRows]{};
Addr g_chat_send_node = 0;
Addr g_chat_send_norm = 0;
Addr g_chat_send_press = 0;
Addr g_chat_send_btn_label = 0;
int64_t g_chat_send_flash_expire_ns = 0;
int g_chat_layout_mode = -1;
float g_chat_layout_win_w = 0.0f;
float g_chat_layout_rmargin = -1.0f;
float g_chat_cur_pill_x = 1088.0f;
float g_chat_cur_pill_y = 21.0f;
float g_chat_cur_panel_x = 748.5f;
float g_chat_cur_panel_y = 70.0f;
float g_chat_cur_send_x = 768.0f;
float g_chat_cur_send_y = 80.0f;

using FnMainLoop = void (*)(Addr);
using FnVisit5 = void (*)(Addr, Addr, const float*, uint32_t, uint32_t);
using FnGetLocalMat = const float* (*)(Addr);
using FnDiffClosure = void (*)(Addr, Addr*, uint32_t*);
using FnSongSelectedThunk = void (*)(Addr, Addr, uint32_t, uint32_t, Addr, uint32_t, uint32_t);
using FnSongHighlight = void (*)(Addr, Addr, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, int32_t);
using FnNeedsDownload = bool (*)(Addr, uint32_t);
using FnPlaySfx = void (*)(Addr, uint32_t, uint32_t, uint32_t);
using FnRefRelease = void (*)(Addr);
using FnAddImageAsync = void (*)(Addr, const LibcxxString*, const LibcxxString*, const EmptyStdFunction48*);
using FnOperatorNew = void* (*)(size_t);
using FnStringAssignCstr = LibcxxString* (*)(LibcxxString*, const char*);
using FnOperatorDelete = void (*)(void*);
using FnAfGet = uint32_t (*)(Addr);
using FnAfSet = void (*)(Addr, const int32_t*, Addr);
using FnUserDefaultGetInstance = Addr (*)();
using FnUserDefaultGetBool = bool (*)(Addr, const char*, bool);
using FnUserDefaultSetBool = void (*)(Addr, const char*, bool);
using FnDialogLayerCreate = Addr (*)(const LibcxxString*, Addr, int32_t, const LibcxxString*, const LibcxxString*, const void*, const void*);
using FnSongFactory = Addr (*)(Addr, uint32_t);
using FnDirectorGetInstance = Addr (*)();
using FnNodeCreate = Addr (*)();
using FnScale9Create = Addr (*)();
using FnScale9InitWithFile = bool (*)(Addr, const LibcxxString*, const Rect*, const Rect*);
using FnLabelCreate = Addr (*)();
using FnLabelCreateWithTTF = Addr (*)(const LibcxxString*, const LibcxxString*, float);
using FnLabelSetString = void (*)(Addr, const LibcxxString*);
using FnLabelSetSystemFontName = void (*)(Addr, const LibcxxString*);
using FnLabelSetSystemFontSize = void (*)(Addr, float);
using FnLabelSetMaxLineWidth = void (*)(Addr, float);
using FnTouchListenerCreate = Addr (*)();
using FnTouchListenerSetSwallow = void (*)(Addr, bool);
using FnAddEventListenerSgp = void (*)(Addr, Addr, Addr);
using FnResultInit = bool (*)(
    Addr, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t,
    float,
    uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t,
    uint64_t, uint64_t, uint64_t, uint64_t, uint64_t);

FnMainLoop orig_mainLoop = nullptr;
FnVisit5 orig_packCellVisit = nullptr;
FnVisit5 orig_songCellVisit = nullptr;
FnVisit5 orig_songGroupCellVisit = nullptr;
FnDiffClosure orig_diffClosureInvoke = nullptr;
FnSongSelectedThunk orig_songSelectedThunk = nullptr;
FnResultInit orig_resultInit = nullptr;
FnAfGet orig_afGet = nullptr;
FnAfSet orig_afSet = nullptr;

void (*orig_glGenBuffers)(int32_t, uint32_t*) = nullptr;
void (*orig_glBindBuffer)(uint32_t, uint32_t) = nullptr;
void (*orig_glDeleteBuffers)(int32_t, const uint32_t*) = nullptr;
void (*orig_glBufferData)(uint32_t, intptr_t, const void*, uint32_t) = nullptr;
void (*orig_glBufferSubData)(uint32_t, intptr_t, intptr_t, const void*) = nullptr;
void (*orig_glGetIntegerv)(uint32_t, int32_t*) = nullptr;
void (*orig_glPixelStorei)(uint32_t, int32_t) = nullptr;
void (*orig_glTexImage2D)(
    uint32_t, int32_t, int32_t, int32_t, int32_t, int32_t,
    uint32_t, uint32_t, const void*) = nullptr;

inline bool is_owner() {
    return pthread_self() == g_owner_thread.load(std::memory_order_relaxed);
}

inline int64_t monotonic_now_ns() {
    timespec ts{};
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return static_cast<int64_t>(ts.tv_sec) * 1000000000ll + static_cast<int64_t>(ts.tv_nsec);
}

uint64_t read_mem_available_mb() {
    const int fd = open("/proc/meminfo", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    char buf[512]{};
    const ssize_t n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (n <= 0) return 0;
    buf[n] = '\0';
    const char* p = std::strstr(buf, "MemAvailable:");
    if (!p) return 0;
    p += 13;
    while (*p == ' ' || *p == '\t') ++p;
    uint64_t kb = 0;
    while (*p >= '0' && *p <= '9') {
        kb = kb * 10ull + static_cast<uint64_t>(*p - '0');
        ++p;
    }
    return kb / 1024ull;
}

void init_memory_tier() {
    const long pages = sysconf(_SC_PHYS_PAGES);
    const long psize = sysconf(_SC_PAGESIZE);
    uint64_t total_mb = 4096ull;
    if (pages > 0 && psize > 0) {
        total_mb = (static_cast<uint64_t>(pages) * static_cast<uint64_t>(psize)) / (1024ull * 1024ull);
    }
    const uint64_t avail_mb = read_mem_available_mb();
    g_init_avail_mb = avail_mb;

    if (total_mb >= 6500ull && (avail_mb == 0ull || avail_mb >= 1650ull)) {
        g_mem_tier = 'S';
        g_base_budget_bytes = 960ull * 1024ull * 1024ull;
        g_static_prewarm_enabled = true;
        g_static_stop_pct = 78u;
        g_predictive_enabled = true;
    } else if (total_mb >= 6500ull && avail_mb >= 1100ull) {
        g_mem_tier = 'A';
        g_base_budget_bytes = 512ull * 1024ull * 1024ull;
        g_static_prewarm_enabled = true;
        g_static_stop_pct = 72u;
        g_predictive_enabled = true;
    } else if (total_mb >= 4500ull && (avail_mb == 0ull || avail_mb >= 850ull)) {
        g_mem_tier = 'B';
        g_base_budget_bytes = 288ull * 1024ull * 1024ull;
        g_static_prewarm_enabled = false;
        g_static_stop_pct = 0u;
        g_predictive_enabled = true;
    } else {
        g_mem_tier = 'C';
        g_base_budget_bytes = 128ull * 1024ull * 1024ull;
        g_static_prewarm_enabled = false;
        g_static_stop_pct = 0u;
        g_predictive_enabled = false;
    }
    g_tex_budget_bytes = g_base_budget_bytes;
}

void check_memory_pressure() {
    const uint64_t avail_mb = read_mem_available_mb();
    if (avail_mb == 0ull) return;

    if (avail_mb < 750ull) {
        constexpr uint64_t kFloorBytes = 128ull * 1024ull * 1024ull;
        const uint64_t drop = (850ull - avail_mb) * 1024ull * 1024ull;
        uint64_t target = (g_pinned_bytes > drop + kFloorBytes) ? (g_pinned_bytes - drop) : kFloorBytes;
        if (target > g_base_budget_bytes) target = g_base_budget_bytes;
        if (target < g_tex_budget_bytes) {
            g_tex_budget_bytes = target;
            g_prewarm_cursor = g_prewarm_count;
            __android_log_print(ANDROID_LOG_WARN, TAG,
                "Memory pressure valve active: avail=%lluMB -> budget=%lluMB",
                static_cast<unsigned long long>(avail_mb),
                static_cast<unsigned long long>(g_tex_budget_bytes / (1024ull * 1024ull)));
        }
    } else if (avail_mb >= 1200ull && g_tex_budget_bytes < g_base_budget_bytes) {
        g_tex_budget_bytes = g_base_budget_bytes;
    }
}

inline uint64_t fnv1a_str(const char* s, size_t len) {
    uint64_t h = 14695981039346656037ull;
    for (size_t i = 0; i < len; ++i) {
        h ^= static_cast<uint8_t>(s[i]);
        h *= 1099511628211ull;
    }
    return h;
}

inline size_t hash_addr(Addr p) {
    uint64_t x = static_cast<uint64_t>(p) >> 4;
    x ^= x >> 33;
    x *= 0xff51afd7ed558ccdull;
    x ^= x >> 33;
    return static_cast<size_t>(x & (kHashSize - 1));
}

void rebuild_pin_hash() {
    std::memset(g_pin_hash, 0xff, sizeof(g_pin_hash));
    for (size_t i = 0; i < g_pin_count; ++i) {
        size_t slot = hash_addr(g_pins[i].tex);
        while (g_pin_hash[slot] != kHashEmpty) {
            slot = (slot + 1) & (kHashSize - 1);
        }
        g_pin_hash[slot] = static_cast<uint16_t>(i);
    }
}

size_t find_pin(Addr tex) {
    size_t slot = hash_addr(tex);
    while (true) {
        const uint16_t idx = g_pin_hash[slot];
        if (idx == kHashEmpty) return g_pin_count;
        if (g_pins[idx].tex == tex) return idx;
        slot = (slot + 1) & (kHashSize - 1);
    }
}

void insert_pin_hash(Addr tex, size_t idx) {
    size_t slot = hash_addr(tex);
    while (g_pin_hash[slot] != kHashEmpty) {
        slot = (slot + 1) & (kHashSize - 1);
    }
    g_pin_hash[slot] = static_cast<uint16_t>(idx);
}

bool read_libcxx_str(Addr std_str_addr, const char*& out_ptr, size_t& out_len) {
    const uint8_t tag = *reinterpret_cast<const uint8_t*>(std_str_addr);
    const bool is_long = (tag & 1u) != 0u;
    const size_t len = is_long ? *reinterpret_cast<const size_t*>(std_str_addr + 8)
                               : static_cast<size_t>(tag >> 1);
    const char* s = is_long ? *reinterpret_cast<const char* const*>(std_str_addr + 16)
                            : reinterpret_cast<const char*>(std_str_addr + 1);
    if (!s || len == 0 || len > 512) return false;
    out_ptr = s;
    out_len = len;
    return true;
}

inline bool ends_with(const char* s, size_t len, const char* suffix, size_t slen) {
    return len >= slen && std::memcmp(s + len - slen, suffix, slen) == 0;
}

bool classify_asset_path(const char* raw, size_t len,
                         char (&out)[kMaxPathLen], size_t& out_len,
                         uint8_t& out_prio, bool& out_persist_prewarm) {
    out_prio = 0u;
    out_persist_prewarm = false;
    if (!raw || len < 5 || len > 500) return false;

    const char* rel = raw;
    if (const char* cb = std::strstr(raw, "/cb/active/")) {
        rel = cb + 11;
    } else if (std::strncmp(raw, "assets/", 7) == 0) {
        rel = raw + 7;
    }

    const size_t rlen = std::strlen(rel);
    if (rlen < 5 || rlen >= kMaxPathLen) return false;

    const bool is_pack = (std::strncmp(rel, "songs/pack/", 11) == 0);
    if (!is_pack) {
        if (std::strncmp(rel, "songs/", 6) == 0 || std::strstr(rel, "/songs/") != nullptr) {
            return false;
        }
    }

    const bool is_img_ext = ends_with(rel, rlen, ".png", 4) || ends_with(rel, rlen, ".jpg", 4);
    if (!is_img_ext) return false;

    for (size_t i = 0; i < rlen; ++i) {
        const unsigned char c = static_cast<unsigned char>(rel[i]);
        if (c < 0x20u || c == '\n' || c == '\r') return false;
    }

    if (std::strncmp(rel, "img/bg/1080/", 12) == 0 ||
        (std::strncmp(rel, "img/bg/", 7) == 0 &&
         (ends_with(rel, rlen, ".jpg", 4) || ends_with(rel, rlen, "_clear.png", 10)))) {
        out_prio = 1u;
        out_persist_prewarm = false;
        std::memcpy(out, rel, rlen + 1);
        out_len = rlen;
        return true;
    }

    if (is_pack ||
        std::strncmp(rel, "img/", 4) == 0 ||
        std::strncmp(rel, "char/", 5) == 0 ||
        std::strncmp(rel, "models/char/", 12) == 0 ||
        std::strncmp(rel, "startup/", 8) == 0 ||
        std::strncmp(rel, "layouts/", 8) == 0) {
        out_prio = 2u;
        out_persist_prewarm = true;
        std::memcpy(out, rel, rlen + 1);
        out_len = rlen;
        return true;
    }

    return false;
}

inline bool is_partner_full_sprite(const char* rel, size_t rlen) {
    if (std::strncmp(rel, "models/char/", 12) == 0) {
        return ends_with(rel, rlen, ".png", 4);
    }
    return std::strncmp(rel, "char/", 5) == 0 &&
           ends_with(rel, rlen, ".png", 4) &&
           !ends_with(rel, rlen, "_icon.png", 9) &&
           !ends_with(rel, rlen, "_mp.png", 7);
}

bool register_prewarm_path(const char* rel, size_t rlen, bool from_seed, bool mark_dirty) {
    if (!rel || rlen < 5 || rlen >= kMaxPathLen || g_prewarm_count >= kMaxPrewarmPaths) return false;
    const uint64_t h = fnv1a_str(rel, rlen);
    for (size_t i = 0; i < g_prewarm_count; ++i) {
        if (g_prewarm_hashes[i] == h && std::strcmp(g_prewarm_paths[i], rel) == 0) {
            if (from_seed) g_prewarm_from_seed[i] = 1u;
            return false;
        }
    }
    std::memcpy(g_prewarm_paths[g_prewarm_count], rel, rlen + 1);
    g_prewarm_hashes[g_prewarm_count] = h;
    g_prewarm_from_seed[g_prewarm_count] = from_seed ? 1u : 0u;
    ++g_prewarm_count;
    if (mark_dirty && !from_seed) g_prewarm_dirty = true;
    return true;
}

void load_prewarm_profile() {
    if (g_prewarm_loaded || !g_static_prewarm_enabled) return;
    g_prewarm_loaded = true;
    g_prewarm_count = 0;
    g_prewarm_cursor = 0;
    g_prewarm_queued = 0;
    g_prewarm_done_logged = false;

    static char learned_buf[kMaxLearnedSave][kMaxPathLen]{};
    static size_t learned_lens[kMaxLearnedSave]{};
    size_t learned_n = 0;
    size_t raw_file_lines = 0;

    if (g_files_dir[0] != '\0') {
        char path[640]{};
        const int n = std::snprintf(path, sizeof(path), "%s/akaine_prewarm_v1.txt", g_files_dir);
        if (n > 0 && static_cast<size_t>(n) < sizeof(path)) {
            FILE* f = std::fopen(path, "r");
            if (f) {
                char line[256]{};
                while (std::fgets(line, sizeof(line), f)) {
                    size_t l = std::strlen(line);
                    while (l > 0 && (line[l - 1] == '\n' || line[l - 1] == '\r')) line[--l] = '\0';
                    if (l == 0) continue;
                    ++raw_file_lines;
                    char norm[kMaxPathLen]{};
                    size_t nlen = 0;
                    uint8_t prio = 0;
                    bool persist = false;
                    if (classify_asset_path(line, l, norm, nlen, prio, persist) && persist) {
                        if (learned_n < kMaxLearnedSave) {
                            std::memcpy(learned_buf[learned_n], norm, nlen + 1);
                            learned_lens[learned_n] = nlen;
                            ++learned_n;
                        }
                    }
                }
                std::fclose(f);
            }
        }
    }

    // 1) Active learned full partner sprites first (up to 6)
    size_t partner_first = 0;
    for (size_t i = 0; i < learned_n && partner_first < 6; ++i) {
        if (is_partner_full_sprite(learned_buf[i], learned_lens[i])) {
            if (register_prewarm_path(learned_buf[i], learned_lens[i], false, false)) {
                ++partner_first;
            }
        }
    }

    // 1b) On Tier S (960 MB budget), proactively prewarm heavy Spine/Ember sheets during StartScene
    if (g_mem_tier == 'S') {
        static constexpr const char* kTierSHeavySeeds[2] = {
            "models/char/102u/Amiya_Arcaea.png",
            "startup/1080/cg2s_select.jpg",
        };
        for (const char* hp : kTierSHeavySeeds) {
            register_prewarm_path(hp, std::strlen(hp), true, false);
        }
    }

    // 2) Built-in 100% universal priority-ordered seed (Tier 0 SongSelect/Pack/ALL-Themes -> Tier 1 Gameplay/Result)
    size_t from_seed = 0;
    for (const char* seed : kBuiltinSeedPaths) {
        const size_t slen = std::strlen(seed);
        if (register_prewarm_path(seed, slen, true, false)) {
            ++from_seed;
        }
    }

    // 3) Remaining learned partner icons and extra UI
    size_t learned_extra = 0;
    for (size_t i = 0; i < learned_n; ++i) {
        if (register_prewarm_path(learned_buf[i], learned_lens[i], false, false)) {
            ++learned_extra;
        }
    }

    if (raw_file_lines > partner_first + learned_extra) {
        g_prewarm_dirty = true;
    }

    __android_log_print(ANDROID_LOG_INFO, TAG,
        "Async prewarm profile ready: total=%zu (partners=%zu seed=%zu learned_extra=%zu)",
        g_prewarm_count, partner_first, from_seed, learned_extra);
}

void flush_prewarm_profile_if_dirty() {
    if (!g_prewarm_dirty || !g_static_prewarm_enabled || g_files_dir[0] == '\0') return;
    if (g_frame_count < g_prewarm_last_save_frame + 360ull) return;
    g_prewarm_last_save_frame = g_frame_count;
    g_prewarm_dirty = false;

    char tmp_path[640]{};
    char dst_path[640]{};
    const int n1 = std::snprintf(tmp_path, sizeof(tmp_path), "%s/akaine_prewarm_v1.txt.tmp", g_files_dir);
    const int n2 = std::snprintf(dst_path, sizeof(dst_path), "%s/akaine_prewarm_v1.txt", g_files_dir);
    if (n1 <= 0 || static_cast<size_t>(n1) >= sizeof(tmp_path) ||
        n2 <= 0 || static_cast<size_t>(n2) >= sizeof(dst_path)) {
        return;
    }
    FILE* f = std::fopen(tmp_path, "wb");
    if (!f) return;
    size_t written = 0;
    for (size_t i = 0; i < g_prewarm_count && written < kMaxLearnedSave; ++i) {
        if (g_prewarm_from_seed[i] != 0u) continue;
        std::fputs(g_prewarm_paths[i], f);
        std::fputc('\n', f);
        ++written;
    }
    std::fclose(f);
    std::rename(tmp_path, dst_path);
}

inline void call_get_jacket_path(Addr fn_addr, Addr diff_obj, uint32_t is256, LibcxxString* out_sret) {
    register Addr r_x0 asm("x0") = diff_obj;
    register uint32_t r_w1 asm("w1") = is256;
    register LibcxxString* r_x8 asm("x8") = out_sret;
    register Addr r_fn asm("x9") = fn_addr;
    asm volatile(
        "blr %[fn]\n"
        : "+r"(r_x0), "+r"(r_w1), "+r"(r_x8), [fn] "+r"(r_fn)
        :
        : "x2", "x3", "x4", "x5", "x6", "x7",
          "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "x30",
          "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7",
          "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15",
          "v16", "v17", "v18", "v19", "v20", "v21", "v22", "v23",
          "v24", "v25", "v26", "v27", "v28", "v29", "v30", "v31",
          "cc", "memory");
}

inline void destroy_libcxx_str(Addr base, LibcxxString& s) {
    if ((s.tag & 1u) != 0u && s.ptr != nullptr) {
        reinterpret_cast<FnOperatorDelete>(base + kPltOperatorDelete)(s.ptr);
    }
    std::memset(&s, 0, sizeof(s));
}

inline void assign_libcxx_str(Addr base, Addr dst_addr, const char* cstr) {
    reinterpret_cast<FnStringAssignCstr>(base + kPltStringAssignCstr)(
        reinterpret_cast<LibcxxString*>(dst_addr), cstr ? cstr : "");
}

bool is_asset_file_exist(Addr base, const char* rel) {
    if (!rel || !rel[0]) return false;
    if (!base || !g_file_utils_ok) return true;
    using FnFileUtilsGet = Addr (*)();
    using FnIsFileExist = bool (*)(Addr, const LibcxxString*);
    const Addr fu = reinterpret_cast<FnFileUtilsGet>(base + kFnFileUtilsGetInstance)();
    if (!fu) return true;
    const Addr vt = *reinterpret_cast<const Addr*>(fu);
    if (!vt) return true;
    LibcxxString s{};
    assign_libcxx_str(base, reinterpret_cast<Addr>(&s), rel);
    const bool ok = reinterpret_cast<FnIsFileExist>(*reinterpret_cast<const Addr*>(vt + 0x110))(fu, &s);
    destroy_libcxx_str(base, s);
    return ok;
}

void enqueue_predict_path(const char* p) {
    if (!p) return;
    if (g_predict_head > 0 && g_predict_head == g_predict_tail) {
        g_predict_head = 0;
        g_predict_tail = 0;
    }
    if (g_predict_tail >= kPredictRingCap) return;
    const size_t len = std::strlen(p);
    if (len < 5 || len >= kMaxPathLen) return;
    for (size_t i = g_predict_head; i < g_predict_tail; ++i) {
        if (std::strcmp(g_predict_ring[i], p) == 0) return;
    }
    std::memcpy(g_predict_ring[g_predict_tail], p, len + 1);
    ++g_predict_tail;
}

bool is_valid_bg_id(const char* s, size_t len) {
    if (!s || len == 0 || len > 64) return false;
    for (size_t i = 0; i < len; ++i) {
        const char c = s[i];
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                        (c >= '0' && c <= '9') || c == '_' || c == '-';
        if (!ok) return false;
    }
    return true;
}

void enqueue_bg_from_str(Addr base, Addr str_addr, char (&seen_bgs)[4][65], size_t& seen_cnt) {
    if (!str_addr || seen_cnt >= 4) return;
    const char* ptr = nullptr;
    size_t len = 0;
    if (!read_libcxx_str(str_addr, ptr, len)) return;
    if (!is_valid_bg_id(ptr, len)) return;

    char id[65]{};
    std::memcpy(id, ptr, len);
    id[len] = '\0';
    for (size_t i = 0; i < seen_cnt; ++i) {
        if (std::strcmp(seen_bgs[i], id) == 0) return;
    }
    std::memcpy(seen_bgs[seen_cnt], id, len + 1);
    ++seen_cnt;

    // Match Arcaea's getBgPath (0xbfc650..0xbfc6d8): load img/bg/1080/<id>.jpg if present,
    // only fall back to img/bg/<id>.jpg if missing, and skip nonexistent _clear.png variants.
    char buf[kMaxPathLen]{};
    int n = std::snprintf(buf, sizeof(buf), "img/bg/1080/%s.jpg", id);
    if (n > 0 && static_cast<size_t>(n) < sizeof(buf) && is_asset_file_exist(base, buf)) {
        enqueue_predict_path(buf);
    } else {
        n = std::snprintf(buf, sizeof(buf), "img/bg/%s.jpg", id);
        if (n > 0 && static_cast<size_t>(n) < sizeof(buf) && is_asset_file_exist(base, buf)) {
            enqueue_predict_path(buf);
        }
    }
    n = std::snprintf(buf, sizeof(buf), "img/bg/1080/%s_clear.png", id);
    if (n > 0 && static_cast<size_t>(n) < sizeof(buf) && is_asset_file_exist(base, buf)) {
        enqueue_predict_path(buf);
    }
}

void poll_equipped_partner() {
    if (!g_predictive_enabled || !g_char_mgr_ok || !is_owner()) return;
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (!base) return;
    const Addr mgr = *reinterpret_cast<const Addr*>(base + kGlobalCharMgrSlot);
    if (!mgr) return;
    const Addr settings = *reinterpret_cast<const Addr*>(mgr + 0x78);
    if (!settings) return;
    const Addr model = *reinterpret_cast<const Addr*>(settings + 0x18);
    if (!model) return;
    const Addr eq = *reinterpret_cast<const Addr*>(model + 0x58);
    if (!eq || *reinterpret_cast<const Addr*>(eq) != base + kVtCharacter) return;
    const int32_t cid = *reinterpret_cast<const int32_t*>(eq + 0x0c);
    if (cid < 0 || cid > 255 || cid == g_last_equipped_char_id) return;
    g_last_equipped_char_id = cid;

    if (cid == 102) {
        enqueue_predict_path("models/char/102u/Amiya_Arcaea.png");
        enqueue_predict_path("models/char/102/Amiya_Arcaea.png");
    }

    char buf[kMaxPathLen]{};
    const char* fmts[8] = {
        "char/1080/%du.png",
        "char/1080/%d.png",
        "char/%du_icon.png",
        "char/%d_icon.png",
        "char/%du_mp.png",
        "char/%d_mp.png",
        "char/%du.png",
        "char/%d.png",
    };
    for (const char* fmt : fmts) {
        const int n = std::snprintf(buf, sizeof(buf), fmt, cid);
        if (n > 0 && static_cast<size_t>(n) < sizeof(buf)) {
            enqueue_predict_path(buf);
        }
    }
    __android_log_print(ANDROID_LOG_INFO, TAG, "Equipped partner preload queued: char_id=%d", cid);
}

bool read_song_id(Addr song, char (&out)[65]);
bool is_playable_difficulty(Addr song, uint32_t diff);

void predict_song_assets(Addr song, uint32_t diff) {
    if (!g_predictive_enabled || !is_owner() || !song || diff >= 5u) return;
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (!base) return;
    if (song == g_last_pred_song && diff == g_last_pred_diff) return;
    g_last_pred_song = song;
    g_last_pred_diff = diff;

    // Prioritize latest highlighted song immediately over stale taps
    g_predict_head = 0;
    g_predict_tail = 0;

    Addr d = 0;
    if (*reinterpret_cast<const uint8_t*>(song + 0x250 + diff) != 0) {
        d = *reinterpret_cast<const Addr*>(song + 0x228 + static_cast<size_t>(diff) * 8);
    }

    if (d != 0 && g_jacket_helper_ok) {
        LibcxxString jstr{};
        call_get_jacket_path(base + kFnGetJacketPath, d, 0u, &jstr);
        const char* jptr = nullptr;
        size_t jlen = 0;
        if (read_libcxx_str(reinterpret_cast<Addr>(&jstr), jptr, jlen) && jlen < kMaxPathLen) {
            char jbuf[kMaxPathLen]{};
            std::memcpy(jbuf, jptr, jlen);
            jbuf[jlen] = '\0';
            enqueue_predict_path(jbuf);
        }
        if ((jstr.tag & 1u) != 0u && jstr.ptr != nullptr) {
            reinterpret_cast<FnOperatorDelete>(base + kPltOperatorDelete)(jstr.ptr);
        }
    }

    char sid[65]{};
    read_song_id(song, sid);
    if (std::strcmp(sid, "ember") == 0) {
        enqueue_predict_path("startup/1080/cg2s_select.jpg");
    }

    char seen_bgs[4][65]{};
    size_t seen_cnt = 0;
    if (d != 0) {
        enqueue_bg_from_str(base, d + 0x88, seen_bgs, seen_cnt);
        enqueue_bg_from_str(base, d + 0xa0, seen_bgs, seen_cnt);
    }
    enqueue_bg_from_str(base, song + 0x100, seen_bgs, seen_cnt);
    enqueue_bg_from_str(base, song + 0x118, seen_bgs, seen_cnt);

    __android_log_print(ANDROID_LOG_INFO, TAG,
        "Predictive preload queued: song=%s diff=%u items=%zu",
        sid[0] ? sid : "?", diff, g_predict_tail - g_predict_head);
}

void request_predict_song(Addr song, uint32_t diff) {
    if (!g_predictive_enabled || !is_owner() || !song || diff >= 5u) return;
    if (song == g_cand_pred_song && diff == g_cand_pred_diff) return;
    g_cand_pred_song = song;
    g_cand_pred_diff = diff;
    g_cand_pred_since_ns = monotonic_now_ns();
}

inline void mul_mat4_2d(const float* p, const float* l, float* out16) {
    for (int col = 0; col < 4; ++col) {
        const float l0 = l[col * 4 + 0];
        const float l1 = l[col * 4 + 1];
        const float l2 = l[col * 4 + 2];
        const float l3 = l[col * 4 + 3];
        out16[col * 4 + 0] = p[0] * l0 + p[4] * l1 + p[8] * l2 + p[12] * l3;
        out16[col * 4 + 1] = p[1] * l0 + p[5] * l1 + p[9] * l2 + p[13] * l3;
        out16[col * 4 + 2] = p[2] * l0 + p[6] * l1 + p[10] * l2 + p[14] * l3;
        out16[col * 4 + 3] = p[3] * l0 + p[7] * l1 + p[11] * l2 + p[15] * l3;
    }
}

inline bool is_rect_outside_ortho(const float* m, float w, float h, float margin) {
    if (std::fabs(m[3]) > 1e-4f || std::fabs(m[7]) > 1e-4f ||
        std::fabs(m[11]) > 1e-4f || std::fabs(m[15] - 1.0f) > 1e-4f) {
        return false;
    }
    if (w <= 0.0f || h <= 0.0f) return false;
    const float tx = m[12], ty = m[13];
    const float ax = m[0] * w, ay = m[1] * w;
    const float bx = m[4] * h, by = m[5] * h;
    const float x0 = tx, x1 = tx + ax, x2 = tx + bx, x3 = tx + ax + bx;
    const float y0 = ty, y1 = ty + ay, y2 = ty + by, y3 = ty + ay + by;
    float minx = x0; if (x1 < minx) minx = x1; if (x2 < minx) minx = x2; if (x3 < minx) minx = x3;
    float maxx = x0; if (x1 > maxx) maxx = x1; if (x2 > maxx) maxx = x2; if (x3 > maxx) maxx = x3;
    float miny = y0; if (y1 < miny) miny = y1; if (y2 < miny) miny = y2; if (y3 < miny) miny = y3;
    float maxy = y0; if (y1 > maxy) maxy = y1; if (y2 > maxy) maxy = y2; if (y3 > maxy) maxy = y3;
    return (maxx < -margin) || (minx > g_win_w + margin) || (maxy < -margin) || (miny > g_win_h + margin);
}

inline bool cell_offscreen(Addr node, const float* parent_mat, float margin) {
    if (!node || !parent_mat) return false;
    if (*reinterpret_cast<const uint8_t*>(node + 0x1c1) == 0) return true;
    const float w = *reinterpret_cast<const float*>(node + 0x5c);
    const float h = *reinterpret_cast<const float*>(node + 0x60);
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    const float* local = reinterpret_cast<FnGetLocalMat>(*reinterpret_cast<const Addr*>(vt + 0x3c8))(node);
    if (!local) return false;
    float world[16];
    mul_mat4_2d(parent_mat, local, world);
    return is_rect_outside_ortho(world, w, h, margin);
}

void release_all_tex_pins(bool call_release) {
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (call_release && base) {
        const auto rel_fn = reinterpret_cast<FnRefRelease>(base + kFnRefRelease);
        for (size_t i = 0; i < g_pin_count; ++i) {
            if (g_pins[i].tex) {
                rel_fn(g_pins[i].tex);
            }
        }
    }
    g_pin_count = 0;
    g_pinned_bytes = 0;
    std::memset(g_pin_hash, 0xff, sizeof(g_pin_hash));
}

void maintain_texture_cache_lru(Addr director) {
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (!base || !director) return;
    const Addr tc = *reinterpret_cast<const Addr*>(director + 0xf8);
    if (!tc) return;

    const Addr vt_tex2d = base + kVtTexture2D;
    const auto rel_fn = reinterpret_cast<FnRefRelease>(base + kFnRefRelease);
    const uint32_t gen = ++g_tex_scan_gen;
    if (gen == 0) {
        for (size_t i = 0; i < g_pin_count; ++i) g_pins[i].seen_gen = 0;
        g_tex_scan_gen = 1;
    }
    const uint32_t cur_gen = g_tex_scan_gen;

    Addr node = *reinterpret_cast<const Addr*>(tc + 0x140);
    size_t walked = 0;
    while (node && walked < 6144) {
        ++walked;
        const Addr next = *reinterpret_cast<const Addr*>(node);
        const Addr tex = *reinterpret_cast<const Addr*>(node + 0x28);
        if (tex && *reinterpret_cast<const Addr*>(tex) == vt_tex2d) {
            const uint32_t gl_name = *reinterpret_cast<const uint32_t*>(tex + 0x20);
            const int32_t pw = *reinterpret_cast<const int32_t*>(tex + 0x18);
            const int32_t ph = *reinterpret_cast<const int32_t*>(tex + 0x1c);
            const uint32_t rc = *reinterpret_cast<const uint32_t*>(tex + 8);
            const bool high_tier = (g_mem_tier == 'S' || g_mem_tier == 'A');
            const int32_t max_pin_dim = high_tier ? 8192 : 4096;
            const uint64_t max_pin_bytes = high_tier
                ? (88ull * 1024ull * 1024ull)
                : (36ull * 1024ull * 1024ull);
            if (gl_name != 0 && pw > 0 && ph > 0 && pw <= max_pin_dim && ph <= max_pin_dim && rc >= 1u && rc < 100000u) {
                const uint64_t bytes = static_cast<uint64_t>(pw) * static_cast<uint64_t>(ph) * 4ull;
                if (bytes <= max_pin_bytes) {
                    const size_t idx = find_pin(tex);
                    if (idx < g_pin_count) {
                        g_pins[idx].seen_gen = cur_gen;
                        if (rc > 2u) {
                            g_pins[idx].last_active_frame = g_frame_count;
                        }
                    } else if (g_pin_count < kMaxPinnedTex) {
                        uint8_t prio = 0u;
                        const char* raw_key = nullptr;
                        size_t raw_len = 0;
                        if (read_libcxx_str(node + 0x10, raw_key, raw_len)) {
                            char norm[kMaxPathLen]{};
                            size_t nlen = 0;
                            bool persist = false;
                            if (classify_asset_path(raw_key, raw_len, norm, nlen, prio, persist)) {
                                if (g_static_prewarm_enabled && persist) {
                                    register_prewarm_path(norm, nlen, false, true);
                                }
                            }
                        }
                        *reinterpret_cast<uint32_t*>(tex + 8) = rc + 1u;
                        const size_t new_idx = g_pin_count++;
                        g_pins[new_idx] = {tex, bytes, g_frame_count, cur_gen, prio};
                        insert_pin_hash(tex, new_idx);
                        g_pinned_bytes += bytes;
                    }
                }
            }
        }
        node = next;
    }

    bool table_dirty = false;
    size_t write_i = 0;
    for (size_t i = 0; i < g_pin_count; ++i) {
        if (g_pins[i].seen_gen != cur_gen) {
            if (g_pinned_bytes >= g_pins[i].bytes) g_pinned_bytes -= g_pins[i].bytes;
            else g_pinned_bytes = 0;
            rel_fn(g_pins[i].tex);
            table_dirty = true;
        } else {
            if (write_i != i) g_pins[write_i] = g_pins[i];
            ++write_i;
        }
    }
    g_pin_count = write_i;

    while (g_pinned_bytes > g_tex_budget_bytes && g_pin_count > 0) {
        size_t victim = g_pin_count;
        for (uint8_t pass_prio = 0; pass_prio <= 2u && victim == g_pin_count; ++pass_prio) {
            uint64_t oldest = UINT64_MAX;
            for (size_t i = 0; i < g_pin_count; ++i) {
                if (g_pins[i].priority != pass_prio) continue;
                const uint32_t rc = *reinterpret_cast<const uint32_t*>(g_pins[i].tex + 8);
                if (rc <= 2u && g_pins[i].last_active_frame < oldest) {
                    oldest = g_pins[i].last_active_frame;
                    victim = i;
                }
            }
        }
        if (victim == g_pin_count) {
            // No low-refcount candidate. Releasing our own pin is still safe: cocos and
            // any live sprite hold their own references, so the texture cannot be freed
            // out from under them. Without this fallback the LRU never evicted anything
            // (field logs showed pinned=959 / 824MB with evictions=0) because pinning
            // itself bumps the refcount above the rc<=2 filter.
            uint64_t oldest_any = UINT64_MAX;
            for (size_t i = 0; i < g_pin_count; ++i) {
                if (g_pins[i].last_active_frame < oldest_any) {
                    oldest_any = g_pins[i].last_active_frame;
                    victim = i;
                }
            }
            if (victim == g_pin_count) break;
        }
        const PinnedTex evicted = g_pins[victim];
        g_pins[victim] = g_pins[--g_pin_count];
        if (g_pinned_bytes >= evicted.bytes) g_pinned_bytes -= evicted.bytes;
        else g_pinned_bytes = 0;
        ++g_tex_evictions;
        table_dirty = true;
        rel_fn(evicted.tex);
    }

    if (table_dirty) {
        rebuild_pin_hash();
    }

    const uint64_t mb = g_pinned_bytes / (1024ull * 1024ull);
    if (g_last_logged_mb == 0 || (mb >= g_last_logged_mb + 64ull) || (mb + 64ull <= g_last_logged_mb)) {
        g_last_logged_mb = mb ? mb : 1ull;
        __android_log_print(ANDROID_LOG_INFO, TAG,
            "TextureCache LRU v5: tier=%c pinned=%zu bytes=%lluMB/%lluMB evictions=%llu recorded=%zu predicted=%llu",
            g_mem_tier,
            g_pin_count,
            static_cast<unsigned long long>(mb),
            static_cast<unsigned long long>(g_tex_budget_bytes / (1024ull * 1024ull)),
            static_cast<unsigned long long>(g_tex_evictions),
            g_prewarm_count,
            static_cast<unsigned long long>(g_predict_queued));
    }
}

void ensure_predictive_headroom(Addr base, uint64_t reserve_bytes) {
    if (!base || g_pin_count == 0) return;
    const uint64_t ceiling = (g_tex_budget_bytes > reserve_bytes)
        ? (g_tex_budget_bytes - reserve_bytes)
        : ((g_tex_budget_bytes * 90ull) / 100ull);
    if (g_pinned_bytes <= ceiling) return;

    const auto rel_fn = reinterpret_cast<FnRefRelease>(base + kFnRefRelease);
    bool table_dirty = false;
    while (g_pinned_bytes > ceiling && g_pin_count > 0) {
        size_t victim = g_pin_count;
        for (uint8_t pass_prio = 0; pass_prio <= 1u && victim == g_pin_count; ++pass_prio) {
            uint64_t oldest = UINT64_MAX;
            for (size_t i = 0; i < g_pin_count; ++i) {
                if (g_pins[i].priority != pass_prio) continue;
                const uint32_t rc = *reinterpret_cast<const uint32_t*>(g_pins[i].tex + 8);
                if (rc <= 2u && g_pins[i].last_active_frame < oldest) {
                    oldest = g_pins[i].last_active_frame;
                    victim = i;
                }
            }
        }
        if (victim == g_pin_count) {
            // Same rc<=2 trap as maintain_texture_cache_lru: without a fallback no
            // headroom can ever be created, which is what produced the field log
            // "Async prewarm stopped at 78% budget" while evictions stayed at 0.
            uint64_t oldest_any = UINT64_MAX;
            for (size_t i = 0; i < g_pin_count; ++i) {
                if (g_pins[i].last_active_frame < oldest_any) {
                    oldest_any = g_pins[i].last_active_frame;
                    victim = i;
                }
            }
            if (victim == g_pin_count) break;
        }
        const PinnedTex evicted = g_pins[victim];
        g_pins[victim] = g_pins[--g_pin_count];
        if (g_pinned_bytes >= evicted.bytes) g_pinned_bytes -= evicted.bytes;
        else g_pinned_bytes = 0;
        ++g_tex_evictions;
        table_dirty = true;
        rel_fn(evicted.tex);
    }
    if (table_dirty) {
        rebuild_pin_hash();
    }
}

inline void submit_async_path(Addr base, Addr tc, const char* p) {
    const auto fn_assign = reinterpret_cast<FnStringAssignCstr>(base + kPltStringAssignCstr);
    const auto fn_del = reinterpret_cast<FnOperatorDelete>(base + kPltOperatorDelete);
    const auto fn_async = reinterpret_cast<FnAddImageAsync>(base + kFnAddImageAsync);
    LibcxxString empty_key{};
    EmptyStdFunction48 empty_cb{};
    LibcxxString path_str{};
    fn_assign(&path_str, p);
    fn_async(tc, &path_str, &empty_key, &empty_cb);
    if ((path_str.tag & 1u) != 0u && path_str.ptr != nullptr) {
        fn_del(path_str.ptr);
    }
}

void step_async_prewarm(Addr director) {
    if ((!g_static_prewarm_enabled && !g_predictive_enabled) || g_frame_count < 15ull) return;
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (!base || !director) return;

    if (g_static_prewarm_enabled && !g_prewarm_loaded) {
        load_prewarm_profile();
    }

    const Addr scene = *reinterpret_cast<const Addr*>(director + 0x140);
    if (!scene) return;
    const Addr svt = *reinterpret_cast<const Addr*>(scene);
    // Strict safety gate: ONLY pre-warm, poll memory/partner, or save profile on Start/MainMenu/SongSelect (NEVER GameScene!)
    const bool is_songselect = (svt == base + kVtSongSelectScene);
    const bool safe_scene = is_songselect ||
                            (svt == base + kVtStartScene) ||
                            (svt == base + kVtMainMenuScene);
    if (!safe_scene) return;

    if ((g_frame_count & 127ull) == 0ull) {
        check_memory_pressure();
    }

    flush_prewarm_profile_if_dirty();

    if (g_predictive_enabled && (g_frame_count & 15ull) == 0ull) {
        poll_equipped_partner();
    }

    const int64_t now_ns = monotonic_now_ns();
    const bool scroll_active = is_songselect && (g_last_scroll_active_ns != 0) &&
                               ((now_ns - g_last_scroll_active_ns) < kScrollIdleGateNs);
    const bool scene_settled = (g_lru_scene_enter_ns == 0) ||
                               ((now_ns - g_lru_scene_enter_ns) >= kSceneLruSettleNs);
    const bool prewarm_settled = g_lru_scene_enter_ns != 0 &&
                                 (now_ns - g_lru_scene_enter_ns) >= kPrewarmSceneSettleNs;

    if (g_predictive_enabled && is_songselect && (g_frame_count & 7ull) == 0ull) {
        if (*reinterpret_cast<const uint8_t*>(scene + 0x1c0) == 1u &&
            *reinterpret_cast<const uint8_t*>(scene + 0x1c1) == 1u &&
            *reinterpret_cast<const uint8_t*>(scene + 0x391) == 0u) {
            const Addr access = *reinterpret_cast<const Addr*>(scene + 0x368);
            const Addr state = access ? *reinterpret_cast<const Addr*>(access) : 0;
            const Addr cur_song = state ? *reinterpret_cast<const Addr*>(state + 0x30) : 0;
            const uint32_t cur_diff = state ? *reinterpret_cast<const uint32_t*>(state + 0x28) : 5u;
            if (cur_song && is_playable_difficulty(cur_song, cur_diff)) {
                request_predict_song(cur_song, cur_diff);
            }
        }
    }

    if (g_predictive_enabled && is_songselect && !scroll_active &&
        g_cand_pred_song != 0 && (now_ns - g_cand_pred_since_ns) >= kPredictDebounceNs) {
        if (g_cand_pred_song != g_last_pred_song || g_cand_pred_diff != g_last_pred_diff) {
            predict_song_assets(g_cand_pred_song, g_cand_pred_diff);
        }
    }

    // Scroll-Idle Gate: pause BOTH predictive & static uploads while SongSelect/PackSelect is actively scrolling
    if (scroll_active) {
        return;
    }

    const Addr tc = *reinterpret_cast<const Addr*>(director + 0xf8);
    if (!tc) return;

    uint32_t in_flight = *reinterpret_cast<const uint32_t*>(tc + 0x12c);

    // Priority 1: Equipped Partner & Predictive on-highlight song assets (strictly 1-in-flight -> zero upload burst)
    if (g_predictive_enabled && (g_predict_head < g_predict_tail || g_predict_pending_pin)) {
        if (in_flight != 0u) return;
        const bool finished_pin = g_predict_pending_pin;
        if (g_predict_pending_pin) {
            maintain_texture_cache_lru(director);
            g_predict_pending_pin = false;
        }
        if (g_predict_head < g_predict_tail) {
            const uint64_t reserve = (g_mem_tier == 'S')
                ? (88ull * 1024ull * 1024ull)
                : ((g_mem_tier == 'A') ? (72ull * 1024ull * 1024ull) : (24ull * 1024ull * 1024ull));
            ensure_predictive_headroom(base, reserve);
            if (g_pinned_bytes < g_tex_budget_bytes) {
                for (int tries = 0; tries < 6 && g_predict_head < g_predict_tail; ++tries) {
                    const char* p = g_predict_ring[g_predict_head++];
                    submit_async_path(base, tc, p);
                    if (*reinterpret_cast<const uint32_t*>(tc + 0x12c) != 0u) {
                        ++g_predict_queued;
                        g_predict_pending_pin = true;
                        return;
                    }
                }
            } else {
                g_predict_head = 0;
                g_predict_tail = 0;
            }
        }
        if (g_predict_head >= g_predict_tail) {
            g_predict_head = 0;
            g_predict_tail = 0;
            if (finished_pin) {
                __android_log_print(ANDROID_LOG_INFO, TAG,
                    "Predictive preload ready: predicted=%llu pinned=%zu bytes=%lluMB",
                    static_cast<unsigned long long>(g_predict_queued),
                    g_pin_count,
                    static_cast<unsigned long long>(g_pinned_bytes / (1024ull * 1024ull)));
            }
        }
        return;
    }

    // Priority 2: Static universal UI/Pack/ALL-Themes/Gameplay/Result prewarm (Tier S & Tier A only)
    if (!g_static_prewarm_enabled) return;

    // Defer until the menu has settled, then rate-limit: scene changes (including the
    // boot -> Start -> MainMenu walk) no longer compete with the prewarmer for GL time.
    if (!prewarm_settled) return;
    if (g_prewarm_next_ns != 0 && now_ns < g_prewarm_next_ns) return;
    if (!g_prewarm_start_logged) {
        g_prewarm_start_logged = true;
        __android_log_print(ANDROID_LOG_INFO, TAG,
            "Async prewarm started throttled: total=%zu interval=%lldms (deferred %.1fs after scene settle)",
            g_prewarm_count, static_cast<long long>(kPrewarmMinIntervalNs / 1000000ll),
            static_cast<double>(kPrewarmSceneSettleNs) / 1e9);
    }
    g_prewarm_next_ns = now_ns + kPrewarmMinIntervalNs;

    if (g_prewarm_cursor >= g_prewarm_count) {
        if (!g_prewarm_done_logged && g_prewarm_queued > 0) {
            g_prewarm_done_logged = true;
            __android_log_print(ANDROID_LOG_INFO, TAG,
                "Async prewarm complete: processed=%zu/%zu newly_queued=%zu pinned=%zu bytes=%lluMB",
                g_prewarm_cursor, g_prewarm_count, g_prewarm_queued, g_pin_count,
                static_cast<unsigned long long>(g_pinned_bytes / (1024ull * 1024ull)));
        }
        return;
    }

    if (g_pinned_bytes >= (g_tex_budget_bytes * static_cast<uint64_t>(g_static_stop_pct)) / 100ull) {
        g_prewarm_cursor = g_prewarm_count;
        if (!g_prewarm_done_logged) {
            g_prewarm_done_logged = true;
            __android_log_print(ANDROID_LOG_INFO, TAG,
                "Async prewarm stopped at %u%% budget: queued=%zu pinned=%zu bytes=%lluMB",
                g_static_stop_pct, g_prewarm_queued, g_pin_count,
                static_cast<unsigned long long>(g_pinned_bytes / (1024ull * 1024ull)));
        }
        return;
    }

    const uint32_t max_in_flight = (is_songselect || g_prewarm_cursor < 12u) ? 1u : 2u;
    const int max_new_loads = 1;
    const int max_checks = is_songselect ? 16 : 24;

    if (in_flight >= max_in_flight) return;

    if (g_prewarm_queued > 0 && in_flight == 0u && scene_settled && (g_frame_count & 31ull) != 0ull) {
        maintain_texture_cache_lru(director);
    }

    int new_loads = 0;
    for (int tries = 0; tries < max_checks && g_prewarm_cursor < g_prewarm_count; ++tries) {
        if (new_loads >= max_new_loads || in_flight >= max_in_flight) break;
        const char* p = g_prewarm_paths[g_prewarm_cursor++];
        const uint32_t before = *reinterpret_cast<const uint32_t*>(tc + 0x12c);
        submit_async_path(base, tc, p);
        const uint32_t after = *reinterpret_cast<const uint32_t*>(tc + 0x12c);
        if (after > before) {
            ++g_prewarm_queued;
            ++new_loads;
            in_flight = after;
        }
    }
}

bool read_song_id(Addr song, char (&out)[65]) {
    out[0] = '\0';
    if (!song) return false;
    const uint8_t tag = *reinterpret_cast<const uint8_t*>(song);
    const bool is_long = (tag & 1u) != 0u;
    const size_t len = is_long ? *reinterpret_cast<const size_t*>(song + 8)
                               : static_cast<size_t>(tag >> 1);
    const char* data = is_long ? *reinterpret_cast<const char* const*>(song + 16)
                               : reinterpret_cast<const char*>(song + 1);
    if (!len || len > 64 || !data || data[len] != '\0') return false;
    for (size_t i = 0; i < len; ++i) {
        const char c = data[i];
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                        (c >= '0' && c <= '9') || c == '_' || c == '-';
        if (!ok) return false;
    }
    std::memcpy(out, data, len + 1);
    return true;
}

bool is_playable_difficulty(Addr song, uint32_t diff) {
    if (!song || diff >= 5u) return false;
    if (*reinterpret_cast<const uint8_t*>(song + 0x250 + diff) == 0) return false;
    const Addr d = *reinterpret_cast<const Addr*>(song + 0x228 + static_cast<size_t>(diff) * 8);
    if (!d) return false;
    const int32_t rating = *reinterpret_cast<const int32_t*>(d + 0x110);
    const uint32_t rclass = *reinterpret_cast<const uint32_t*>(d + 0x124);
    return rating > 0 && rclass == diff;
}

int find_fallback_difficulty(Addr song, uint32_t requested) {
    static constexpr uint32_t kOrderHigh[5] = {3u, 2u, 4u, 1u, 0u};
    static constexpr uint32_t kOrderLow[5] = {2u, 3u, 1u, 0u, 4u};
    const uint32_t* order = (requested >= 2u) ? kOrderHigh : kOrderLow;
    for (int i = 0; i < 5; ++i) {
        if (is_playable_difficulty(song, order[i])) {
            return static_cast<int>(order[i]);
        }
    }
    return -1;
}

void play_error_sfx() {
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (!base) return;
    const Addr ctx_slot = *reinterpret_cast<const Addr*>(base + kGlobalContextSlot);
    if (!ctx_slot) return;
    const Addr ctx = *reinterpret_cast<const Addr*>(ctx_slot);
    if (!ctx) return;
    const Addr sound_mgr = *reinterpret_cast<const Addr*>(ctx + 0x10);
    if (!sound_mgr) return;
    reinterpret_cast<FnPlaySfx>(base + kFnPlaySfx)(sound_mgr, 0x190u, 0u, 0u);
}

bool check_aff_fd_is_stub_or_corrupt(int fd) {
    struct stat st{};
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) return true;
    if (st.st_size < 48) return true;
    uint8_t hdr[96]{};
    const ssize_t n = pread(fd, hdr, sizeof(hdr), 0);
    if (n < 48) return true;
    if (std::memcmp(hdr, "AKFC", 4) == 0) {
        if (st.st_size < 96 || n < 96) return true;
        uint16_t header_size = 0;
        uint64_t pt_size = 0;
        uint16_t wk_size = 0;
        std::memcpy(&header_size, hdr + 6, sizeof(header_size));
        std::memcpy(&pt_size, hdr + 12, sizeof(pt_size));
        std::memcpy(&wk_size, hdr + 20, sizeof(wk_size));
        const uint8_t nonce_sz = hdr[22];
        const uint8_t tag_sz = hdr[23];
        if (header_size != 96u || pt_size < 48ull) return true;
        const uint64_t expected = 96ull + static_cast<uint64_t>(wk_size) +
                                  static_cast<uint64_t>(nonce_sz) + pt_size +
                                  static_cast<uint64_t>(tag_sz);
        if (expected < pt_size || static_cast<uint64_t>(st.st_size) < expected) return true;
    }
    return false;
}

bool is_local_chart_stub_or_missing(Addr song, uint32_t diff) {
    if (g_files_dir[0] == '\0' || diff >= 5u) return false;
    char sid[65]{};
    if (!read_song_id(song, sid)) return false;

    char path[640]{};
    int len = std::snprintf(path, sizeof(path), "%s/dl/%s_%u", g_files_dir, sid, diff);
    if (len > 0 && static_cast<size_t>(len) < sizeof(path)) {
        const int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd >= 0) {
            const bool bad = check_aff_fd_is_stub_or_corrupt(fd);
            close(fd);
            return bad;
        }
    }

    len = std::snprintf(path, sizeof(path), "%s/cb/active/songs/%s/%u.aff", g_files_dir, sid, diff);
    if (len > 0 && static_cast<size_t>(len) < sizeof(path)) {
        const int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd >= 0) {
            const bool bad = check_aff_fd_is_stub_or_corrupt(fd);
            close(fd);
            return bad;
        }
    }

    const uint8_t remote_dl = *reinterpret_cast<const uint8_t*>(song + 0x160);
    if (remote_dl != 0) {
        const Addr base = g_base.load(std::memory_order_relaxed);
        const bool needs_dl = reinterpret_cast<FnNeedsDownload>(base + kFnNeedsDownload)(song, diff);
        if (!needs_dl) {
            return true;
        }
    }
    return false;
}

inline void node_set_scale(Addr node, float s) {
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    reinterpret_cast<void (*)(Addr, float)>(*reinterpret_cast<const Addr*>(vt + 0x80))(node, s);
}

inline void node_set_scale_xy(Addr node, float sx, float sy) {
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    reinterpret_cast<void (*)(Addr, float, float)>(*reinterpret_cast<const Addr*>(vt + 0x90))(node, sx, sy);
}

inline void node_set_position(Addr node, float x, float y) {
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    const Vec2 p{x, y};
    reinterpret_cast<void (*)(Addr, const Vec2*)>(*reinterpret_cast<const Addr*>(vt + 0x98))(node, &p);
}

inline void node_set_anchor(Addr node, float x, float y) {
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    const Vec2 a{x, y};
    reinterpret_cast<void (*)(Addr, const Vec2*)>(*reinterpret_cast<const Addr*>(vt + 0x128))(node, &a);
}

inline void node_set_content_size(Addr node, float w, float h) {
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    const Size s{w, h};
    reinterpret_cast<void (*)(Addr, const Size*)>(*reinterpret_cast<const Addr*>(vt + 0x140))(node, &s);
}

inline void node_set_visible(Addr node, bool v) {
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    reinterpret_cast<void (*)(Addr, bool)>(*reinterpret_cast<const Addr*>(vt + 0x150))(node, v);
}

inline void node_add_child_z(Addr parent, Addr child, int32_t z) {
    const Addr vt = *reinterpret_cast<const Addr*>(parent);
    reinterpret_cast<void (*)(Addr, Addr, int32_t)>(*reinterpret_cast<const Addr*>(vt + 0x1f0))(parent, child, z);
}

inline void node_set_opacity(Addr node, uint8_t op) {
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    reinterpret_cast<void (*)(Addr, uint8_t)>(*reinterpret_cast<const Addr*>(vt + 0x470))(node, op);
}

inline void node_set_cascade_opacity(Addr node, bool en) {
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    reinterpret_cast<void (*)(Addr, bool)>(*reinterpret_cast<const Addr*>(vt + 0x488))(node, en);
}

inline void node_set_color(Addr node, uint8_t r, uint8_t g, uint8_t b) {
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    const Color3B c{r, g, b};
    reinterpret_cast<void (*)(Addr, const Color3B*)>(*reinterpret_cast<const Addr*>(vt + 0x4a0))(node, &c);
}

inline void label_set_cstr(Addr base, Addr label, const char* text) {
    LibcxxString s{};
    assign_libcxx_str(base, reinterpret_cast<Addr>(&s), text);
    reinterpret_cast<FnLabelSetString>(base + kFnLabelSetString)(label, &s);
    destroy_libcxx_str(base, s);
}

inline void uitext_set_cstr(Addr base, Addr text_node, const char* text) {
    LibcxxString s{};
    assign_libcxx_str(base, reinterpret_cast<Addr>(&s), text);
    reinterpret_cast<FnLabelSetString>(base + kFnUiTextSetString)(text_node, &s);
    destroy_libcxx_str(base, s);
}

inline Addr create_scale9(Addr base, const char* path,
                          float tex_w, float tex_h,
                          float cap_x, float cap_y, float cap_w, float cap_h,
                          float pre_w, float pre_h, float scale) {
    const Addr s9 = reinterpret_cast<FnScale9Create>(base + kFnScale9Create)();
    if (!s9) return 0;
    LibcxxString f{};
    assign_libcxx_str(base, reinterpret_cast<Addr>(&f), path);
    const Rect full{0.0f, 0.0f, tex_w, tex_h};
    const Rect cap{cap_x, cap_y, cap_w, cap_h};
    const Addr vt = *reinterpret_cast<const Addr*>(s9);
    const bool ok = reinterpret_cast<FnScale9InitWithFile>(
        *reinterpret_cast<const Addr*>(vt + 0x508))(s9, &f, &full, &cap);
    destroy_libcxx_str(base, f);
    if (!ok) return 0;
    node_set_content_size(s9, pre_w, pre_h);
    node_set_anchor(s9, 0.0f, 0.0f);
    node_set_scale(s9, scale);
    node_set_position(s9, 0.0f, 0.0f);
    node_set_cascade_opacity(s9, true);
    return s9;
}

inline Addr create_ttf_label(Addr base, const char* text, const char* font_file,
                             float font_size,
                             uint8_t r, uint8_t g, uint8_t b) {
    LibcxxString s{};
    LibcxxString f{};
    assign_libcxx_str(base, reinterpret_cast<Addr>(&s), text);
    assign_libcxx_str(base, reinterpret_cast<Addr>(&f), font_file);
    const Addr lbl = reinterpret_cast<FnLabelCreateWithTTF>(base + kFnLabelCreateWithTTF)(&s, &f, font_size);
    destroy_libcxx_str(base, f);
    destroy_libcxx_str(base, s);
    if (!lbl) return 0;
    node_set_color(lbl, r, g, b);
    return lbl;
}

inline Addr create_sys_label(Addr base, const char* text, float font_size, float max_w,
                             uint8_t r, uint8_t g, uint8_t b) {
    const Addr lbl = reinterpret_cast<FnLabelCreate>(base + kFnLabelCreate)();
    if (!lbl) return 0;
    LibcxxString font{};
    assign_libcxx_str(base, reinterpret_cast<Addr>(&font), "sans-serif-medium");
    reinterpret_cast<FnLabelSetSystemFontName>(base + kFnLabelSetSystemFontName)(lbl, &font);
    destroy_libcxx_str(base, font);
    reinterpret_cast<FnLabelSetSystemFontSize>(base + kFnLabelSetSystemFontSize)(lbl, font_size);
    if (max_w > 0.0f) {
        reinterpret_cast<FnLabelSetMaxLineWidth>(base + kFnLabelSetMaxLineWidth)(lbl, max_w);
    }
    node_set_color(lbl, r, g, b);
    label_set_cstr(base, lbl, text);
    return lbl;
}

inline Vec2 call_touch_get_location(Addr fn_addr, Addr touch_obj) {
    Vec2 out{0.0f, 0.0f};
    register Addr r_x0 asm("x0") = touch_obj;
    register Vec2* r_x8 asm("x8") = &out;
    register Addr r_fn asm("x9") = fn_addr;
    asm volatile(
        "blr %[fn]\n"
        : "+r"(r_x0), "+r"(r_x8), [fn] "+r"(r_fn)
        :
        : "x1", "x2", "x3", "x4", "x5", "x6", "x7",
          "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "x30",
          "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7",
          "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15",
          "v16", "v17", "v18", "v19", "v20", "v21", "v22", "v23",
          "v24", "v25", "v26", "v27", "v28", "v29", "v30", "v31",
          "cc", "memory");
    return out;
}

// ---------- April Fools Mode (Huong 1, English Native 11DialogLayer) ----------

void enqueue_af_jackets() {
    if (!g_predictive_enabled) return;
    char buf[kMaxPathLen]{};
    for (size_t i = 0; i < kAfCount; ++i) {
        const int n = std::snprintf(buf, sizeof(buf), "songs/%s/1080_base.jpg", kAfEntries[i].af_id);
        if (n > 0 && static_cast<size_t>(n) < sizeof(buf)) {
            enqueue_predict_path(buf);
        }
    }
}

bool read_april_fools_pref() {
    if (!g_april_fools_loaded) {
        const Addr base = g_base.load(std::memory_order_relaxed);
        if (base && is_owner()) {
            const Addr ud = reinterpret_cast<FnUserDefaultGetInstance>(base + kFnUserDefaultGetInstance)();
            if (ud) {
                const bool val = reinterpret_cast<FnUserDefaultGetBool>(base + kFnUserDefaultGetBool)(
                    ud, "AkaineAprilFools", false);
                g_april_fools_enabled.store(val, std::memory_order_release);
                g_april_fools_loaded = true;
            }
        }
    }
    return g_april_fools_enabled.load(std::memory_order_acquire);
}

// 11-slot libc++ std::__ndk1::__function::__func vtable helpers (shared by DialogLayer & Chat touch callbacks)
struct ChatTouchCb {
    Addr vtable = 0;
    uint64_t tag = 0;
};
struct InlineStdFunction48 {
    ChatTouchCb inline_cb{};
    uint64_t pad[2]{};
    ChatTouchCb* f_ptr = nullptr;
    uint64_t end_pad = 0;
};
static_assert(sizeof(InlineStdFunction48) == 48, "InlineStdFunction48 must be 48 bytes");

void chat_cb_destroy(ChatTouchCb*) {}
void chat_cb_delete(ChatTouchCb* self) {
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (base && self) reinterpret_cast<FnOperatorDelete>(base + kPltOperatorDelete)(self);
}
ChatTouchCb* chat_cb_clone(const ChatTouchCb* self) {
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (!base) return nullptr;
    auto* copy = static_cast<ChatTouchCb*>(reinterpret_cast<FnOperatorNew>(base + kPltOperatorNew)(sizeof(ChatTouchCb)));
    if (copy) std::memcpy(copy, self, sizeof(ChatTouchCb));
    return copy;
}
void chat_cb_clone_into(const ChatTouchCb* self, ChatTouchCb* dst) {
    if (dst) std::memcpy(dst, self, sizeof(ChatTouchCb));
}
Addr chat_cb_target(ChatTouchCb*, Addr) { return 0; }
Addr chat_cb_type(ChatTouchCb*) { return g_base.load(std::memory_order_relaxed) + kTypeInfoVoid; }

Addr g_af_dlg_vt[11]{};
bool g_af_dlg_vt_init = false;

void af_dlg_cb_invoke(ChatTouchCb*, Addr const* dlg_ptr) {
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (base && dlg_ptr && *dlg_ptr) {
        reinterpret_cast<void (*)(Addr)>(base + kFnDialogLayerClose)(*dlg_ptr);
    }
}

void init_af_dlg_vtable(Addr base) {
    if (g_af_dlg_vt_init) return;
    g_af_dlg_vt[0] = 0;
    g_af_dlg_vt[1] = base + kTypeInfoVoid;
    g_af_dlg_vt[2] = reinterpret_cast<Addr>(&chat_cb_destroy);
    g_af_dlg_vt[3] = reinterpret_cast<Addr>(&chat_cb_delete);
    g_af_dlg_vt[4] = reinterpret_cast<Addr>(&chat_cb_clone);
    g_af_dlg_vt[5] = reinterpret_cast<Addr>(&chat_cb_clone_into);
    g_af_dlg_vt[6] = reinterpret_cast<Addr>(&chat_cb_destroy);
    g_af_dlg_vt[7] = reinterpret_cast<Addr>(&chat_cb_delete);
    g_af_dlg_vt[8] = reinterpret_cast<Addr>(&af_dlg_cb_invoke);
    g_af_dlg_vt[9] = reinterpret_cast<Addr>(&chat_cb_target);
    g_af_dlg_vt[10] = reinterpret_cast<Addr>(&chat_cb_type);
    g_af_dlg_vt_init = true;
}

void show_april_fools_dialog(Addr base) {
    if (!base || !is_owner()) return;
    const Addr director = reinterpret_cast<FnDirectorGetInstance>(base + kFnDirectorGetInstance)();
    if (!director) return;
    const Addr scene = *reinterpret_cast<const Addr*>(director + 0x140);
    if (!scene) return;

    const Addr content = reinterpret_cast<FnNodeCreate>(base + kFnNodeCreate)();
    if (!content) return;
    node_set_cascade_opacity(content, true);
    node_set_content_size(content, 720.0f, 450.0f);

    static constexpr const char* kAfEnglishBody =
        "April Fools Mode is now enabled!\n"
        "Select any supported track in Music Play to jump straight\n"
        "into its April Fools chart (unranked):\n\n"
        "2018  Ignotus  ->  Ignotus Afterburn\n"
        "2019  Red and Blue  ->  Red and Blue and Green\n"
        "2020  Singularity  ->  Singularity VVVIP\n"
        "2021  dropdead  ->  overdead.\n"
        "2022  Malicious Mischance  ->  Mistempered Malignance\n"
        "2023  #1f1e33  ->  0xe0e1ccull\n"
        "2024  HIVEMIND  ->  HIVEMIND INTERLINKED\n"
        "2025  Live Fast Die Young  ->  Live Faster Die Younger\n"
        "2026  UNKNOWN LEVELS  ->  UNUSED LEVELS\n\n"
        "Have fun playing!";

    const Addr lbl = create_sys_label(base, kAfEnglishBody, 19.0f, 660.0f, 46u, 38u, 60u);
    if (lbl) {
        node_set_anchor(lbl, 0.5f, 0.5f);
        node_set_position(lbl, 360.0f, 225.0f);
        node_add_child_z(content, lbl, 1);
    }

    LibcxxString title{}, btn1{}, btn2{};
    init_af_dlg_vtable(base);
    InlineStdFunction48 cb1{}, cb2{};
    cb1.inline_cb = {reinterpret_cast<Addr>(g_af_dlg_vt + 2), 1ull};
    cb1.f_ptr = &cb1.inline_cb;
    cb2.inline_cb = {reinterpret_cast<Addr>(g_af_dlg_vt + 2), 2ull};
    cb2.f_ptr = &cb2.inline_cb;
    assign_libcxx_str(base, reinterpret_cast<Addr>(&title), "April Fools Mode");
    assign_libcxx_str(base, reinterpret_cast<Addr>(&btn1), "Have Fun!");
    assign_libcxx_str(base, reinterpret_cast<Addr>(&btn2), "");

    const Addr dialog = reinterpret_cast<FnDialogLayerCreate>(base + kFnDialogLayerCreate)(
        &title, content, 450, &btn1, &btn2, &cb1, &cb2);

    destroy_libcxx_str(base, title);
    destroy_libcxx_str(base, btn1);
    destroy_libcxx_str(base, btn2);

    if (dialog) {
        constexpr int32_t kAfDialogZ = 0x7ffffffa;
        node_add_child_z(scene, dialog, kAfDialogZ);
        const Addr dvt = *reinterpret_cast<const Addr*>(dialog);
        reinterpret_cast<void (*)(Addr)>(*reinterpret_cast<const Addr*>(dvt + 0x628))(dialog);
        __android_log_print(ANDROID_LOG_INFO, TAG, "Opened English April Fools DialogLayer (z=%d)", kAfDialogZ);
    }
}

// ---- in-game announcement dialog ------------------------------------------------
// Feed: GET <api origin>/notice/me -> {"success":true,"data":{"ver":N,"title":..,"body":..}}
// (server/server/notice.py). Java fetches it through the existing HttpURLConnection
// helper and hands it over via AkainePerf73.nativeSetNotice; the dialog itself is the
// stock DialogLayer - a centred modal with two buttons - built exactly like the April
// Fools notice above, so no new symbol has to be located.
//
// Button 1 = "\u672c\u6b21\u5173\u95ed" (close this time), button 2 =
// "\u4e0d\u518d\u663e\u793a" (don't show again). Dismissal stores the notice version in
// the files dir, because only UserDefault::getBool/setBool are pinned and a version is
// not a boolean. Republishing bumps ver on the server, so a dismissed player sees it
// again.
char g_notice_title[192] = {};
char g_notice_body[1536] = {};
std::atomic<int32_t> g_notice_ver{0};
std::atomic<bool> g_notice_pending{false};
int32_t g_notice_shown_ver = -1;

constexpr char kNoticeDismissFile[] = "akaine_notice_dismissed.txt";

int32_t read_notice_dismissed_ver() {
    if (!g_files_dir[0]) return -1;
    char path[704];
    std::snprintf(path, sizeof(path), "%s/%s", g_files_dir, kNoticeDismissFile);
    FILE* f = std::fopen(path, "rb");
    if (!f) return -1;
    int ver = -1;
    if (std::fscanf(f, "%d", &ver) != 1) ver = -1;
    std::fclose(f);
    return ver;
}

void write_notice_dismissed_ver(int32_t ver) {
    if (!g_files_dir[0]) return;
    char path[704];
    std::snprintf(path, sizeof(path), "%s/%s", g_files_dir, kNoticeDismissFile);
    FILE* f = std::fopen(path, "wb");
    if (!f) return;
    std::fprintf(f, "%d", ver);
    std::fclose(f);
}

Addr g_notice_dlg_vt[11]{};
bool g_notice_dlg_vt_init = false;

void notice_dlg_cb_invoke(ChatTouchCb* self, Addr const* dlg_ptr) {
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (self && self->tag == 2ull) {
        write_notice_dismissed_ver(g_notice_ver.load(std::memory_order_relaxed));
        __android_log_print(ANDROID_LOG_INFO, TAG, "Notice dismissed forever ver=%d",
                            g_notice_ver.load(std::memory_order_relaxed));
    }
    if (base && dlg_ptr && *dlg_ptr) {
        reinterpret_cast<void (*)(Addr)>(base + kFnDialogLayerClose)(*dlg_ptr);
    }
}

void init_notice_dlg_vtable(Addr base) {
    if (g_notice_dlg_vt_init) return;
    g_notice_dlg_vt[0] = 0;
    g_notice_dlg_vt[1] = base + kTypeInfoVoid;
    g_notice_dlg_vt[2] = reinterpret_cast<Addr>(&chat_cb_destroy);
    g_notice_dlg_vt[3] = reinterpret_cast<Addr>(&chat_cb_delete);
    g_notice_dlg_vt[4] = reinterpret_cast<Addr>(&chat_cb_clone);
    g_notice_dlg_vt[5] = reinterpret_cast<Addr>(&chat_cb_clone_into);
    g_notice_dlg_vt[6] = reinterpret_cast<Addr>(&chat_cb_destroy);
    g_notice_dlg_vt[7] = reinterpret_cast<Addr>(&chat_cb_delete);
    g_notice_dlg_vt[8] = reinterpret_cast<Addr>(&notice_dlg_cb_invoke);
    g_notice_dlg_vt[9] = reinterpret_cast<Addr>(&chat_cb_target);
    g_notice_dlg_vt[10] = reinterpret_cast<Addr>(&chat_cb_type);
    g_notice_dlg_vt_init = true;
}

void show_notice_dialog(Addr base) {
    if (!base || !is_owner()) return;
    const int32_t ver = g_notice_ver.load(std::memory_order_relaxed);
    if (ver <= 0 || !g_notice_body[0]) return;
    if (read_notice_dismissed_ver() >= ver) return;   // player chose "do not show again"
    if (g_notice_shown_ver == ver) return;            // once per session

    const Addr director = reinterpret_cast<FnDirectorGetInstance>(base + kFnDirectorGetInstance)();
    if (!director) return;
    const Addr scene = *reinterpret_cast<const Addr*>(director + 0x140);
    if (!scene) return;

    const Addr content = reinterpret_cast<FnNodeCreate>(base + kFnNodeCreate)();
    if (!content) return;
    node_set_cascade_opacity(content, true);
    node_set_content_size(content, 720.0f, 450.0f);

    const Addr lbl = create_sys_label(base, g_notice_body, 19.0f, 660.0f, 46u, 38u, 60u);
    if (lbl) {
        node_set_anchor(lbl, 0.5f, 0.5f);
        node_set_position(lbl, 360.0f, 225.0f);
        node_add_child_z(content, lbl, 1);
    }

    LibcxxString title{}, btn1{}, btn2{};
    init_notice_dlg_vtable(base);
    InlineStdFunction48 cb1{}, cb2{};
    cb1.inline_cb = {reinterpret_cast<Addr>(g_notice_dlg_vt + 2), 1ull};
    cb1.f_ptr = &cb1.inline_cb;
    cb2.inline_cb = {reinterpret_cast<Addr>(g_notice_dlg_vt + 2), 2ull};
    cb2.f_ptr = &cb2.inline_cb;
    assign_libcxx_str(base, reinterpret_cast<Addr>(&title),
                      g_notice_title[0] ? g_notice_title : "\xe5\x85\xac\xe5\x91\x8a");
    assign_libcxx_str(base, reinterpret_cast<Addr>(&btn1),
                      "\xe6\x9c\xac\xe6\xac\xa1\xe5\x85\xb3\xe9\x97\xad");
    assign_libcxx_str(base, reinterpret_cast<Addr>(&btn2),
                      "\xe4\xb8\x8d\xe5\x86\x8d\xe6\x98\xbe\xe7\xa4\xba");

    const Addr dialog = reinterpret_cast<FnDialogLayerCreate>(base + kFnDialogLayerCreate)(
        &title, content, 450, &btn1, &btn2, &cb1, &cb2);

    destroy_libcxx_str(base, title);
    destroy_libcxx_str(base, btn1);
    destroy_libcxx_str(base, btn2);

    if (dialog) {
        node_add_child_z(scene, dialog, 0x7ffffff9);
        const Addr dvt = *reinterpret_cast<const Addr*>(dialog);
        reinterpret_cast<void (*)(Addr)>(*reinterpret_cast<const Addr*>(dvt + 0x628))(dialog);
        g_notice_shown_ver = ver;
        __android_log_print(ANDROID_LOG_INFO, TAG, "Notice dialog shown ver=%d", ver);
    }
}

void set_april_fools_pref(bool enabled, bool show_dialog) {
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (!base || !is_owner()) return;
    const bool prev = read_april_fools_pref();
    const Addr ud = reinterpret_cast<FnUserDefaultGetInstance>(base + kFnUserDefaultGetInstance)();
    if (ud) {
        reinterpret_cast<FnUserDefaultSetBool>(base + kFnUserDefaultSetBool)(ud, "AkaineAprilFools", enabled);
    }
    g_april_fools_enabled.store(enabled, std::memory_order_release);
    g_april_fools_loaded = true;
    __android_log_print(ANDROID_LOG_INFO, TAG, "April Fools Mode -> %s (prev=%d)", enabled ? "ENABLED" : "DISABLED", prev ? 1 : 0);
    if (enabled && !prev) {
        enqueue_af_jackets();
        if (show_dialog) {
            show_april_fools_dialog(base);
        }
    }
}

uint32_t hook_aprilFoolsGet(Addr) {
    return read_april_fools_pref() ? 1u : 0u;
}

void hook_aprilFoolsSet(Addr, const int32_t* new_val_ptr, Addr) {
    const bool enabled = (new_val_ptr && *new_val_ptr != 0);
    set_april_fools_pref(enabled, true);
}

int find_af_parent(const char* song_id) {
    if (!song_id || song_id[0] == '\0') return -1;
    for (size_t i = 0; i < kAfCount; ++i) {
        if (std::strcmp(kAfEntries[i].parent_id, song_id) == 0) {
            return static_cast<int>(i);
        }
    }
    return -1;
}

bool is_linkplay_active(Addr base, Addr* out_mp = nullptr) {
    if (out_mp) *out_mp = 0;
    if (!base) return false;
    const Addr ctx_slot = *reinterpret_cast<const Addr*>(base + kGlobalContextSlot);
    if (!ctx_slot) return false;
    const Addr ctx = *reinterpret_cast<const Addr*>(ctx_slot);
    if (!ctx) return false;
    const Addr mp = *reinterpret_cast<const Addr*>(ctx + 0xb0);
    if (out_mp) *out_mp = mp;
    if (!mp) return false;
    const uint8_t in_room = *reinterpret_cast<const uint8_t*>(mp + 0x08);
    return in_room != 0u;
}

struct SongMapPair {
    LibcxxString key{};
    Addr song = 0;
};
static_assert(sizeof(SongMapPair) == 32, "SongMapPair must be 32 bytes");

Addr get_or_create_af_song(Addr base, size_t idx, Addr parent_song) {
    if (!base || idx >= kAfCount) return 0;
    const Addr ctx_slot = *reinterpret_cast<const Addr*>(base + kGlobalContextSlot);
    const Addr ctx = ctx_slot ? *reinterpret_cast<const Addr*>(ctx_slot) : 0;
    const Addr song_repo = ctx ? *reinterpret_cast<const Addr*>(ctx + 0x20) : 0;
    if (!song_repo) return 0;

    Addr af = g_af_songs[idx];
    if (af == 0) {
        af = reinterpret_cast<FnSongFactory>(base + kFnSongFactory)(song_repo, 1u);
        if (!af) return 0;

        const AfEntry& e = kAfEntries[idx];
        assign_libcxx_str(base, af + 0x00, e.af_id);

        const Addr tnode = *reinterpret_cast<const Addr*>(af + 0x20);
        if (tnode && tnode != af + 0x28) {
            assign_libcxx_str(base, tnode + 0x38, e.title);
        }
        const Addr anode = *reinterpret_cast<const Addr*>(af + 0xb8);
        if (anode && anode != af + 0xc0) {
            assign_libcxx_str(base, anode + 0x38, e.artist);
        }

        const Addr d = (*reinterpret_cast<const uint8_t*>(af + 0x250 + 1) != 0u)
            ? *reinterpret_cast<const Addr*>(af + 0x228 + 1 * 8)
            : 0;
        for (size_t k = 0; k < 5; ++k) {
            *reinterpret_cast<Addr*>(af + 0x228 + k * 8) = 0;
            *reinterpret_cast<uint8_t*>(af + 0x250 + k) = 0u;
        }
        if (d) {
            *reinterpret_cast<Addr*>(d + 0x00) = 0;        // Difficulty::unlock_requirements = nullptr (SongFactory)
            assign_libcxx_str(base, d + 0x20, e.artist);
            assign_libcxx_str(base, d + 0x38, "");
            assign_libcxx_str(base, d + 0x58, e.charter);
            assign_libcxx_str(base, d + 0x70, "lowiro");
            assign_libcxx_str(base, d + 0x88, e.bg);
            assign_libcxx_str(base, d + 0xb8, e.af_id);   // Difficulty::song_id (0xca61cc)
            *reinterpret_cast<int32_t*>(d + 0x110) = 0;   // FTR ?
            *reinterpret_cast<int32_t*>(d + 0x124) = 2;   // ratingClass = 2 (FTR)
            *reinterpret_cast<Addr*>(af + 0x228 + 2 * 8) = d;
            *reinterpret_cast<uint8_t*>(af + 0x250 + 2) = 1u;
        }

        assign_libcxx_str(base, af + 0x100, "base");
        assign_libcxx_str(base, af + 0x118, e.bg);
        *reinterpret_cast<uint8_t*>(af + 0x160) = 0u;  // remote_dl = false
        *reinterpret_cast<uint8_t*>(af + 0x1c0) = 0u;  // is_dl = false (resolves songs/<af_id>/)
        *reinterpret_cast<int32_t*>(af + 0x164) = e.preview_start;
        *reinterpret_cast<int32_t*>(af + 0x168) = e.preview_end;
        assign_libcxx_str(base, af + 0x170, e.bpm);
        *reinterpret_cast<float*>(af + 0x188) = e.base_bpm;
        *reinterpret_cast<int32_t*>(af + 0x1b0) = e.side;

        g_af_songs[idx] = af;
    }

    const bool map_pins_ok =
        (*reinterpret_cast<const uint32_t*>(base + kFnSongMgrGetById + 0x10) == kPinSongMgrGet0) &&
        (*reinterpret_cast<const uint32_t*>(base + kFnSongMgrGetById + 0x24) == kPinSongMgrGet1) &&
        (*reinterpret_cast<const uint32_t*>(base + kFnSongMapEmplace) == kPinSongMapEmp0) &&
        (*reinterpret_cast<const uint32_t*>(base + kFnSongMapEmplace + 0x64) == kPinSongMapEmp1);
    if (!map_pins_ok) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "SongManager map pin mismatch; aborting AF intercept");
        return 0;
    }
    using FnGetSongById = Addr (*)(Addr, const LibcxxString*);
    using FnEmplaceSong = void (*)(Addr, const LibcxxString*, SongMapPair*);
    const char* af_id = kAfEntries[idx].af_id;
    LibcxxString probe{};
    assign_libcxx_str(base, reinterpret_cast<Addr>(&probe), af_id);
    const Addr existing = reinterpret_cast<FnGetSongById>(base + kFnSongMgrGetById)(song_repo, &probe);
    destroy_libcxx_str(base, probe);
    if (existing != af) {
        SongMapPair pair{};
        assign_libcxx_str(base, reinterpret_cast<Addr>(&pair.key), af_id);
        pair.song = af;
        reinterpret_cast<FnEmplaceSong>(base + kFnSongMapEmplace)(song_repo + 0x18, &pair.key, &pair);
        destroy_libcxx_str(base, pair.key);
    }

    // Inherit unlocked Pack* (+0x190) and idx (+0x18) from the selected parent song
    // so SongSelectScene::onSongSelected (0x1844c50 / 0x1844d60 / 0x18453a4) always launches.
    if (parent_song != 0) {
        *reinterpret_cast<uint32_t*>(af + 0x18) = *reinterpret_cast<const uint32_t*>(parent_song + 0x18);
        *reinterpret_cast<Addr*>(af + 0x190) = *reinterpret_cast<const Addr*>(parent_song + 0x190);
        *reinterpret_cast<uint8_t*>(af + 0x1e0) = 1u;
        *reinterpret_cast<uint8_t*>(af + 0x256) = 0u;
    }
    return af;
}

// ---------- Link Play Chat Overlay + JNI Bridge ----------

void derive_api_origin(Addr base) {
    if (!base) return;
    // Primary: decode routes.shared_api (0x1c4a868) XOR 32-byte keystream (works across all 7.3.1 operator builds).
    constexpr Addr kSharedApiXorSlot = 0x1c4a868;
    constexpr uint8_t kSharedRouteKs32[32] = {
        0x25, 0x42, 0x38, 0x06, 0x4b, 0x6e, 0x4b, 0x3b,
        0x63, 0x85, 0x43, 0xcd, 0xe6, 0xdf, 0xbb, 0x6f,
        0xb8, 0x97, 0x5e, 0xad, 0xfc, 0xb7, 0xf0, 0xef,
        0xe4, 0xb7, 0x0e, 0x4f, 0x68, 0x5d, 0x85, 0xb2,
    };
    char decoded[33]{};
    const uint8_t* enc = reinterpret_cast<const uint8_t*>(base + kSharedApiXorSlot);
    size_t dlen = 0;
    for (size_t i = 0; i < 32; ++i) {
        const char ch = static_cast<char>(enc[i] ^ kSharedRouteKs32[i]);
        if (ch == '\0') break;
        decoded[dlen++] = ch;
    }
    decoded[dlen] = '\0';
    while (dlen > 0 && decoded[dlen - 1] == '/') decoded[--dlen] = '\0';
    if (dlen > 8 && (std::strncmp(decoded, "https://", 8) == 0 || std::strncmp(decoded, "http://", 7) == 0)) {
        std::memcpy(g_api_origin, decoded, dlen + 1);
        return;
    }
    const char* raw = reinterpret_cast<const char*>(base + kApiComposeAggregateUrl);
    if (!raw || (std::strncmp(raw, "https://", 8) != 0 && std::strncmp(raw, "http://", 7) != 0)) {
        return;
    }
    const char* cut = std::strstr(raw, "/compose/");
    size_t len = cut ? static_cast<size_t>(cut - raw) : std::strlen(raw);
    while (len > 0 && raw[len - 1] == '/') --len;
    if (len > 8 && len < sizeof(g_api_origin)) {
        std::memcpy(g_api_origin, raw, len);
        g_api_origin[len] = '\0';
    }
}

void init_chat_jni(JNIEnv* env) {
    if (!env) return;
    env->GetJavaVM(&g_jvm);
    if (g_chat_cls) return;
    jclass local = env->FindClass("org/cocos2dx/lib/AkaineLinkPlayChat73");
    if (!local || env->ExceptionCheck()) {
        env->ExceptionClear();
        if (local) env->DeleteLocalRef(local);
        return;
    }
    g_chat_cls = static_cast<jclass>(env->NewGlobalRef(local));
    env->DeleteLocalRef(local);
    if (!g_chat_cls) return;
    g_mid_syncSession = env->GetStaticMethodID(
        g_chat_cls, "syncSession", "(ZLjava/lang/String;Ljava/lang/String;Ljava/lang/String;)V");
    g_mid_enqueueSend = env->GetStaticMethodID(
        g_chat_cls, "enqueueSend", "(Ljava/lang/String;)Z");
    g_mid_openInputDialog = env->GetStaticMethodID(
        g_chat_cls, "openInputDialog", "()V");
    if (env->ExceptionCheck() || !g_mid_syncSession || !g_mid_enqueueSend || !g_mid_openInputDialog) {
        env->ExceptionClear();
        env->DeleteGlobalRef(g_chat_cls);
        g_chat_cls = nullptr;
        g_mid_syncSession = nullptr;
        g_mid_enqueueSend = nullptr;
        g_mid_openInputDialog = nullptr;
    }
}

JNIEnv* get_attached_jni_env() {
    if (!g_jvm) return nullptr;
    JNIEnv* env = nullptr;
    if (g_jvm->GetEnv(reinterpret_cast<void**>(&env), JNI_VERSION_1_6) != JNI_OK || !env) {
        return nullptr;
    }
    return env;
}

void jni_sync_chat_session(bool active, uint64_t token, const char* room_code) {
    if (!g_chat_cls || !g_mid_syncSession) return;
    JNIEnv* env = get_attached_jni_env();
    if (!env) return;
    char tok_buf[32]{};
    if (active && token > 0) {
        std::snprintf(tok_buf, sizeof(tok_buf), "%llu", static_cast<unsigned long long>(token));
    }
    jstring jtok = env->NewStringUTF(tok_buf);
    jstring jroom = env->NewStringUTF(room_code ? room_code : "");
    jstring jorig = env->NewStringUTF(g_api_origin);
    env->CallStaticVoidMethod(g_chat_cls, g_mid_syncSession, active ? JNI_TRUE : JNI_FALSE, jtok, jroom, jorig);
    if (env->ExceptionCheck()) env->ExceptionClear();
    if (jtok) env->DeleteLocalRef(jtok);
    if (jroom) env->DeleteLocalRef(jroom);
    if (jorig) env->DeleteLocalRef(jorig);
}

bool jni_enqueue_chat_send(const char* text) {
    if (!text || !text[0] || !g_chat_cls || !g_mid_enqueueSend) return false;
    JNIEnv* env = get_attached_jni_env();
    if (!env) return false;
    jstring jtxt = env->NewStringUTF(text);
    const jboolean res = env->CallStaticBooleanMethod(g_chat_cls, g_mid_enqueueSend, jtxt);
    if (env->ExceptionCheck()) {
        env->ExceptionClear();
        if (jtxt) env->DeleteLocalRef(jtxt);
        return false;
    }
    if (jtxt) env->DeleteLocalRef(jtxt);
    return res == JNI_TRUE;
}

void jni_open_chat_input() {
    if (!g_chat_cls || !g_mid_openInputDialog) return;
    JNIEnv* env = get_attached_jni_env();
    if (!env) return;
    env->CallStaticVoidMethod(g_chat_cls, g_mid_openInputDialog);
    if (env->ExceptionCheck()) env->ExceptionClear();
}

// 11-slot libc++ std::function<bool(Touch*, Event*)> vtable for Chat overlay touch listener
Addr g_chat_touch_vt[11]{};
bool g_chat_touch_vt_init = false;

// Native Arcaea Link Play Chat overlay dimensions (Cocos2d-x design units)
constexpr float kChatPillW = 172.0f;
constexpr float kChatPillH = 45.0f;

constexpr float kChatBubbleW = 462.0f;
constexpr float kChatBubbleH = 50.16f;

constexpr float kChatPanelW = 511.5f;
constexpr float kChatPanelH = 231.0f;

constexpr float kChatSendLocalX = 96.0f;
constexpr float kChatSendLocalY = 10.0f;
constexpr float kChatSendW = 396.0f;
constexpr float kChatSendH = 34.0f;

void truncate_utf8_codepoints(const char* src, char* dst, size_t dst_cap, size_t max_cp) {
    if (!dst || dst_cap == 0) return;
    if (!src) {
        dst[0] = '\0';
        return;
    }
    size_t pos = 0;
    size_t cp = 0;
    const unsigned char* p = reinterpret_cast<const unsigned char*>(src);
    while (*p && cp < max_cp) {
        size_t clen = 1;
        if ((*p & 0x80u) == 0u) clen = 1;
        else if ((*p & 0xE0u) == 0xC0u) clen = 2;
        else if ((*p & 0xF0u) == 0xE0u) clen = 3;
        else if ((*p & 0xF8u) == 0xF0u) clen = 4;
        if (pos + clen + 4 >= dst_cap) break;
        for (size_t k = 0; k < clen && *p; ++k) {
            dst[pos++] = static_cast<char>(*p++);
        }
        ++cp;
    }
    if (*p && pos + 3 < dst_cap) {
        dst[pos++] = '.';
        dst[pos++] = '.';
        dst[pos++] = '.';
    }
    dst[pos] = '\0';
}

bool chat_cb_on_touch_began(ChatTouchCb*, Addr const* touch_ptr, Addr const*) {
    if (!g_chat_root || !touch_ptr || !*touch_ptr) return false;
    if (*reinterpret_cast<const uint8_t*>(g_chat_root + 0x1c1) == 0u) return false;
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (!base) return false;

    const Vec2 loc = call_touch_get_location(base + kFnTouchGetLocation, *touch_ptr);

    // 1. Toggle hex pill hit
    if (loc.x >= g_chat_cur_pill_x && loc.x <= g_chat_cur_pill_x + kChatPillW &&
        loc.y >= g_chat_cur_pill_y && loc.y <= g_chat_cur_pill_y + kChatPillH) {
        pthread_mutex_lock(&g_chat_mu);
        g_chat_panel_open = !g_chat_panel_open;
        if (g_chat_panel_open) {
            g_chat_unread = 0;
        }
        g_chat_ui_dirty = true;
        pthread_mutex_unlock(&g_chat_mu);
        return true;
    }

    // 2. Open crystal tray hits
    bool open = false;
    pthread_mutex_lock(&g_chat_mu);
    open = g_chat_panel_open;
    pthread_mutex_unlock(&g_chat_mu);

    if (open) {
        if (loc.x >= g_chat_cur_send_x && loc.x <= g_chat_cur_send_x + kChatSendW &&
            loc.y >= g_chat_cur_send_y && loc.y <= g_chat_cur_send_y + kChatSendH) {
            g_chat_send_flash_expire_ns = monotonic_now_ns() + 180000000ll;
            jni_open_chat_input();
            return true;
        }
        if (loc.x >= g_chat_cur_panel_x && loc.x <= g_chat_cur_panel_x + kChatPanelW &&
            loc.y >= g_chat_cur_panel_y && loc.y <= g_chat_cur_panel_y + kChatPanelH) {
            return true;
        }
    }
    return false;
}

void init_chat_touch_vtable(Addr base) {
    if (g_chat_touch_vt_init) return;
    g_chat_touch_vt[0] = 0;
    g_chat_touch_vt[1] = base + kTypeInfoVoid;
    g_chat_touch_vt[2] = reinterpret_cast<Addr>(&chat_cb_destroy);
    g_chat_touch_vt[3] = reinterpret_cast<Addr>(&chat_cb_delete);
    g_chat_touch_vt[4] = reinterpret_cast<Addr>(&chat_cb_clone);
    g_chat_touch_vt[5] = reinterpret_cast<Addr>(&chat_cb_clone_into);
    g_chat_touch_vt[6] = reinterpret_cast<Addr>(&chat_cb_destroy);
    g_chat_touch_vt[7] = reinterpret_cast<Addr>(&chat_cb_delete);
    g_chat_touch_vt[8] = reinterpret_cast<Addr>(&chat_cb_on_touch_began);
    g_chat_touch_vt[9] = reinterpret_cast<Addr>(&chat_cb_target);
    g_chat_touch_vt[10] = reinterpret_cast<Addr>(&chat_cb_type);
    g_chat_touch_vt_init = true;
}

void reset_chat_ui_ptrs() {
    g_chat_ui_scene = 0;
    g_chat_root = 0;
    g_chat_pill_bg = 0;
    g_chat_pill_norm = 0;
    g_chat_pill_press = 0;
    g_chat_pill_label = 0;
    g_chat_bubble_bg = 0;
    g_chat_bubble_label = 0;
    g_chat_panel_bg = 0;
    g_chat_panel_tray_s9 = 0;
    g_chat_panel_title = 0;
    for (size_t i = 0; i < kChatPanelRows; ++i) g_chat_row_labels[i] = 0;
    g_chat_send_node = 0;
    g_chat_send_norm = 0;
    g_chat_send_press = 0;
    g_chat_send_btn_label = 0;
    g_chat_send_flash_expire_ns = 0;
    g_chat_layout_mode = -1;
    g_chat_layout_win_w = 0.0f;
    g_chat_layout_rmargin = -1.0f;
}

void apply_chat_layout_mode(bool right_inline, float right_margin) {
    const int mode = right_inline ? 1 : 0;
    if (mode == g_chat_layout_mode &&
        std::fabs(g_win_w - g_chat_layout_win_w) < 0.5f &&
        std::fabs(right_margin - g_chat_layout_rmargin) < 0.5f) {
        return;
    }
    g_chat_layout_mode = mode;
    g_chat_layout_win_w = g_win_w;
    g_chat_layout_rmargin = right_margin;

    float pill_x = 18.0f;
    float pill_y = 65.0f;
    float bub_x = 196.0f;
    float bub_y = 62.5f;
    float panel_x = 18.0f;
    float panel_y = 114.0f;
    float send_local_x = kChatSendLocalX;

    if (right_inline) {
        const float win_w = (g_win_w > 400.0f) ? g_win_w : 1280.0f;
        pill_x = win_w - right_margin - kChatPillW;
        pill_y = 21.0f;
        bub_x = pill_x - kChatBubbleW + 12.0f;
        bub_y = 18.5f;
        panel_x = win_w - 20.0f - kChatPanelW;
        panel_y = 70.0f;
        send_local_x = 19.5f;

        if (g_chat_panel_tray_s9) {
            node_set_scale_xy(g_chat_panel_tray_s9, -0.55f, 0.55f);
            node_set_position(g_chat_panel_tray_s9, kChatPanelW, 0.0f);
        }
    } else {
        if (g_chat_panel_tray_s9) {
            node_set_scale_xy(g_chat_panel_tray_s9, 0.55f, 0.55f);
            node_set_position(g_chat_panel_tray_s9, 0.0f, 0.0f);
        }
    }

    if (g_chat_send_node) {
        node_set_position(g_chat_send_node, send_local_x, kChatSendLocalY);
    }

    g_chat_cur_pill_x = pill_x;
    g_chat_cur_pill_y = pill_y;
    g_chat_cur_panel_x = panel_x;
    g_chat_cur_panel_y = panel_y;
    g_chat_cur_send_x = panel_x + send_local_x;
    g_chat_cur_send_y = panel_y + kChatSendLocalY;

    if (g_chat_pill_bg) node_set_position(g_chat_pill_bg, pill_x, pill_y);
    if (g_chat_bubble_bg) node_set_position(g_chat_bubble_bg, bub_x, bub_y);
    if (g_chat_panel_bg) node_set_position(g_chat_panel_bg, panel_x, panel_y);
}

void build_chat_overlay(Addr base, Addr director, Addr scene) {
    reset_chat_ui_ptrs();
    if (!base || !director || !scene || !g_chat_ui_pins_ok) return;

    const Addr root = reinterpret_cast<FnNodeCreate>(base + kFnNodeCreate)();
    if (!root) return;
    node_set_anchor(root, 0.0f, 0.0f);
    node_set_position(root, 0.0f, 0.0f);

    // 1. Native Hex [Chat] button (unscaled 1.0f container + Scale9Sprite lobby-options-btn + Exo-SemiBold)
    const Addr pill = reinterpret_cast<FnNodeCreate>(base + kFnNodeCreate)();
    if (!pill) return;
    node_set_anchor(pill, 0.0f, 0.0f);
    node_set_content_size(pill, kChatPillW, kChatPillH);
    node_set_cascade_opacity(pill, true);
    node_add_child_z(root, pill, 2);

    const Addr pill_norm = create_scale9(
        base, "layouts/multiplayer/lobby-options-btn.png",
        197.0f, 45.0f, 42.0f, 12.0f, 113.0f, 21.0f,
        kChatPillW, kChatPillH, 1.0f);
    if (pill_norm) node_add_child_z(pill, pill_norm, 0);

    const Addr pill_press = create_scale9(
        base, "layouts/multiplayer/lobby-options-btn-pressed.png",
        197.0f, 45.0f, 42.0f, 12.0f, 113.0f, 21.0f,
        kChatPillW, kChatPillH, 1.0f);
    if (pill_press) {
        node_set_visible(pill_press, false);
        node_add_child_z(pill, pill_press, 0);
    }

    const Addr pill_lbl = create_ttf_label(
        base, "Chat", "Fonts/Exo-SemiBold.ttf", 19.0f, 245u, 242u, 252u);
    if (pill_lbl) {
        node_set_anchor(pill_lbl, 0.5f, 0.5f);
        node_set_position(pill_lbl, kChatPillW * 0.5f, kChatPillH * 0.5f);
        node_add_child_z(pill, pill_lbl, 2);
    }

    // 2. Native 4.0s auto-fading violet hex speech bubble (extra-message.png Scale9Sprite)
    const Addr bub = reinterpret_cast<FnNodeCreate>(base + kFnNodeCreate)();
    if (bub) {
        node_set_anchor(bub, 0.0f, 0.0f);
        node_set_content_size(bub, kChatBubbleW, kChatBubbleH);
        node_set_cascade_opacity(bub, true);
        node_set_visible(bub, false);
        node_add_child_z(root, bub, 2);

        const Addr bub_s9 = create_scale9(
            base, "layouts/multiplayer/voting/extra-message.png",
            608.0f, 76.0f, 110.0f, 22.0f, 388.0f, 32.0f,
            700.0f, 76.0f, 0.66f);
        if (bub_s9) node_add_child_z(bub, bub_s9, 0);

        const Addr bub_lbl = create_sys_label(base, "", 15.5f, 312.0f, 248u, 242u, 255u);
        if (bub_lbl) {
            node_set_anchor(bub_lbl, 0.0f, 0.5f);
            node_set_position(bub_lbl, 78.0f, 25.0f);
            node_add_child_z(bub, bub_lbl, 2);
            g_chat_bubble_label = bub_lbl;
        }
        g_chat_bubble_bg = bub;
    }

    // 3. Native StickerTray crystal 5-line chat panel (sticker-tray.png Scale9Sprite @ 0.55f)
    const Addr panel = reinterpret_cast<FnNodeCreate>(base + kFnNodeCreate)();
    if (panel) {
        node_set_anchor(panel, 0.0f, 0.0f);
        node_set_content_size(panel, kChatPanelW, kChatPanelH);
        node_set_cascade_opacity(panel, true);
        node_set_visible(panel, false);
        node_add_child_z(root, panel, 3);

        const Addr tray_s9 = create_scale9(
            base, "layouts/multiplayer/sticker_tray/sticker-tray.png",
            1334.0f, 314.0f, 805.0f, 95.0f, 440.0f, 120.0f,
            930.0f, 420.0f, 0.55f);
        if (tray_s9) node_add_child_z(panel, tray_s9, 0);
        g_chat_panel_tray_s9 = tray_s9;

        const Addr hdr_lbl = create_ttf_label(
            base, "LINK PLAY CHAT", "Fonts/Exo-SemiBold.ttf", 16.0f, 224u, 204u, 255u);
        if (hdr_lbl) {
            node_set_anchor(hdr_lbl, 0.0f, 0.5f);
            node_set_position(hdr_lbl, 22.0f, 184.0f);
            node_add_child_z(panel, hdr_lbl, 2);
            g_chat_panel_title = hdr_lbl;
        }

        for (size_t i = 0; i < kChatPanelRows; ++i) {
            const Addr rlbl = create_sys_label(base, "", 15.5f, 468.0f, 236u, 240u, 248u);
            if (rlbl) {
                node_set_anchor(rlbl, 0.0f, 0.5f);
                const float ry = 156.0f - static_cast<float>(i) * 25.0f;
                node_set_position(rlbl, 22.0f, ry);
                node_add_child_z(panel, rlbl, 2);
                g_chat_row_labels[i] = rlbl;
            }
        }

        // Native OAuth hex textbox button inside lower-right glass shelf (clears bottom-left notch).
        // Note: layouts/1080/ assets load at 1.5x contentScaleFactor (376.67x34.67 pts), so Rect::ZERO + 1.0f scale maps 1:1.
        const Addr send_node = reinterpret_cast<FnNodeCreate>(base + kFnNodeCreate)();
        if (send_node) {
            node_set_anchor(send_node, 0.0f, 0.0f);
            node_set_content_size(send_node, kChatSendW, kChatSendH);
            node_set_position(send_node, kChatSendLocalX, kChatSendLocalY);
            node_set_cascade_opacity(send_node, true);
            node_add_child_z(panel, send_node, 2);

            const Addr send_norm = create_scale9(
                base, "layouts/1080/network/oauth/oauth-textbox.png",
                0.0f, 0.0f, 32.0f, 9.0f, 312.0f, 16.0f,
                kChatSendW, kChatSendH, 1.0f);
            if (send_norm) node_add_child_z(send_node, send_norm, 0);

            const Addr send_press = create_scale9(
                base, "layouts/1080/network/oauth/oauth-textbox-pressed.png",
                0.0f, 0.0f, 32.0f, 9.0f, 312.0f, 16.0f,
                kChatSendW, kChatSendH, 1.0f);
            if (send_press) {
                node_set_visible(send_press, false);
                node_add_child_z(send_node, send_press, 0);
            }

            const Addr slbl = create_ttf_label(
                base, "Send Message...", "Fonts/Exo-Medium.ttf", 15.5f, 228u, 218u, 246u);
            if (slbl) {
                node_set_anchor(slbl, 0.5f, 0.5f);
                node_set_position(slbl, kChatSendW * 0.5f, kChatSendH * 0.5f);
                node_add_child_z(send_node, slbl, 2);
                g_chat_send_btn_label = slbl;
            }
            g_chat_send_node = send_node;
            g_chat_send_norm = send_norm;
            g_chat_send_press = send_press;
        }
        g_chat_panel_bg = panel;
    }

    // Touch listener attached to root
    const Addr listener = reinterpret_cast<FnTouchListenerCreate>(base + kFnTouchListenerCreate)();
    const Addr ed = *reinterpret_cast<const Addr*>(director + 0xb0);
    if (listener && ed) {
        init_chat_touch_vtable(base);
        reinterpret_cast<FnTouchListenerSetSwallow>(base + kFnTouchListenerSetSwallow)(listener, true);
        ChatTouchCb cb{reinterpret_cast<Addr>(g_chat_touch_vt + 2), 1ull};
        std::memcpy(reinterpret_cast<void*>(listener + 0x80), &cb, sizeof(cb));
        const Addr target = listener + 0x80;
        std::memcpy(reinterpret_cast<void*>(listener + 0xa0), &target, sizeof(target));
        reinterpret_cast<FnAddEventListenerSgp>(base + kFnAddEventListenerSgp)(ed, listener, root);
    }

    // Mount above SongSelectScene's MultiplayerLobbyLayer (0x7fffffed), VotingLayer (0x7fffffee), and StickerTray (0x7fffffef).
    node_add_child_z(scene, root, 0x7ffffff5);
    g_chat_ui_scene = scene;
    g_chat_root = root;
    g_chat_pill_bg = pill;
    g_chat_pill_norm = pill_norm;
    g_chat_pill_press = pill_press;
    g_chat_pill_label = pill_lbl;
}

bool node_has_visible_vt_depth2(Addr parent, Addr vt0, Addr vt1, Addr vt2) {
    if (!parent) return false;
    const Addr vec = *reinterpret_cast<const Addr*>(parent + 0x140);
    if (!vec) return false;
    const Addr begin = *reinterpret_cast<const Addr*>(vec);
    const Addr end = *reinterpret_cast<const Addr*>(vec + 8);
    if (!begin || end <= begin || (end - begin) > 4096) return false;
    size_t checked = 0;
    for (Addr p = begin; p < end && checked < 64; p += 8, ++checked) {
        const Addr child = *reinterpret_cast<const Addr*>(p);
        if (!child || *reinterpret_cast<const uint8_t*>(child + 0x1c1) == 0u) continue;
        const Addr cvt = *reinterpret_cast<const Addr*>(child);
        if (cvt == vt0 || cvt == vt1 || cvt == vt2) return true;
        const Addr sub_vec = *reinterpret_cast<const Addr*>(child + 0x140);
        if (!sub_vec) continue;
        const Addr sbegin = *reinterpret_cast<const Addr*>(sub_vec);
        const Addr send = *reinterpret_cast<const Addr*>(sub_vec + 8);
        if (!sbegin || send <= sbegin || (send - sbegin) > 4096) continue;
        size_t sub_checked = 0;
        for (Addr q = sbegin; q < send && sub_checked < 64; q += 8, ++sub_checked) {
            const Addr gc = *reinterpret_cast<const Addr*>(q);
            if (!gc || *reinterpret_cast<const uint8_t*>(gc + 0x1c1) == 0u) continue;
            const Addr gvt = *reinterpret_cast<const Addr*>(gc);
            if (gvt == vt0 || gvt == vt1 || gvt == vt2) return true;
        }
    }
    return false;
}

bool scene_has_blocking_modal(Addr base, Addr scene) {
    return node_has_visible_vt_depth2(
        scene,
        base + kVtSettingsLayerV2,
        base + kVtDialogLayer,
        base + kVtDialogLayerV2);
}

bool is_sticker_tray_expanded(Addr base, Addr scene, Addr svt) {
    if (!base || !scene) return false;
    const Addr st_vt = base + kVtStickerTray;
    if (svt == base + kVtSongSelectScene) {
        const Addr st = *reinterpret_cast<const Addr*>(scene + 0x4c8);
        if (st && *reinterpret_cast<const Addr*>(st) == st_vt &&
            *reinterpret_cast<const uint8_t*>(st + 0x434) != 0u) {
            return true;
        }
    }
    const Addr vec = *reinterpret_cast<const Addr*>(scene + 0x140);
    if (!vec) return false;
    const Addr begin = *reinterpret_cast<const Addr*>(vec);
    const Addr end = *reinterpret_cast<const Addr*>(vec + 8);
    if (!begin || end <= begin || (end - begin) > 4096) return false;
    size_t checked = 0;
    for (Addr p = begin; p < end && checked < 64; p += 8, ++checked) {
        const Addr child = *reinterpret_cast<const Addr*>(p);
        if (!child || *reinterpret_cast<const uint8_t*>(child + 0x1c1) == 0u) continue;
        if (*reinterpret_cast<const Addr*>(child) == st_vt &&
            *reinterpret_cast<const uint8_t*>(child + 0x434) != 0u) {
            return true;
        }
    }
    return false;
}

bool is_widget_truly_visible(Addr node, Addr stop_ancestor) {
    if (!node) return false;
    if (*reinterpret_cast<const uint8_t*>(node + 0x314) == 0u ||
        *reinterpret_cast<const uint8_t*>(node + 0x315) == 0u) {
        return false;
    }
    Addr cur = node;
    for (int depth = 0; cur && depth < 12; ++depth) {
        if (*reinterpret_cast<const uint8_t*>(cur + 0x1c1) == 0u) return false;
        if (*reinterpret_cast<const uint8_t*>(cur + 0x1d1) == 0u) return false;
        if (cur == stop_ancestor) break;
        cur = *reinterpret_cast<const Addr*>(cur + 0x148);
    }
    return true;
}

bool compute_chat_layout(Addr base, Addr scene, Addr svt, float& out_right_margin) {
    out_right_margin = 20.0f;
    if (!base || !scene || svt != base + kVtSongSelectScene) return false;
    // Keep ReadyUpLayer in elevated left mode above Back so bottom-right READY button stays completely unobstructed.
    if (node_has_visible_vt_depth2(
            scene, base + kVtReadyUpLayer, base + kVtReadyUpLayer, base + kVtReadyUpLayer)) {
        return false;
    }
    const uint32_t lp_drawer_mode = *reinterpret_cast<const uint32_t*>(scene + 0x4b0);
    const Addr lobby = *reinterpret_cast<const Addr*>(scene + 0x4b8);
    const bool lobby_vis = lobby &&
        *reinterpret_cast<const Addr*>(lobby) == base + kVtLobbyLayer &&
        *reinterpret_cast<const uint8_t*>(lobby + 0x1c1) != 0u;
    const Addr voting = *reinterpret_cast<const Addr*>(scene + 0x4c0);
    const bool voting_vis = voting &&
        *reinterpret_cast<const Addr*>(voting) == base + kVtVotingLayer &&
        *reinterpret_cast<const uint8_t*>(voting + 0x1c1) != 0u;
    if (lp_drawer_mode == 0u && !lobby_vis && !voting_vis) {
        return false;
    }
    if (lobby_vis) {
        const Addr skip_btn = *reinterpret_cast<const Addr*>(lobby + 0x880);
        if (is_widget_truly_visible(skip_btn, lobby)) {
            out_right_margin = 292.0f;
        }
    }
    return true;
}

void refresh_chat_ui_nodes(Addr base, int64_t now_ns) {
    if (!g_chat_root) return;

    ChatMsg snap[kChatPanelRows]{};
    size_t snap_n = 0;
    bool open = false;
    int32_t unread = 0;
    char room[16]{};
    char bubble[320]{};
    int64_t bubble_exp = 0;
    char notice[64]{};
    int64_t notice_exp = 0;
    bool dirty = false;

    pthread_mutex_lock(&g_chat_mu);
    open = g_chat_panel_open;
    unread = g_chat_unread;
    std::memcpy(room, g_chat_room_code, sizeof(room));
    std::memcpy(bubble, g_chat_bubble_text, sizeof(bubble));
    bubble_exp = g_chat_bubble_expire_ns;
    std::memcpy(notice, g_chat_notice, sizeof(notice));
    notice_exp = g_chat_notice_expire_ns;
    dirty = g_chat_ui_dirty;
    g_chat_ui_dirty = false;
    const size_t start = (g_chat_count > kChatPanelRows) ? (g_chat_count - kChatPanelRows) : 0;
    for (size_t i = start; i < g_chat_count && snap_n < kChatPanelRows; ++i) {
        snap[snap_n++] = g_chat_msgs[i];
    }
    pthread_mutex_unlock(&g_chat_mu);

    if (dirty) {
        if (g_chat_pill_norm) node_set_visible(g_chat_pill_norm, !open);
        if (g_chat_pill_press) node_set_visible(g_chat_pill_press, open);

        if (g_chat_pill_label) {
            char pbuf[32]{};
            if (open) {
                std::snprintf(pbuf, sizeof(pbuf), "Close");
            } else if (unread > 0) {
                std::snprintf(pbuf, sizeof(pbuf), "Chat (%d)", unread > 99 ? 99 : unread);
            } else {
                std::snprintf(pbuf, sizeof(pbuf), "Chat");
            }
            uitext_set_cstr(base, g_chat_pill_label, pbuf);
        }

        if (g_chat_panel_bg) {
            node_set_visible(g_chat_panel_bg, open);
        }

        if (g_chat_panel_title) {
            char hbuf[48]{};
            if (room[0]) {
                std::snprintf(hbuf, sizeof(hbuf), "LINK PLAY CHAT  [%s]", room);
            } else {
                std::snprintf(hbuf, sizeof(hbuf), "LINK PLAY CHAT");
            }
            uitext_set_cstr(base, g_chat_panel_title, hbuf);
        }

        static constexpr Color3B kPlayerCols[4] = {
            {195u, 232u, 255u},
            {252u, 198u, 238u},
            {255u, 230u, 168u},
            {196u, 242u, 216u},
        };
        for (size_t i = 0; i < kChatPanelRows; ++i) {
            if (!g_chat_row_labels[i]) continue;
            if (i < snap_n) {
                char line[320]{};
                std::snprintf(line, sizeof(line), "%s: %s", snap[i].name, snap[i].text);
                const Color3B c = kPlayerCols[static_cast<uint32_t>(snap[i].player_index) & 3u];
                node_set_color(g_chat_row_labels[i], c.r, c.g, c.b);
                label_set_cstr(base, g_chat_row_labels[i], line);
            } else if (i == 0 && snap_n == 0) {
                node_set_color(g_chat_row_labels[i], 158u, 148u, 184u);
                label_set_cstr(base, g_chat_row_labels[i], "No messages yet.");
            } else {
                label_set_cstr(base, g_chat_row_labels[i], "");
            }
        }

        if (g_chat_send_btn_label) {
            if (notice[0] && now_ns < notice_exp) {
                uitext_set_cstr(base, g_chat_send_btn_label, notice);
            } else {
                uitext_set_cstr(base, g_chat_send_btn_label, "Send Message...");
            }
        }

        if (g_chat_bubble_label && bubble[0]) {
            char short_bub[220]{};
            truncate_utf8_codepoints(bubble, short_bub, sizeof(short_bub), 48);
            label_set_cstr(base, g_chat_bubble_label, short_bub);
        }
    }

    const bool send_flash = (g_chat_send_flash_expire_ns > 0 && now_ns < g_chat_send_flash_expire_ns);
    if (g_chat_send_norm) node_set_visible(g_chat_send_norm, !send_flash);
    if (g_chat_send_press) node_set_visible(g_chat_send_press, send_flash);

    if (g_chat_send_btn_label && notice[0] && now_ns >= notice_exp) {
        pthread_mutex_lock(&g_chat_mu);
        g_chat_notice[0] = '\0';
        pthread_mutex_unlock(&g_chat_mu);
        uitext_set_cstr(base, g_chat_send_btn_label, "Send Message...");
    }

    if (g_chat_bubble_bg) {
        const bool show_bub = !open && bubble[0] != '\0' && now_ns < bubble_exp;
        node_set_visible(g_chat_bubble_bg, show_bub);
        if (show_bub) {
            const int64_t rem_ns = bubble_exp - now_ns;
            constexpr int64_t kFadeNs = 800000000ll;
            uint8_t op = 255u;
            if (rem_ns < kFadeNs) {
                const int64_t scaled = (rem_ns * 255ll) / kFadeNs;
                op = (scaled > 0) ? static_cast<uint8_t>(scaled) : 0u;
            }
            node_set_opacity(g_chat_bubble_bg, op);
        }
    }
}

void step_lp_chat(Addr base, Addr director, Addr scene, Addr svt, bool is_game) {
    if (!base || !director || !g_chat_cls) return;

    Addr mp = 0;
    const bool mp_active = is_linkplay_active(base, &mp);
    uint64_t token = 0;
    char room_code[16]{};

    if (mp_active && mp) {
        token = *reinterpret_cast<const uint64_t*>(mp + 0x88);
        const char* rptr = nullptr;
        size_t rlen = 0;
        if (read_libcxx_str(mp + 0x58, rptr, rlen) && rlen < sizeof(room_code)) {
            std::memcpy(room_code, rptr, rlen);
            room_code[rlen] = '\0';
        }
    }

    const bool can_show_scene =
        !is_game && mp_active && token > 0 && scene != 0 &&
        ((svt == base + kVtLinkPlayResult) ||
         (svt == base + kVtParallelLinkPlayResult) ||
         (svt == base + kVtSongSelectScene));

    // Sync background Java poller: pause during GameScene or outside Link Play
    const bool should_poll = can_show_scene;
    bool need_sync = false;
    bool room_changed = false;

    pthread_mutex_lock(&g_chat_mu);
    if (should_poll != g_chat_synced_active ||
        (should_poll && (token != g_chat_synced_token || std::strcmp(room_code, g_chat_room_code) != 0))) {
        need_sync = true;
        room_changed = (token != g_chat_synced_token || std::strcmp(room_code, g_chat_room_code) != 0);
        g_chat_synced_active = should_poll;
        g_chat_synced_token = should_poll ? token : 0;
        if (!mp_active || room_changed) {
            g_chat_count = 0;
            g_chat_last_seq = 0;
            g_chat_unread = 0;
            g_chat_panel_open = false;
            g_chat_bubble_text[0] = '\0';
            g_chat_bubble_expire_ns = 0;
            g_chat_notice[0] = '\0';
            g_chat_notice_expire_ns = 0;
        }
        std::snprintf(g_chat_room_code, sizeof(g_chat_room_code), "%s", should_poll ? room_code : "");
        g_chat_ui_dirty = true;
    }
    pthread_mutex_unlock(&g_chat_mu);

    if (need_sync) {
        jni_sync_chat_session(should_poll, token, room_code);
    }

    if (scene != g_chat_ui_scene) {
        reset_chat_ui_ptrs();
    }

    const bool st_open = can_show_scene && is_sticker_tray_expanded(base, scene, svt);
    if (st_open) {
        pthread_mutex_lock(&g_chat_mu);
        if (g_chat_panel_open) {
            g_chat_panel_open = false;
            g_chat_ui_dirty = true;
        }
        pthread_mutex_unlock(&g_chat_mu);
    }

    if (!can_show_scene || st_open || scene_has_blocking_modal(base, scene)) {
        if (g_chat_root) {
            node_set_visible(g_chat_root, false);
        }
        return;
    }

    if (!g_chat_root && g_chat_ui_pins_ok) {
        build_chat_overlay(base, director, scene);
        pthread_mutex_lock(&g_chat_mu);
        g_chat_ui_dirty = true;
        pthread_mutex_unlock(&g_chat_mu);
    }
    if (g_chat_root) {
        float right_margin = 20.0f;
        const bool right_inline = compute_chat_layout(base, scene, svt, right_margin);
        apply_chat_layout_mode(right_inline, right_margin);
        node_set_visible(g_chat_root, true);
        refresh_chat_ui_nodes(base, monotonic_now_ns());
    }
}

// A score may arrive after TopBar::updateInfo has populated the result HUD.
// Only touch the current scene on the render thread. Never retain UI pointers.
std::atomic<bool> reward_pending{false};

Addr find_reward_bar(Addr node, Addr bar_vt, unsigned depth) {
    const Addr vec = *reinterpret_cast<const Addr*>(node + 0x140);
    if (!vec) return 0;
    const Addr first = *reinterpret_cast<const Addr*>(vec);
    const Addr last = *reinterpret_cast<const Addr*>(vec + 8);
    if (!first || last <= first || last - first > 4096) return 0;
    for (Addr p = first; p < last; p += sizeof(Addr)) {
        const Addr child = *reinterpret_cast<const Addr*>(p);
        if (!child) continue;
        if (*reinterpret_cast<const Addr*>(child) == bar_vt) return child;
        if (depth) {
            const Addr bar = find_reward_bar(child, bar_vt, depth - 1);
            if (bar) return bar;
        }
    }
    return 0;
}

void refresh_reward_bar(Addr base, Addr scene, Addr svt, int64_t now) {
    static int64_t until = 0, next = 0;
    if (reward_pending.load(std::memory_order_relaxed) && reward_pending.exchange(false)) {
        __android_log_print(ANDROID_LOG_INFO, "ArcReward", "HUD queued scene=%lx", (unsigned long)(svt-base));
        until = now + 10000000000LL;
        next = now;
    }
    if (!scene || !base || now > until || now < next) return;
    next = now + 100000000LL;
    const Addr type = svt - base;
    if (type != 0x1c08008 && type != 0x1bc8170 && type != 0x1c06dd8 &&
        type != 0x1c0ac60 && type != 0x1c2c0d0 && type != kVtLinkPlayResult &&
        type != kVtParallelLinkPlayResult) return;
    const Addr bar = find_reward_bar(scene, base + 0x1bcf000, 2);
    if (!bar) return;
    const Addr root = *reinterpret_cast<const Addr*>(bar + 0x2b8);
    if (!root) return;
    LibcxxString key{};
    assign_libcxx_str(base, reinterpret_cast<Addr>(&key), "memoriesCountLabel");
    const Addr vt = *reinterpret_cast<const Addr*>(root);
    const auto lookup = reinterpret_cast<Addr (*)(Addr, const LibcxxString*)>(
        *reinterpret_cast<const Addr*>(vt + 0x210));
    const Addr label = lookup(root, &key);
    destroy_libcxx_str(base, key);
    if (!label) return;
    const int balance = reinterpret_cast<int (*)()>(base + 0x195922c)();
    char text[16];
    std::snprintf(text, sizeof(text), "%d", balance);
    uitext_set_cstr(base, label, text);
    *reinterpret_cast<int*>(bar + 0x2d4) = balance;
    until = 0;
    __android_log_print(ANDROID_LOG_INFO, "ArcReward", "Result HUD refreshed");
}

void hook_mainLoop(Addr director) {
    if (fn_eglGetCurrentContext) {
        void* ctx = fn_eglGetCurrentContext();
        if (ctx != g_last_egl_ctx) {
            g_last_egl_ctx = ctx;
            g_vbo_ring.reset_handles();
            g_ibo_ring.reset_handles();
            g_gl_max_tex_size = 0;
        }
    }
    const Addr base = g_base.load(std::memory_order_relaxed);
    const Addr scene = director ? *reinterpret_cast<const Addr*>(director + 0x140) : 0;
    const Addr svt = scene ? *reinterpret_cast<const Addr*>(scene) : 0;
    const bool is_game = (base != 0 && svt == base + kVtGameScene);
    const int64_t now_ns = monotonic_now_ns();
    refresh_reward_bar(base, scene, svt, now_ns);
    if (scene != g_lru_last_scene) {
        g_lru_last_scene = scene;
        g_lru_scene_enter_ns = now_ns;
        g_cand_pred_song = 0;
        g_cand_pred_diff = 0xffffffffu;
    }

    if (is_game && g_af_active_song != 0) {
        if (*reinterpret_cast<const Addr*>(scene + 0x318) == g_af_active_song) {
            // [GameScene + 0x34c] = 1 marks April Fools unranked in GameScene::onSongComplete (0x1084bac);
            // [GameScene + 0x4b9] = 1 keeps partner ability sealed (0xee17c4).
            *reinterpret_cast<uint8_t*>(scene + 0x34c) = 1u;
            *reinterpret_cast<uint8_t*>(scene + 0x4b9) = 1u;
        }
    } else if (!is_game && g_af_active_song != 0 && svt == base + kVtSongSelectScene) {
        g_af_active_song = 0;
    }

    if ((g_frame_count & 63) == 0) {
        const Addr glview = *reinterpret_cast<const Addr*>(director + 0xf0);
        if (glview) {
            const Addr gv_vt = *reinterpret_cast<const Addr*>(glview);
            if (gv_vt) {
                using FnGetSizeRef = const float* (*)(Addr);
                const float* sz = reinterpret_cast<FnGetSizeRef>(*reinterpret_cast<const Addr*>(gv_vt + 0xb0))(glview);
                if (sz && sz[0] > 100.0f && sz[1] > 100.0f) {
                    g_win_w = sz[0];
                    g_win_h = sz[1];
                }
            }
        }
    }
    if (!is_game && (g_frame_count & 31) == 0 && (now_ns - g_lru_scene_enter_ns) >= kSceneLruSettleNs) {
        maintain_texture_cache_lru(director);
    }
    step_async_prewarm(director);
    step_lp_chat(base, director, scene, svt, is_game);
    if (base && svt == base + kVtMainMenuScene && g_notice_pending.load(std::memory_order_relaxed)) {
        g_notice_pending.store(false, std::memory_order_relaxed);
        show_notice_dialog(base);
    }
    ++g_frame_count;
    orig_mainLoop(director);
}

void hook_songGroupCellVisit(Addr self, Addr renderer, const float* parent_mat, uint32_t flags, uint32_t arg4) {
    if (parent_mat && g_song_group_scroll_frame != g_frame_count) {
        if (g_song_group_scroll_frame + 1ull == g_frame_count &&
            (std::fabs(parent_mat[12] - g_last_song_group_scroll_x) > 0.5f ||
             std::fabs(parent_mat[13] - g_last_song_group_scroll_y) > 0.5f)) {
            g_last_scroll_active_ns = monotonic_now_ns();
        }
        g_last_song_group_scroll_x = parent_mat[12];
        g_last_song_group_scroll_y = parent_mat[13];
        g_song_group_scroll_frame = g_frame_count;
    }
    // Only cull collapsed SongGroupCell containers ([self + 0x5a1] != 0); expanded groups delegate to child SongSelectionCell culling.
    if (*reinterpret_cast<const uint8_t*>(self + 0x5a1) != 0u && cell_offscreen(self, parent_mat, 160.0f)) return;
    orig_songGroupCellVisit(self, renderer, parent_mat, flags, arg4);
}

void hook_packCellVisit(Addr self, Addr renderer, const float* parent_mat, uint32_t flags, uint32_t arg4) {
    if (parent_mat && g_pack_scroll_frame != g_frame_count) {
        if (g_pack_scroll_frame + 1ull == g_frame_count &&
            (std::fabs(parent_mat[12] - g_last_pack_scroll_x) > 0.5f ||
             std::fabs(parent_mat[13] - g_last_pack_scroll_y) > 0.5f)) {
            g_last_scroll_active_ns = monotonic_now_ns();
        }
        g_last_pack_scroll_x = parent_mat[12];
        g_last_pack_scroll_y = parent_mat[13];
        g_pack_scroll_frame = g_frame_count;
    }
    if (cell_offscreen(self, parent_mat, 160.0f)) return;
    orig_packCellVisit(self, renderer, parent_mat, flags, arg4);
}

void hook_songCellVisit(Addr self, Addr renderer, const float* parent_mat, uint32_t flags, uint32_t arg4) {
    if (parent_mat && g_song_scroll_frame != g_frame_count) {
        if (g_song_scroll_frame + 1ull == g_frame_count &&
            (std::fabs(parent_mat[12] - g_last_song_scroll_x) > 0.5f ||
             std::fabs(parent_mat[13] - g_last_song_scroll_y) > 0.5f)) {
            g_last_scroll_active_ns = monotonic_now_ns();
        }
        g_last_song_scroll_x = parent_mat[12];
        g_last_song_scroll_y = parent_mat[13];
        g_song_scroll_frame = g_frame_count;
    }
    if (cell_offscreen(self, parent_mat, 180.0f)) return;
    orig_songCellVisit(self, renderer, parent_mat, flags, arg4);
}

void hook_diffClosureInvoke(Addr closure, Addr* ref_ptr, uint32_t* event_ptr) {
    const Addr base = g_base.load(std::memory_order_relaxed);
    Addr layer_ok = 0;
    if (base && closure && event_ptr && *event_ptr == 2u) {
        const Addr layer = *reinterpret_cast<const Addr*>(closure + 8);
        const uint32_t diff = *reinterpret_cast<const uint32_t*>(closure + 0x10);
        if (layer && *reinterpret_cast<const Addr*>(layer) == base + kVtSelectedSongLayer) {
            layer_ok = layer;
            if (diff < 3u) {
                const Addr access = *reinterpret_cast<const Addr*>(layer + 0x330);
                const Addr state = access ? *reinterpret_cast<const Addr*>(access) : 0;
                const Addr song = state ? *reinterpret_cast<const Addr*>(state + 0x30) : 0;
                if (song && !is_playable_difficulty(song, diff)) {
                    char sid[65]{};
                    read_song_id(song, sid);
                    __android_log_print(ANDROID_LOG_WARN, TAG,
                        "Blocked unplayable difficulty tap: song=%s diff=%u", sid[0] ? sid : "?", diff);
                    play_error_sfx();
                    const uint32_t cur = *reinterpret_cast<const uint32_t*>(state + 0x28);
                    if (!is_playable_difficulty(song, cur)) {
                        const int best = find_fallback_difficulty(song, diff);
                        if (best >= 0) {
                            reinterpret_cast<FnSongHighlight>(base + kFnSongHighlight)(
                                access, song, static_cast<uint32_t>(best), 0u, 0u, 1u, 0u, 0u, -1);
                            request_predict_song(song, static_cast<uint32_t>(best));
                        }
                    }
                    return;
                }
            }
        }
    }
    orig_diffClosureInvoke(closure, ref_ptr, event_ptr);
    if (layer_ok) {
        const Addr access = *reinterpret_cast<const Addr*>(layer_ok + 0x330);
        const Addr state = access ? *reinterpret_cast<const Addr*>(access) : 0;
        const Addr cur_song = state ? *reinterpret_cast<const Addr*>(state + 0x30) : 0;
        const uint32_t cur_diff = state ? *reinterpret_cast<const uint32_t*>(state + 0x28) : 5u;
        if (cur_song && is_playable_difficulty(cur_song, cur_diff)) {
            request_predict_song(cur_song, cur_diff);
        }
    }
}

bool launch_april_fools_game(Addr base, Addr af_song) {
    if (!base || !af_song) return false;
    const Addr director = reinterpret_cast<FnDirectorGetInstance>(base + kFnDirectorGetInstance)();
    if (!director) return false;

    const Addr ctx_slot = *reinterpret_cast<const Addr*>(base + kGlobalContextSlot);
    const Addr ctx = ctx_slot ? *reinterpret_cast<const Addr*>(ctx_slot) : 0;
    if (ctx) {
        const Addr bgm_mgr = *reinterpret_cast<const Addr*>(ctx + 0xa8);
        if (bgm_mgr) {
            reinterpret_cast<void (*)(Addr, uint32_t, Addr, uint32_t)>(base + kFnStopPreviewBgm)(
                bgm_mgr, 1u, 0, 1u);
        }
        const Addr sfx_mgr = *reinterpret_cast<const Addr*>(ctx + 0x10);
        if (sfx_mgr) {
            reinterpret_cast<FnPlaySfx>(base + kFnPlaySfx)(sfx_mgr, 500u, 0u, 0u);
        }
    }

    const Addr cur_song_str = *reinterpret_cast<const Addr*>(base + kGlobalCurSongIdSlot);
    if (cur_song_str) {
        char af_sid[65]{};
        if (read_song_id(af_song, af_sid)) {
            assign_libcxx_str(base, cur_song_str, af_sid);
        }
    }
    uint32_t* const cur_diff_ptr = *reinterpret_cast<uint32_t* const*>(base + kGlobalCurDiffSlot);
    if (cur_diff_ptr) {
        *cur_diff_ptr = 2u;
    }

    void* gs_mem = reinterpret_cast<FnOperatorNew>(base + kPltOperatorNew)(0x4f0);
    if (!gs_mem) return false;
    const Addr gs = reinterpret_cast<Addr>(gs_mem);

    using FnGameSceneCtor = void (*)(
        Addr self, Addr song, uint32_t diff, uint32_t game_mode,
        uint32_t w4, uint32_t w5, uint32_t w6, Addr x7,
        uint64_t stk0_return_target, uint64_t stk1, uint64_t stk2,
        uint64_t stk3, uint64_t stk4_is_ranked, uint64_t stk5_gauge);
    // gauge_mode=0u (Normal Recall Gauge + standard Music Play HUD/PauseLayer),
    // stk0=1ull (returns to SongSelectScene on Quit/Result), stk4=1ull ([gs+0x4b9]=1 partner skill sealed), stk5=100ull.
    reinterpret_cast<FnGameSceneCtor>(base + kFnGameSceneCtor)(
        gs, af_song, 2u, 0u, 0u, 0u, 0u, 0,
        1ull, 0ull, 0ull, 0ull, 1ull, 100ull);

    const Addr trans = reinterpret_cast<Addr (*)(Addr, uint32_t)>(base + kFnCreateGameTransition)(gs, 0u);
    if (!trans) return false;
    reinterpret_cast<void (*)(Addr, Addr)>(base + kFnDirectorReplaceScene)(director, trans);
    return true;
}

void hook_songSelectedThunk(Addr delegate_this, Addr song, uint32_t diff, uint32_t w3, Addr x4, uint32_t w5, uint32_t w6) {
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (base && delegate_this > 0x308 && song != 0) {
        const Addr scene = delegate_this - 0x308;
        if (*reinterpret_cast<const Addr*>(scene) == base + kVtSongSelectScene) {
            if ((w5 & 1u) != 0u) {
                g_af_active_song = 0;
                if (read_april_fools_pref() && !is_linkplay_active(base)) {
                    char sid[65]{};
                    if (read_song_id(song, sid)) {
                        const int af_idx = find_af_parent(sid);
                        if (af_idx >= 0) {
                            const Addr af_song = get_or_create_af_song(base, static_cast<size_t>(af_idx), song);
                            if (af_song && !is_local_chart_stub_or_missing(af_song, 2u)) {
                                g_af_active_song = af_song;
                                __android_log_print(ANDROID_LOG_INFO, TAG,
                                    "April Fools intercept: %s (diff=%u) -> %s (diff=2, unranked)",
                                    sid, diff, kAfEntries[af_idx].af_id);
                                if (launch_april_fools_game(base, af_song)) {
                                    return;
                                }
                            }
                            __android_log_print(ANDROID_LOG_WARN, TAG,
                                "April Fools chart missing/stub for %s -> falling back to normal song",
                                kAfEntries[af_idx].af_id);
                        }
                    }
                }
            }
            if (!is_playable_difficulty(song, diff)) {
                char sid[65]{};
                read_song_id(song, sid);
                const int best = find_fallback_difficulty(song, diff);
                __android_log_print(ANDROID_LOG_WARN, TAG,
                    "Guarded unplayable difficulty select/start: song=%s diff=%u w5=%u best=%d",
                    sid[0] ? sid : "?", diff, w5 & 1u, best);
                if ((w5 & 1u) != 0u) {
                    play_error_sfx();
                    const Addr access = *reinterpret_cast<const Addr*>(scene + 0x368);
                    if (best >= 0 && access) {
                        reinterpret_cast<FnSongHighlight>(base + kFnSongHighlight)(
                            access, song, static_cast<uint32_t>(best), 0u, 0u, 1u, 0u, 0u, -1);
                        request_predict_song(song, static_cast<uint32_t>(best));
                    }
                    return;
                }
                if (best >= 0) {
                    diff = static_cast<uint32_t>(best);
                } else {
                    play_error_sfx();
                    return;
                }
            } else if ((w5 & 1u) != 0u && is_local_chart_stub_or_missing(song, diff)) {
                char sid[65]{};
                read_song_id(song, sid);
                __android_log_print(ANDROID_LOG_ERROR, TAG,
                    "Blocked start on missing/stub/corrupt local AFF: song=%s diff=%u",
                    sid[0] ? sid : "?", diff);
                play_error_sfx();
                return;
            }
            if ((w5 & 1u) == 0u && is_playable_difficulty(song, diff)) {
                request_predict_song(song, diff);
            }
        }
    }
    orig_songSelectedThunk(delegate_this, song, diff, w3, x4, w5, w6);
}

bool is_active_gamescene() {
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (!base || !is_owner()) return false;
    const Addr director = reinterpret_cast<FnDirectorGetInstance>(base + kFnDirectorGetInstance)();
    if (!director) return false;
    const Addr scene = *reinterpret_cast<const Addr*>(director + 0x140);
    return scene && (*reinterpret_cast<const Addr*>(scene) == base + kVtGameScene);
}

bool hook_resultInit(
    Addr self, uint32_t w1, uint32_t w2, uint32_t w3,
    uint32_t w4, uint32_t w5, uint32_t w6, uint32_t w7,
    float hp_s0,
    uint64_t stk0, uint64_t stk1, uint64_t stk2, uint64_t stk3,
    uint64_t stk4, uint64_t stk5, uint64_t stk6, uint64_t stk7,
    uint64_t stk8, uint64_t stk9, uint64_t stk10) {
    const uint32_t gauge_mode = static_cast<uint32_t>(stk0 & 0xffffffffu);
    const bool is_hard_like = (gauge_mode == 2u) || (gauge_mode >= 6u && gauge_mode <= 13u);
    bool force_failed = false;
    if (is_hard_like && is_active_gamescene()) {
        if (!(hp_s0 > 0.0f)) {
            if (hp_s0 > -0.99f) {
                __android_log_print(ANDROID_LOG_WARN, TAG,
                    "Fixed Hard/Nullified song-end 0-HP clear race: mode=%u hp=%.4f -> -1.0f (TRACK LOST)",
                    gauge_mode, static_cast<double>(hp_s0));
            }
            hp_s0 = -1.0f;
            force_failed = true;
        } else if (hp_s0 < 1.0f) {
            __android_log_print(ANDROID_LOG_INFO, TAG,
                "Clamped survived fractional Hard/Nullified HP: mode=%u hp=%.4f -> 1.0f",
                gauge_mode, static_cast<double>(hp_s0));
            hp_s0 = 1.0f;
        }
    }
    const bool ok = orig_resultInit(
        self, w1, w2, w3, w4, w5, w6, w7, hp_s0,
        stk0, stk1, stk2, stk3, stk4, stk5, stk6, stk7, stk8, stk9, stk10);
    if (ok && self && force_failed) {
        *reinterpret_cast<uint8_t*>(self + 0xb7) = 1u;
    }
    return ok;
}

bool upload_via_ring(TargetRing& ring, uint32_t target, intptr_t size, const void* data) {
    if (!orig_glGenBuffers || !orig_glBindBuffer || !orig_glBufferSubData || !orig_glBufferData) {
        return false;
    }
    RingBucket* chosen = nullptr;
    for (auto& b : ring.buckets) {
        if (size <= b.cap) {
            chosen = &b;
            break;
        }
    }
    if (!chosen) return false;

    const uint32_t idx = chosen->cursor % chosen->count;
    chosen->cursor = idx + 1u;
    uint32_t buf = chosen->bufs[idx];
    if (buf == 0) {
        orig_glGenBuffers(1, &buf);
        if (buf == 0) return false;
        chosen->bufs[idx] = buf;
        chosen->allocd[idx] = 0;
    }
    orig_glBindBuffer(target, buf);
    if (!chosen->allocd[idx]) {
        orig_glBufferData(target, chosen->cap, nullptr, kGlDynamicDraw);
        chosen->allocd[idx] = 1;
    }
    orig_glBufferSubData(target, 0, size, data);
    return true;
}

void hook_glBufferData(uint32_t target, intptr_t size, const void* data, uint32_t usage) {
    if (is_owner() && data != nullptr && size > 0) {
        constexpr Addr kVaMask = 0x0000ffffffffffffull;
        const Addr base = g_base.load(std::memory_order_relaxed) & kVaMask;
        const Addr ret = reinterpret_cast<Addr>(__builtin_return_address(0)) & kVaMask;
        if (base && target == kGlArrayBuffer && ret == base + kRetBatchVboUpload) {
            if (upload_via_ring(g_vbo_ring, target, size, data)) {
                if (!g_logged_vbo_ring) {
                    g_logged_vbo_ring = true;
                    __android_log_print(ANDROID_LOG_INFO, TAG,
                        "Adreno VBO ring active @ drawBatchedTriangles (first_sz=%ld)",
                        static_cast<long>(size));
                }
                return;
            }
        } else if (base && target == kGlElementArrayBuffer && ret == base + kRetBatchIboUpload) {
            if (upload_via_ring(g_ibo_ring, target, size, data)) {
                if (!g_logged_ibo_ring) {
                    g_logged_ibo_ring = true;
                    __android_log_print(ANDROID_LOG_INFO, TAG,
                        "Adreno IBO ring active @ drawBatchedTriangles (first_sz=%ld)",
                        static_cast<long>(size));
                }
                return;
            }
        }
    }
    orig_glBufferData(target, size, data, usage);
}

void refresh_forced_max_tex() {
    g_forced_max_tex_size = 0;
    char prop[PROP_VALUE_MAX]{};
    const int plen = __system_property_get("debug.akaine.max_tex", prop);
    if (plen > 0) {
        const int32_t val = std::atoi(prop);
        if (val >= 1024 && val <= 16384) {
            g_forced_max_tex_size = val;
            __android_log_print(ANDROID_LOG_INFO, TAG,
                "Forced GL_MAX_TEXTURE_SIZE=%d via debug.akaine.max_tex", val);
            return;
        }
    }
    if (g_files_dir[0] != '\0') {
        char path[560]{};
        std::snprintf(path, sizeof(path), "%s/akaine_force_max_tex", g_files_dir);
        const int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd >= 0) {
            char buf[32]{};
            const ssize_t n = read(fd, buf, sizeof(buf) - 1);
            close(fd);
            if (n > 0) {
                const int32_t val = std::atoi(buf);
                if (val >= 1024 && val <= 16384) {
                    g_forced_max_tex_size = val;
                    __android_log_print(ANDROID_LOG_INFO, TAG,
                        "Forced GL_MAX_TEXTURE_SIZE=%d via debug file", val);
                }
            }
        }
    }
}

void hook_glTexImage2D(
    uint32_t target, int32_t level, int32_t internalformat,
    int32_t width, int32_t height, int32_t border,
    uint32_t format, uint32_t type, const void* pixels) {
    if (!orig_glTexImage2D) return;

    int32_t max_tex = g_forced_max_tex_size;
    if (max_tex <= 0) {
        max_tex = g_gl_max_tex_size;
        if (max_tex <= 0) {
            int32_t queried = 0;
            if (orig_glGetIntegerv) {
                orig_glGetIntegerv(0x0D33u /* GL_MAX_TEXTURE_SIZE */, &queried);
            }
            max_tex = (queried >= 1024 && queried <= 65536) ? queried : 4096;
            g_gl_max_tex_size = max_tex;
            __android_log_print(ANDROID_LOG_INFO, TAG, "Detected GL_MAX_TEXTURE_SIZE=%d", max_tex);
        }
    }

    const bool is_2d_target =
        (target == 0x0DE1u /* GL_TEXTURE_2D */) ||
        (target >= 0x8515u && target <= 0x851Au /* GL_TEXTURE_CUBE_MAP_* */);
    if (!is_2d_target || width <= 0 || height <= 0 || (width <= max_tex && height <= max_tex)) {
        orig_glTexImage2D(target, level, internalformat, width, height, border, format, type, pixels);
        return;
    }

    int32_t dst_w = width;
    int32_t dst_h = height;
    while (dst_w > max_tex) dst_w = (dst_w > 1) ? (dst_w >> 1) : 1;
    while (dst_h > max_tex) dst_h = (dst_h > 1) ? (dst_h >> 1) : 1;

    if (!pixels) {
        orig_glTexImage2D(target, level, internalformat, dst_w, dst_h, border, format, type, nullptr);
        return;
    }

    size_t channels = 0;
    size_t bpp = 0;
    if (type == 0x1401u /* GL_UNSIGNED_BYTE */) {
        switch (format) {
            case 0x1908u /* GL_RGBA */: channels = 4; bpp = 4; break;
            case 0x1907u /* GL_RGB */: channels = 3; bpp = 3; break;
            case 0x8227u /* GL_RG */:
            case 0x190Au /* GL_LUMINANCE_ALPHA */: channels = 2; bpp = 2; break;
            case 0x1903u /* GL_RED */:
            case 0x1906u /* GL_ALPHA */:
            case 0x1909u /* GL_LUMINANCE */: channels = 1; bpp = 1; break;
            default: break;
        }
    } else if (type == 0x8033u /* GL_UNSIGNED_SHORT_4_4_4_4 */ ||
               type == 0x8034u /* GL_UNSIGNED_SHORT_5_5_5_1 */ ||
               type == 0x8363u /* GL_UNSIGNED_SHORT_5_6_5 */) {
        channels = 0;
        bpp = 2;
    }

    if (bpp == 0) {
        orig_glTexImage2D(target, level, internalformat, width, height, border, format, type, pixels);
        return;
    }

    int32_t prev_align = 4;
    if (orig_glGetIntegerv) {
        orig_glGetIntegerv(0x0CF5u /* GL_UNPACK_ALIGNMENT */, &prev_align);
    }
    if (prev_align != 1 && prev_align != 2 && prev_align != 4 && prev_align != 8) {
        prev_align = 4;
    }
    const size_t align_u = static_cast<size_t>(prev_align);
    const size_t src_stride = ((static_cast<size_t>(width) * bpp) + (align_u - 1u)) & ~(align_u - 1u);
    const size_t dst_stride = static_cast<size_t>(dst_w) * bpp;
    const size_t dst_bytes = dst_stride * static_cast<size_t>(dst_h);
    uint8_t* dst = static_cast<uint8_t*>(std::malloc(dst_bytes));
    if (!dst) {
        orig_glTexImage2D(target, level, internalformat, width, height, border, format, type, pixels);
        return;
    }

    const uint8_t* src = static_cast<const uint8_t*>(pixels);
    if (channels > 0) {
        for (int32_t dy = 0; dy < dst_h; ++dy) {
            int32_t sy0 = static_cast<int32_t>((static_cast<int64_t>(dy) * height) / dst_h);
            int32_t sy1 = static_cast<int32_t>((static_cast<int64_t>(dy + 1) * height) / dst_h);
            if (sy1 <= sy0) sy1 = sy0 + 1;
            if (sy1 > height) sy1 = height;
            uint8_t* out_row = dst + static_cast<size_t>(dy) * dst_stride;
            for (int32_t dx = 0; dx < dst_w; ++dx) {
                int32_t sx0 = static_cast<int32_t>((static_cast<int64_t>(dx) * width) / dst_w);
                int32_t sx1 = static_cast<int32_t>((static_cast<int64_t>(dx + 1) * width) / dst_w);
                if (sx1 <= sx0) sx1 = sx0 + 1;
                if (sx1 > width) sx1 = width;
                uint32_t sum[4] = {0, 0, 0, 0};
                uint32_t cnt = 0;
                for (int32_t sy = sy0; sy < sy1; ++sy) {
                    const uint8_t* srow = src + static_cast<size_t>(sy) * src_stride;
                    for (int32_t sx = sx0; sx < sx1; ++sx) {
                        const uint8_t* sp = srow + static_cast<size_t>(sx) * channels;
                        for (size_t c = 0; c < channels; ++c) {
                            sum[c] += sp[c];
                        }
                        ++cnt;
                    }
                }
                const uint32_t half = cnt >> 1;
                uint8_t* dp = out_row + static_cast<size_t>(dx) * channels;
                for (size_t c = 0; c < channels; ++c) {
                    dp[c] = static_cast<uint8_t>((sum[c] + half) / cnt);
                }
            }
        }
    } else {
        for (int32_t dy = 0; dy < dst_h; ++dy) {
            int32_t sy = static_cast<int32_t>((static_cast<int64_t>(dy) * height + (height >> 1)) / dst_h);
            if (sy >= height) sy = height - 1;
            const uint8_t* srow = src + static_cast<size_t>(sy) * src_stride;
            uint8_t* out_row = dst + static_cast<size_t>(dy) * dst_stride;
            for (int32_t dx = 0; dx < dst_w; ++dx) {
                int32_t sx = static_cast<int32_t>((static_cast<int64_t>(dx) * width + (width >> 1)) / dst_w);
                if (sx >= width) sx = width - 1;
                const uint8_t* sp = srow + static_cast<size_t>(sx) * 2u;
                uint8_t* dp = out_row + static_cast<size_t>(dx) * 2u;
                dp[0] = sp[0];
                dp[1] = sp[1];
            }
        }
    }

    if (prev_align != 1 && orig_glPixelStorei) {
        orig_glPixelStorei(0x0CF5u /* GL_UNPACK_ALIGNMENT */, 1);
    }
    orig_glTexImage2D(target, level, internalformat, dst_w, dst_h, border, format, type, dst);
    if (prev_align != 1 && orig_glPixelStorei) {
        orig_glPixelStorei(0x0CF5u /* GL_UNPACK_ALIGNMENT */, prev_align);
    }
    std::free(dst);

    if (g_tex_downscale_logs < 16u) {
        ++g_tex_downscale_logs;
        __android_log_print(ANDROID_LOG_INFO, TAG,
            "Auto-downscaled oversized GL texture: %dx%d -> %dx%d (max=%d fmt=0x%x)",
            width, height, dst_w, dst_h, max_tex, format);
    }
}

int locate_core(dl_phdr_info* module, size_t, void* result) {
    const char* path = module->dlpi_name;
    if (!path) return 0;
    const char* slash = std::strrchr(path, '/');
    if (std::strcmp(slash ? slash + 1 : path, "libcocos2dcpp.so")) return 0;
    bool ok_rx = false, ok_rw = false;
    for (size_t i = 0; i < module->dlpi_phnum; ++i) {
        const auto& p = module->dlpi_phdr[i];
        if (p.p_type != PT_LOAD) continue;
        if (!p.p_vaddr && p.p_flags == (PF_R | PF_X) && p.p_filesz == kRxEnd && p.p_memsz == kRxEnd) ok_rx = true;
        if (p.p_vaddr == kRwVa && p.p_flags == (PF_R | PF_W)) ok_rw = true;
    }
    if (!ok_rx || !ok_rw) return 1;
    *static_cast<Addr*>(result) = module->dlpi_addr;
    return 1;
}

// One-shot: prepareNative runs again on every engine re-entry, and the Java worker
// already guards itself, but re-arming here would make the fetch thread restart and
// re-post the same announcement.
static bool g_notice_fetch_started = false;

void start_notice_fetch(JNIEnv* env) {
    if (!env || g_notice_fetch_started) return;
    jclass cls = env->FindClass("org/cocos2dx/lib/AkaineNotice73");
    if (!cls || env->ExceptionCheck()) {
        env->ExceptionClear();
        if (cls) env->DeleteLocalRef(cls);
        __android_log_print(ANDROID_LOG_WARN, TAG, "Notice class unavailable");
        return;
    }
    jmethodID start = env->GetStaticMethodID(cls, "start", "()V");
    if (!start || env->ExceptionCheck()) {
        env->ExceptionClear();
        env->DeleteLocalRef(cls);
        __android_log_print(ANDROID_LOG_WARN, TAG, "Notice start() unavailable");
        return;
    }
    g_notice_fetch_started = true;
    env->CallStaticVoidMethod(cls, start);
    if (env->ExceptionCheck()) {
        env->ExceptionClear();
        __android_log_print(ANDROID_LOG_WARN, TAG, "Notice start() threw");
    }
    env->DeleteLocalRef(cls);
}

void cache_files_dir(JNIEnv* env) {
    if (!env || g_files_dir[0] != '\0') return;
    jclass helper_cls = env->FindClass("org/cocos2dx/lib/Cocos2dxHelper");
    if (!helper_cls || env->ExceptionCheck()) {
        env->ExceptionClear();
        return;
    }
    jmethodID get_act = env->GetStaticMethodID(helper_cls, "getActivity", "()Landroid/app/Activity;");
    jobject act = (get_act && !env->ExceptionCheck()) ? env->CallStaticObjectMethod(helper_cls, get_act) : nullptr;
    env->DeleteLocalRef(helper_cls);
    if (!act || env->ExceptionCheck()) {
        env->ExceptionClear();
        if (act) env->DeleteLocalRef(act);
        return;
    }
    jclass act_cls = env->GetObjectClass(act);
    jmethodID get_files = act_cls ? env->GetMethodID(act_cls, "getFilesDir", "()Ljava/io/File;") : nullptr;
    jobject file_obj = (get_files && !env->ExceptionCheck()) ? env->CallObjectMethod(act, get_files) : nullptr;
    if (act_cls) env->DeleteLocalRef(act_cls);
    env->DeleteLocalRef(act);
    if (!file_obj || env->ExceptionCheck()) {
        env->ExceptionClear();
        if (file_obj) env->DeleteLocalRef(file_obj);
        return;
    }
    jclass file_cls = env->GetObjectClass(file_obj);
    jmethodID get_abs = file_cls ? env->GetMethodID(file_cls, "getAbsolutePath", "()Ljava/lang/String;") : nullptr;
    jstring path_str = (get_abs && !env->ExceptionCheck())
        ? static_cast<jstring>(env->CallObjectMethod(file_obj, get_abs)) : nullptr;
    if (file_cls) env->DeleteLocalRef(file_cls);
    env->DeleteLocalRef(file_obj);
    if (!path_str || env->ExceptionCheck()) {
        env->ExceptionClear();
        if (path_str) env->DeleteLocalRef(path_str);
        return;
    }
    const char* utf = env->GetStringUTFChars(path_str, nullptr);
    if (utf) {
        const size_t n = std::strlen(utf);
        if (n > 0 && n < 440) {
            std::memcpy(g_files_dir, utf, n + 1);
        }
        env->ReleaseStringUTFChars(path_str, utf);
    }
    env->DeleteLocalRef(path_str);
}

bool patch_slot(Addr slot_addr, void* replacement, void** saved_orig,
                Addr expected_orig = 0, const char* sym_fallback = nullptr) {
    const long pg = sysconf(_SC_PAGESIZE);
    if (pg != 4096 && pg != 16384) return false;
    const Addr page = slot_addr & ~static_cast<Addr>(pg - 1);
    const Addr cur_raw = *reinterpret_cast<const Addr*>(slot_addr);
    if (expected_orig && cur_raw != expected_orig) {
        __android_log_print(ANDROID_LOG_ERROR, TAG,
            "Pin mismatch @ %p: got=%p expected=%p",
            reinterpret_cast<void*>(slot_addr),
            reinterpret_cast<void*>(cur_raw),
            reinterpret_cast<void*>(expected_orig));
        return false;
    }
    if (mprotect(reinterpret_cast<void*>(page), static_cast<size_t>(pg), PROT_READ | PROT_WRITE) != 0) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "mprotect failed @ %p", reinterpret_cast<void*>(slot_addr));
        return false;
    }
    Addr cur = cur_raw;
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (sym_fallback && cur >= base && cur < base + 0x1c00000) {
        void* sym = dlsym(RTLD_DEFAULT, sym_fallback);
        if (sym) cur = reinterpret_cast<Addr>(sym);
    }
    if (saved_orig) *saved_orig = reinterpret_cast<void*>(cur);
    __atomic_store_n(reinterpret_cast<Addr*>(slot_addr), reinterpret_cast<Addr>(replacement), __ATOMIC_RELEASE);
    if (kRelroEnd > kRelroStart && page >= base + kRelroStart && page + static_cast<Addr>(pg) <= base + kRelroEnd) {
        mprotect(reinterpret_cast<void*>(page), static_cast<size_t>(pg), PROT_READ);
    }
    return true;
}

void resolve_gl_fn(Addr base, Addr got_off, const char* sym_name, void** out_fn) {
    void* fn = dlsym(RTLD_DEFAULT, sym_name);
    if (!fn && base) {
        const Addr cur = *reinterpret_cast<const Addr*>(base + got_off);
        if (cur && !(cur >= base && cur < base + 0x1c00000)) {
            fn = reinterpret_cast<void*>(cur);
        }
    }
    *out_fn = fn;
}

} // namespace

extern "C" JNIEXPORT jboolean JNICALL
Java_org_cocos2dx_lib_AkainePerf73_prepareNative(JNIEnv* env, jclass) {
    g_owner_thread.store(pthread_self(), std::memory_order_release);
    g_vbo_ring.reset_handles();
    g_ibo_ring.reset_handles();
    g_last_egl_ctx = fn_eglGetCurrentContext ? fn_eglGetCurrentContext() : nullptr;
    g_gl_max_tex_size = 0;
    cache_files_dir(env);
    refresh_forced_max_tex();

    g_predict_head = 0;
    g_predict_tail = 0;
    g_last_pred_song = 0;
    g_last_pred_diff = 0xffffffffu;
    g_cand_pred_song = 0;
    g_cand_pred_diff = 0xffffffffu;
    g_cand_pred_since_ns = 0;
    g_last_equipped_char_id = -1;
    g_predict_pending_pin = false;
    g_pack_scroll_frame = 0;
    g_song_scroll_frame = 0;
    g_song_group_scroll_frame = 0;
    g_last_scroll_active_ns = 0;
    g_lru_last_scene = 0;
    g_lru_scene_enter_ns = 0;
    g_prewarm_next_ns = 0;
    g_prewarm_start_logged = false;
    reset_chat_ui_ptrs();
    init_chat_jni(env);
    g_notice_shown_ver = -1;

    if (g_installed.load(std::memory_order_acquire)) {
        release_all_tex_pins(true);
        g_prewarm_cursor = 0;
        g_prewarm_queued = 0;
        g_prewarm_done_logged = false;
        // Re-entry skips the whole install path below, so the announcement has to be
        // kicked here too - otherwise a player whose first prepareNative happened
        // before the route was derived never fetches /notice/me at all.
        start_notice_fetch(env);
        return JNI_TRUE;
    }

    Addr base = 0;
    dl_iterate_phdr(locate_core, &base);
    if (!base) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "libcocos2dcpp.so validation failed");
        return JNI_FALSE;
    }
    g_base.store(base, std::memory_order_release);
    derive_api_origin(base);
    init_memory_tier();
    g_jacket_helper_ok =
        (*reinterpret_cast<const uint32_t*>(base + kFnGetJacketPath) == kPinJacket0) &&
        (*reinterpret_cast<const uint32_t*>(base + kFnGetJacketPath + 0x28) == kPinJacket28);
    g_char_mgr_ok =
        (*reinterpret_cast<const uint32_t*>(base + kPinCharMgrAddr0) == kPinCharMgrWord0) &&
        (*reinterpret_cast<const uint32_t*>(base + kPinCharMgrAddr8) == kPinCharMgrWord8);
    g_chat_ui_pins_ok =
        (*reinterpret_cast<const uint32_t*>(base + kFnSpriteCreate) == 0xa9be7bfdu) &&
        (*reinterpret_cast<const uint32_t*>(base + kFnScale9Create) == 0xa9be7bfdu) &&
        (*reinterpret_cast<const uint32_t*>(base + kFnLabelCreateWithTTF) == 0xfc1d0fe8u);
    g_file_utils_ok =
        (*reinterpret_cast<const uint32_t*>(base + kFnFileUtilsGetInstance) == kPinFileUtils0) &&
        (*reinterpret_cast<const uint32_t*>(base + kFnFileUtilsGetInstance + 0x10) == kPinFileUtils10);
    std::memset(g_pin_hash, 0xff, sizeof(g_pin_hash));

    fn_eglGetCurrentContext = reinterpret_cast<void* (*)()>(dlsym(RTLD_DEFAULT, "eglGetCurrentContext"));
    if (fn_eglGetCurrentContext) {
        g_last_egl_ctx = fn_eglGetCurrentContext();
    }

    resolve_gl_fn(base, kGotGenBuffers, "glGenBuffers", reinterpret_cast<void**>(&orig_glGenBuffers));
    resolve_gl_fn(base, kGotBindBuffer, "glBindBuffer", reinterpret_cast<void**>(&orig_glBindBuffer));
    resolve_gl_fn(base, kGotDeleteBuffers, "glDeleteBuffers", reinterpret_cast<void**>(&orig_glDeleteBuffers));
    resolve_gl_fn(base, kGotBufferSubData, "glBufferSubData", reinterpret_cast<void**>(&orig_glBufferSubData));
    resolve_gl_fn(base, kGotGetIntegerv, "glGetIntegerv", reinterpret_cast<void**>(&orig_glGetIntegerv));
    resolve_gl_fn(base, kGotPixelStorei, "glPixelStorei", reinterpret_cast<void**>(&orig_glPixelStorei));

    bool ok = true;
    ok &= patch_slot(base + kVtDisplayLinkDirector + 0x38,
                     reinterpret_cast<void*>(&hook_mainLoop),
                     reinterpret_cast<void**>(&orig_mainLoop));
    ok &= patch_slot(base + kVtPackSelectionCell + 0x338,
                     reinterpret_cast<void*>(&hook_packCellVisit),
                     reinterpret_cast<void**>(&orig_packCellVisit),
                     base + kOrigWidgetVisit);
    ok &= patch_slot(base + kVtSongSelectionCell + 0x338,
                     reinterpret_cast<void*>(&hook_songCellVisit),
                     reinterpret_cast<void**>(&orig_songCellVisit),
                     base + kOrigWidgetVisit);
    ok &= patch_slot(base + kVtSongGroupCell + 0x338,
                     reinterpret_cast<void*>(&hook_songGroupCellVisit),
                     reinterpret_cast<void**>(&orig_songGroupCellVisit),
                     base + kOrigWidgetVisit);
    ok &= patch_slot(base + kVtDiffClosure + 0x30,
                     reinterpret_cast<void*>(&hook_diffClosureInvoke),
                     reinterpret_cast<void**>(&orig_diffClosureInvoke),
                     base + kOrigDiffClosureInvoke);
    ok &= patch_slot(base + kVtSongDelegate + 0x30,
                     reinterpret_cast<void*>(&hook_songSelectedThunk),
                     reinterpret_cast<void**>(&orig_songSelectedThunk),
                     base + kOrigSongSelectedThunk);
    ok &= patch_slot(base + kVtResult + 0x10,
                     reinterpret_cast<void*>(&hook_resultInit),
                     reinterpret_cast<void**>(&orig_resultInit),
                     base + kOrigResultInit);
    ok &= patch_slot(base + kVtAfGetClosure + 0x30,
                     reinterpret_cast<void*>(&hook_aprilFoolsGet),
                     reinterpret_cast<void**>(&orig_afGet),
                     base + kOrigAfGet);
    ok &= patch_slot(base + kVtAfSetClosure + 0x30,
                     reinterpret_cast<void*>(&hook_aprilFoolsSet),
                     reinterpret_cast<void**>(&orig_afSet),
                     base + kOrigAfSet);

    ok &= patch_slot(base + kGotBufferData, reinterpret_cast<void*>(&hook_glBufferData),
                     reinterpret_cast<void**>(&orig_glBufferData), 0, "glBufferData");
    ok &= patch_slot(base + kGotTexImage2D, reinterpret_cast<void*>(&hook_glTexImage2D),
                     reinterpret_cast<void**>(&orig_glTexImage2D), 0, "glTexImage2D");

    const bool af_pref = read_april_fools_pref();
    if (af_pref) {
        enqueue_af_jackets();
    }

    g_installed.store(ok, std::memory_order_release);
    __android_log_print(ANDROID_LOG_INFO, TAG,
        "Hooks active (base=%p files_dir=%s ok=%d mode=" AKAINE_PERF_MODE "-r18-x10 tier=%c tex_budget=%lluMB avail=%lluMB static_prewarm=%d predictive=%d jacket_pin=%d char_pin=%d file_pin=%d af_pref=%d chat_jni=%d chat_ui_pins=%d api=%s)",
        reinterpret_cast<void*>(base),
        g_files_dir[0] ? g_files_dir : "<unset>",
        ok ? 1 : 0,
        g_mem_tier,
        static_cast<unsigned long long>(g_tex_budget_bytes / (1024ull * 1024ull)),
        static_cast<unsigned long long>(g_init_avail_mb),
        g_static_prewarm_enabled ? 1 : 0,
        g_predictive_enabled ? 1 : 0,
        g_jacket_helper_ok ? 1 : 0,
        g_char_mgr_ok ? 1 : 0,
        g_file_utils_ok ? 1 : 0,
        af_pref ? 1 : 0,
        g_chat_cls ? 1 : 0,
        g_chat_ui_pins_ok ? 1 : 0,
        g_api_origin);
    // Only now is g_api_origin known; the fetch worker reads it through
    // nativeNoticeApiOrigin(), so starting it any earlier makes every attempt a no-op.
    start_notice_fetch(env);
    return ok ? JNI_TRUE : JNI_FALSE;
}

extern "C" JNIEXPORT void JNICALL
Java_org_cocos2dx_lib_AkaineLinkPlayChat73_nativeOnChatPayload(
    JNIEnv* env, jclass, jstring jroom, jint jseq, jstring jencoded) {
    if (!env) return;
    const char* room_utf = jroom ? env->GetStringUTFChars(jroom, nullptr) : nullptr;
    const char* enc_utf = jencoded ? env->GetStringUTFChars(jencoded, nullptr) : nullptr;

    const int64_t now_ns = monotonic_now_ns();
    pthread_mutex_lock(&g_chat_mu);
    if (room_utf && room_utf[0] && g_chat_room_code[0] && std::strcmp(room_utf, g_chat_room_code) != 0) {
        pthread_mutex_unlock(&g_chat_mu);
        if (room_utf) env->ReleaseStringUTFChars(jroom, room_utf);
        if (enc_utf) env->ReleaseStringUTFChars(jencoded, enc_utf);
        return;
    }
    if (enc_utf && enc_utf[0]) {
        const char* p = enc_utf;
        while (*p) {
            const char* nl = std::strchr(p, '\n');
            const size_t line_len = nl ? static_cast<size_t>(nl - p) : std::strlen(p);
            if (line_len > 0) {
                char line[384]{};
                const size_t cp = (line_len < sizeof(line) - 1) ? line_len : (sizeof(line) - 1);
                std::memcpy(line, p, cp);
                line[cp] = '\0';

                char* t1 = std::strchr(line, '\t');
                char* t2 = t1 ? std::strchr(t1 + 1, '\t') : nullptr;
                char* t3 = t2 ? std::strchr(t2 + 1, '\t') : nullptr;
                if (t1 && t2 && t3) {
                    *t1 = '\0';
                    *t2 = '\0';
                    *t3 = '\0';
                    const int32_t seq = std::atoi(line);
                    const int32_t pidx = std::atoi(t1 + 1);
                    const char* name = t2 + 1;
                    const char* text = t3 + 1;
                    if (seq > g_chat_last_seq && text[0] != '\0') {
                        g_chat_last_seq = seq;
                        if (g_chat_count >= kChatCap) {
                            std::memmove(&g_chat_msgs[0], &g_chat_msgs[1], (kChatCap - 1) * sizeof(ChatMsg));
                            g_chat_count = kChatCap - 1;
                        }
                        ChatMsg& dst = g_chat_msgs[g_chat_count++];
                        dst.seq = seq;
                        dst.player_index = pidx;
                        std::snprintf(dst.name, sizeof(dst.name), "%s", name);
                        std::snprintf(dst.text, sizeof(dst.text), "%s", text);
                        if (!g_chat_panel_open) {
                            ++g_chat_unread;
                        }
                        std::snprintf(g_chat_bubble_text, sizeof(g_chat_bubble_text), "%s: %s", dst.name, dst.text);
                        g_chat_bubble_expire_ns = now_ns + 4000000000ll;
                        g_chat_ui_dirty = true;
                    }
                }
            }
            if (!nl) break;
            p = nl + 1;
        }
    }
    if (jseq > g_chat_last_seq) {
        g_chat_last_seq = jseq;
    }
    pthread_mutex_unlock(&g_chat_mu);

    if (room_utf) env->ReleaseStringUTFChars(jroom, room_utf);
    if (enc_utf) env->ReleaseStringUTFChars(jencoded, enc_utf);
}

extern "C" JNIEXPORT void JNICALL
Java_org_cocos2dx_lib_AkaineLinkPlayChat73_nativeOnSendError(JNIEnv*, jclass, jint err_code) {
    const int64_t now_ns = monotonic_now_ns();
    pthread_mutex_lock(&g_chat_mu);
    if (err_code == 1299) {
        std::snprintf(g_chat_notice, sizeof(g_chat_notice), "Slow down...");
    } else if (err_code == 1298) {
        std::snprintf(g_chat_notice, sizeof(g_chat_notice), "Invalid message");
    } else if (err_code == 108) {
        std::snprintf(g_chat_notice, sizeof(g_chat_notice), "Room disconnected");
    } else {
        std::snprintf(g_chat_notice, sizeof(g_chat_notice), "Send failed (%d)", static_cast<int>(err_code));
    }
    g_chat_notice_expire_ns = now_ns + 2500000000ll;
    g_chat_ui_dirty = true;
    pthread_mutex_unlock(&g_chat_mu);
}

static size_t append_json_escaped(char* dst, size_t cap, size_t pos, const char* s) {
    auto put = [&](char c) {
        if (pos + 1 < cap) dst[pos] = c;
        ++pos;
    };
    put('"');
    if (s) {
        for (const unsigned char* p = reinterpret_cast<const unsigned char*>(s); *p; ++p) {
            if (*p == '"' || *p == '\\') {
                put('\\');
                put(static_cast<char>(*p));
            } else if (*p < 0x20u) {
                put(' ');
            } else {
                put(static_cast<char>(*p));
            }
        }
    }
    put('"');
    if (pos < cap) dst[pos] = '\0';
    else if (cap > 0) dst[cap - 1] = '\0';
    return pos;
}

extern "C" __attribute__((visibility("default")))
void* akaine_perf73_song_selected_thunk_ptr() {
    return reinterpret_cast<void*>(&hook_songSelectedThunk);
}

extern "C" __attribute__((visibility("default")))
int akaine_perf73_april_fools_get() {
    return read_april_fools_pref() ? 1 : 0;
}

extern "C" __attribute__((visibility("default")))
int akaine_perf73_april_fools_set(int enabled, int show_dialog) {
    if (!g_installed.load(std::memory_order_acquire) || !is_owner()) return 0;
    set_april_fools_pref(enabled != 0, show_dialog != 0);
    return 1;
}

extern "C" __attribute__((visibility("default")))
int akaine_perf73_chat_send(const char* text) {
    if (!text || !text[0] || !g_installed.load(std::memory_order_acquire)) return 0;
    return jni_enqueue_chat_send(text) ? 1 : 0;
}

extern "C" __attribute__((visibility("default")))
int akaine_perf73_chat_set_panel(int open) {
    if (!g_installed.load(std::memory_order_acquire)) return 0;
    pthread_mutex_lock(&g_chat_mu);
    g_chat_panel_open = (open != 0);
    if (g_chat_panel_open) g_chat_unread = 0;
    g_chat_ui_dirty = true;
    pthread_mutex_unlock(&g_chat_mu);
    return 1;
}

extern "C" __attribute__((visibility("default")))
int akaine_perf73_chat_snapshot(char* out_buf, int out_cap) {
    if (!out_buf || out_cap <= 2) return 0;
    const size_t cap = static_cast<size_t>(out_cap);
    size_t pos = 0;

    auto append_raw = [&](const char* s) {
        const size_t n = std::strlen(s);
        if (pos + n < cap) {
            std::memcpy(out_buf + pos, s, n);
            out_buf[pos + n] = '\0';
        }
        pos += n;
    };

    pthread_mutex_lock(&g_chat_mu);
    char hdr[160]{};
    std::snprintf(hdr, sizeof(hdr),
        "{\"active\":%s,\"panel_open\":%s,\"seq\":%d,\"unread\":%d,\"room_code\":",
        g_chat_synced_active ? "true" : "false",
        g_chat_panel_open ? "true" : "false",
        g_chat_last_seq,
        g_chat_unread);
    append_raw(hdr);
    pos = append_json_escaped(out_buf, cap, pos, g_chat_room_code);
    append_raw(",\"messages\":[");
    for (size_t i = 0; i < g_chat_count; ++i) {
        if (i > 0) append_raw(",");
        char mh[96]{};
        std::snprintf(mh, sizeof(mh), "{\"seq\":%d,\"player_index\":%d,\"name\":",
            g_chat_msgs[i].seq, g_chat_msgs[i].player_index);
        append_raw(mh);
        pos = append_json_escaped(out_buf, cap, pos, g_chat_msgs[i].name);
        append_raw(",\"text\":");
        pos = append_json_escaped(out_buf, cap, pos, g_chat_msgs[i].text);
        append_raw("}");
    }
    append_raw("]}");
    pthread_mutex_unlock(&g_chat_mu);

    if (pos >= cap) {
        out_buf[cap - 1] = '\0';
        return 0;
    }
    return static_cast<int>(pos);
}

extern "C" JNIEXPORT void JNICALL
Java_org_cocos2dx_lib_AkainePerf73_nativeRewardChanged(JNIEnv*, jclass) {
    reward_pending.store(true);
}

// ---- notice JNI entries -----------------------------------------------------------
// Must live inside the AKAINE_PERF_IS_731 branch: the #else half of this file is not
// compiled for the 7.3.1 client, and placing them there made them silently disappear
// from libakaine_perf73.so (and --gc-sections then dropped show_notice_dialog too).
extern "C" JNIEXPORT jstring JNICALL
Java_org_cocos2dx_lib_AkainePerf73_nativeNoticeApiOrigin(JNIEnv* env, jclass) {
    if (!g_api_origin[0]) return env->NewStringUTF("");
    return env->NewStringUTF(g_api_origin);
}

// Called from Java once GET /notice/me has been parsed. ver<=0 means "no notice".
extern "C" JNIEXPORT void JNICALL
Java_org_cocos2dx_lib_AkainePerf73_nativeSetNotice(
        JNIEnv* env, jclass, jint ver, jstring title, jstring body) {
    if (ver <= 0) {
        g_notice_ver.store(0, std::memory_order_release);
        return;
    }
    if (title) {
        const char* t = env->GetStringUTFChars(title, nullptr);
        if (t) {
            std::snprintf(g_notice_title, sizeof(g_notice_title), "%s", t);
            env->ReleaseStringUTFChars(title, t);
        }
    } else {
        g_notice_title[0] = '\0';
    }
    if (!body) {
        g_notice_body[0] = '\0';
        return;
    }
    const char* b = env->GetStringUTFChars(body, nullptr);
    if (!b) return;
    std::snprintf(g_notice_body, sizeof(g_notice_body), "%s", b);
    env->ReleaseStringUTFChars(body, b);
    g_notice_ver.store(static_cast<int32_t>(ver), std::memory_order_release);
    g_notice_pending.store(true, std::memory_order_release);
    __android_log_print(ANDROID_LOG_INFO, TAG, "Notice staged ver=%d body=%zu bytes",
                        static_cast<int>(ver), std::strlen(g_notice_body));
}


#else

namespace {

using Addr = uintptr_t;

constexpr const char* TAG = "AkainePerf73";

struct VboSizeSlot {
    uint32_t buf = 0xffffffffu;
    intptr_t size = -1;
};

std::atomic<Addr> g_base{0};
std::atomic<bool> g_installed{false};
std::atomic<pthread_t> g_owner_thread{0};

float g_win_w = 1280.0f;
float g_win_h = 720.0f;
uint64_t g_frame_count = 0;

uint32_t g_array_buf = 0xffffffffu;
VboSizeSlot g_vbo_sizes[256]{};

using FnMainLoop = void (*)(Addr);
using FnVisit5 = void (*)(Addr, Addr, const float*, uint32_t, uint32_t);
using FnGetLocalMat = const float* (*)(Addr);

FnMainLoop orig_mainLoop = nullptr;
FnVisit5 orig_packCellVisit = nullptr;
FnVisit5 orig_songCellVisit = nullptr;

void (*orig_glBindBuffer)(uint32_t, uint32_t) = nullptr;
void (*orig_glDeleteBuffers)(int32_t, const uint32_t*) = nullptr;
void (*orig_glBufferData)(uint32_t, intptr_t, const void*, uint32_t) = nullptr;
void (*orig_glBufferSubData)(uint32_t, intptr_t, intptr_t, const void*) = nullptr;

inline bool is_owner() {
    return pthread_self() == g_owner_thread.load(std::memory_order_relaxed);
}

inline int64_t monotonic_now_ns() {
    timespec ts{};
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return static_cast<int64_t>(ts.tv_sec) * 1000000000ll + static_cast<int64_t>(ts.tv_nsec);
}

inline void mul_mat4_2d(const float* p, const float* l, float* out16) {
    for (int col = 0; col < 4; ++col) {
        const float l0 = l[col * 4 + 0];
        const float l1 = l[col * 4 + 1];
        const float l2 = l[col * 4 + 2];
        const float l3 = l[col * 4 + 3];
        out16[col * 4 + 0] = p[0] * l0 + p[4] * l1 + p[8] * l2 + p[12] * l3;
        out16[col * 4 + 1] = p[1] * l0 + p[5] * l1 + p[9] * l2 + p[13] * l3;
        out16[col * 4 + 2] = p[2] * l0 + p[6] * l1 + p[10] * l2 + p[14] * l3;
        out16[col * 4 + 3] = p[3] * l0 + p[7] * l1 + p[11] * l2 + p[15] * l3;
    }
}

inline bool is_rect_outside_ortho(const float* m, float w, float h, float margin) {
    if (std::fabs(m[3]) > 1e-4f || std::fabs(m[7]) > 1e-4f ||
        std::fabs(m[11]) > 1e-4f || std::fabs(m[15] - 1.0f) > 1e-4f) {
        return false;
    }
    if (w <= 0.0f || h <= 0.0f) return false;
    const float tx = m[12], ty = m[13];
    const float ax = m[0] * w, ay = m[1] * w;
    const float bx = m[4] * h, by = m[5] * h;
    const float x0 = tx, x1 = tx + ax, x2 = tx + bx, x3 = tx + ax + bx;
    const float y0 = ty, y1 = ty + ay, y2 = ty + by, y3 = ty + ay + by;
    float minx = x0; if (x1 < minx) minx = x1; if (x2 < minx) minx = x2; if (x3 < minx) minx = x3;
    float maxx = x0; if (x1 > maxx) maxx = x1; if (x2 > maxx) maxx = x2; if (x3 > maxx) maxx = x3;
    float miny = y0; if (y1 < miny) miny = y1; if (y2 < miny) miny = y2; if (y3 < miny) miny = y3;
    float maxy = y0; if (y1 > maxy) maxy = y1; if (y2 > maxy) maxy = y2; if (y3 > maxy) maxy = y3;
    return (maxx < -margin) || (minx > g_win_w + margin) || (maxy < -margin) || (miny > g_win_h + margin);
}

inline bool cell_offscreen(Addr node, const float* parent_mat, float margin) {
    if (!node || !parent_mat) return false;
    if (*reinterpret_cast<const uint8_t*>(node + 0x1c1) == 0) return true;
    const float w = *reinterpret_cast<const float*>(node + 0x5c);
    const float h = *reinterpret_cast<const float*>(node + 0x60);
    const Addr vt = *reinterpret_cast<const Addr*>(node);
    const float* local = reinterpret_cast<FnGetLocalMat>(*reinterpret_cast<const Addr*>(vt + 0x3c8))(node);
    if (!local) return false;
    float world[16];
    mul_mat4_2d(parent_mat, local, world);
    return is_rect_outside_ortho(world, w, h, margin);
}

void hook_mainLoop(Addr director) {
    if ((g_frame_count & 63) == 0) {
        const Addr glview = *reinterpret_cast<const Addr*>(director + 0xf0);
        if (glview) {
            const Addr gv_vt = *reinterpret_cast<const Addr*>(glview);
            if (gv_vt) {
                using FnGetSizeRef = const float* (*)(Addr);
                const float* sz = reinterpret_cast<FnGetSizeRef>(*reinterpret_cast<const Addr*>(gv_vt + 0xb0))(glview);
                if (sz && sz[0] > 100.0f && sz[1] > 100.0f) {
                    g_win_w = sz[0];
                    g_win_h = sz[1];
                }
            }
        }
    }
    ++g_frame_count;
    orig_mainLoop(director);
}

void hook_packCellVisit(Addr self, Addr renderer, const float* parent_mat, uint32_t flags, uint32_t arg4) {
    if (cell_offscreen(self, parent_mat, 160.0f)) return;
    orig_packCellVisit(self, renderer, parent_mat, flags, arg4);
}

void hook_songCellVisit(Addr self, Addr renderer, const float* parent_mat, uint32_t flags, uint32_t arg4) {
    if (cell_offscreen(self, parent_mat, 180.0f)) return;
    orig_songCellVisit(self, renderer, parent_mat, flags, arg4);
}

void hook_glBindBuffer(uint32_t target, uint32_t buf) {
    if (is_owner() && target == 0x8892) g_array_buf = buf;
    orig_glBindBuffer(target, buf);
}

void hook_glDeleteBuffers(int32_t n, const uint32_t* buffers) {
    if (is_owner() && buffers && n > 0) {
        for (int i = 0; i < n; ++i) {
            if (g_array_buf == buffers[i]) g_array_buf = 0xffffffffu;
            auto& vs = g_vbo_sizes[buffers[i] & 255];
            if (vs.buf == buffers[i]) {
                vs.buf = 0xffffffffu;
                vs.size = -1;
            }
        }
    }
    orig_glDeleteBuffers(n, buffers);
}

void hook_glBufferData(uint32_t target, intptr_t size, const void* data, uint32_t usage) {
    if (is_owner() && target == 0x8892 && g_array_buf != 0xffffffffu && g_array_buf != 0) {
        g_vbo_sizes[g_array_buf & 255] = {g_array_buf, size};
    }
    orig_glBufferData(target, size, data, usage);
}

void hook_glBufferSubData(uint32_t target, intptr_t offset, intptr_t size, const void* data) {
    if (is_owner() && target == 0x8892 && offset == 0 && size >= 512 &&
        g_array_buf != 0xffffffffu && g_array_buf != 0) {
        const auto& vs = g_vbo_sizes[g_array_buf & 255];
        if (vs.buf == g_array_buf && vs.size == size) {
            orig_glBufferData(target, size, data, 0x88e0 /* GL_STREAM_DRAW */);
            return;
        }
    }
    orig_glBufferSubData(target, offset, size, data);
}

int locate_core(dl_phdr_info* module, size_t, void* result) {
    const char* path = module->dlpi_name;
    if (!path) return 0;
    const char* slash = std::strrchr(path, '/');
    if (std::strcmp(slash ? slash + 1 : path, "libcocos2dcpp.so")) return 0;
    bool ok_rx = false, ok_rw = false;
    for (size_t i = 0; i < module->dlpi_phnum; ++i) {
        const auto& p = module->dlpi_phdr[i];
        if (p.p_type != PT_LOAD) continue;
        if (!p.p_vaddr && p.p_flags == (PF_R | PF_X) && p.p_filesz == kRxEnd && p.p_memsz == kRxEnd) ok_rx = true;
        if (p.p_vaddr == kRwVa && p.p_flags == (PF_R | PF_W)) ok_rw = true;
    }
    if (!ok_rx || !ok_rw) return 1;
    *static_cast<Addr*>(result) = module->dlpi_addr;
    return 1;
}

bool patch_slot(Addr slot_addr, void* replacement, void** saved_orig, const char* sym_fallback = nullptr) {
    const long pg = sysconf(_SC_PAGESIZE);
    if (pg != 4096 && pg != 16384) return false;
    const Addr page = slot_addr & ~static_cast<Addr>(pg - 1);
    if (mprotect(reinterpret_cast<void*>(page), static_cast<size_t>(pg), PROT_READ | PROT_WRITE) != 0) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "mprotect failed @ %p", reinterpret_cast<void*>(slot_addr));
        return false;
    }
    Addr cur = *reinterpret_cast<const Addr*>(slot_addr);
    const Addr base = g_base.load(std::memory_order_relaxed);
    if (sym_fallback && cur >= base && cur < base + kRwVa + 0x100000) {
        void* sym = dlsym(RTLD_DEFAULT, sym_fallback);
        if (sym) cur = reinterpret_cast<Addr>(sym);
    }
    if (saved_orig) *saved_orig = reinterpret_cast<void*>(cur);
    __atomic_store_n(reinterpret_cast<Addr*>(slot_addr), reinterpret_cast<Addr>(replacement), __ATOMIC_RELEASE);
    if (kRelroEnd > kRelroStart && page >= base + kRelroStart && page + static_cast<Addr>(pg) <= base + kRelroEnd) {
        mprotect(reinterpret_cast<void*>(page), static_cast<size_t>(pg), PROT_READ);
    }
    return true;
}

} // namespace

extern "C" JNIEXPORT jboolean JNICALL
Java_org_cocos2dx_lib_AkainePerf73_prepareNative(JNIEnv*, jclass) {
    g_owner_thread.store(pthread_self(), std::memory_order_release);
    g_array_buf = 0xffffffffu;

    if (g_installed.load(std::memory_order_acquire)) {
        return JNI_TRUE;
    }

    Addr base = 0;
    dl_iterate_phdr(locate_core, &base);
    if (!base) {
        __android_log_print(ANDROID_LOG_ERROR, TAG, "libcocos2dcpp.so validation failed");
        return JNI_FALSE;
    }
    g_base.store(base, std::memory_order_release);

    bool ok = true;
    ok &= patch_slot(base + kVtDisplayLinkDirector + 0x38,
                     reinterpret_cast<void*>(&hook_mainLoop),
                     reinterpret_cast<void**>(&orig_mainLoop));
    ok &= patch_slot(base + kVtPackSelectionCell + 0x338,
                     reinterpret_cast<void*>(&hook_packCellVisit),
                     reinterpret_cast<void**>(&orig_packCellVisit));
    ok &= patch_slot(base + kVtSongSelectionCell + 0x338,
                     reinterpret_cast<void*>(&hook_songCellVisit),
                     reinterpret_cast<void**>(&orig_songCellVisit));
    ok &= patch_slot(base + kGotBindBuffer, reinterpret_cast<void*>(&hook_glBindBuffer),
                     reinterpret_cast<void**>(&orig_glBindBuffer), "glBindBuffer");
    ok &= patch_slot(base + kGotDeleteBuffers, reinterpret_cast<void*>(&hook_glDeleteBuffers),
                     reinterpret_cast<void**>(&orig_glDeleteBuffers), "glDeleteBuffers");
    ok &= patch_slot(base + kGotBufferData, reinterpret_cast<void*>(&hook_glBufferData),
                     reinterpret_cast<void**>(&orig_glBufferData), "glBufferData");
    ok &= patch_slot(base + kGotBufferSubData, reinterpret_cast<void*>(&hook_glBufferSubData),
                     reinterpret_cast<void**>(&orig_glBufferSubData), "glBufferSubData");

    g_installed.store(ok, std::memory_order_release);
    __android_log_print(ANDROID_LOG_INFO, TAG,
        "Hooks active (base=%p ok=%d mode=" AKAINE_PERF_MODE "-reloc)",
        reinterpret_cast<void*>(base), ok ? 1 : 0);
    return ok ? JNI_TRUE : JNI_FALSE;
}

extern "C" JNIEXPORT void JNICALL
Java_org_cocos2dx_lib_AkaineLinkPlayChat73_nativeOnChatPayload(JNIEnv*, jclass, jstring, jint, jstring) {}

extern "C" JNIEXPORT void JNICALL
Java_org_cocos2dx_lib_AkaineLinkPlayChat73_nativeOnSendError(JNIEnv*, jclass, jint) {}

extern "C" __attribute__((visibility("default")))
void* akaine_perf73_song_selected_thunk_ptr() { return nullptr; }

extern "C" __attribute__((visibility("default")))
int akaine_perf73_april_fools_get() { return 0; }

extern "C" __attribute__((visibility("default")))
int akaine_perf73_april_fools_set(int, int) { return 0; }

extern "C" __attribute__((visibility("default")))
int akaine_perf73_chat_send(const char*) { return 0; }

extern "C" __attribute__((visibility("default")))
int akaine_perf73_chat_set_panel(int) { return 0; }

extern "C" __attribute__((visibility("default")))
int akaine_perf73_chat_snapshot(char* out_buf, int out_cap) {
    if (out_buf && out_cap > 2) std::snprintf(out_buf, static_cast<size_t>(out_cap), "{\"active\":false}");
    return 0;
}

#endif

extern "C" JNIEXPORT jlong JNICALL
Java_org_cocos2dx_lib_AkainePerf73_paceCap60(JNIEnv*, jclass, jlong next_target_ns) {
    constexpr int64_t kFrameNs = 16666668ll;
    constexpr int64_t kEarlyWakeNs = 450000ll;
    constexpr int64_t kMaxWaitCapNs = 35000000ll;

    int64_t now = monotonic_now_ns();
    int64_t rem = next_target_ns - now;
    if (rem <= 0) {
        return (now - next_target_ns >= kFrameNs) ? now : next_target_ns;
    }
    if (rem > kMaxWaitCapNs) {
        return now;
    }

    if (rem > kEarlyWakeNs + 400000ll) {
        const int64_t wake_ns = next_target_ns - kEarlyWakeNs;
        timespec ts{};
        ts.tv_sec = static_cast<time_t>(wake_ns / 1000000000ll);
        ts.tv_nsec = static_cast<long>(wake_ns % 1000000000ll);
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, nullptr);
    }

    const int64_t hard_limit = next_target_ns + 2000000ll;
    while (true) {
        now = monotonic_now_ns();
        if (now >= next_target_ns || now >= hard_limit) break;
        if (next_target_ns - now > 150000ll) sched_yield();
    }

    return (now - next_target_ns >= kFrameNs) ? now : next_target_ns;
}
