"""Shared account provisioning within a caller-owned SQLite transaction.

This module performs no configuration or database work during import. Bot and
CLI adapters own connection, journal policy, commit, rollback and close.
"""
import random
import re
import time

from .content_grants import grant_missing_content, grant_missing_full_characters, missing_content_count
from .password_hash import hash_password as hash_user_password

FALLBACK_DEFAULT_MEMORIES = 67
FALLBACK_BOOTSTRAP_MISSIONS = (
    "mission_1_1_tutorial",
    "mission_1_2_clearsong",
    "mission_1_3_settings",
    "mission_1_4_allsongsview",
    "mission_1_5_fragunlock",
    "mission_1_end",
    "mission_2_1_account",
    "mission_2_2_profile",
    "mission_2_3_partner",
    "mission_2_5_prologuestart",
)


USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9]{3,16}$")
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 32


class BotCoreError(Exception):
    pass


class ValidationError(BotCoreError):
    pass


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


def configured_default_memories():
    try:
        from core.config_manager import Config

        return int(Config.DEFAULT_MEMORIES)
    except Exception:
        return FALLBACK_DEFAULT_MEMORIES


def bootstrap_mission_ids():
    try:
        from core.mission import MISSION_STATE_BOOTSTRAP_IDS

        return tuple(MISSION_STATE_BOOTSTRAP_IDS)
    except Exception:
        return FALLBACK_BOOTSTRAP_MISSIONS


def grant_current_entitlements(cur, user_id):
    """Use the same additive nonconsumable policy as API registration and repair."""
    return grant_missing_content(cur, user_id)


def verify_created_account(cur, user_id):
    """Fail the transaction instead of committing a partially provisioned account."""
    expected_characters = cur.execute("SELECT COUNT(*) FROM character").fetchone()[0]
    from .config_manager import Config
    char_table = 'user_char' if Config.PROGRESSION_ENABLED else 'user_char_full'
    actual_characters = cur.execute(
        f"SELECT COUNT(*) FROM {char_table} WHERE user_id = ?", (user_id,)
    ).fetchone()[0]
    missing_entitlements = missing_content_count(cur, user_id)
    if actual_characters != expected_characters or missing_entitlements:
        raise RuntimeError("account provisioning verification failed")
    return {
        "full_character_count": actual_characters,
        "missing_entitlement_count": missing_entitlements,
    }


def initialize_default_characters(cur, user_id):
    cur.execute(
        """
        INSERT INTO user_char
        (user_id, character_id, level, exp, is_uncapped, is_uncapped_override, skill_flag)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, 0, 1, 0, 0, 0, 0),
    )
    cur.execute(
        """
        INSERT INTO user_char
        (user_id, character_id, level, exp, is_uncapped, is_uncapped_override, skill_flag)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, 1, 1, 0, 0, 0, 0),
    )

    return grant_missing_full_characters(cur, user_id)


def initialize_bootstrap_missions(cur, user_id):
    cur.execute("SELECT EXISTS(SELECT 1 FROM user_mission WHERE user_id = ?)", (user_id,))
    if cur.fetchone()[0]:
        return 0
    missions = tuple(bootstrap_mission_ids())
    cur.executemany(
        "INSERT OR IGNORE INTO user_mission (user_id, mission_id, status) VALUES (?, ?, 4)",
        [(user_id, mission_id) for mission_id in missions],
    )
    return len(missions)


def provision_account(cur, username, password, email=None, dry_run=False):
    """Provision inside the caller's transaction; never commits or closes it."""
    username = validate_username(username)
    password = validate_password(password)
    email = email.strip() if email else f"{username}@example.local"
    cur.execute("SELECT 1 FROM user WHERE name = ?", (username,))
    if cur.fetchone():
        raise ValueError("username already exists")

    cur.execute("SELECT MAX(user_id) FROM user")
    max_id = cur.fetchone()[0]
    user_id = int(max_id) + 1 if max_id is not None else 2000001

    cur.execute("SELECT user_code FROM user")
    existing_codes = {str(row["user_code"]) for row in cur.fetchall() if row["user_code"] is not None}
    while True:
        user_code = str(random.randint(100000000, 999999999))
        if user_code not in existing_codes:
            break

    now = str(int(time.time() * 1000))
    cur.execute(
        """
        INSERT INTO user
        (user_id, name, password, join_date, user_code, rating_ptt, character_id,
         is_skill_sealed, is_char_uncapped, is_char_uncapped_override, is_hide_rating,
         favorite_character, max_stamina_notification_enabled, current_map, ticket,
         prog_boost, email)
        VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 0, 0, -1, 0, '', ?, 0, ?)
        """,
        (
            user_id,
            username,
            hash_user_password(password),
            now,
            user_code,
            configured_default_memories(),
            email,
        ),
    )

    full_character_count = initialize_default_characters(cur, user_id)
    mission_count = initialize_bootstrap_missions(cur, user_id)
    entitlement_results = grant_current_entitlements(cur, user_id)
    verification = verify_created_account(cur, user_id)

    result = {
        "status": "success",
        "dry_run": dry_run,
        "user_id": user_id,
        "username": username,
        "user_code": user_code,
        "email": email,
        "initialization": {
            "full_character_count": full_character_count,
            "bootstrap_mission_count": mission_count,
        },
        "entitlement_reconcile": entitlement_results,
        "verification": verification,
    }
    return result
