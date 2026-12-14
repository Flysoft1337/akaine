from __future__ import annotations

import hashlib
import hmac
import json
import math
import random
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional


_SERVER_ROOT = Path(__file__).resolve().parents[1]
if (_SERVER_ROOT / "core" / "ptt_v7.py").is_file():
    import sys as _sys

    if str(_SERVER_ROOT) not in _sys.path:
        _sys.path.insert(0, str(_SERVER_ROOT))
    from core.ptt_v7 import (
        BEST_COUNT,
        TOP_COUNT,
        TOP_WEIGHT,
        potential_v7,
        stored_potential,
    )
else:
    BEST_COUNT = 50
    TOP_COUNT = 10
    TOP_WEIGHT = 2

    def potential_v7(
        ratings: Iterable[float],
        best_count: int = BEST_COUNT,
        top_count: int = TOP_COUNT,
        top_weight: int = TOP_WEIGHT,
        divisor: Optional[float] = None,
    ) -> float:
        if divisor is None:
            divisor = top_count * top_weight + (best_count - top_count)
        best = sorted((max(float(r), 0.0) for r in ratings), reverse=True)[:best_count]
        return (top_weight * sum(best[:top_count]) + sum(best[top_count:])) / divisor

    def stored_potential(value: float) -> int:
        return int(value * 100 + 1e-9)


B50_DIVISOR = float(TOP_COUNT * TOP_WEIGHT + (BEST_COUNT - TOP_COUNT))
WHATIF_MODES = ("safe", "comfort", "push")

if (_SERVER_ROOT / "core" / "account_provisioning.py").is_file():
    import sys as _sys

    if str(_SERVER_ROOT) not in _sys.path:
        _sys.path.insert(0, str(_SERVER_ROOT))
    from core.account_provisioning import (
        BotCoreError,
        MAX_PASSWORD_LENGTH,
        MIN_PASSWORD_LENGTH,
        USERNAME_PATTERN,
        ValidationError,
        provision_account,
        validate_password,
        validate_username,
    )
    from core.password_hash import (
        hash_password as _shared_hash_password,
        verify_password as _shared_verify_password,
    )

    _HAS_SHARED_PROVISIONING = True
else:
    _HAS_SHARED_PROVISIONING = False
    USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9]{3,16}$")
    MIN_PASSWORD_LENGTH = 8
    MAX_PASSWORD_LENGTH = 32
    provision_account = None  # type: ignore[assignment]
    _shared_hash_password = None
    _shared_verify_password = None

MAX_DISCORD_LINKS_PER_ACCOUNT = 3
LINK_MAX_FAILURES = 5
LINK_LOCKOUT_SECONDS = 900
MIN_MEMORIES = 0
MAX_MEMORIES = 9999
MEMORIES_COOLDOWN_SECONDS = 30 * 60
KV_SETTING_CLASS = "setting"
KV_HIDE_GLOBAL_RANK_KEY = "hide_global_rank"
CHART_CACHE_TTL_SECONDS = 300

DIFFICULTY_NAMES = {
    0: "PST",
    1: "PRS",
    2: "FTR",
    3: "BYD",
    4: "ETR",
}

DIFFICULTY_FULL_NAMES = {
    0: "Past",
    1: "Present",
    2: "Future",
    3: "Beyond",
    4: "Eternal",
}

CLEAR_TYPE_NAMES = {
    0: "TRACK LOST",
    1: "NORMAL CLEAR",
    2: "FULL RECALL",
    3: "PURE MEMORY",
    4: "EASY CLEAR",
    5: "HARD CLEAR",
}

CLEAR_TYPE_SHORT = {
    0: "TL",
    1: "NC",
    2: "FR",
    3: "PM",
    4: "EC",
    5: "HC",
}

LEVEL_BUCKET_ORDER = (
    "≤7+",
    "8",
    "8+",
    "9",
    "9+",
    "10",
    "10+",
    "11",
    "11+",
    "12",
)


if not _HAS_SHARED_PROVISIONING:

    class BotCoreError(Exception):
        pass

    class ValidationError(BotCoreError):
        pass


class AuthenticationFailed(BotCoreError):
    pass


class AccountConflict(BotCoreError):
    pass


class PermissionDenied(BotCoreError):
    pass


class AccountNotFound(BotCoreError):
    pass


@dataclass(frozen=True)
class Account:
    discord_id: str
    user_id: int
    username: str
    user_code: str
    created_at: Optional[str] = None
    is_primary: bool = True
    is_default: bool = False


@dataclass(frozen=True)
class Profile:
    user_id: int
    username: str
    user_code: str
    ptt: str
    character_id: Optional[int]
    character_level: Optional[int]
    joined_at: Optional[str]
    best_score_count: int
    recent_play_count: int
    is_public: bool
    server_rank: Optional[int] = None
    b30_avg: float = 0.0
    r10_avg: float = 0.0
    pm_count: int = 0
    fr_count: int = 0
    ex_plus_count: int = 0
    is_char_uncapped: bool = False
    last_song_id: Optional[str] = None
    last_song_title: Optional[str] = None
    last_difficulty: Optional[int] = None
    last_score: Optional[int] = None
    ticket: Optional[int] = None
    b50_ptt: float = 0.0
    top10_avg: float = 0.0
    b50_floor: float = 0.0
    hide_global_rank: bool = False


@dataclass(frozen=True)
class MemoriesUpdateResult:
    account: Account
    previous_memories: int
    new_memories: int
    next_allowed_at: int


@dataclass(frozen=True)
class RankDisplayUpdateResult:
    account: Account
    previous_hidden: bool
    hidden: bool


@dataclass(frozen=True)
class RecentScore:
    song_id: str
    difficulty: str
    score: int
    clear_type: str
    rating: float
    time_played: int
    pure_count: int
    shiny_pure_count: int
    near_count: int
    miss_count: int
    difficulty_id: int = 2
    song_title: str = ""
    constant: Optional[float] = None
    clear_type_id: int = 0
    pb_score: Optional[int] = None
    pb_delta: Optional[int] = None
    b30_rank: Optional[int] = None
    chart_rank: Optional[int] = None
    chart_total_players: int = 0


@dataclass(frozen=True)
class RankingEntry:
    rank: int
    username: str
    ptt: str


@dataclass(frozen=True)
class RankingPage:
    entries: tuple[RankingEntry, ...]
    page: int
    page_count: int
    total_players: int


@dataclass(frozen=True)
class ChartInfo:
    song_id: str
    title: str
    constants: dict[int, float]
    play_count: int = 0
    top_score: Optional[int] = None
    top_player: Optional[str] = None
    top_difficulty: Optional[int] = None
    song_set: str = ""
    is_custom: bool = False


@dataclass(frozen=True)
class ScoreCardData:
    username: str
    user_ptt: str
    song_id: str
    song_title: str
    difficulty_id: int
    difficulty: str
    constant: Optional[float]
    score: int
    grade: str
    clear_type_id: int
    clear_type: str
    clear_short: str
    pure_count: int
    shiny_pure_count: int
    near_count: int
    miss_count: int
    rating: float
    time_played: int
    is_recent: bool
    recent_index: int
    recent_total: int
    pb_score: Optional[int]
    pb_delta: Optional[int]
    b30_rank: Optional[int]
    chart_rank: Optional[int]
    chart_total_players: int
    user_code: str = ""
    character_id: Optional[int] = None
    is_char_uncapped: bool = False
    raw_ptt: int = -1


@dataclass(frozen=True)
class ChartLeaderboardEntry:
    rank: int
    user_id: int
    username: str
    score: int
    grade: str
    clear_short: str
    pure_count: int
    shiny_pure_count: int
    near_count: int
    miss_count: int
    rating: float
    time_played: int


@dataclass(frozen=True)
class ChartLeaderboardPage:
    chart: ChartInfo
    difficulty_id: int
    constant: Optional[float]
    entries: tuple[ChartLeaderboardEntry, ...]
    page: int
    page_count: int
    total_entries: int
    viewer_entry: Optional[ChartLeaderboardEntry]


@dataclass(frozen=True)
class TopScoreEntry:
    rank: int
    b30_rank: Optional[int]
    song_id: str
    song_title: str
    difficulty_id: int
    difficulty: str
    constant: Optional[float]
    score: int
    grade: str
    clear_short: str
    rating: float
    time_played: int
    b50_rank: Optional[int] = None


@dataclass(frozen=True)
class TopScoresPage:
    username: str
    entries: tuple[TopScoreEntry, ...]
    page: int
    page_count: int
    total_entries: int
    b30_avg: float
    b50_ptt: float = 0.0
    top10_avg: float = 0.0
    b50_floor: float = 0.0


@dataclass(frozen=True)
class PlayerSkillProfile:
    raw_ptt: float
    displayed_ptt: float
    next_step_ptt: float
    raw_needed_next_step: float
    top10_avg: float
    top10_floor: float
    b50_ceiling: float
    b50_floor: float
    b50_count: int
    comfort_cc: float
    proven_ex_ceiling: float
    has_ex_history: bool = False


@dataclass(frozen=True)
class WhatIfStep:
    song_id: str
    song_title: str
    difficulty_id: int
    difficulty: str
    constant: float
    current_score: Optional[int]
    target_score: int
    ptt_gain: float
    cumulative_ptt: float


@dataclass(frozen=True)
class WhatIfRecommendation:
    song_id: str
    song_title: str
    difficulty_id: int
    difficulty: str
    constant: float
    current_score: Optional[int]
    target_score: int
    projected_rating: float
    b30_gain: float
    b50_gain: float = 0.0
    just_enough_score: Optional[int] = None
    reaches_goal: bool = False
    b50_slot_tag: str = ""
    reason: str = ""
    is_custom: bool = False


@dataclass(frozen=True)
class WhatIfSummary:
    username: str
    ptt: str
    b30_avg: float
    r10_avg: float
    b30_ceiling: float
    b30_floor: float
    b30_count: int
    recommendations: tuple[WhatIfRecommendation, ...]
    b50_ptt: float = 0.0
    top10_avg: float = 0.0
    top10_floor: float = 0.0
    b50_floor: float = 0.0
    b50_count: int = 0
    comfort_cc: float = 8.0
    proven_ex_ceiling: float = 8.5
    effective_max_cc: float = 8.5
    mode: str = "safe"
    goal_ptt: float = 0.0
    raw_needed_to_goal: float = 0.0
    step_plan: tuple[WhatIfStep, ...] = ()
    include_custom: bool = False
    has_custom_catalogue: bool = False
    fallback_used: bool = False


@dataclass(frozen=True)
class WhatIfChartResult:
    username: str
    chart: ChartInfo
    difficulty_id: int
    constant: float
    b30_avg: float
    b30_floor: float
    current_pb: Optional[int]
    current_rating: float
    score_to_enter_b30: Optional[int]
    milestones: tuple[tuple[str, Optional[int]], ...]
    simulated_score: Optional[int]
    simulated_rating: Optional[float]
    simulated_new_b30: Optional[float]
    simulated_b30_delta: Optional[float]
    b50_ptt: float = 0.0
    top10_floor: float = 0.0
    b50_floor: float = 0.0
    b50_rank: Optional[int] = None
    score_to_enter_b50: Optional[int] = None
    score_to_enter_top10: Optional[int] = None
    next_step_ptt: float = 0.0
    score_for_next_step: Optional[int] = None
    simulated_new_b50: Optional[float] = None
    simulated_b50_delta: Optional[float] = None


@dataclass(frozen=True)
class ProgressBucket:
    label: str
    total_charts: int
    played: int
    cleared: int
    ex_count: int
    ex_plus_count: int
    fr_count: int
    pm_count: int


@dataclass(frozen=True)
class ProgressSummary:
    username: str
    difficulty_filter: Optional[int]
    buckets: tuple[ProgressBucket, ...]
    total_played: int
    total_pm: int
    total_fr: int
    total_ex_plus: int


@dataclass(frozen=True)
class CompareResult:
    chart: ChartInfo
    difficulty_id: int
    constant: Optional[float]
    left_username: str
    left_score: Optional[ScoreCardData]
    right_username: Optional[str]
    right_score: Optional[ScoreCardData]


if not _HAS_SHARED_PROVISIONING:

    def validate_username(username: str) -> str:
        value = username.strip()
        if not USERNAME_PATTERN.fullmatch(value):
            raise ValidationError("Username must be 3-16 ASCII letters or digits.")
        return value


    def validate_password(password: str) -> str:
        if password != password.strip():
            raise ValidationError("Password cannot start or end with whitespace.")
        if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
            raise ValidationError("Password must be 8-32 characters.")
        return password


def validate_memories(value: int | str) -> int:
    if isinstance(value, bool):
        raise ValidationError(
            f"Memories must be a whole number from {MIN_MEMORIES} to {MAX_MEMORIES}."
        )
    if isinstance(value, int):
        amount = value
    elif isinstance(value, str):
        raw = value.strip()
        if not re.fullmatch(r"[0-9]+", raw):
            raise ValidationError(
                f"Memories must be a whole number from {MIN_MEMORIES} to {MAX_MEMORIES}."
            )
        amount = int(raw)
    else:
        raise ValidationError(
            f"Memories must be a whole number from {MIN_MEMORIES} to {MAX_MEMORIES}."
        )
    if not MIN_MEMORIES <= amount <= MAX_MEMORIES:
        raise ValidationError(
            f"Memories must be between {MIN_MEMORIES} and {MAX_MEMORIES}."
        )
    return amount


