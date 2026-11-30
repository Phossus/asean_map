
export function initNavToggle() {
  const button = document.querySelector('[data-menu-toggle]');
  const nav = document.querySelector('#site-nav');

  // Mobile navigation
  if (button && nav) {
    button.addEventListener('click', () => {
      const open = nav.classList.toggle('is-open');
      button.setAttribute('aria-expanded', String(open));
    });
  }

  // Click-to-open dropdowns on desktop and mobile
  document.querySelectorAll('.site-nav__trigger').forEach((trigger) => {
    trigger.addEventListener('click', (event) => {
      event.preventDefault();

      const item = trigger.closest('.site-nav__item');
      if (!item) return;

      const isOpen = item.classList.contains('is-open');

      // Close other dropdowns first
      document.querySelectorAll('.site-nav__item.is-open').forEach((openItem) => {
        openItem.classList.remove('is-open');
        openItem.querySelector('.site-nav__trigger')
          ?.setAttribute('aria-expanded', 'false');
      });

      // Toggle selected dropdown
      if (!isOpen) {
        item.classList.add('is-open');
        trigger.setAttribute('aria-expanded', 'true');
      }
    });

    // Keyboard support
    trigger.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        const item = trigger.closest('.site-nav__item');
        item?.classList.remove('is-open');
        trigger.setAttribute('aria-expanded', 'false');
        trigger.focus();
      }
    });
  });

  // Close dropdown when clicking outside
  document.addEventListener('click', (event) => {
    if (!event.target.closest('.site-nav__item')) {
      document.querySelectorAll('.site-nav__item.is-open').forEach((item) => {
        item.classList.remove('is-open');
        item.querySelector('.site-nav__trigger')
          ?.setAttribute('aria-expanded', 'false');
      });
    }
  });
}
