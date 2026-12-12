"""Shared CTE for latest station-reading reports."""

RANKED = (
    t"WITH ranked AS ("
    t"SELECT station_id, sample_id, quality, "
    t"ROW_NUMBER() OVER (PARTITION BY station_id ORDER BY sampled_at DESC, sample_id DESC) AS position "
    t"FROM station_sample) "
)
