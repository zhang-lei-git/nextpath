(() => {
  // All three primary charts (#trendSvg, #subjectBarsSvg, #targetScaleSvg) are statically
  // server-rendered inline SVGs so offline HTML, screenshots, and WeChat webviews never render blank.
  const report = window.__STUDENT_REPORT_DATA__;
  if (!report || !report.data || !Array.isArray(report.data.exams)) return;

  const scoreSvg = document.getElementById('scoreChart');
  const rankSvg = document.getElementById('rankChart');
  if (!scoreSvg && !rankSvg) return;

  const NS = 'http://www.w3.org/2000/svg';
  const palette = ['#16766D', '#2b6f9f', '#2e8b57', '#c0503f', '#c9872f', '#7456a5'];
  const subjects = (report.subjects || []).filter(subject => subject.trend);
  const exams = report.data.exams.filter(exam => exam.comparable !== false);

  function el(name, attrs = {}, text = '') {
    const node = document.createElementNS(NS, name);
    Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
    if (text !== '') node.textContent = text;
    return node;
  }

  function linePath(points) {
    return points.map((point, index) => `${index ? 'L' : 'M'} ${point[0].toFixed(1)} ${point[1].toFixed(1)}`).join(' ');
  }

  if (scoreSvg && subjects.length > 0 && exams.length >= 2) {
    scoreSvg.innerHTML = '';
    const W = 980, H = 400, m = { l: 52, r: 86, t: 30, b: 72 };
    const plotW = W - m.l - m.r, plotH = H - m.t - m.b;
    const x = index => m.l + plotW * index / (exams.length - 1);
    const y = value => m.t + plotH * (100 - value) / 100;
    subjects.forEach((subject, sIdx) => {
      const values = exams.map((exam, index) => {
        const score = exam.scores?.[subject.key];
        return typeof score === 'number' && subject.max > 0 ? { index, rate: score / subject.max * 100 } : null;
      }).filter(Boolean);
      if (values.length < 2) return;
      const pts = values.map(v => [x(v.index), y(v.rate)]);
      const color = palette[sIdx % palette.length];
      scoreSvg.appendChild(el('path', { d: linePath(pts), fill: 'none', stroke: color, 'stroke-width': 3 }));
    });
  }

  if (rankSvg && exams.length >= 2) {
    const ranked = exams
      .map(exam => ({
        label: exam.label,
        rank: typeof exam.rank === 'number' ? exam.rank : (typeof exam.class_rank === 'number' ? exam.class_rank : null)
      }))
      .filter(item => item.rank !== null);
    if (ranked.length >= 2) {
      rankSvg.innerHTML = '';
      const W = 560, H = 380, m = { l: 46, r: 26, t: 34, b: 70 };
      const plotW = W - m.l - m.r, plotH = H - m.t - m.b;
      const minR = Math.max(1, Math.min(...ranked.map(r => r.rank)) - 2);
      const maxR = Math.max(...ranked.map(r => r.rank)) + 2;
      const x = index => m.l + plotW * index / (ranked.length - 1);
      const y = value => m.t + plotH * (value - minR) / Math.max(1, maxR - minR);
      const pts = ranked.map((item, idx) => [x(idx), y(item.rank)]);
      rankSvg.appendChild(el('path', { d: linePath(pts), fill: 'none', stroke: '#16766D', 'stroke-width': 3 }));
    }
  }
})();
