// Keep a single live table so references and heading IDs remain unique.
document.querySelectorAll('.cloud-expand').forEach(button => {
  const panel = button.closest('.cloud-panel');
  const heading = panel.querySelector('h2,h3');
  const scroll = panel.querySelector('.cloud-scroll');
  const dialog = document.createElement('dialog');
  dialog.className = 'cloud-dialog';
  dialog.setAttribute('aria-labelledby', heading.id);
  let pageY;

  function display(expanded) {
    panel.classList.toggle('is-expanded', expanded);
    button.title = expanded ? '退出全屏' : '全屏查看';
    button.setAttribute('aria-label', button.title + heading.textContent);
    scroll.scrollTop = scroll.scrollLeft = 0;
    if (expanded) {
      scroll.tabIndex = 0;
    } else {
      scroll.removeAttribute('tabindex');
      window.scrollTo({top: pageY, behavior: 'instant'});
    }
    button.focus({preventScroll: true});
  }

  panel.addEventListener('fullscreenchange', () => display(document.fullscreenElement === panel));
  dialog.addEventListener('close', () => {
    dialog.replaceWith(panel);
    display(false);
  });
  button.addEventListener('click', async () => {
    if (dialog.open) return dialog.close();
    if (document.fullscreenElement === panel) return document.exitFullscreen();
    pageY = window.scrollY;
    if (document.fullscreenEnabled && panel.requestFullscreen) {
      try {
        await panel.requestFullscreen();
        return;
      } catch {
        // Embedded pages and some mobile browsers only support a viewport dialog.
      }
    }
    panel.before(dialog);
    dialog.append(panel);
    dialog.showModal();
    display(true);
  });
  button.hidden = !(document.fullscreenEnabled && panel.requestFullscreen || dialog.showModal);
});
