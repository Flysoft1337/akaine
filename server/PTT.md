# Potential on 7.x

A cleared play earns 0.2 before the zero floor. Track Lost earns no bonus. The highest score and the highest play rating may come from different attempts. The server stores the best passing score for recalculation. Best 50 includes the top ten twice and divides by 60.

Before upgrading, stop writes and back up the main SQLite database. On startup the database check creates best_pass_score and seeds it from cleared high scores. Run the admin rating refresh once after verifying chart constants. The recompute_ptt tool only aggregates existing play ratings. Earlier passes cannot be recovered from a clear lamp alone. Save imports without a per-play clear type receive no bonus.

The existing 100x rating_ptt scale now allows fractional values in SQLite. Use round(rating_ptt * 10) for the current 1000x client contract. Consumers casting to integer hundredths lose the last digit.

To roll back, stop the server, restore the previous code and matching backup, then restart. A restore discards intervening writes.
