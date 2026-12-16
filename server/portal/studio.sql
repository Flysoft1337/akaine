CREATE TABLE IF NOT EXISTS portal_profile(
 user_id INTEGER PRIMARY KEY, bio TEXT NOT NULL, palette TEXT NOT NULL, badge TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS portal_invite(digest TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS portal_news(id INTEGER PRIMARY KEY, body TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS clean_portal_profile AFTER DELETE ON user
BEGIN DELETE FROM portal_profile WHERE user_id=OLD.user_id; END;
CREATE TABLE IF NOT EXISTS portal_invite_history(
 digest TEXT PRIMARY KEY, expires INTEGER NOT NULL, state TEXT NOT NULL,
 changed INTEGER NOT NULL, account TEXT);
CREATE TABLE IF NOT EXISTS portal_batch(
 nonce TEXT PRIMARY KEY, created INTEGER NOT NULL, actor TEXT NOT NULL, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS portal_invite_batch(
 digest TEXT PRIMARY KEY, batch_id TEXT NOT NULL, position INTEGER NOT NULL,
 UNIQUE(batch_id, position));
CREATE TABLE IF NOT EXISTS portal_invite_label(batch_id TEXT PRIMARY KEY,label TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS portal_notice(id INTEGER PRIMARY KEY, body TEXT NOT NULL, created INTEGER NOT NULL);
-- In-game native announcement feed (GET /notice/me). ver increases on every publish,
-- so a client that dismissed an older ver shows the new one again.
CREATE TABLE IF NOT EXISTS client_notice(
 ver INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS portal_qq_invite(
 identity TEXT PRIMARY KEY, nonce TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
 user_id INTEGER UNIQUE, bound_at INTEGER);
CREATE TABLE IF NOT EXISTS portal_qq_policy(
 id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1, checked INTEGER);
INSERT OR IGNORE INTO portal_qq_policy(id) VALUES(1);
CREATE TABLE IF NOT EXISTS portal_qq_state(
 identity TEXT PRIMARY KEY, suffix TEXT, present INTEGER, due INTEGER,
 paused INTEGER NOT NULL DEFAULT 0, exempt INTEGER NOT NULL DEFAULT 0,
 released INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS portal_qq_log(
 id INTEGER PRIMARY KEY, stamp INTEGER NOT NULL, identity TEXT, action TEXT NOT NULL, actor TEXT NOT NULL);
