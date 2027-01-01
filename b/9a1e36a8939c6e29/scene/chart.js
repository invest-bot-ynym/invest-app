// 終値のチャート: 画面に入ったら線を引き、指（かマウス）でなぞるか、左右の矢印キーで動かすと、その日の終値を出す。値は頁に書いてあるものを読むだけ。
export function liveChart(svg) {
  const [dates, closes] = [svg.dataset.dates.split(','), svg.dataset.closes.split(',')];
  const points = svg.querySelector('.chart__close').getAttribute('points').split(' ').map((p) => p.split(',').map(Number));
  const [scan, spot, tip, day] = ['.chart__scan', '.chart__spot', '.chart__tip:not(.chart__tip--day)', '.chart__tip--day'].map((s) => svg.querySelector(s));
  const parts = [scan, spot, tip, day];
  const show = (on) => { for (const p of parts) p.toggleAttribute('hidden', !on); };
  const last = points.length - 1;
  const end = points[last][0];
  let now = last; // 矢印キーで動かす起点
  const say = () => { svg.setAttribute('aria-valuenow', now); svg.setAttribute('aria-valuetext', `${dates[now]} $${closes[now]}`); };
  const place = (to) => {
    const i = now = Math.max(0, Math.min(last, to));
    const [px, py] = points[i];
    scan.setAttribute('x1', px); scan.setAttribute('x2', px);
    spot.setAttribute('cx', px); spot.setAttribute('cy', py);
    const left = px > end * 0.62; // 右寄りの日は、文字を左に出す
    for (const t of [tip, day]) { t.setAttribute('x', px + (left ? -8 : 8)); t.setAttribute('text-anchor', left ? 'end' : 'start'); }
    tip.textContent = `$${closes[i]}`;
    day.textContent = dates[i];
    say();
    show(true);
  };
  const read = (e) => {
    const box = svg.getBoundingClientRect();
    const x = ((e.clientX - box.left) / box.width) * svg.viewBox.baseVal.width;
    if (x > end + 14) show(false); else place(Math.round((x / end) * last));
  };
  for (const [name, value] of [['tabindex', 0], ['role', 'slider'], ['aria-valuemin', 0], ['aria-valuemax', last]]) svg.setAttribute(name, value);
  say();
  svg.addEventListener('keydown', (e) => {
    const to = { ArrowLeft: now - 1, ArrowRight: now + 1, Home: 0, End: last }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    place(to);
  });
  svg.addEventListener('blur', () => show(false));
  svg.addEventListener('pointerdown', read);
  svg.addEventListener('pointermove', (e) => { if (e.pointerType === 'mouse' || e.pressure > 0) read(e); });
  for (const name of ['pointerleave', 'pointerup', 'pointercancel']) svg.addEventListener(name, (e) => { if (name === 'pointerleave' || e.pointerType !== 'mouse') show(false); });
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  svg.classList.add('is-waiting');
  new IntersectionObserver(([entry], watcher) => { if (!entry.isIntersecting) return; watcher.disconnect(); svg.classList.remove('is-waiting'); }, { threshold: 0.35 }).observe(svg);
}
