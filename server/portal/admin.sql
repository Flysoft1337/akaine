CREATE TABLE IF NOT EXISTS portal_admin (
    user_id INTEGER PRIMARY KEY,
    role TEXT NOT NULL CHECK(role IN ('super', 'admin'))
);
CREATE TRIGGER IF NOT EXISTS portal_admin_cleanup AFTER DELETE ON user
BEGIN
    DELETE FROM portal_admin WHERE user_id = OLD.user_id;
END;
