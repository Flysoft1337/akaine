"""Clear rewards share the caller's game database transaction."""
from .config_manager import Config

SCHEMA = """CREATE TABLE IF NOT EXISTS play_memory_reward (
    user_id INTEGER NOT NULL, song_id TEXT NOT NULL, difficulty INTEGER NOT NULL,
    played_at INTEGER NOT NULL, amount INTEGER NOT NULL, first_clear INTEGER NOT NULL,
    submission TEXT, PRIMARY KEY(user_id, song_id, difficulty, played_at)
) WITHOUT ROWID"""


def reward_settings(cur):
    if cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_settings'").fetchone():
        row = cur.execute("SELECT per_clear,bonus FROM memory_settings WHERE id=1").fetchone()
        if row:
            return tuple(row)
    return Config.CLEAR_MEMORIES, Config.FIRST_CLEAR_BONUS


def save_reward_settings(cur, per_clear, bonus):
    if any(type(v) is not int or not 0 <= v <= 99999 for v in (per_clear, bonus)):
        raise ValueError("Invalid reward amount")
    cur.execute("""CREATE TABLE IF NOT EXISTS memory_settings(
        id INTEGER PRIMARY KEY CHECK(id=1), per_clear INTEGER NOT NULL, bonus INTEGER NOT NULL)""")
    cur.execute("INSERT OR REPLACE INTO memory_settings VALUES(1,?,?)", (per_clear, bonus))


def reward_clear(cur, uid, song, difficulty, timestamp, submission=None):
    key = (uid, song, difficulty)
    # Ordinary play tokens can be constant. Identical results from later plays
    # must still count, but immediate retries of the same upload must not.
    previous = cur.execute(
        """SELECT played_at,submission FROM play_memory_reward
           WHERE user_id=? AND song_id=? AND difficulty=?
           ORDER BY played_at DESC LIMIT 1""", key).fetchone()
    if previous and (timestamp <= previous[0] or
                     (submission and submission == previous[1] and timestamp - previous[0] < 60)):
        return None
    first = previous is None
    per_clear, bonus = reward_settings(cur)
    amount = per_clear + (bonus if first else 0)
    cur.execute("INSERT INTO play_memory_reward VALUES(?,?,?,?,?,?,?)",
                (*key, timestamp, amount, int(first), submission))
    cur.execute("UPDATE user SET ticket=ticket+? WHERE user_id=?", (amount, uid))
    return cur.execute("SELECT ticket FROM user WHERE user_id=?", (uid,)).fetchone()[0]
