CREATE TABLE holds (
    site TEXT NOT NULL,
    hold_id INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('held', 'released')),
    PRIMARY KEY (site, hold_id)
) STRICT;
CREATE INDEX holds_due ON holds(site, state, expires_at, hold_id);