_LEGACY_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def hash_password(password: str) -> str:
    validated = validate_password(password)
    if _shared_hash_password is not None:
        return _shared_hash_password(validated)
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(validated.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${dk.hex()}"


def verify_password_with_upgrade(password: str, expected_hash: str) -> tuple[bool, bool]:
    try:
        validated = validate_password(password)
    except ValidationError:
        return False, False
    stored = expected_hash or ""
    if _shared_verify_password is not None:
        return _shared_verify_password(validated, stored)
    if stored.startswith("scrypt$"):
        parts = stored.split("$")
        if len(parts) != 6:
            return False, False
        _, n_s, r_s, p_s, salt_hex, dk_hex = parts
        try:
            n, r, p = int(n_s), int(r_s), int(p_s)
            if not (1024 <= n <= 1048576 and 1 <= r <= 32 and 1 <= p <= 16):
                return False, False
            salt, expected_dk = bytes.fromhex(salt_hex), bytes.fromhex(dk_hex)
            if not salt or not expected_dk:
                return False, False
            derived = hashlib.scrypt(
                validated.encode("utf-8"),
                salt=salt,
                n=n,
                r=r,
                p=p,
                dklen=len(expected_dk),
                maxmem=128 * n * r + 1024 * 1024,
            )
        except (ValueError, OverflowError):
            return False, False
        return hmac.compare_digest(derived.hex(), expected_dk.hex()), False
    if _LEGACY_SHA256_RE.fullmatch(stored):
        candidate = hashlib.sha256(validated.encode("utf-8")).hexdigest()
        matched = hmac.compare_digest(candidate, stored)
        return matched, matched
    return False, False


def verify_password(password: str, expected_hash: str) -> bool:
    valid, _ = verify_password_with_upgrade(password, expected_hash)
    return valid


def format_ptt(rating_ptt: Optional[float]) -> str:
    if rating_ptt is None or float(rating_ptt) < 0:
        return "Hidden"
    val = float(rating_ptt)
    if val.is_integer():
        return f"{int(val) / 100:.2f}"
    return f"{val / 100:.3f}"


def difficulty_name(difficulty: int) -> str:
    value = int(difficulty)
    return DIFFICULTY_NAMES.get(value, f"D{value}")


def clear_type_name(clear_type: int) -> str:
    value = int(clear_type)
    return CLEAR_TYPE_NAMES.get(value, f"CLEAR {value}")


def clear_type_short(clear_type: int) -> str:
    value = int(clear_type)
    return CLEAR_TYPE_SHORT.get(value, f"C{value}")


def score_grade(score: int) -> str:
    value = int(score)
    if value >= 9_900_000:
        return "EX+"
    if value >= 9_800_000:
        return "EX"
    if value >= 9_500_000:
        return "AA"
    if value >= 9_200_000:
        return "A"
    if value >= 8_900_000:
        return "B"
    if value >= 8_600_000:
        return "C"
    return "D"


def format_score_commas(score: int) -> str:
    return f"{int(score):,}"


def format_score_arcaea(score: int) -> str:
    sc = str(max(0, int(score))).zfill(8)
    return f"{sc[:-6]}'{sc[-6:-3]}'{sc[-3:]}"


def calculate_play_rating(constant: float, score: int) -> float:
    if constant <= 0:
        return 0.0
    s = int(score)
    if s >= 10_000_000:
        return float(constant) + 2.0
    if s >= 9_800_000:
        return float(constant) + 1.0 + (s - 9_800_000) / 200_000.0
    return max(0.0, float(constant) + (s - 9_500_000) / 300_000.0)


def score_for_target_rating(constant: float, target_rating: float) -> Optional[int]:
    if constant <= 0:
        return None
    if target_rating <= 0:
        return 0
    if target_rating > constant + 2.0 + 1e-9:
        return None
    if target_rating >= constant + 2.0 - 1e-9:
        return 10_000_000
    if target_rating >= constant + 1.0:
        needed = 9_800_000.0 + (target_rating - constant - 1.0) * 200_000.0
        return min(10_000_000, max(9_800_000, int(math.ceil(needed - 1e-9))))
    needed = 9_500_000.0 + (target_rating - constant) * 300_000.0
    return min(9_799_999, max(0, int(math.ceil(needed - 1e-9))))


def score_for_target_b50_ptt(
    constant: float,
    others_sorted_desc: Iterable[float],
    current_rating: float,
    target_raw_ptt: float,
) -> Optional[int]:
    """Exact minimum score on a chart with `constant` to reach `target_raw_ptt` under Arcaea 7.x B50."""
    if constant <= 0:
        return None
    others = sorted((max(float(r), 0.0) for r in others_sorted_desc), reverse=True)[:BEST_COUNT]
    others49 = others[: BEST_COUNT - 1]
    cur_r = max(float(current_rating), 0.0)
    cur_total = potential_v7(others49 + [cur_r] if cur_r > 0 else others)
    if target_raw_ptt <= cur_total + 1e-12:
        return score_for_target_rating(constant, cur_r) if cur_r > 0 else 0

    pm_total = potential_v7(others49 + [float(constant) + 2.0])
    if pm_total + 1e-9 < target_raw_ptt:
        return None

    if len(others49) < TOP_COUNT:
        r_needed = (B50_DIVISOR * target_raw_ptt) / TOP_WEIGHT - sum(others49)
    else:
        top10_sum = sum(others49[:TOP_COUNT])
        rest_sum = sum(others49[TOP_COUNT:])
        r_1x = B50_DIVISOR * target_raw_ptt - TOP_WEIGHT * top10_sum - rest_sum
        if r_1x <= others49[TOP_COUNT - 1] + 1e-12:
            r_needed = r_1x
        else:
            r_needed = (
                B50_DIVISOR * target_raw_ptt
                - TOP_WEIGHT * sum(others49[: TOP_COUNT - 1])
                - sum(others49[TOP_COUNT - 1 :])
            ) / TOP_WEIGHT

    r_needed = max(r_needed, cur_r)
    sc = score_for_target_rating(constant, r_needed)
    if sc is None:
        return None

    # Refine by a few score points so floating-point rounding never falls shy or overshoots.
    for _ in range(8):
        if sc > 0 and potential_v7(others49 + [calculate_play_rating(constant, sc - 1)]) + 1e-12 >= target_raw_ptt:
            sc -= 1
        else:
            break
    for _ in range(8):
        if sc < 10_000_000 and potential_v7(others49 + [calculate_play_rating(constant, sc)]) + 1e-9 < target_raw_ptt:
            sc += 1
        else:
            break
    if potential_v7(others49 + [calculate_play_rating(constant, sc)]) + 1e-9 < target_raw_ptt:
        return None
    return sc


def _percentile_sorted(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    idx = min(len(values) - 1, max(0, int(pct * (len(values) - 1) + 0.5)))
    return values[idx]


def _round_up_1k(score: int, cap: int = 10_000_000) -> int:
    rounded = ((int(score) + 999) // 1000) * 1000
    return min(cap, max(int(score), rounded))


def _simulate_b50_from_top50(
    top50: list[tuple[tuple[str, int], float]],
    chart_key: tuple[str, int],
    new_rating: float,
) -> float:
    cur_r = 0.0
    others: list[float] = []
    for k, r in top50:
        if k == chart_key:
            cur_r = r
        else:
            others.append(r)
    effective = max(float(new_rating), cur_r)
    return potential_v7(others[: BEST_COUNT - 1] + [effective])


def analyze_player_skill(
    best_rows: Iterable[dict | sqlite3.Row],
    charts: dict[str, ChartInfo],
) -> PlayerSkillProfile:
    rows = list(best_rows)
    ratings = [float(r["rating"]) for r in rows if float(r["rating"] or 0.0) > 0.0]
    raw_ptt = potential_v7(ratings)
    displayed_int = stored_potential(raw_ptt)
    displayed_ptt = displayed_int / 100.0
    next_step_ptt = (displayed_int + 1) / 100.0
    raw_needed_next_step = max(0.0, next_step_ptt - raw_ptt)

    top50_r = sorted(ratings, reverse=True)[:BEST_COUNT]
    top10_r = top50_r[:TOP_COUNT]
    top10_avg = sum(top10_r) / len(top10_r) if top10_r else 0.0
    top10_floor = top10_r[-1] if len(top10_r) >= TOP_COUNT else 0.0
    b50_ceiling = top50_r[0] if top50_r else 0.0
    b50_floor = top50_r[-1] if len(top50_r) >= BEST_COUNT else 0.0

    played: list[tuple[float, int, int]] = []
    for r in rows:
        sid = str(r["song_id"])
        diff_id = int(r["difficulty"])
        chart = charts.get(sid)
        if not chart:
            continue
        const = chart.constants.get(diff_id)
        if const is None or const <= 0:
            continue
        sc = int(r["score"] or 0)
        ct = int(r["ct"] if "ct" in r.keys() else 1) if hasattr(r, "keys") else int(r.get("ct", 1))
        played.append((const, sc, ct))

    ex_ccs = sorted(cc for cc, sc, _ in played if sc >= 9_800_000)
    aa_ccs = sorted(cc for cc, sc, ct in played if sc >= 9_500_000 and (ct != 0 or sc >= 9_700_000))

    if ex_ccs:
        comfort_cc = round(_percentile_sorted(ex_ccs, 0.80), 1)
        proven_ex_ceiling = round(
            min(ex_ccs[-1], ex_ccs[-2] + 0.4) if len(ex_ccs) >= 3 else ex_ccs[-1], 1
        )
        comfort_cc = min(comfort_cc, proven_ex_ceiling)
    elif aa_ccs:
        comfort_cc = round(_percentile_sorted(aa_ccs, 0.75), 1)
        proven_ex_ceiling = round(comfort_cc + 0.2, 1)
    elif played:
        comfort_cc = round(max(4.0, min(cc for cc, _, _ in played)), 1)
        proven_ex_ceiling = round(comfort_cc + 0.5, 1)
    else:
        comfort_cc = 7.5
        proven_ex_ceiling = 8.5

    return PlayerSkillProfile(
        raw_ptt=raw_ptt,
        displayed_ptt=displayed_ptt,
        next_step_ptt=next_step_ptt,
        raw_needed_next_step=raw_needed_next_step,
        top10_avg=top10_avg,
        top10_floor=top10_floor,
        b50_ceiling=b50_ceiling,
        b50_floor=b50_floor,
        b50_count=len(top50_r),
        comfort_cc=comfort_cc,
        proven_ex_ceiling=proven_ex_ceiling,
        has_ex_history=bool(ex_ccs),
    )


def level_bucket(constant: float) -> str:
    tenths = int(round(float(constant) * 10))
    if tenths <= 79:
        return "≤7+"
    if tenths <= 86:
        return "8"
    if tenths <= 89:
        return "8+"
    if tenths <= 96:
        return "9"
    if tenths <= 99:
        return "9+"
    if tenths <= 106:
        return "10"
    if tenths <= 109:
        return "10+"
    if tenths <= 116:
        return "11"
    if tenths <= 119:
        return "11+"
    return "12"


def normalize_timestamp_seconds(ts: Optional[int]) -> int:
    if not ts:
        return 0
    value = int(ts)
    if value > 10_000_000_000:
        return value // 1000
    return value


class BotRepository:
    def __init__(self, game_db_path: str | Path, mapping_db_path: str | Path) -> None:
        self.game_db_path = Path(game_db_path)
        self.mapping_db_path = Path(mapping_db_path)
        self._chart_cache: dict[str, ChartInfo] = {}
        self._chart_cache_at: float = 0.0

    @staticmethod
    def _connect(path: Path) -> sqlite3.Connection:
        connection = sqlite3.connect(path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    @staticmethod
    def _existing_tables(connection: sqlite3.Connection) -> set[str]:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        return {str(row[0]) for row in rows}

    def migrate_mapping_schema(self) -> None:
        connection = self._connect(self.mapping_db_path)
        try:
            self._create_external_api_key_table(connection)
            self._create_link_failures_table(connection)
            self._create_memories_cooldown_table(connection)
            connection.commit()
            table_exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_mapping'"
            ).fetchone()
            if not table_exists:
                self._create_mapping_table(connection)
                connection.commit()
                return

            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(user_mapping)")
            }
            if "password" in columns or self._has_single_user_id_unique(connection):
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DROP TABLE IF EXISTS user_mapping_v2")
                self._create_mapping_table(connection, table_name="user_mapping_v2")
                primary_expr = "COALESCE(is_primary, 0)" if "is_primary" in columns else "0"
                default_expr = "COALESCE(is_default, 0)" if "is_default" in columns else "0"
                connection.execute(
                    f"""
                    INSERT OR IGNORE INTO user_mapping_v2 (
                        discord_id, user_id, username, user_code, created_at, is_primary, is_default
                    )
                    SELECT
                        CAST(discord_id AS TEXT), CAST(user_id AS INTEGER),
                        username, user_code, created_at, {primary_expr}, {default_expr}
                    FROM user_mapping
                    WHERE discord_id IS NOT NULL
                      AND user_id IS NOT NULL
                      AND username IS NOT NULL
                      AND user_code IS NOT NULL
                    ORDER BY created_at, rowid
                    """
                )
                connection.execute("DROP TABLE user_mapping")
                connection.execute("ALTER TABLE user_mapping_v2 RENAME TO user_mapping")
                self._create_mapping_indexes(connection)
                self._backfill_primary_flags(connection)
                self._backfill_default_flags(connection)
                connection.commit()
                return

            connection.execute("BEGIN IMMEDIATE")
            if "is_primary" not in columns:
                connection.execute(
                    "ALTER TABLE user_mapping ADD COLUMN is_primary INTEGER NOT NULL DEFAULT 0"
                )
            if "is_default" not in columns:
                connection.execute(
                    "ALTER TABLE user_mapping ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0"
                )
            self._create_mapping_indexes(connection)
            self._backfill_primary_flags(connection)
            self._backfill_default_flags(connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _create_mapping_table(
        connection: sqlite3.Connection,
        table_name: str = "user_mapping",
    ) -> None:
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                discord_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                user_code TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                is_primary INTEGER NOT NULL DEFAULT 0,
                is_default INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (discord_id, user_id),
                UNIQUE (discord_id, username)
            )
            """
        )

    @staticmethod
    def _backfill_primary_flags(connection: sqlite3.Connection) -> None:
        user_rows = connection.execute(
            """
            SELECT user_id, SUM(COALESCE(is_primary, 0)) AS primary_count
            FROM user_mapping
            GROUP BY user_id
            HAVING primary_count < 1
            """
        ).fetchall()
        for row in user_rows:
            uid = int(row["user_id"])
            oldest = connection.execute(
                """
                SELECT rowid
                FROM user_mapping
                WHERE user_id = ?
                ORDER BY created_at ASC, rowid ASC
                LIMIT 1
                """,
                (uid,),
            ).fetchone()
            if oldest is not None:
                connection.execute(
                    "UPDATE user_mapping SET is_primary = 1 WHERE rowid = ?",
                    (int(oldest["rowid"]),),
                )

    @staticmethod
    def _backfill_default_flags(connection: sqlite3.Connection) -> None:
        discord_rows = connection.execute(
            """
            SELECT discord_id, SUM(COALESCE(is_default, 0)) AS default_count
            FROM user_mapping
            GROUP BY discord_id
            HAVING default_count <> 1
            """
        ).fetchall()
        for row in discord_rows:
            did = str(row["discord_id"])
            count = int(row["default_count"])
            if count == 0:
                chosen = connection.execute(
                    """
                    SELECT rowid
                    FROM user_mapping
                    WHERE discord_id = ?
                    ORDER BY is_primary DESC, created_at DESC, user_id DESC
                    LIMIT 1
                    """,
                    (did,),
                ).fetchone()
                if chosen is not None:
                    connection.execute(
                        "UPDATE user_mapping SET is_default = 1 WHERE rowid = ?",
                        (int(chosen["rowid"]),),
                    )
            else:
                chosen = connection.execute(
                    """
                    SELECT rowid
                    FROM user_mapping
                    WHERE discord_id = ? AND COALESCE(is_default, 0) = 1
                    ORDER BY is_primary DESC, created_at DESC, user_id DESC
                    LIMIT 1
                    """,
                    (did,),
                ).fetchone()
                if chosen is not None:
                    connection.execute(
                        "UPDATE user_mapping SET is_default = CASE WHEN rowid = ? THEN 1 ELSE 0 END WHERE discord_id = ?",
                        (int(chosen["rowid"]), did),
                    )

    @staticmethod
    def _has_single_user_id_unique(connection: sqlite3.Connection) -> bool:
        for row in connection.execute("PRAGMA index_list(user_mapping)").fetchall():
            if row[2] != 1:
                continue
            safe_name = str(row[1]).replace('"', '""')
            cols = connection.execute(f'PRAGMA index_info("{safe_name}")').fetchall()
            if [col[2] for col in cols] == ["user_id"]:
                return True
        return False

    @staticmethod
    def _create_mapping_indexes(connection: sqlite3.Connection) -> None:
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_mapping_discord_id "
            "ON user_mapping(discord_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_mapping_user_id "
            "ON user_mapping(user_id)"
        )

    @staticmethod
    def _create_external_api_key_table(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS external_api_key (
                key_hash TEXT PRIMARY KEY,
                created_by TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                scope TEXT NOT NULL DEFAULT 'admin',
                label TEXT NOT NULL DEFAULT ''
            )
            """
        )
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(external_api_key)")
        }
        if "scope" not in columns:
            connection.execute(
                "ALTER TABLE external_api_key ADD COLUMN scope TEXT NOT NULL DEFAULT 'admin'"
            )
        if "label" not in columns:
            connection.execute(
                "ALTER TABLE external_api_key ADD COLUMN label TEXT NOT NULL DEFAULT ''"
            )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_external_api_key_owner "
            "ON external_api_key(created_by, scope)"
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS external_api_ban (
                discord_id TEXT PRIMARY KEY,
                banned_by TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                banned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

    @staticmethod
    def _create_link_failures_table(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS link_failures (
                scope_key TEXT NOT NULL,
                failed_at INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_link_failures_scope "
            "ON link_failures(scope_key, failed_at)"
        )

    @staticmethod
    def _create_memories_cooldown_table(
        connection: sqlite3.Connection,
        db_prefix: str = "",
    ) -> None:
        connection.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {db_prefix}memories_cooldown (
                scope_key TEXT PRIMARY KEY,
                updated_at INTEGER NOT NULL
            )
            """
        )

    @staticmethod
    def _memories_cooldown_scopes(discord_id: str | int, user_id: int) -> tuple[str, str]:
        return (f"discord:{discord_id}", f"user:{int(user_id)}")

    @staticmethod
    def _format_cooldown_wait(seconds: int) -> str:
        remaining = max(1, int(seconds))
        mins, secs = divmod(remaining, 60)
        if mins > 0:
            return f"{mins}m {secs}s" if secs else f"{mins}m"
        return f"{secs}s"

    def count_linked_discords(self, user_id: int) -> int:
        connection = self._connect(self.mapping_db_path)
        try:
            row = connection.execute(
                "SELECT COUNT(*) FROM user_mapping WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            return int(row[0]) if row is not None else 0
        finally:
            connection.close()

    def list_linked_discord_ids(
        self, user_id: int, exclude_discord_id: Optional[str | int] = None
    ) -> list[str]:
        connection = self._connect(self.mapping_db_path)
        try:
            if exclude_discord_id is not None:
                rows = connection.execute(
                    "SELECT discord_id FROM user_mapping WHERE user_id = ? AND discord_id <> ?",
                    (int(user_id), str(exclude_discord_id)),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT discord_id FROM user_mapping WHERE user_id = ?",
                    (int(user_id),),
                ).fetchall()
            return [str(row["discord_id"]) for row in rows]
        finally:
            connection.close()

    def rotate_external_api_key(self, created_by: str | int) -> str:
        token = secrets.token_urlsafe(32)
        key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        connection = self._connect(self.mapping_db_path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._create_external_api_key_table(connection)
            connection.execute("DELETE FROM external_api_key WHERE COALESCE(scope, 'admin') = 'admin'")
            connection.execute(
                "INSERT INTO external_api_key (key_hash, created_by, scope, label) VALUES (?, ?, 'admin', 'admin')",
                (key_hash, str(created_by)),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return token

    def revoke_external_api_key(self, target_discord_id: Optional[str | int] = None) -> bool:
        connection = self._connect(self.mapping_db_path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._create_external_api_key_table(connection)
            if target_discord_id is None:
                changed = (
                    connection.execute(
                        "DELETE FROM external_api_key WHERE COALESCE(scope, 'admin') = 'admin'"
                    ).rowcount
                    > 0
                )
            else:
                changed = (
                    connection.execute(
                        "DELETE FROM external_api_key WHERE created_by = ? AND scope = 'community'",
                        (str(target_discord_id),),
                    ).rowcount
                    > 0
                )
            connection.commit()
            return changed
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _validate_api_key_label(label: str) -> str:
        clean = label.strip()
        if len(clean) > 40:
            raise ValidationError("API key label must be 40 characters or fewer.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in clean):
            raise ValidationError("API key label contains unsupported control characters.")
        return clean

    def issue_community_api_key(self, discord_id: str | int, label: str = "") -> tuple[str, bool]:
        clean_label = self._validate_api_key_label(label)
        if not self.list_accounts(discord_id):
            raise AccountNotFound(
                "Link or create an Akaine account first (`/create` or `/link`) before creating a developer API key."
            )
        token = "akdev_" + secrets.token_urlsafe(32)
        key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        connection = self._connect(self.mapping_db_path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._create_external_api_key_table(connection)
            banned = connection.execute(
                "SELECT 1 FROM external_api_ban WHERE discord_id = ?",
                (str(discord_id),),
            ).fetchone()
            if banned is not None:
                raise PermissionDenied("Your Discord account is restricted from developer API access.")
            replaced = (
                connection.execute(
                    "DELETE FROM external_api_key WHERE created_by = ? AND scope = 'community'",
                    (str(discord_id),),
                ).rowcount
                > 0
            )
            connection.execute(
                "INSERT INTO external_api_key (key_hash, created_by, scope, label) VALUES (?, ?, 'community', ?)",
                (key_hash, str(discord_id), clean_label),
            )
            connection.commit()
            return token, replaced
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def get_community_api_key_info(self, discord_id: str | int) -> Optional[dict]:
        connection = self._connect(self.mapping_db_path)
        try:
            tables = self._existing_tables(connection)
            if "external_api_key" not in tables:
                return None
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(external_api_key)")
            }
            if "scope" not in columns:
                return None
            label_expr = "label" if "label" in columns else "''"
            row = connection.execute(
                f"""
                SELECT created_at, {label_expr} AS label
                FROM external_api_key
                WHERE created_by = ? AND scope = 'community'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (str(discord_id),),
            ).fetchone()
            if row is None:
                return None
            return {"created_at": str(row["created_at"]), "label": str(row["label"] or "")}
        finally:
            connection.close()

    def revoke_community_api_key(self, discord_id: str | int) -> bool:
        return self.revoke_external_api_key(discord_id)

    def ban_community_api_user(
        self, discord_id: str | int, admin_id: str | int, reason: str = ""
    ) -> bool:
        clean_reason = reason.strip()[:160]
        connection = self._connect(self.mapping_db_path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._create_external_api_key_table(connection)
            revoked = (
                connection.execute(
                    "DELETE FROM external_api_key WHERE created_by = ? AND scope = 'community'",
                    (str(discord_id),),
                ).rowcount
                > 0
            )
            connection.execute(
                "INSERT OR REPLACE INTO external_api_ban (discord_id, banned_by, reason) VALUES (?, ?, ?)",
                (str(discord_id), str(admin_id), clean_reason),
            )
            connection.commit()
            return revoked
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def unban_community_api_user(self, discord_id: str | int) -> bool:
        connection = self._connect(self.mapping_db_path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._create_external_api_key_table(connection)
            changed = (
                connection.execute(
                    "DELETE FROM external_api_ban WHERE discord_id = ?",
                    (str(discord_id),),
                ).rowcount
                > 0
            )
            connection.commit()
            return changed
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _account_from_row(row: sqlite3.Row) -> Account:
        keys = row.keys()
        is_primary = bool(row["is_primary"]) if "is_primary" in keys else True
        is_default = bool(row["is_default"]) if "is_default" in keys else False
        return Account(
            discord_id=str(row["discord_id"]),
            user_id=int(row["user_id"]),
            username=str(row["username"]),
            user_code=str(row["user_code"]),
            created_at=row["created_at"],
            is_primary=is_primary,
            is_default=is_default,
        )

    def list_accounts(self, discord_id: str | int) -> list[Account]:
        connection = self._connect(self.mapping_db_path)
        try:
            rows = connection.execute(
                """
                SELECT discord_id, user_id, username, user_code, created_at, is_primary, is_default
                FROM user_mapping
                WHERE discord_id = ?
                ORDER BY is_default DESC, is_primary DESC, created_at DESC, user_id DESC
                """,
                (str(discord_id),),
            ).fetchall()
            return [self._account_from_row(row) for row in rows]
        finally:
            connection.close()

    def get_owned_account(self, discord_id: str | int, user_id: int) -> Account:
        connection = self._connect(self.mapping_db_path)
        try:
            row = connection.execute(
                """
                SELECT discord_id, user_id, username, user_code, created_at, is_primary, is_default
                FROM user_mapping
                WHERE discord_id = ? AND user_id = ?
                """,
                (str(discord_id), int(user_id)),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            raise PermissionDenied("This Discord user does not own that account.")
        return self._account_from_row(row)

    def find_user_id(self, username: str) -> int:
        value = validate_username(username)
        connection = self._connect(self.game_db_path)
        try:
            row = connection.execute(
                "SELECT user_id FROM user WHERE name = ?",
                (value,),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            raise AccountNotFound("Account does not exist.")
        return int(row["user_id"])

    def create_account(self, discord_id: str | int, username: str, password: str) -> Account:
        if provision_account is None:
            from create_user_cli import provision_account as _provision_fn
        else:
            _provision_fn = provision_account

        username = validate_username(username)
        password = validate_password(password)
        connection = self._connect(self.game_db_path)
        try:
            connection.execute("ATTACH DATABASE ? AS botdb", (str(self.mapping_db_path),))
            for database in ("main", "botdb"):
                mode = connection.execute(f"PRAGMA {database}.journal_mode").fetchone()[0]
                if mode not in ("delete", "truncate", "persist"):
                    raise RuntimeError("Atomic account creation requires rollback-journal databases.")
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM user WHERE name = ?", (username,)).fetchone():
                raise AccountConflict("Username already exists.")
            payload = _provision_fn(connection.cursor(), username, password)
            existing_for_discord = int(
                connection.execute(
                    "SELECT COUNT(*) FROM botdb.user_mapping WHERE discord_id = ?",
                    (str(discord_id),),
                ).fetchone()[0]
            )
            is_default = 1 if existing_for_discord == 0 else 0
            connection.execute(
                "INSERT INTO botdb.user_mapping (discord_id, user_id, username, user_code, is_primary, is_default) "
                "VALUES (?, ?, ?, ?, 1, ?)",
                (str(discord_id), payload["user_id"], payload["username"], payload["user_code"], is_default),
            )
            account_row = connection.execute(
                "SELECT discord_id, user_id, username, user_code, created_at, is_primary, is_default "
                "FROM botdb.user_mapping WHERE discord_id = ? AND user_id = ?",
                (str(discord_id), payload["user_id"]),
            ).fetchone()
            account = self._account_from_row(account_row)
            connection.commit()
            return account
        except sqlite3.IntegrityError as error:
            connection.rollback()
            raise AccountConflict("Account creation or linking conflicted; no account was created.") from error
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def register_mapping(
        self,
        discord_id: str | int,
        user_id: int,
        username: str,
        user_code: str,
    ) -> Account:
        value = validate_username(username)
        game = self._connect(self.game_db_path)
        try:
            row = game.execute(
                "SELECT user_id, name, user_code FROM user WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
        finally:
            game.close()
        if row is None:
            raise AccountNotFound("Created account does not exist in the game database.")
        if row["name"] != value or str(row["user_code"]) != str(user_code):
            raise AccountConflict("Created account details do not match the game database.")

        mapping = self._connect(self.mapping_db_path)
        try:
            mapping.execute("BEGIN IMMEDIATE")
            existing_count = int(
                mapping.execute(
                    "SELECT COUNT(*) FROM user_mapping WHERE user_id = ?",
                    (int(user_id),),
                ).fetchone()[0]
            )
            existing_for_discord = int(
                mapping.execute(
                    "SELECT COUNT(*) FROM user_mapping WHERE discord_id = ?",
                    (str(discord_id),),
                ).fetchone()[0]
            )
            is_primary = 1 if existing_count == 0 else 0
            is_default = 1 if existing_for_discord == 0 else 0
            mapping.execute(
                """
                INSERT INTO user_mapping (
                    discord_id, user_id, username, user_code, is_primary, is_default
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (str(discord_id), int(user_id), value, str(user_code), is_primary, is_default),
            )
            account_row = mapping.execute(
                """
                SELECT discord_id, user_id, username, user_code, created_at, is_primary, is_default
                FROM user_mapping WHERE discord_id = ? AND user_id = ?
                """,
                (str(discord_id), int(user_id)),
            ).fetchone()
            mapping.commit()
        except sqlite3.IntegrityError as error:
            mapping.rollback()
            raise AccountConflict("This account is already linked.") from error
        except Exception:
            mapping.rollback()
            raise
        finally:
            mapping.close()
        return self._account_from_row(account_row)

    def unlink_account(self, discord_id: str | int, user_id: int) -> Account:
        mapping = self._connect(self.mapping_db_path)
        try:
            mapping.execute("BEGIN IMMEDIATE")
            row = mapping.execute(
                """
                SELECT discord_id, user_id, username, user_code, created_at, is_primary, is_default
                FROM user_mapping WHERE discord_id = ? AND user_id = ?
                """,
                (str(discord_id), int(user_id)),
            ).fetchone()
            if row is None:
                raise PermissionDenied("This Discord user does not own that account.")
            was_primary = bool(row["is_primary"])
            was_default = bool(row["is_default"])
            mapping.execute(
                "DELETE FROM user_mapping WHERE discord_id = ? AND user_id = ?",
                (str(discord_id), int(user_id)),
            )
            if was_primary:
                next_owner = mapping.execute(
                    """
                    SELECT rowid
                    FROM user_mapping
                    WHERE user_id = ?
                    ORDER BY created_at ASC, rowid ASC
                    LIMIT 1
                    """,
                    (int(user_id),),
                ).fetchone()
                if next_owner is not None:
                    mapping.execute(
                        "UPDATE user_mapping SET is_primary = 1 WHERE rowid = ?",
                        (int(next_owner["rowid"]),),
                    )
            if was_default:
                next_default = mapping.execute(
                    """
                    SELECT rowid
                    FROM user_mapping
                    WHERE discord_id = ?
                    ORDER BY is_primary DESC, created_at DESC, user_id DESC
                    LIMIT 1
                    """,
                    (str(discord_id),),
                ).fetchone()
                if next_default is not None:
                    mapping.execute(
                        "UPDATE user_mapping SET is_default = 1 WHERE rowid = ?",
                        (int(next_default["rowid"]),),
                    )
            mapping.commit()
        except Exception:
            mapping.rollback()
            raise
        finally:
            mapping.close()
        return self._account_from_row(row)

    def set_default_account(self, discord_id: str | int, user_id: int) -> Account:
        mapping = self._connect(self.mapping_db_path)
        try:
            mapping.execute("BEGIN IMMEDIATE")
            exists = mapping.execute(
                "SELECT 1 FROM user_mapping WHERE discord_id = ? AND user_id = ?",
                (str(discord_id), int(user_id)),
            ).fetchone()
            if exists is None:
                raise PermissionDenied("This Discord user does not own that account.")
            mapping.execute(
                "UPDATE user_mapping SET is_default = CASE WHEN user_id = ? THEN 1 ELSE 0 END WHERE discord_id = ?",
                (int(user_id), str(discord_id)),
            )
            account_row = mapping.execute(
                """
                SELECT discord_id, user_id, username, user_code, created_at, is_primary, is_default
                FROM user_mapping WHERE discord_id = ? AND user_id = ?
                """,
                (str(discord_id), int(user_id)),
            ).fetchone()
            mapping.commit()
            return self._account_from_row(account_row)
        except Exception:
            mapping.rollback()
            raise
        finally:
            mapping.close()

    def set_default_account_by_name(self, discord_id: str | int, account_query: str) -> Account:
        query = account_query.strip()
        if not query:
            raise ValidationError("Provide an account username, user code, or user ID.")
        accounts = self.list_accounts(discord_id)
        if not accounts:
            raise AccountNotFound("Use `/create` or `/link` first.")
        matched: Optional[Account] = None
        q_lower = query.lower()
        for acc in accounts:
            if str(acc.user_id) == query or acc.user_code == query or acc.username.lower() == q_lower:
                matched = acc
                break
        if matched is None:
            raise AccountNotFound("That account is not linked to your Discord user.")
        return self.set_default_account(discord_id, matched.user_id)

    @staticmethod
    def _link_failure_scopes(discord_id: str | int, username: str) -> tuple[str, str]:
        did = str(discord_id)
        return (f"discord:{did}", f"target:{did}:{username.lower()}")

    def _check_link_lockout(self, discord_id: str | int, username: str, now_ts: int) -> None:
        cutoff = now_ts - LINK_LOCKOUT_SECONDS
        scopes = self._link_failure_scopes(discord_id, username)
        mapping = self._connect(self.mapping_db_path)
        try:
            self._create_link_failures_table(mapping)
            mapping.execute("DELETE FROM link_failures WHERE failed_at < ?", (cutoff,))
            for scope in scopes:
                row = mapping.execute(
                    """
                    SELECT COUNT(*) AS cnt, MIN(failed_at) AS oldest
                    FROM link_failures
                    WHERE scope_key = ? AND failed_at >= ?
                    """,
                    (scope, cutoff),
                ).fetchone()
                if row is not None and int(row["cnt"]) >= LINK_MAX_FAILURES:
                    oldest = int(row["oldest"] or now_ts)
                    wait_secs = max(60, oldest + LINK_LOCKOUT_SECONDS - now_ts)
                    wait_mins = (wait_secs + 59) // 60
                    mapping.commit()
                    raise PermissionDenied(
                        f"Too many failed `/link` attempts. Try again in {wait_mins} minute(s)."
                    )
            mapping.commit()
        finally:
            mapping.close()

    def _record_link_failure(self, discord_id: str | int, username: str, now_ts: int) -> None:
        scopes = self._link_failure_scopes(discord_id, username)
        mapping = self._connect(self.mapping_db_path)
        try:
            mapping.execute("BEGIN IMMEDIATE")
            self._create_link_failures_table(mapping)
            for scope in scopes:
                mapping.execute(
                    "INSERT INTO link_failures (scope_key, failed_at) VALUES (?, ?)",
                    (scope, now_ts),
                )
            mapping.commit()
        except Exception:
            mapping.rollback()
            raise
        finally:
            mapping.close()

    def _clear_link_failures(self, mapping: sqlite3.Connection, discord_id: str | int, username: str) -> None:
        self._create_link_failures_table(mapping)
        for scope in self._link_failure_scopes(discord_id, username):
            mapping.execute("DELETE FROM link_failures WHERE scope_key = ?", (scope,))

    def link_account(
        self,
        discord_id: str | int,
        username: str,
        password: str,
        *,
        now_ts: Optional[int] = None,
    ) -> Account:
        validated_username = validate_username(username)
        validate_password(password)
        ts = int(time.time()) if now_ts is None else int(now_ts)

        self._check_link_lockout(discord_id, validated_username, ts)

        game = self._connect(self.game_db_path)
        try:
            row = game.execute(
                "SELECT user_id, name, password, user_code FROM user WHERE name = ?",
                (validated_username,),
            ).fetchone()
        finally:
            game.close()

        valid, _ = verify_password_with_upgrade(password, row["password"]) if row is not None else (False, False)
        if not valid:
            self._record_link_failure(discord_id, validated_username, ts)
            raise AuthenticationFailed("Username or password is incorrect.")

        mapping = self._connect(self.mapping_db_path)
        try:
            mapping.execute("BEGIN IMMEDIATE")
            already_self = mapping.execute(
                "SELECT 1 FROM user_mapping WHERE discord_id = ? AND user_id = ?",
                (str(discord_id), int(row["user_id"])),
            ).fetchone()
            if already_self is not None:
                raise AccountConflict("This account is already linked to your Discord user.")
            linked_count = int(
                mapping.execute(
                    "SELECT COUNT(*) FROM user_mapping WHERE user_id = ?",
                    (int(row["user_id"]),),
                ).fetchone()[0]
            )
            if linked_count >= MAX_DISCORD_LINKS_PER_ACCOUNT:
                raise AccountConflict(
                    f"This account already has the maximum of {MAX_DISCORD_LINKS_PER_ACCOUNT} linked Discord accounts."
                )
            is_primary = 1 if linked_count == 0 else 0
            mapping.execute(
                """
                INSERT INTO user_mapping (
                    discord_id, user_id, username, user_code, is_primary
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (str(discord_id), int(row["user_id"]), row["name"], row["user_code"], is_primary),
            )
            self._clear_link_failures(mapping, discord_id, validated_username)
            account_row = mapping.execute(
                """
                SELECT discord_id, user_id, username, user_code, created_at, is_primary
                FROM user_mapping WHERE discord_id = ? AND user_id = ?
                """,
                (str(discord_id), int(row["user_id"])),
            ).fetchone()
            mapping.commit()
        except sqlite3.IntegrityError as error:
            mapping.rollback()
            raise AccountConflict("This account is already linked.") from error
        except Exception:
            mapping.rollback()
            raise
        finally:
            mapping.close()

        return self._account_from_row(account_row)

    def rename_account(
        self,
        discord_id: str | int,
        user_id: int,
        new_username: str,
    ) -> Account:
        username = validate_username(new_username)
        connection = self._connect(self.game_db_path)
        try:
            connection.execute("ATTACH DATABASE ? AS botdb", (str(self.mapping_db_path),))
            connection.execute("BEGIN IMMEDIATE")
            owner = connection.execute(
                """
                SELECT discord_id, user_id, username, user_code, created_at, is_primary
                FROM botdb.user_mapping
                WHERE discord_id = ? AND user_id = ?
                """,
                (str(discord_id), int(user_id)),
            ).fetchone()
            if owner is None:
                raise PermissionDenied("This Discord user does not own that account.")
            if not bool(owner["is_primary"]):
                raise PermissionDenied("Only the primary linked Discord account can perform this action.")

            conflict = connection.execute(
                "SELECT user_id FROM user WHERE name = ? AND user_id <> ?",
                (username, int(user_id)),
            ).fetchone()
            if conflict is not None:
                raise AccountConflict("Username already exists.")

            changed = connection.execute(
                "UPDATE user SET name = ? WHERE user_id = ?",
                (username, int(user_id)),
            ).rowcount
            if changed != 1:
                raise AccountNotFound("Account no longer exists.")
            connection.execute(
                "UPDATE botdb.user_mapping SET username = ? WHERE user_id = ?",
                (username, int(user_id)),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

        accounts = [item for item in self.list_accounts(discord_id) if item.user_id == int(user_id)]
        if not accounts:
            raise AccountNotFound("Updated account mapping is missing.")
        return accounts[0]

    def reset_password(
        self,
        discord_id: str | int,
        user_id: int,
        new_password: str,
    ) -> int:
        password_hash = hash_password(new_password)
        connection = self._connect(self.game_db_path)
        try:
            connection.execute("ATTACH DATABASE ? AS botdb", (str(self.mapping_db_path),))
            connection.execute("BEGIN IMMEDIATE")
            owner = connection.execute(
                "SELECT is_primary FROM botdb.user_mapping WHERE discord_id = ? AND user_id = ?",
                (str(discord_id), int(user_id)),
            ).fetchone()
            if owner is None:
                raise PermissionDenied("This Discord user does not own that account.")
            if not bool(owner["is_primary"]):
                raise PermissionDenied("Only the primary linked Discord account can perform this action.")
            changed = connection.execute(
                "UPDATE user SET password = ? WHERE user_id = ?",
                (password_hash, int(user_id)),
            ).rowcount
            if changed != 1:
                raise AccountNotFound("Account no longer exists.")
            connection.execute("DELETE FROM login WHERE user_id = ?", (int(user_id),))
            unlinked_others = int(
                connection.execute(
                    "DELETE FROM botdb.user_mapping WHERE user_id = ? AND discord_id <> ?",
                    (int(user_id), str(discord_id)),
                ).rowcount
            )
            connection.commit()
            return unlinked_others
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def revoke_other_discords(self, discord_id: str | int, user_id: int) -> int:
        mapping = self._connect(self.mapping_db_path)
        try:
            mapping.execute("BEGIN IMMEDIATE")
            owner = mapping.execute(
                "SELECT is_primary FROM user_mapping WHERE discord_id = ? AND user_id = ?",
                (str(discord_id), int(user_id)),
            ).fetchone()
            if owner is None:
                raise PermissionDenied("This Discord user does not own that account.")
            if not bool(owner["is_primary"]):
                raise PermissionDenied("Only the primary linked Discord account can perform this action.")
            removed = int(
                mapping.execute(
                    "DELETE FROM user_mapping WHERE user_id = ? AND discord_id <> ?",
                    (int(user_id), str(discord_id)),
                ).rowcount
            )
            mapping.commit()
            return removed
        except Exception:
            mapping.rollback()
            raise
        finally:
            mapping.close()

    def set_memories(
        self,
        discord_id: str | int,
        user_id: int,
        amount: int | str,
        *,
        now_ts: Optional[int] = None,
    ) -> MemoriesUpdateResult:
        new_memories = validate_memories(amount)
        ts = int(time.time()) if now_ts is None else int(now_ts)
        scopes = self._memories_cooldown_scopes(discord_id, user_id)

        connection = self._connect(self.game_db_path)
        try:
            connection.execute("ATTACH DATABASE ? AS botdb", (str(self.mapping_db_path),))
            self._create_memories_cooldown_table(connection, "botdb.")
            connection.execute("BEGIN IMMEDIATE")
            owner = connection.execute(
                """
                SELECT discord_id, user_id, username, user_code, created_at, is_primary, is_default
                FROM botdb.user_mapping
                WHERE discord_id = ? AND user_id = ?
                """,
                (str(discord_id), int(user_id)),
            ).fetchone()
            if owner is None:
                raise PermissionDenied("This Discord user does not own that account.")
            if not bool(owner["is_primary"]):
                raise PermissionDenied(
                    "Only the primary linked Discord account can perform this action."
                )

            user_row = connection.execute(
                "SELECT ticket FROM user WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            if user_row is None:
                raise AccountNotFound("Account no longer exists.")

            previous_memories = int(user_row["ticket"]) if user_row["ticket"] is not None else 0
            if previous_memories == new_memories:
                raise ValidationError(f"Memories is already `{new_memories}`.")

            cooldown_row = connection.execute(
                """
                SELECT MAX(updated_at) AS last_updated
                FROM botdb.memories_cooldown
                WHERE scope_key IN (?, ?)
                """,
                scopes,
            ).fetchone()
            last_updated = cooldown_row["last_updated"] if cooldown_row is not None else None
            if last_updated is not None and ts < int(last_updated) + MEMORIES_COOLDOWN_SECONDS:
                next_allowed = int(last_updated) + MEMORIES_COOLDOWN_SECONDS
                wait_text = self._format_cooldown_wait(next_allowed - ts)
                raise PermissionDenied(
                    f"You can only change memories once every 30 minutes. "
                    f"Try again in {wait_text} (<t:{next_allowed}:R>)."
                )

            changed = connection.execute(
                "UPDATE user SET ticket = ? WHERE user_id = ?",
                (new_memories, int(user_id)),
            ).rowcount
            if changed != 1:
                raise AccountNotFound("Account no longer exists.")

            for scope in scopes:
                connection.execute(
                    "INSERT OR REPLACE INTO botdb.memories_cooldown (scope_key, updated_at) VALUES (?, ?)",
                    (scope, ts),
                )
            connection.commit()
            return MemoriesUpdateResult(
                account=self._account_from_row(owner),
                previous_memories=previous_memories,
                new_memories=new_memories,
                next_allowed_at=ts + MEMORIES_COOLDOWN_SECONDS,
            )
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def set_memories_by_account(
        self,
        discord_id: str | int,
        amount: int | str,
        account_query: Optional[str] = None,
        *,
        now_ts: Optional[int] = None,
    ) -> MemoriesUpdateResult:
        validate_memories(amount)
        accounts = self.list_accounts(discord_id)
        if not accounts:
            raise AccountNotFound("Use `/create` or `/link` first.")

        if account_query is None or not account_query.strip():
            target = next((acc for acc in accounts if acc.is_default), accounts[0])
        else:
            query = account_query.strip()
            q_lower = query.lower()
            target = next(
                (
                    acc
                    for acc in accounts
                    if str(acc.user_id) == query
                    or acc.user_code == query
                    or acc.username.lower() == q_lower
                ),
                None,
            )
            if target is None:
                raise AccountNotFound("That account is not linked to your Discord user.")

        return self.set_memories(discord_id, target.user_id, amount, now_ts=now_ts)

    def set_hide_global_rank(
        self,
        discord_id: str | int,
        user_id: int,
        hidden: Optional[bool] = None,
    ) -> RankDisplayUpdateResult:
        connection = self._connect(self.game_db_path)
        try:
            connection.execute("ATTACH DATABASE ? AS botdb", (str(self.mapping_db_path),))
            connection.execute("BEGIN IMMEDIATE")
            owner = connection.execute(
                """
                SELECT discord_id, user_id, username, user_code, created_at, is_primary, is_default
                FROM botdb.user_mapping
                WHERE discord_id = ? AND user_id = ?
                """,
                (str(discord_id), int(user_id)),
            ).fetchone()
            if owner is None:
                raise PermissionDenied("This Discord user does not own that account.")
            if not bool(owner["is_primary"]):
                raise PermissionDenied(
                    "Only the primary linked Discord account can perform this action."
                )

            user_row = connection.execute(
                "SELECT 1 FROM user WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            if user_row is None:
                raise AccountNotFound("Account no longer exists.")

            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS user_kvdata(
                    user_id int,
                    class text,
                    key text,
                    idx int,
                    value,
                    primary key(user_id, class, key, idx)
                )
                """
            )
            kv_row = connection.execute(
                """
                SELECT value FROM user_kvdata
                WHERE user_id = ? AND class = ? AND key = ? AND idx = 0
                """,
                (int(user_id), KV_SETTING_CLASS, KV_HIDE_GLOBAL_RANK_KEY),
            ).fetchone()
            previous_hidden = bool(kv_row is not None and str(kv_row[0]) == "1")
            new_hidden = (not previous_hidden) if hidden is None else bool(hidden)

            connection.execute(
                """
                INSERT OR REPLACE INTO user_kvdata (user_id, class, key, idx, value)
                VALUES (?, ?, ?, 0, ?)
                """,
                (int(user_id), KV_SETTING_CLASS, KV_HIDE_GLOBAL_RANK_KEY, 1 if new_hidden else 0),
            )
            connection.commit()
            return RankDisplayUpdateResult(
                account=self._account_from_row(owner),
                previous_hidden=previous_hidden,
                hidden=new_hidden,
            )
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def set_hide_global_rank_by_account(
        self,
        discord_id: str | int,
        hidden: Optional[bool] = None,
        account_query: Optional[str] = None,
    ) -> RankDisplayUpdateResult:
        accounts = self.list_accounts(discord_id)
        if not accounts:
            raise AccountNotFound("Use `/create` or `/link` first.")

        if account_query is None or not account_query.strip():
            target = next((acc for acc in accounts if acc.is_default), accounts[0])
        else:
            query = account_query.strip()
            q_lower = query.lower()
            target = next(
                (
                    acc
                    for acc in accounts
                    if str(acc.user_id) == query
                    or acc.user_code == query
                    or acc.username.lower() == q_lower
                ),
                None,
            )
            if target is None:
                raise AccountNotFound("That account is not linked to your Discord user.")

        return self.set_hide_global_rank(discord_id, target.user_id, hidden)

    def _load_songlist_sets(self) -> tuple[dict[str, str], set[str]]:
        mod_packs: set[str] = {"xd_fan_album"}
        song_sets: dict[str, str] = {}
        candidates = (
            self.game_db_path.parent / "songs" / "songlist",
            self.game_db_path.parent.parent / "songs" / "songlist",
        )
        songlist_path = next((p for p in candidates if p.is_file()), None)
        if songlist_path is None:
            return song_sets, mod_packs
        try:
            payload = json.loads(songlist_path.read_text(encoding="utf-8"))
            for item in payload.get("songs", ()):
                if isinstance(item, dict) and item.get("id"):
                    song_sets[str(item["id"])] = str(item.get("set") or "")
        except (OSError, ValueError, TypeError):
            return song_sets, mod_packs
        packlist_path = songlist_path.parent / "packlist"
        if packlist_path.is_file():
            try:
                packs_payload = json.loads(packlist_path.read_text(encoding="utf-8"))
                for pk in packs_payload.get("packs", ()):
                    if not isinstance(pk, dict) or not pk.get("id"):
                        continue
                    if pk.get("section") == "mod" or pk.get("pack_parent") == "xd_fan_album":
                        mod_packs.add(str(pk["id"]))
            except (OSError, ValueError, TypeError):
                pass
        return song_sets, mod_packs

    def _load_charts_unlocked(self, force: bool = False) -> dict[str, ChartInfo]:
        now = time.monotonic()
        if not force and self._chart_cache and (now - self._chart_cache_at) < CHART_CACHE_TTL_SECONDS:
            return self._chart_cache

        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            if "chart" not in tables:
                self._chart_cache = {}
                self._chart_cache_at = now
                return self._chart_cache

            rows = connection.execute(
                """
                SELECT song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr
                FROM chart
                """
            ).fetchall()
        finally:
            connection.close()

        song_sets, mod_packs = self._load_songlist_sets()
        loaded: dict[str, ChartInfo] = {}
        cols = ("rating_pst", "rating_prs", "rating_ftr", "rating_byn", "rating_etr")
        for row in rows:
            constants: dict[int, float] = {}
            for diff_id, col in enumerate(cols):
                raw = row[col]
                if raw is not None and int(raw) > 0:
                    constants[diff_id] = round(int(raw) / 10.0, 1)
            sid = str(row["song_id"])
            title = str(row["name"] or sid)
            song_set = song_sets.get(sid, "")
            loaded[sid] = ChartInfo(
                song_id=sid,
                title=title,
                constants=constants,
                song_set=song_set,
                is_custom=(song_set in mod_packs),
            )
        self._chart_cache = loaded
        self._chart_cache_at = now
        return loaded

    def search_charts(self, query: str, limit: int = 25) -> list[ChartInfo]:
        charts = self._load_charts_unlocked()
        q = query.strip().lower()
        if not q:
            items = sorted(
                charts.values(),
                key=lambda c: (-(max(c.constants.values()) if c.constants else 0.0), c.title.lower()),
            )
            return items[:limit]

        scored: list[tuple[int, str, ChartInfo]] = []
        for chart in charts.values():
            title_l = chart.title.lower()
            sid_l = chart.song_id.lower()
            if q == sid_l or q == title_l:
                rank = 0
            elif title_l.startswith(q) or sid_l.startswith(q):
                rank = 1
            elif q in title_l:
                rank = 2
            elif q in sid_l:
                rank = 3
            else:
                continue
            scored.append((rank, title_l, chart))
        scored.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in scored[:limit]]

    def resolve_chart(
        self, query: str, difficulty: Optional[int] = None
    ) -> tuple[ChartInfo, int, Optional[float]]:
        q = query.strip()
        if not q:
            raise ValidationError("Provide a song name or ID.")
        charts = self._load_charts_unlocked()
        chart = charts.get(q) or charts.get(q.lower())
        if chart is None:
            matches = self.search_charts(q, limit=5)
            if not matches:
                raise AccountNotFound(f"No chart matching `{q}` was found.")
            chart = matches[0]

        if difficulty is not None:
            diff_id = int(difficulty)
            if diff_id not in DIFFICULTY_NAMES:
                raise ValidationError("Invalid difficulty.")
            if chart.constants and diff_id not in chart.constants:
                available = ", ".join(
                    f"{difficulty_name(d)} {cc:.1f}" for d, cc in sorted(chart.constants.items())
                )
                raise ValidationError(
                    f"`{chart.title}` does not have a `{difficulty_name(diff_id)}` chart. Available: {available}"
                )
            return chart, diff_id, chart.constants.get(diff_id)

        if chart.constants:
            best_diff = max(chart.constants.keys())
            return chart, best_diff, chart.constants.get(best_diff)
        return chart, 2, None

    def get_chart_info(self, query: str) -> ChartInfo:
        chart, _, _ = self.resolve_chart(query, None)
        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            if "best_score" not in tables:
                return chart
            play_row = connection.execute(
                "SELECT COUNT(*) FROM best_score WHERE song_id = ?",
                (chart.song_id,),
            ).fetchone()
            play_count = int(play_row[0]) if play_row else 0
            top_row = None
            if chart.constants:
                pref_diff = max(chart.constants.keys())
                top_row = connection.execute(
                    """
                    SELECT b.score, b.difficulty, u.name
                    FROM best_score b
                    JOIN user u ON u.user_id = b.user_id
                    WHERE b.song_id = ? AND b.difficulty = ?
                    ORDER BY b.score DESC, b.time_played ASC
                    LIMIT 1
                    """,
                    (chart.song_id, pref_diff),
                ).fetchone()
            if top_row is None:
                top_row = connection.execute(
                    """
                    SELECT b.score, b.difficulty, u.name
                    FROM best_score b
                    JOIN user u ON u.user_id = b.user_id
                    WHERE b.song_id = ?
                    ORDER BY b.difficulty DESC, b.score DESC
                    LIMIT 1
                    """,
                    (chart.song_id,),
                ).fetchone()
        finally:
            connection.close()

        return ChartInfo(
            song_id=chart.song_id,
            title=chart.title,
            constants=chart.constants,
            play_count=play_count,
            top_score=int(top_row["score"]) if top_row else None,
            top_player=str(top_row["name"]) if top_row else None,
            top_difficulty=int(top_row["difficulty"]) if top_row else None,
            song_set=chart.song_set,
            is_custom=chart.is_custom,
        )

    def get_profile(self, user_id: int) -> Profile:
        charts = self._load_charts_unlocked()
        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            user_cols = {row[1] for row in connection.execute("PRAGMA table_info(user)").fetchall()}
            has_user_char = "user_char" in tables
            has_best = "best_score" in tables
            has_recent = "recent30" in tables
            char_join = (
                "LEFT JOIN user_char uc ON uc.user_id = u.user_id AND uc.character_id = u.character_id"
                if has_user_char
                else ""
            )
            char_level_col = "uc.level AS character_level" if has_user_char else "NULL AS character_level"
            best_cnt_col = (
                "(SELECT COUNT(*) FROM best_score b WHERE b.user_id = u.user_id) AS best_score_count"
                if has_best
                else "0 AS best_score_count"
            )
            recent_cnt_col = (
                "(SELECT COUNT(*) FROM recent30 r WHERE r.user_id = u.user_id) AS recent_play_count"
                if has_recent
                else "0 AS recent_play_count"
            )
            hide_col = "COALESCE(u.is_hide_rating, 0)" if "is_hide_rating" in user_cols else "0"
            uncap_ov_col = "COALESCE(u.is_char_uncapped_override, 0)" if "is_char_uncapped_override" in user_cols else "0"
            uncap_col = "COALESCE(u.is_char_uncapped, 0)" if "is_char_uncapped" in user_cols else "0"
            last_sid_col = "u.song_id" if "song_id" in user_cols else "NULL"
            last_diff_col = "u.difficulty" if "difficulty" in user_cols else "NULL"
            last_score_col = "u.score" if "score" in user_cols else "NULL"
            ticket_col = "u.ticket" if "ticket" in user_cols else "NULL"
            row = connection.execute(
                f"""
                SELECT
                    u.user_id, u.name, u.user_code, u.rating_ptt,
                    u.character_id, u.join_date, u.is_profile_public,
                    {hide_col} AS is_hide_rating,
                    {uncap_ov_col} AS is_char_uncapped_override,
                    {uncap_col} AS is_char_uncapped,
                    {last_sid_col} AS last_song_id,
                    {last_diff_col} AS last_difficulty,
                    {last_score_col} AS last_score,
                    {ticket_col} AS ticket,
                    {char_level_col},
                    {best_cnt_col},
                    {recent_cnt_col}
                FROM user u
                {char_join}
                WHERE u.user_id = ?
                """,
                (int(user_id),),
            ).fetchone()
            if row is None:
                raise AccountNotFound("Account no longer exists.")

            rating_ptt = -1 if int(row["is_hide_rating"]) == 1 else row["rating_ptt"]
            rank_hide_expr = "COALESCE(is_hide_rating, 0)" if "is_hide_rating" in user_cols else "0"
            rank_row = connection.execute(
                f"""
                SELECT COUNT(*) FROM user
                WHERE (CASE WHEN {rank_hide_expr} = 1 THEN -1 ELSE COALESCE(rating_ptt, -1) END)
                    > (CASE WHEN ? < 0 OR ? IS NULL THEN -1 ELSE ? END)
                """,
                (rating_ptt, rating_ptt, rating_ptt),
            ).fetchone()
            server_rank = (int(rank_row[0]) + 1) if (rating_ptt is not None and int(rating_ptt) >= 0) else None

            b30_avg = 0.0
            r10_avg = 0.0
            b50_ptt = 0.0
            top10_avg = 0.0
            b50_floor = 0.0
            pm_count = 0
            fr_count = 0
            ex_plus_count = 0
            if has_best:
                b50_rows = connection.execute(
                    "SELECT rating FROM best_score WHERE user_id = ? AND rating > 0 ORDER BY rating DESC LIMIT 50",
                    (int(user_id),),
                ).fetchall()
                if b50_rows:
                    b50_ratings = [float(r["rating"]) for r in b50_rows]
                    b30_avg = sum(b50_ratings[:30]) / 30.0
                    b50_ptt = potential_v7(b50_ratings)
                    top10 = b50_ratings[:TOP_COUNT]
                    top10_avg = sum(top10) / len(top10) if top10 else 0.0
                    b50_floor = b50_ratings[-1] if len(b50_ratings) >= BEST_COUNT else 0.0
                agg = connection.execute(
                    """
                    SELECT
                        SUM(CASE WHEN COALESCE(best_clear_type, clear_type) = 3 THEN 1 ELSE 0 END) AS pm_cnt,
                        SUM(CASE WHEN COALESCE(best_clear_type, clear_type) = 2 THEN 1 ELSE 0 END) AS fr_cnt,
                        SUM(CASE WHEN score >= 9900000 THEN 1 ELSE 0 END) AS ex_plus_cnt
                    FROM best_score
                    WHERE user_id = ?
                    """,
                    (int(user_id),),
                ).fetchone()
                if agg is not None:
                    pm_count = int(agg["pm_cnt"] or 0)
                    fr_count = int(agg["fr_cnt"] or 0)
                    ex_plus_count = int(agg["ex_plus_cnt"] or 0)
            if has_recent:
                r10_rows = connection.execute(
                    "SELECT rating FROM recent30 WHERE user_id = ? AND rating > 0 ORDER BY rating DESC LIMIT 10",
                    (int(user_id),),
                ).fetchall()
                if r10_rows:
                    r10_avg = sum(float(r["rating"]) for r in r10_rows) / len(r10_rows)
            hide_global_rank = False
            if "user_kvdata" in tables:
                kv_row = connection.execute(
                    "SELECT value FROM user_kvdata WHERE user_id = ? AND class = ? AND key = ? AND idx = 0",
                    (int(user_id), KV_SETTING_CLASS, KV_HIDE_GLOBAL_RANK_KEY),
                ).fetchone()
                hide_global_rank = bool(kv_row is not None and str(kv_row[0]) == "1")
        finally:
            connection.close()

        last_sid = str(row["last_song_id"]) if row["last_song_id"] else None
        last_title = charts[last_sid].title if last_sid and last_sid in charts else last_sid
        is_uncapped = bool(row["is_char_uncapped"]) and not bool(row["is_char_uncapped_override"])
        return Profile(
            user_id=int(row["user_id"]),
            username=str(row["name"]),
            user_code=str(row["user_code"]),
            ptt=format_ptt(rating_ptt),
            character_id=row["character_id"],
            character_level=row["character_level"],
            joined_at=row["join_date"],
            best_score_count=int(row["best_score_count"]),
            recent_play_count=int(row["recent_play_count"]),
            is_public=bool(row["is_profile_public"]),
            server_rank=server_rank,
            b30_avg=b30_avg,
            r10_avg=r10_avg,
            pm_count=pm_count,
            fr_count=fr_count,
            ex_plus_count=ex_plus_count,
            is_char_uncapped=is_uncapped,
            last_song_id=last_sid,
            last_song_title=last_title,
            last_difficulty=int(row["last_difficulty"]) if row["last_difficulty"] is not None else None,
            last_score=int(row["last_score"]) if row["last_score"] is not None else None,
            ticket=int(row["ticket"]) if row["ticket"] is not None else None,
            b50_ptt=b50_ptt,
            top10_avg=top10_avg,
            b50_floor=b50_floor,
            hide_global_rank=hide_global_rank,
        )

    def _enrich_score_card(
        self,
        connection: sqlite3.Connection,
        tables: set[str],
        charts: dict[str, ChartInfo],
        *,
        user_id: int,
        username: str,
        user_ptt: str,
        user_code: str = "",
        character_id: Optional[int] = None,
        is_char_uncapped: bool = False,
        raw_ptt: int = -1,
        song_id: str,
        difficulty_id: int,
        score: int,
        clear_type_id: int,
        rating: float,
        time_played: int,
        pure_count: int,
        shiny_pure_count: int,
        near_count: int,
        miss_count: int,
        is_recent: bool,
        recent_index: int = 1,
        recent_total: int = 1,
        b30_map: Optional[dict[tuple[str, int], int]] = None,
    ) -> ScoreCardData:
        chart = charts.get(song_id)
        title = chart.title if chart else song_id
        constant = chart.constants.get(difficulty_id) if chart else None

        pb_score: Optional[int] = None
        pb_delta: Optional[int] = None
        chart_rank: Optional[int] = None
        chart_total_players = 0

        if "best_score" in tables:
            pb_row = connection.execute(
                "SELECT score FROM best_score WHERE user_id = ? AND song_id = ? AND difficulty = ?",
                (int(user_id), song_id, int(difficulty_id)),
            ).fetchone()
            if pb_row is not None:
                pb_score = int(pb_row["score"])
                pb_delta = int(score) - pb_score
            lb_row = connection.execute(
                """
                SELECT
                    COUNT(*) AS total_players,
                    SUM(CASE WHEN score > ? THEN 1 ELSE 0 END) AS higher_count
                FROM best_score
                WHERE song_id = ? AND difficulty = ?
                """,
                (pb_score if pb_score is not None else int(score), song_id, int(difficulty_id)),
            ).fetchone()
            if lb_row is not None and int(lb_row["total_players"]) > 0:
                chart_total_players = int(lb_row["total_players"])
                if pb_score is not None or not is_recent:
                    chart_rank = int(lb_row["higher_count"] or 0) + 1

        b30_rank = b30_map.get((song_id, difficulty_id)) if b30_map else None

        return ScoreCardData(
            username=username,
            user_ptt=user_ptt,
            song_id=song_id,
            song_title=title,
            difficulty_id=int(difficulty_id),
            difficulty=difficulty_name(difficulty_id),
            constant=constant,
            score=int(score),
            grade=score_grade(score),
            clear_type_id=int(clear_type_id),
            clear_type=clear_type_name(clear_type_id),
            clear_short=clear_type_short(clear_type_id),
            pure_count=int(pure_count),
            shiny_pure_count=int(shiny_pure_count),
            near_count=int(near_count),
            miss_count=int(miss_count),
            rating=float(rating),
            time_played=normalize_timestamp_seconds(time_played),
            is_recent=is_recent,
            recent_index=recent_index,
            recent_total=recent_total,
            pb_score=pb_score,
            pb_delta=pb_delta,
            b30_rank=b30_rank,
            chart_rank=chart_rank,
            chart_total_players=chart_total_players,
            user_code=user_code,
            character_id=character_id,
            is_char_uncapped=is_char_uncapped,
            raw_ptt=raw_ptt,
        )

    @staticmethod
    def _load_b30_rank_map(
        connection: sqlite3.Connection, tables: set[str], user_id: int
    ) -> dict[tuple[str, int], int]:
        if "best_score" not in tables:
            return {}
        rows = connection.execute(
            """
            SELECT song_id, difficulty
            FROM best_score
            WHERE user_id = ? AND rating > 0
            ORDER BY rating DESC
            LIMIT 30
            """,
            (int(user_id),),
        ).fetchall()
        return {
            (str(row["song_id"]), int(row["difficulty"])): idx
            for idx, row in enumerate(rows, 1)
        }

    @staticmethod
    def _load_b50_rank_map(
        connection: sqlite3.Connection, tables: set[str], user_id: int
    ) -> dict[tuple[str, int], int]:
        if "best_score" not in tables:
            return {}
        rows = connection.execute(
            """
            SELECT song_id, difficulty
            FROM best_score
            WHERE user_id = ? AND rating > 0
            ORDER BY rating DESC
            LIMIT 50
            """,
            (int(user_id),),
        ).fetchall()
        return {
            (str(row["song_id"]), int(row["difficulty"])): idx
            for idx, row in enumerate(rows, 1)
        }

    def get_recent_score_cards(self, user_id: int, limit: int = 30) -> list[ScoreCardData]:
        bounded_limit = max(1, min(int(limit), 30))
        charts = self._load_charts_unlocked()
        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            user_cols = {row[1] for row in connection.execute("PRAGMA table_info(user)").fetchall()}
            hide_col = "COALESCE(is_hide_rating, 0)" if "is_hide_rating" in user_cols else "0"
            ucode_col = "user_code" if "user_code" in user_cols else "''"
            char_col = "character_id" if "character_id" in user_cols else "NULL"
            uncap_ov_col = "COALESCE(is_char_uncapped_override, 0)" if "is_char_uncapped_override" in user_cols else "0"
            uncap_col = "COALESCE(is_char_uncapped, 0)" if "is_char_uncapped" in user_cols else "0"
            extra_cols = []
            for col, default in (
                ("song_id", "NULL"),
                ("difficulty", "NULL"),
                ("score", "0"),
                ("shiny_perfect_count", "0"),
                ("perfect_count", "0"),
                ("near_count", "0"),
                ("miss_count", "0"),
                ("clear_type", "0"),
                ("rating", "0.0"),
                ("time_played", "0"),
            ):
                extra_cols.append(f"{col}" if col in user_cols else f"{default} AS {col}")
            user_row = connection.execute(
                f"SELECT name, rating_ptt, {hide_col} AS is_hide_rating, {ucode_col} AS user_code, "
                f"{char_col} AS character_id, {uncap_ov_col} AS is_char_uncapped_override, "
                f"{uncap_col} AS is_char_uncapped, {', '.join(extra_cols)} "
                "FROM user WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            if user_row is None:
                raise AccountNotFound("Account no longer exists.")
            username = str(user_row["name"])
            raw_ptt = -1 if int(user_row["is_hide_rating"]) == 1 or user_row["rating_ptt"] is None else int(user_row["rating_ptt"])
            user_ptt = format_ptt(raw_ptt)
            user_code = str(user_row["user_code"] or "")
            character_id = int(user_row["character_id"]) if user_row["character_id"] is not None else None
            is_uncapped = bool(user_row["is_char_uncapped_override"]) or bool(user_row["is_char_uncapped"])
            b30_map = self._load_b30_rank_map(connection, tables, user_id)

            rows = []
            if "recent30" in tables:
                rows = connection.execute(
                    """
                    SELECT
                        song_id, difficulty, score, clear_type, rating, time_played,
                        perfect_count, shiny_perfect_count, near_count, miss_count
                    FROM recent30
                    WHERE user_id = ?
                    ORDER BY time_played DESC, r_index DESC
                    LIMIT ?
                    """,
                    (int(user_id), bounded_limit),
                ).fetchall()

            if user_row["song_id"]:
                latest_row = {
                    "song_id": user_row["song_id"],
                    "difficulty": user_row["difficulty"] if user_row["difficulty"] is not None else 2,
                    "score": user_row["score"] or 0,
                    "clear_type": user_row["clear_type"] or 0,
                    "rating": user_row["rating"] or 0.0,
                    "time_played": user_row["time_played"] or 0,
                    "perfect_count": user_row["perfect_count"] or 0,
                    "shiny_perfect_count": user_row["shiny_perfect_count"] or 0,
                    "near_count": user_row["near_count"] or 0,
                    "miss_count": user_row["miss_count"] or 0,
                }
                if not rows:
                    rows = [latest_row]
                else:
                    latest_ts = normalize_timestamp_seconds(latest_row["time_played"])
                    top = rows[0]
                    top_ts = normalize_timestamp_seconds(top["time_played"])
                    same_as_top = (
                        str(top["song_id"]) == str(latest_row["song_id"])
                        and int(top["difficulty"] if top["difficulty"] is not None else 2) == int(latest_row["difficulty"])
                        and int(top["score"] or 0) == int(latest_row["score"] or 0)
                        and abs(top_ts - latest_ts) <= 2
                    )
                    if not same_as_top and latest_ts >= top_ts:
                        rows = [latest_row, *rows][:bounded_limit]

            total = len(rows)
            cards: list[ScoreCardData] = []
            for idx, row in enumerate(rows, 1):
                cards.append(
                    self._enrich_score_card(
                        connection,
                        tables,
                        charts,
                        user_id=user_id,
                        username=username,
                        user_ptt=user_ptt,
                        user_code=user_code,
                        character_id=character_id,
                        is_char_uncapped=is_uncapped,
                        raw_ptt=raw_ptt,
                        song_id=str(row["song_id"]),
                        difficulty_id=int(row["difficulty"]),
                        score=int(row["score"] or 0),
                        clear_type_id=int(row["clear_type"] or 0),
                        rating=float(row["rating"] or 0.0),
                        time_played=int(row["time_played"] or 0),
                        pure_count=int(row["perfect_count"] or 0),
                        shiny_pure_count=int(row["shiny_perfect_count"] or 0),
                        near_count=int(row["near_count"] or 0),
                        miss_count=int(row["miss_count"] or 0),
                        is_recent=True,
                        recent_index=idx,
                        recent_total=total,
                        b30_map=b30_map,
                    )
                )
            return cards
        finally:
            connection.close()

    def get_recent_scores(self, user_id: int, limit: int = 5) -> list[RecentScore]:
        cards = self.get_recent_score_cards(user_id, limit=min(int(limit), 30))
        return [
            RecentScore(
                song_id=c.song_id,
                difficulty=c.difficulty,
                score=c.score,
                clear_type=c.clear_type,
                rating=c.rating,
                time_played=c.time_played,
                pure_count=c.pure_count,
                shiny_pure_count=c.shiny_pure_count,
                near_count=c.near_count,
                miss_count=c.miss_count,
                difficulty_id=c.difficulty_id,
                song_title=c.song_title,
                constant=c.constant,
                clear_type_id=c.clear_type_id,
                pb_score=c.pb_score,
                pb_delta=c.pb_delta,
                b30_rank=c.b30_rank,
                chart_rank=c.chart_rank,
                chart_total_players=c.chart_total_players,
            )
            for c in cards
        ]

    def get_user_chart_score(
        self, user_id: int, query: str, difficulty: Optional[int] = None
    ) -> ScoreCardData:
        chart, diff_id, _ = self.resolve_chart(query, difficulty)
        charts = self._load_charts_unlocked()
        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            user_cols = {row[1] for row in connection.execute("PRAGMA table_info(user)").fetchall()}
            hide_col = "COALESCE(is_hide_rating, 0)" if "is_hide_rating" in user_cols else "0"
            ucode_col = "user_code" if "user_code" in user_cols else "''"
            char_col = "character_id" if "character_id" in user_cols else "NULL"
            uncap_ov_col = "COALESCE(is_char_uncapped_override, 0)" if "is_char_uncapped_override" in user_cols else "0"
            uncap_col = "COALESCE(is_char_uncapped, 0)" if "is_char_uncapped" in user_cols else "0"
            user_row = connection.execute(
                f"SELECT name, rating_ptt, {hide_col} AS is_hide_rating, {ucode_col} AS user_code, "
                f"{char_col} AS character_id, {uncap_ov_col} AS is_char_uncapped_override, "
                f"{uncap_col} AS is_char_uncapped FROM user WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            if user_row is None:
                raise AccountNotFound("Account no longer exists.")
            username = str(user_row["name"])
            raw_ptt = -1 if int(user_row["is_hide_rating"]) == 1 or user_row["rating_ptt"] is None else int(user_row["rating_ptt"])
            user_ptt = format_ptt(raw_ptt)
            user_code = str(user_row["user_code"] or "")
            character_id = int(user_row["character_id"]) if user_row["character_id"] is not None else None
            is_uncapped = bool(user_row["is_char_uncapped_override"]) or bool(user_row["is_char_uncapped"])

            if "best_score" not in tables:
                raise AccountNotFound(
                    f"`{username}` has no recorded score on `{chart.title}` [{difficulty_name(diff_id)}]."
                )

            row = connection.execute(
                """
                SELECT
                    song_id, difficulty, score, COALESCE(best_clear_type, clear_type) AS clear_type,
                    rating, time_played, perfect_count, shiny_perfect_count, near_count, miss_count
                FROM best_score
                WHERE user_id = ? AND song_id = ? AND difficulty = ?
                """,
                (int(user_id), chart.song_id, int(diff_id)),
            ).fetchone()

            if row is None and difficulty is None:
                alt = connection.execute(
                    """
                    SELECT
                        song_id, difficulty, score, COALESCE(best_clear_type, clear_type) AS clear_type,
                        rating, time_played, perfect_count, shiny_perfect_count, near_count, miss_count
                    FROM best_score
                    WHERE user_id = ? AND song_id = ?
                    ORDER BY difficulty DESC
                    LIMIT 1
                    """,
                    (int(user_id), chart.song_id),
                ).fetchone()
                if alt is not None:
                    row = alt
                    diff_id = int(alt["difficulty"])

            if row is None:
                raise AccountNotFound(
                    f"`{username}` has no recorded score on `{chart.title}` [{difficulty_name(diff_id)}]."
                )

            b30_map = self._load_b30_rank_map(connection, tables, user_id)
            return self._enrich_score_card(
                connection,
                tables,
                charts,
                user_id=user_id,
                username=username,
                user_ptt=user_ptt,
                user_code=user_code,
                character_id=character_id,
                is_char_uncapped=is_uncapped,
                raw_ptt=raw_ptt,
                song_id=chart.song_id,
                difficulty_id=diff_id,
                score=int(row["score"] or 0),
                clear_type_id=int(row["clear_type"] or 0),
                rating=float(row["rating"] or 0.0),
                time_played=int(row["time_played"] or 0),
                pure_count=int(row["perfect_count"] or 0),
                shiny_pure_count=int(row["shiny_perfect_count"] or 0),
                near_count=int(row["near_count"] or 0),
                miss_count=int(row["miss_count"] or 0),
                is_recent=False,
                recent_index=1,
                recent_total=1,
                b30_map=b30_map,
            )
        finally:
            connection.close()

    def get_chart_leaderboard(
        self,
        query: str,
        difficulty: Optional[int] = None,
        *,
        page: int = 1,
        page_size: int = 10,
        viewer_user_id: Optional[int] = None,
    ) -> ChartLeaderboardPage:
        chart, diff_id, constant = self.resolve_chart(query, difficulty)
        bounded_size = max(1, min(int(page_size), 20))
        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            if "best_score" not in tables:
                return ChartLeaderboardPage(
                    chart=chart,
                    difficulty_id=diff_id,
                    constant=constant,
                    entries=(),
                    page=1,
                    page_count=1,
                    total_entries=0,
                    viewer_entry=None,
                )

            total_entries = int(
                connection.execute(
                    "SELECT COUNT(*) FROM best_score WHERE song_id = ? AND difficulty = ?",
                    (chart.song_id, int(diff_id)),
                ).fetchone()[0]
            )
            page_count = max(1, (total_entries + bounded_size - 1) // bounded_size)
            current_page = max(1, min(int(page), page_count))
            offset = (current_page - 1) * bounded_size

            rows = connection.execute(
                """
                SELECT
                    b.user_id, u.name, b.score, COALESCE(b.best_clear_type, b.clear_type) AS ct,
                    b.perfect_count, b.shiny_perfect_count, b.near_count, b.miss_count,
                    b.rating, b.time_played
                FROM best_score b
                JOIN user u ON u.user_id = b.user_id
                WHERE b.song_id = ? AND b.difficulty = ?
                ORDER BY b.score DESC, b.shiny_perfect_count DESC, b.time_played ASC
                LIMIT ? OFFSET ?
                """,
                (chart.song_id, int(diff_id), bounded_size, offset),
            ).fetchall()

            entries = tuple(
                ChartLeaderboardEntry(
                    rank=offset + idx,
                    user_id=int(r["user_id"]),
                    username=str(r["name"]),
                    score=int(r["score"] or 0),
                    grade=score_grade(r["score"] or 0),
                    clear_short=clear_type_short(r["ct"] or 0),
                    pure_count=int(r["perfect_count"] or 0),
                    shiny_pure_count=int(r["shiny_perfect_count"] or 0),
                    near_count=int(r["near_count"] or 0),
                    miss_count=int(r["miss_count"] or 0),
                    rating=float(r["rating"] or 0.0),
                    time_played=normalize_timestamp_seconds(r["time_played"]),
                )
                for idx, r in enumerate(rows, 1)
            )

            viewer_entry: Optional[ChartLeaderboardEntry] = None
            if viewer_user_id is not None:
                vrow = connection.execute(
                    """
                    SELECT
                        b.user_id, u.name, b.score, COALESCE(b.best_clear_type, b.clear_type) AS ct,
                        b.perfect_count, b.shiny_perfect_count, b.near_count, b.miss_count,
                        b.rating, b.time_played
                    FROM best_score b
                    JOIN user u ON u.user_id = b.user_id
                    WHERE b.song_id = ? AND b.difficulty = ? AND b.user_id = ?
                    """,
                    (chart.song_id, int(diff_id), int(viewer_user_id)),
                ).fetchone()
                if vrow is not None:
                    higher = int(
                        connection.execute(
                            """
                            SELECT COUNT(*) FROM best_score
                            WHERE song_id = ? AND difficulty = ?
                              AND (score > ? OR (score = ? AND shiny_perfect_count > ?))
                            """,
                            (
                                chart.song_id,
                                int(diff_id),
                                int(vrow["score"] or 0),
                                int(vrow["score"] or 0),
                                int(vrow["shiny_perfect_count"] or 0),
                            ),
                        ).fetchone()[0]
                    )
                    viewer_entry = ChartLeaderboardEntry(
                        rank=higher + 1,
                        user_id=int(vrow["user_id"]),
                        username=str(vrow["name"]),
                        score=int(vrow["score"] or 0),
                        grade=score_grade(vrow["score"] or 0),
                        clear_short=clear_type_short(vrow["ct"] or 0),
                        pure_count=int(vrow["perfect_count"] or 0),
                        shiny_pure_count=int(vrow["shiny_perfect_count"] or 0),
                        near_count=int(vrow["near_count"] or 0),
                        miss_count=int(vrow["miss_count"] or 0),
                        rating=float(vrow["rating"] or 0.0),
                        time_played=normalize_timestamp_seconds(vrow["time_played"]),
                    )
        finally:
            connection.close()

        return ChartLeaderboardPage(
            chart=chart,
            difficulty_id=diff_id,
            constant=constant,
            entries=entries,
            page=current_page,
            page_count=page_count,
            total_entries=total_entries,
            viewer_entry=viewer_entry,
        )

    def get_top_scores(
        self,
        user_id: int,
        *,
        difficulty: Optional[int] = None,
        min_cc: Optional[float] = None,
        page: int = 1,
        page_size: int = 10,
    ) -> TopScoresPage:
        charts = self._load_charts_unlocked()
        bounded_size = max(1, min(int(page_size), 15))
        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            user_row = connection.execute(
                "SELECT name FROM user WHERE user_id = ?", (int(user_id),)
            ).fetchone()
            if user_row is None:
                raise AccountNotFound("Account no longer exists.")
            username = str(user_row["name"])
            if "best_score" not in tables:
                return TopScoresPage(
                    username=username, entries=(), page=1, page_count=1, total_entries=0, b30_avg=0.0
                )

            b30_map = self._load_b30_rank_map(connection, tables, user_id)
            b50_map = self._load_b50_rank_map(connection, tables, user_id)
            rows = connection.execute(
                """
                SELECT
                    song_id, difficulty, score, COALESCE(best_clear_type, clear_type) AS ct,
                    rating, time_played
                FROM best_score
                WHERE user_id = ? AND rating > 0
                ORDER BY rating DESC, score DESC
                """,
                (int(user_id),),
            ).fetchall()
        finally:
            connection.close()

        b30_ratings = [float(r["rating"]) for r in rows[:30]]
        b30_avg = sum(b30_ratings) / 30.0 if b30_ratings else 0.0
        b50_ratings = [float(r["rating"]) for r in rows[:BEST_COUNT]]
        b50_ptt = potential_v7(b50_ratings)
        top10_r = b50_ratings[:TOP_COUNT]
        top10_avg = sum(top10_r) / len(top10_r) if top10_r else 0.0
        b50_floor = b50_ratings[-1] if len(b50_ratings) >= BEST_COUNT else 0.0

        filtered: list[TopScoreEntry] = []
        for r in rows:
            sid = str(r["song_id"])
            diff_id = int(r["difficulty"])
            if difficulty is not None and diff_id != int(difficulty):
                continue
            chart = charts.get(sid)
            const = chart.constants.get(diff_id) if chart else None
            if min_cc is not None and (const is None or const + 1e-9 < float(min_cc)):
                continue
            filtered.append(
                TopScoreEntry(
                    rank=len(filtered) + 1,
                    b30_rank=b30_map.get((sid, diff_id)),
                    song_id=sid,
                    song_title=chart.title if chart else sid,
                    difficulty_id=diff_id,
                    difficulty=difficulty_name(diff_id),
                    constant=const,
                    score=int(r["score"] or 0),
                    grade=score_grade(r["score"] or 0),
                    clear_short=clear_type_short(r["ct"] or 0),
                    rating=float(r["rating"] or 0.0),
                    time_played=normalize_timestamp_seconds(r["time_played"]),
                    b50_rank=b50_map.get((sid, diff_id)),
                )
            )

        total_entries = len(filtered)
        page_count = max(1, (total_entries + bounded_size - 1) // bounded_size)
        current_page = max(1, min(int(page), page_count))
        offset = (current_page - 1) * bounded_size
        return TopScoresPage(
            username=username,
            entries=tuple(filtered[offset : offset + bounded_size]),
            page=current_page,
            page_count=page_count,
            total_entries=total_entries,
            b30_avg=b30_avg,
            b50_ptt=b50_ptt,
            top10_avg=top10_avg,
            b50_floor=b50_floor,
        )

    @staticmethod
    def _fetch_best_rows_for_skill(
        connection: sqlite3.Connection, tables: set[str], user_id: int
    ) -> list[sqlite3.Row]:
        if "best_score" not in tables:
            return []
        cols = {row[1] for row in connection.execute("PRAGMA table_info(best_score)").fetchall()}
        if "best_clear_type" in cols and "clear_type" in cols:
            ct_expr = "COALESCE(best_clear_type, clear_type)"
        elif "clear_type" in cols:
            ct_expr = "COALESCE(clear_type, 1)"
        else:
            ct_expr = "1"
        near_expr = "COALESCE(near_count, 0)" if "near_count" in cols else "0"
        miss_expr = "COALESCE(miss_count, 0)" if "miss_count" in cols else "0"
        return connection.execute(
            f"""
            SELECT
                song_id, difficulty, score, rating,
                {ct_expr} AS ct,
                {near_expr} AS near_count,
                {miss_expr} AS miss_count
            FROM best_score
            WHERE user_id = ? AND rating > 0
            ORDER BY rating DESC, score DESC
            """,
            (int(user_id),),
        ).fetchall()

    def get_player_skill_profile(self, user_id: int) -> PlayerSkillProfile:
        charts = self._load_charts_unlocked()
        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            user_row = connection.execute(
                "SELECT user_id FROM user WHERE user_id = ?", (int(user_id),)
            ).fetchone()
            if user_row is None:
                raise AccountNotFound("Account no longer exists.")
            best_rows = self._fetch_best_rows_for_skill(connection, tables, user_id)
        finally:
            connection.close()
        return analyze_player_skill(best_rows, charts)

    @staticmethod
    def _realistic_score_cap(
        const: float,
        cur_score: Optional[int],
        skill: PlayerSkillProfile,
        played_cc_scores: list[tuple[float, int]],
    ) -> int:
        near_scores = sorted(sc for cc, sc in played_cc_scores if cc >= const - 0.3)
        if near_scores:
            personal_base = int(_percentile_sorted([float(s) for s in near_scores], 0.80))
        elif const <= skill.comfort_cc - 0.5:
            personal_base = 9_930_000
        elif const <= skill.comfort_cc:
            personal_base = 9_900_000
        elif const <= skill.proven_ex_ceiling:
            personal_base = 9_860_000
        else:
            personal_base = 9_820_000

        if cur_score is not None:
            if cur_score < 9_700_000:
                max_delta = 120_000
            elif cur_score < 9_800_000:
                max_delta = 75_000
            elif cur_score < 9_900_000:
                max_delta = 60_000
            else:
                max_delta = 35_000
            soft_cap = max(cur_score + 20_000, personal_base + 30_000)
            cap = min(9_980_000, cur_score + max_delta, soft_cap)
            cap = min(9_980_000, max(cur_score + 5_000, cap))
            return min(9_980_000, max(cur_score + 5_000, (cap // 1000) * 1000))
        base_unplayed = min(9_930_000, max(9_800_000, personal_base))
        return min(9_930_000, max(9_800_000, (base_unplayed // 1000) * 1000))

    def get_whatif_summary(
        self,
        user_id: int,
        *,
        mode: str = "safe",
        max_cc: Optional[float] = None,
        target_ptt: Optional[float] = None,
        difficulty: Optional[int] = None,
        include_custom: Optional[bool] = None,
    ) -> WhatIfSummary:
        mode_clean = str(mode or "safe").strip().lower()
        if mode_clean not in WHATIF_MODES:
            raise ValidationError("Mode must be `safe`, `comfort`, or `push`.")
        if max_cc is not None and not (1.0 <= float(max_cc) <= 15.0):
            raise ValidationError("`max_cc` must be between 1.0 and 15.0.")
        if difficulty is not None and int(difficulty) not in DIFFICULTY_NAMES:
            raise ValidationError("Invalid difficulty.")

        charts = self._load_charts_unlocked()
        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            user_cols = {row[1] for row in connection.execute("PRAGMA table_info(user)").fetchall()}
            hide_col = "COALESCE(is_hide_rating, 0)" if "is_hide_rating" in user_cols else "0"
            user_row = connection.execute(
                f"SELECT name, rating_ptt, {hide_col} AS is_hide_rating FROM user WHERE user_id = ?",
                (int(user_id),),
            ).fetchone()
            if user_row is None:
                raise AccountNotFound("Account no longer exists.")
            username = str(user_row["name"])
            ptt = format_ptt(-1 if int(user_row["is_hide_rating"]) == 1 else user_row["rating_ptt"])

            best_rows = self._fetch_best_rows_for_skill(connection, tables, user_id)
        finally:
            connection.close()

        skill = analyze_player_skill(best_rows, charts)

        if target_ptt is None:
            goal_ptt = skill.next_step_ptt
            goal_raw_ptt = skill.next_step_ptt
        else:
            val = float(target_ptt)
            if val <= 0:
                raise ValidationError("`target_ptt` must be greater than 0.")
            if val <= 1.0 and skill.displayed_ptt >= 1.5:
                goal_ptt = round(skill.raw_ptt + val, 4)
                goal_raw_ptt = goal_ptt
            else:
                if val <= skill.displayed_ptt + 1e-9:
                    raise ValidationError(
                        f"Target PTT (`{val:.2f}`) must be higher than your current PTT (`{skill.displayed_ptt:.2f}`)."
                    )
                goal_ptt = round(val, 2)
                goal_raw_ptt = val
        raw_needed_to_goal = max(0.0, goal_raw_ptt - skill.raw_ptt)

        top30 = best_rows[:30]
        b30_sum = sum(float(r["rating"]) for r in top30)
        b30_avg = b30_sum / 30.0 if top30 else 0.0
        b30_ceiling = float(top30[0]["rating"]) if top30 else 0.0
        b30_floor = float(top30[-1]["rating"]) if len(top30) >= 30 else 0.0
        r10_avg = 0.0

        top50_rows = best_rows[:BEST_COUNT]
        top50_items: list[tuple[tuple[str, int], float]] = [
            ((str(r["song_id"]), int(r["difficulty"])), float(r["rating"])) for r in top50_rows
        ]
        b50_rank_by_key = {k: idx for idx, (k, _) in enumerate(top50_items, 1)}
        in_top30: dict[tuple[str, int], float] = {
            (str(r["song_id"]), int(r["difficulty"])): float(r["rating"]) for r in top30
        }

        pb_by_chart: dict[tuple[str, int], tuple[int, float, int, int, int]] = {}
        played_cc_scores: list[tuple[float, int]] = []
        for r in best_rows:
            key = (str(r["song_id"]), int(r["difficulty"]))
            sc = int(r["score"] or 0)
            rt = float(r["rating"] or 0.0)
            pb_by_chart[key] = (sc, rt, int(r["near_count"] or 0), int(r["miss_count"] or 0), int(r["ct"] or 0))
            ch = charts.get(key[0])
            if ch and key[1] in ch.constants and sc >= 9_400_000:
                played_cc_scores.append((ch.constants[key[1]], sc))

        default_max_cc = (
            skill.proven_ex_ceiling
            if mode_clean in ("safe", "comfort")
            else round(skill.proven_ex_ceiling + 0.5, 1)
        )
        effective_max_cc = round(float(max_cc), 1) if max_cc is not None else default_max_cc
        min_comfort_cc = max(1.0, round(min(effective_max_cc - 1.2, skill.comfort_cc - 1.0), 1))

        has_custom_catalogue = any(c.is_custom for c in charts.values())
        has_official = any(not c.is_custom for c in charts.values())
        allow_unplayed_custom = bool(include_custom) if include_custom is not None else (not has_official)

        def _collect_candidates(
            cand_mode: str,
        ) -> list[tuple[float, int, float, float, WhatIfRecommendation]]:
            found: list[tuple[float, int, float, float, WhatIfRecommendation]] = []
            for chart in charts.values():
                for diff_id, const in chart.constants.items():
                    if difficulty is not None and diff_id != int(difficulty):
                        continue
                    if const > effective_max_cc + 1e-9:
                        continue
                    key = (chart.song_id, diff_id)
                    pb = pb_by_chart.get(key)
                    cur_score = pb[0] if pb else None
                    cur_rating = pb[1] if pb else 0.0
                    near_cnt = pb[2] if pb else 0
                    miss_cnt = pb[3] if pb else 0

                    if cand_mode == "safe":
                        if cur_score is None or cur_score < 9_400_000 or cur_score >= 9_975_000:
                            continue
                        if chart.is_custom and include_custom is False:
                            continue
                    elif cand_mode == "comfort":
                        if const < min_comfort_cc - 1e-9:
                            continue
                        if cur_score is not None and cur_score >= 9_850_000:
                            continue
                        if chart.is_custom and not allow_unplayed_custom:
                            continue
                    else:  # push
                        push_floor = max(1.0, min(effective_max_cc - 0.6, skill.comfort_cc))
                        if const < push_floor - 1e-9:
                            continue
                        if cur_score is not None and cur_score >= 9_940_000:
                            continue
                        if chart.is_custom and not allow_unplayed_custom:
                            continue

                    cap = self._realistic_score_cap(const, cur_score, skill, played_cc_scores)
                    others_r = [r for k, r in top50_items if k != key]
                    just_enough = score_for_target_b50_ptt(const, others_r, cur_rating, goal_raw_ptt)
                    if just_enough is not None and just_enough <= cap:
                        if cur_score is not None:
                            base_target = max(just_enough, cur_score + 5_000)
                        else:
                            floor_unplayed = 9_780_000 if const <= skill.comfort_cc else 9_720_000
                            base_target = max(just_enough, floor_unplayed)
                        target_score = min(cap, max(just_enough, _round_up_1k(base_target, cap=cap)))
                    else:
                        target_score = cap

                    proj_r = calculate_play_rating(const, target_score)
                    new_b50 = _simulate_b50_from_top50(top50_items, key, proj_r)
                    b50_gain = new_b50 - skill.raw_ptt
                    if b50_gain < 0.0004:
                        continue

                    baseline30 = in_top30.get(key, b30_floor)
                    b30_gain = max(0.0, proj_r - baseline30) / 30.0
                    reaches_goal = new_b50 + 1e-9 >= goal_raw_ptt

                    if len(top50_items) < TOP_COUNT or proj_r > skill.top10_floor + 1e-9:
                        slot_tag = "Top 10 (x2)"
                    elif key in b50_rank_by_key:
                        slot_tag = f"B50 #{b50_rank_by_key[key]}"
                    else:
                        slot_tag = "Enter B50"

                    if cur_score is not None:
                        delta_k = max(1, (target_score - cur_score + 500) // 1000)
                        fl_hint = f" · {near_cnt}F/{miss_cnt}L" if (near_cnt or miss_cnt) else ""
                        goal_hint = " · Hits goal" if reaches_goal else ""
                        reason = f"Upscore +{delta_k}k{fl_hint}{goal_hint}"
                    else:
                        tier_hint = "Push +CC" if const > skill.proven_ex_ceiling + 1e-9 else "Comfort CC"
                        goal_hint = " · Hits goal" if reaches_goal else ""
                        reason = f"New · {tier_hint}{goal_hint}"

                    comfort_diff = skill.comfort_cc - const
                    comfort_term = (
                        3.0 * min(0.8, comfort_diff) if comfort_diff >= 0 else -6.0 * (-comfort_diff)
                    )
                    score_ease = (9_950_000 - target_score) / 50_000.0
                    delta_term = (
                        (-(target_score - cur_score) / 40_000.0 + 4.0 + 0.4 * min(5, miss_cnt))
                        if cur_score is not None
                        else 0.0
                    )
                    gain_term = min(0.03, b50_gain) * 400.0
                    goal_bonus = 25.0 if reaches_goal else 0.0
                    push_bonus = (
                        10.0
                        if (cand_mode == "push" and const > skill.proven_ex_ceiling + 1e-9)
                        else 0.0
                    )
                    priority = (
                        goal_bonus
                        + comfort_term
                        + score_ease
                        + delta_term
                        + gain_term
                        + push_bonus
                    )
                    rec = WhatIfRecommendation(
                        song_id=chart.song_id,
                        song_title=chart.title,
                        difficulty_id=diff_id,
                        difficulty=difficulty_name(diff_id),
                        constant=const,
                        current_score=cur_score,
                        target_score=target_score,
                        projected_rating=proj_r,
                        b30_gain=b30_gain,
                        b50_gain=b50_gain,
                        just_enough_score=just_enough,
                        reaches_goal=reaches_goal,
                        b50_slot_tag=slot_tag,
                        reason=reason,
                        is_custom=chart.is_custom,
                    )
                    found.append((priority, cap, comfort_term, score_ease, rec))
            found.sort(key=lambda item: (item[0], item[4].b50_gain, -item[4].constant), reverse=True)
            return found

        primary_pool = _collect_candidates(mode_clean)
        fallback_used = False
        if mode_clean == "safe" and len(primary_pool) < 3:
            backfill = _collect_candidates("comfort")
            seen_keys = {(item[4].song_id, item[4].difficulty_id) for item in primary_pool}
            for item in backfill:
                if (item[4].song_id, item[4].difficulty_id) not in seen_keys:
                    primary_pool.append(item)
                    fallback_used = True

        deduped: list[tuple[float, int, float, float, WhatIfRecommendation]] = []
        seen_songs: set[str] = set()
        for item in primary_pool:
            if item[4].song_id in seen_songs:
                continue
            seen_songs.add(item[4].song_id)
            deduped.append(item)

        recs = tuple(item[4] for item in deduped[:5])

        # Build greedy multi-chart step plan (1-4 comfortable charts) reaching goal_raw_ptt.
        steps: list[WhatIfStep] = []
        working_top50: list[tuple[tuple[str, int], float]] = list(top50_items)
        working_ptt = skill.raw_ptt
        used_songs: set[str] = set()
        plan_pool = deduped[:20]

        while len(steps) < 4 and working_ptt + 1e-9 < goal_raw_ptt:
            best_finish: Optional[tuple[float, WhatIfStep, list[tuple[tuple[str, int], float]]]] = None
            best_progress: Optional[tuple[float, WhatIfStep, list[tuple[tuple[str, int], float]]]] = None

            for priority, cap, comfort_term, score_ease, rec in plan_pool:
                if rec.song_id in used_songs:
                    continue
                key = (rec.song_id, rec.difficulty_id)
                cur_r = pb_by_chart[key][1] if key in pb_by_chart else 0.0
                others_w = [r for k, r in working_top50 if k != key]
                je_w = score_for_target_b50_ptt(rec.constant, others_w, cur_r, goal_raw_ptt)
                if je_w is not None and je_w <= cap:
                    if rec.current_score is not None:
                        base_t = max(je_w, rec.current_score + 5_000)
                    else:
                        floor_u = 9_780_000 if rec.constant <= skill.comfort_cc else 9_720_000
                        base_t = max(je_w, floor_u)
                    step_target = min(cap, max(je_w, _round_up_1k(base_t, cap=cap)))
                    finishes = True
                else:
                    step_target = cap
                    finishes = False

                step_r = calculate_play_rating(rec.constant, step_target)
                next_ptt = _simulate_b50_from_top50(working_top50, key, step_r)
                step_gain = next_ptt - working_ptt
                if step_gain < 0.0003:
                    continue

                updated_entries = [(k, r) for k, r in working_top50 if k != key]
                updated_entries.append((key, max(step_r, cur_r)))
                updated_entries.sort(key=lambda pair: pair[1], reverse=True)
                updated_entries = updated_entries[:BEST_COUNT]

                step_obj = WhatIfStep(
                    song_id=rec.song_id,
                    song_title=rec.song_title,
                    difficulty_id=rec.difficulty_id,
                    difficulty=rec.difficulty,
                    constant=rec.constant,
                    current_score=rec.current_score,
                    target_score=step_target,
                    ptt_gain=step_gain,
                    cumulative_ptt=next_ptt,
                )
                if finishes:
                    finish_score = priority
                    if best_finish is None or finish_score > best_finish[0]:
                        best_finish = (finish_score, step_obj, updated_entries)
                else:
                    progress_score = step_gain * 800.0 + comfort_term + score_ease
                    if best_progress is None or progress_score > best_progress[0]:
                        best_progress = (progress_score, step_obj, updated_entries)

            chosen = best_finish or best_progress
            if chosen is None:
                break
            _, step_obj, working_top50 = chosen
            steps.append(step_obj)
            used_songs.add(step_obj.song_id)
            working_ptt = step_obj.cumulative_ptt

        return WhatIfSummary(
            username=username,
            ptt=ptt,
            b30_avg=b30_avg,
            r10_avg=r10_avg,
            b30_ceiling=b30_ceiling,
            b30_floor=b30_floor,
            b30_count=len(top30),
            recommendations=recs,
            b50_ptt=skill.raw_ptt,
            top10_avg=skill.top10_avg,
            top10_floor=skill.top10_floor,
            b50_floor=skill.b50_floor,
            b50_count=skill.b50_count,
            comfort_cc=skill.comfort_cc,
            proven_ex_ceiling=skill.proven_ex_ceiling,
            effective_max_cc=effective_max_cc,
            mode=mode_clean,
            goal_ptt=goal_ptt,
            raw_needed_to_goal=raw_needed_to_goal,
            step_plan=tuple(steps),
            include_custom=allow_unplayed_custom,
            has_custom_catalogue=has_custom_catalogue,
            fallback_used=fallback_used,
        )

    def simulate_whatif_chart(
        self,
        user_id: int,
        query: str,
        difficulty: Optional[int] = None,
        target_score: Optional[int] = None,
    ) -> WhatIfChartResult:
        chart, diff_id, constant = self.resolve_chart(query, difficulty)
        if constant is None or constant <= 0:
            raise ValidationError(f"`{chart.title}` [{difficulty_name(diff_id)}] has no valid chart constant.")
        if target_score is not None and not (0 <= int(target_score) <= 10_005_000):
            raise ValidationError("Target score must be between 0 and 10,005,000.")

        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            user_row = connection.execute(
                "SELECT name FROM user WHERE user_id = ?", (int(user_id),)
            ).fetchone()
            if user_row is None:
                raise AccountNotFound("Account no longer exists.")
            username = str(user_row["name"])

            top50_rows = (
                connection.execute(
                    "SELECT song_id, difficulty, score, rating FROM best_score WHERE user_id = ? AND rating > 0 ORDER BY rating DESC, score DESC LIMIT 50",
                    (int(user_id),),
                ).fetchall()
                if "best_score" in tables
                else []
            )
            pb_row = (
                connection.execute(
                    "SELECT score, rating FROM best_score WHERE user_id = ? AND song_id = ? AND difficulty = ?",
                    (int(user_id), chart.song_id, int(diff_id)),
                ).fetchone()
                if "best_score" in tables
                else None
            )
        finally:
            connection.close()

        top30 = top50_rows[:30]
        b30_sum = sum(float(r["rating"]) for r in top30)
        b30_avg = b30_sum / 30.0 if top30 else 0.0
        b30_floor = float(top30[-1]["rating"]) if len(top30) >= 30 else 0.0

        top50_items = [((str(r["song_id"]), int(r["difficulty"])), float(r["rating"])) for r in top50_rows]
        top50_ratings = [r for _, r in top50_items]
        b50_ptt = potential_v7(top50_ratings)
        top10_floor = top50_ratings[TOP_COUNT - 1] if len(top50_ratings) >= TOP_COUNT else 0.0
        b50_floor = top50_ratings[-1] if len(top50_ratings) >= BEST_COUNT else 0.0
        next_step_ptt = (stored_potential(b50_ptt) + 1) / 100.0

        chart_key = (chart.song_id, diff_id)
        current_pb = int(pb_row["score"]) if pb_row is not None else None
        current_rating = float(pb_row["rating"]) if pb_row is not None else 0.0

        in_top30_rating = next(
            (float(r["rating"]) for r in top30 if str(r["song_id"]) == chart.song_id and int(r["difficulty"]) == diff_id),
            None,
        )
        baseline30 = in_top30_rating if in_top30_rating is not None else b30_floor

        b50_rank = next(
            (idx for idx, (k, _) in enumerate(top50_items, 1) if k == chart_key),
            None,
        )
        others_r = [r for k, r in top50_items if k != chart_key]

        score_enter_b30 = score_for_target_rating(constant, b30_floor) if b30_floor > 0 else 9_000_000
        score_enter_b50 = score_for_target_rating(constant, b50_floor) if b50_floor > 0 else 9_000_000
        score_enter_top10 = (
            score_for_target_rating(constant, top10_floor) if top10_floor > 0 else 9_000_000
        )
        score_next_step = score_for_target_b50_ptt(constant, others_r, current_rating, next_step_ptt)

        milestones = (
            (f"Next badge ({next_step_ptt:.2f})", score_next_step),
            ("+0.01 PTT", score_for_target_b50_ptt(constant, others_r, current_rating, b50_ptt + 0.01)),
            ("+0.02 PTT", score_for_target_b50_ptt(constant, others_r, current_rating, b50_ptt + 0.02)),
            ("+0.05 PTT", score_for_target_b50_ptt(constant, others_r, current_rating, b50_ptt + 0.05)),
        )

        sim_rating: Optional[float] = None
        sim_new_b30: Optional[float] = None
        sim_delta30: Optional[float] = None
        sim_new_b50: Optional[float] = None
        sim_delta50: Optional[float] = None
        if target_score is not None:
            sim_rating = calculate_play_rating(constant, int(target_score))
            if sim_rating > baseline30:
                sim_new_b30 = (b30_sum - baseline30 + sim_rating) / 30.0
            else:
                sim_new_b30 = b30_avg
            sim_delta30 = sim_new_b30 - b30_avg
            sim_new_b50 = _simulate_b50_from_top50(top50_items, chart_key, sim_rating)
            sim_delta50 = sim_new_b50 - b50_ptt

        return WhatIfChartResult(
            username=username,
            chart=chart,
            difficulty_id=diff_id,
            constant=constant,
            b30_avg=b30_avg,
            b30_floor=b30_floor,
            current_pb=current_pb,
            current_rating=current_rating,
            score_to_enter_b30=score_enter_b30,
            milestones=milestones,
            simulated_score=int(target_score) if target_score is not None else None,
            simulated_rating=sim_rating,
            simulated_new_b30=sim_new_b30,
            simulated_b30_delta=sim_delta30,
            b50_ptt=b50_ptt,
            top10_floor=top10_floor,
            b50_floor=b50_floor,
            b50_rank=b50_rank,
            score_to_enter_b50=score_enter_b50,
            score_to_enter_top10=score_enter_top10,
            next_step_ptt=next_step_ptt,
            score_for_next_step=score_next_step,
            simulated_new_b50=sim_new_b50,
            simulated_b50_delta=sim_delta50,
        )

    def get_progress_summary(
        self, user_id: int, difficulty_filter: Optional[int] = None
    ) -> ProgressSummary:
        charts = self._load_charts_unlocked()
        connection = self._connect(self.game_db_path)
        try:
            tables = self._existing_tables(connection)
            user_row = connection.execute(
                "SELECT name FROM user WHERE user_id = ?", (int(user_id),)
            ).fetchone()
            if user_row is None:
                raise AccountNotFound("Account no longer exists.")
            username = str(user_row["name"])
            rows = (
                connection.execute(
                    "SELECT song_id, difficulty, score, COALESCE(best_clear_type, clear_type) AS ct FROM best_score WHERE user_id = ?",
                    (int(user_id),),
                ).fetchall()
                if "best_score" in tables
                else []
            )
        finally:
            connection.close()

        counts: dict[str, dict[str, int]] = {
            b: {"total": 0, "played": 0, "cleared": 0, "ex": 0, "ex_plus": 0, "fr": 0, "pm": 0}
            for b in LEVEL_BUCKET_ORDER
        }
        for chart in charts.values():
            for diff_id, const in chart.constants.items():
                if difficulty_filter is not None and diff_id != int(difficulty_filter):
                    continue
                counts[level_bucket(const)]["total"] += 1

        total_played = 0
        total_pm = 0
        total_fr = 0
        total_ex_plus = 0
        for row in rows:
            sid = str(row["song_id"])
            diff_id = int(row["difficulty"])
            if difficulty_filter is not None and diff_id != int(difficulty_filter):
                continue
            chart = charts.get(sid)
            if not chart or diff_id not in chart.constants:
                continue
            bucket = level_bucket(chart.constants[diff_id])
            st = counts[bucket]
            sc = int(row["score"] or 0)
            ct = int(row["ct"] or 0)
            st["played"] += 1
            total_played += 1
            if ct != 0:
                st["cleared"] += 1
            if sc >= 9_800_000:
                st["ex"] += 1
            if sc >= 9_900_000:
                st["ex_plus"] += 1
                total_ex_plus += 1
            if ct == 2:
                st["fr"] += 1
                total_fr += 1
            elif ct == 3:
                st["pm"] += 1
                total_pm += 1

        buckets = tuple(
            ProgressBucket(
                label=b,
                total_charts=counts[b]["total"],
                played=counts[b]["played"],
                cleared=counts[b]["cleared"],
                ex_count=counts[b]["ex"],
                ex_plus_count=counts[b]["ex_plus"],
                fr_count=counts[b]["fr"],
                pm_count=counts[b]["pm"],
            )
            for b in LEVEL_BUCKET_ORDER
            if counts[b]["total"] > 0 or counts[b]["played"] > 0
        )
        return ProgressSummary(
            username=username,
            difficulty_filter=difficulty_filter,
            buckets=buckets,
            total_played=total_played,
            total_pm=total_pm,
            total_fr=total_fr,
            total_ex_plus=total_ex_plus,
        )

    def get_random_chart(
        self,
        *,
        min_cc: float = 8.0,
        max_cc: float = 11.5,
        difficulty: Optional[int] = None,
        include_custom: bool = True,
    ) -> tuple[ChartInfo, int, float]:
        lo = float(min_cc)
        hi = float(max_cc)
        if lo > hi:
            raise ValidationError("`min_cc` cannot be greater than `max_cc`.")
        charts = self._load_charts_unlocked()
        pool: list[tuple[ChartInfo, int, float]] = []
        for chart in charts.values():
            if not include_custom and chart.is_custom:
                continue
            for diff_id, const in chart.constants.items():
                if difficulty is not None and diff_id != int(difficulty):
                    continue
                if lo - 1e-9 <= const <= hi + 1e-9:
                    pool.append((chart, diff_id, const))
        if not pool:
            raise AccountNotFound(f"No charts match constant {lo:.1f}–{hi:.1f}.")
        return random.choice(pool)

    def compare_scores(
        self,
        query: str,
        difficulty: Optional[int],
        left_user_id: int,
        right_user_id: Optional[int] = None,
    ) -> CompareResult:
        chart, diff_id, constant = self.resolve_chart(query, difficulty)

        def _try_get(uid: int) -> tuple[str, Optional[ScoreCardData]]:
            prof = self.get_profile(uid)
            try:
                card = self.get_user_chart_score(uid, chart.song_id, diff_id)
                return prof.username, card
            except AccountNotFound:
                return prof.username, None

        left_name, left_card = _try_get(left_user_id)
        right_name: Optional[str] = None
        right_card: Optional[ScoreCardData] = None
        if right_user_id is not None and right_user_id != left_user_id:
            right_name, right_card = _try_get(right_user_id)

        return CompareResult(
            chart=chart,
            difficulty_id=diff_id,
            constant=constant,
            left_username=left_name,
            left_score=left_card,
            right_username=right_name,
            right_score=right_card,
        )

    def get_ranking_page(self, page: int, page_size: int = 5) -> RankingPage:
        bounded_size = max(1, min(int(page_size), 25))
        connection = self._connect(self.game_db_path)
        try:
            user_cols = {row[1] for row in connection.execute("PRAGMA table_info(user)").fetchall()}
            hide_expr = "COALESCE(is_hide_rating, 0)" if "is_hide_rating" in user_cols else "0"
            total_players = int(
                connection.execute("SELECT COUNT(*) FROM user").fetchone()[0]
            )
            page_count = max(1, (total_players + bounded_size - 1) // bounded_size)
            current_page = max(1, min(int(page), page_count))
            offset = (current_page - 1) * bounded_size
            rows = connection.execute(
                f"""
                SELECT
                    user_id, name,
                    CASE
                        WHEN {hide_expr} = 1 THEN -1
                        ELSE COALESCE(rating_ptt, -1)
                    END AS public_rating_ptt
                FROM user
                ORDER BY public_rating_ptt DESC, user_id ASC
                LIMIT ? OFFSET ?
                """,
                (bounded_size, offset),
            ).fetchall()
        finally:
            connection.close()

        entries = tuple(
            RankingEntry(
                rank=offset + index,
                username=str(row["name"]),
                ptt=format_ptt(row["public_rating_ptt"]),
            )
            for index, row in enumerate(rows, 1)
        )
        return RankingPage(
            entries=entries,
            page=current_page,
            page_count=page_count,
            total_players=total_players,
        )
