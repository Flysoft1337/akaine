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
