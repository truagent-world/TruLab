'use strict';
// Keep shared links to the original section working.
if (['#case', '#questions'].includes(location.hash)) location.replace('#exploration');
if (location.hash === '#scenarios') location.replace('#traces');
const sections = [...document.querySelectorAll('.landing section')];
const navLinks = document.querySelectorAll('nav a[href^="#"]');
const header = document.querySelector('header');
const motion = matchMedia('(prefers-reduced-motion: no-preference)');
const clamp = n => Math.max(0, Math.min(1,n));

function updatePage() {
  const top = header.offsetHeight;
  const height = innerHeight - top;
  const bounds = sections.map(section => section.getBoundingClientRect());
  let current = '';
  sections.forEach((section, i) => {
    const rect = bounds[i];
    if (rect.top < top + height * .42) current = '#' + section.id;
    if (!motion.matches) return;
    // The page scrolls natively. Only the content moves as it enters or leaves view.
    const enter = clamp((rect.top - top) / height);
    // Keep the hero at its full layout width until the page starts scrolling.
    const exitHeight = section.id === 'home' ? Math.min(height, rect.height) : height;
    const exit = clamp(1 - (rect.bottom - top) / exitHeight);
    const amount = Math.max(enter, exit);
    const style = section.firstElementChild.style;
    style.setProperty('--offset', ((enter - exit) * 42).toFixed(2) + 'px');
    style.setProperty('--scale', (1 - amount * .035).toFixed(4));
    style.setProperty('--opacity', (1 - Math.pow(amount, 3) * .86).toFixed(3));
  });
  for (const link of navLinks) {
    if (link.hash === current) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  }
}
let scheduled = false;
function scheduleUpdate() {
  if (scheduled) return;
  scheduled = true;
  requestAnimationFrame(() => { scheduled = false; updatePage(); });
}
window.addEventListener('scroll', scheduleUpdate, {passive:true});
motion.addEventListener('change', scheduleUpdate);
new ResizeObserver(scheduleUpdate).observe(document.body);
window.addEventListener('resize', scheduleUpdate);
updatePage();
