CREATE TABLE IF NOT EXISTS portal_profile(
 user_id INTEGER PRIMARY KEY, bio TEXT NOT NULL, palette TEXT NOT NULL, badge TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS clean_portal_profile AFTER DELETE ON user
BEGIN DELETE FROM portal_profile WHERE user_id=OLD.user_id; END;
