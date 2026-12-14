'use strict';

(() => {
  const contents = document.querySelector('.guide-index button');
  const nav = document.getElementById('guide-links');
  // Group headings are shortcuts. Only chapter links track the scroll position.
  const links = [...nav.querySelectorAll(':scope > a')];
  const sections = links.map(link => document.getElementById(link.hash.slice(1)));
  const mobile = matchMedia('(max-width: 840px)');
  const header = document.querySelector('header');
  let active;

  function highlight() {
    const edge = header.offsetHeight + (mobile.matches ? contents.offsetHeight : 0) + 42;
    let index = 0;
    for (let i = 1; i < sections.length; i++) {
      if (sections[i].getBoundingClientRect().top <= edge) index = i;
    }
    if (scrollY + innerHeight >= document.documentElement.scrollHeight - 1) index = links.length - 1;
    if (active === links[index]) return;
    active?.removeAttribute('aria-current');
    active = links[index];
    active.setAttribute('aria-current', 'location');
    contents.textContent = 'Contents · ' + active.textContent;
  }

  function resetMenu() {
    contents.hidden = !mobile.matches;
    contents.setAttribute('aria-expanded', 'false');
    highlight();
  }
  contents.addEventListener('click', () => {
    contents.setAttribute('aria-expanded', String(contents.getAttribute('aria-expanded') !== 'true'));
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && contents.getAttribute('aria-expanded') === 'true') {
      resetMenu();
      contents.focus();
    }
  });
  nav.addEventListener('click', event => {
    if (event.target.closest('a')) resetMenu();
  });
  mobile.addEventListener('change', resetMenu);
  window.addEventListener('scroll', highlight, {passive:true});
  window.addEventListener('resize', highlight);
  resetMenu();
})();
