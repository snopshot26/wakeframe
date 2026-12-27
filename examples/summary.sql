-- Run in Perfetto after opening a Wakeframe Chrome JSON export.
-- Each run has an independent zero. Durations in the slice table use ns.
SELECT
  p.name AS recording,
  COUNT(*) AS delayed_waits,
  MAX(s.dur) / 1e6 AS peak_ms,
  SUM(s.dur) / 1e6 AS total_delayed_ms
FROM slice AS s
JOIN thread_track AS tr ON s.track_id = tr.id
JOIN thread AS t USING (utid)
JOIN process AS p USING (upid)
WHERE t.name = 'Delayed waits' AND s.category = 'wakeframe'
GROUP BY p.upid, p.name
ORDER BY p.pid;
