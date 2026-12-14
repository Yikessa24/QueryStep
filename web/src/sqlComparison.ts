// The server owns the verdict. These notes only describe rows in the supplied counterexample.
export type Cell = string | number | null;

export function cellText(value: string | number) {
  if (typeof value !== "string") return String(value);
  if (value.trim() !== value || value === "NULL" || !value || Number.isFinite(Number(value))) return JSON.stringify(value);
  return value;
}

function describe(row: Cell[] | undefined) {
  if (!row) return "（无此行）";
  const value = row.map(cell => cell === null ? "NULL" : JSON.stringify(cell)).join(", ");
  return value.length > 100 ? `(开头为 ${value.slice(0, 100)}…)` : `(${value})`;
}

function unmatched(rows: string[], other: string[]) {
  const remaining = new Map<string, number>();
  for (const key of other) remaining.set(key, (remaining.get(key) ?? 0) + 1);
  return rows.map(key => {
    const count = remaining.get(key) ?? 0;
    if (count) remaining.set(key, count - 1);
    return !count;
  });
}

export function compareRows(actual: Cell[][], expected: Cell[][], ordered: boolean) {
  // Never infer precise count differences from rounded, out-of-range SQLite integers.
  if ([...actual, ...expected].some(row => row.some(v => typeof v === "number" && Math.abs(v) > Number.MAX_SAFE_INTEGER))) {
    return { actual: [], expected: [], note: "结果含超出浏览器精确整数范围的数值。请以服务端验证为准，当前不标注差异行。" };
  }
  const left = actual.map(row => JSON.stringify(row));
  const right = expected.map(row => JSON.stringify(row));
  const extra = unmatched(left, right);
  const missing = unmatched(right, left);
  const sameRows = !extra.includes(true) && !missing.includes(true);
  if (ordered) {
    const a = left.map((key, i) => key !== right[i]);
    const b = right.map((key, i) => key !== left[i]);
    const first = (a.length >= b.length ? a : b).indexOf(true);
    const prefix = sameRows ? "行内容和重复次数一致，只有顺序不同。" : "";
    const note = first < 0 ? "" : `${prefix}第 ${first+1} 行最先不同。你的结果为${describe(actual[first])}，预期为${describe(expected[first])}。`;
    return {actual: a, expected: b, note};
  }
  // Show an unmatched row from each side with its true multiplicity, even beyond the first 100 rows.
  const notes = [];
  for (const [rows, index] of [[actual, extra.indexOf(true)], [expected, missing.indexOf(true)]] as const) {
    if (index === -1) continue;
    const key = JSON.stringify(rows[index]);
    const returned = left.filter(k => k === key).length;
    const wanted = right.filter(k => k === key).length;
    notes.push(`${describe(rows[index])} 在你的结果中出现 ${returned} 次，预期 ${wanted} 次。`);
  }
  return {actual: extra, expected: missing, note: notes.join(" ")};
}
