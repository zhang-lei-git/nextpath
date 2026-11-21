/* Small, testable parser for Excel paste. It never infers campus or ranks. */
(function (root) {
  function parseAdmissionRows(raw, fullMark) {
    if (!Number.isFinite(fullMark) || fullMark <= 0 || fullMark > 1000) throw new Error('请填写正确的计分满分');
    const lines = raw.split(/\r?\n/).filter(line => line.trim());
    if (!lines.length || lines.length > 200) throw new Error('每次请填写1至200所学校');
    const seen = new Set();
    return lines.map((line, i) => {
      const cells = line.split('\t').map(s => s.trim());
      if (cells.length < 4 || cells.length > 5) throw new Error(`第${i + 1}行：请从Excel复制学校、分数、排名、校区、代码五列（排名和代码可空）`);
      const [school, scoreText, rankText, campus, code] = cells;
      const score = Number(scoreText), rank = rankText ? Number(rankText) : null;
      if (!school || !campus || !scoreText || !Number.isFinite(score) || score < 0 || score > fullMark) throw new Error(`第${i + 1}行：请核对学校、校区和分数`);
      if (rank !== null && (!Number.isInteger(rank) || rank < 1)) throw new Error(`第${i + 1}行：排名须为正整数或留空`);
      const key = JSON.stringify([school, campus]);
      if (seen.has(key)) throw new Error(`第${i + 1}行：${school} / ${campus} 重复，请先核对`);
      seen.add(key);
      return {school, score, rank, campus, school_code: code || null, full_mark: fullMark};
    });
  }
  root.parseAdmissionRows = parseAdmissionRows;
  if (typeof module !== 'undefined') module.exports = {parseAdmissionRows};
})(typeof window === 'undefined' ? globalThis : window);
