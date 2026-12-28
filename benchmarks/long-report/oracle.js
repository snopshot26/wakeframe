// Loaded by the benchmark into the offline report after the import completes.
() => {
  function require(condition, message) {
    if (!condition) throw Error(message);
  }

  // Scan all records. Keep the earliest maximum in each bucket. Deliberately
  // avoid timeline(), its early exit and its implementation of hit testing.
  function inspect(left, right, width, result, hitTest) {
    const expected = new Map();
    let best = -1;
    for (const [i, p] of current.entries()) {
      if (!(p.deadline_ms <= right &&
            (p.deadline_ms >= left || p.resumed_ms > left))) continue;
      const key = p.deadline_ms <= left ? 0 :
        Math.trunc((p.deadline_ms - left) * width / (right - left));
      const old = expected.get(key);
      if (old === undefined || current[old].lag_ms < p.lag_ms) expected.set(key, i);
      if (best < 0 || p.lag_ms > current[best].lag_ms) best = i;
    }
    require(result.bars.length === expected.size, "wrong bar count");
    require(result.peak === (current[best]?.lag_ms ?? 0), "wrong window peak");
    let position = 0, peakColumn;
    for (const [column, id] of expected) {
      require(result.bars[position++] === id && result.columns[column] === id,
              "wrong maximum in column " + column);
      if (hitTest) require(nearest({offsetX: 44 + column}) === id, "wrong hit");
      if (best === id) peakColumn = column;
    }
    return {best, peakColumn, columns: expected.size};
  }

  window.checkView = () => inspect(start, end, $('plot').clientWidth - 54, visible, true);
  window.checkEdges = () => {
    const last = current.at(-1);
    const edges = [
      [0, current[0].deadline_ms],
      [current[0].deadline_ms, last.deadline_ms],
      [last.deadline_ms, duration],
      [(last.deadline_ms + last.resumed_ms) / 2, duration],
      [last.resumed_ms, duration + 1]
    ];
    for (const [a, b] of edges) {
      if (b > a) inspect(a, b, 216, timeline(current, a, b, 216), false);
    }
  };
}
