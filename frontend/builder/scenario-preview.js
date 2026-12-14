'use strict';

(() => {
  const links = document.querySelectorAll('#case-scenario[href]');
  if (!links.length || !window.HTMLDialogElement) return;

  const dialog = document.createElement('dialog');
  dialog.className = 'scenario-preview';
  dialog.innerHTML = `
    <div class="preview-tools">
      <button type="button" aria-label="Zoom in">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="10" cy="10" r="7"/><path d="m15 15 6 6M7 10h6"/>
          <path class="plus" d="M10 7v6"/>
        </svg>
      </button>
      <button type="button" aria-label="Close preview" autofocus>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M6 18 18 6"/></svg>
      </button>
    </div>
    <div class="preview-scroll" tabindex="0"><img draggable="false"></div>`;
  document.body.append(dialog);
  const [zoom, close] = dialog.querySelectorAll('button');
  const viewport = dialog.querySelector('.preview-scroll');
  const image = dialog.querySelector('img');

  function setZoom(large, x = 0, y = 0) {
    dialog.classList.toggle('zoomed', large);
    zoom.setAttribute('aria-label', large ? 'Fit to screen' : 'Zoom in');
    if (large) {
      // Keep the part of the diagram that was tapped in view.
      viewport.scrollLeft = x * image.clientWidth - viewport.clientWidth / 2;
      viewport.scrollTop = y * image.clientHeight - viewport.clientHeight / 2;
      viewport.focus({preventScroll: true});
    }
  }

  for (const link of links) {
    link.setAttribute('aria-haspopup', 'dialog');
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      const name = document.getElementById('scenario-name');
      image.alt = name.textContent + ' scenario diagram';
      dialog.setAttribute('aria-label', image.alt);
      image.src = link.href;
      setZoom(false);
      dialog.showModal();
    });
  }
  zoom.addEventListener('click', () => setZoom(!dialog.classList.contains('zoomed')));
  image.addEventListener('click', event => {
    setZoom(!dialog.classList.contains('zoomed'),
      event.offsetX / image.clientWidth, event.offsetY / image.clientHeight);
  });
  close.addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', event => {
    if (event.target === dialog) dialog.close();
  });
})();
