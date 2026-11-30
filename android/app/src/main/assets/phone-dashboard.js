(() => {
  if (document.getElementById('sentinel-phone-style')) return;
  const heading = document.querySelector('main .page-heading');
  const header = document.querySelector('header');
  const status = document.getElementById('connection');
  const nav = header?.querySelector('.auth-nav');
  if (!heading || !status || !nav || !document.querySelector('.ui-jump')) return;
  const style = document.createElement('style');
  style.id = 'sentinel-phone-style';
  style.textContent = `
    body > header { display: none; }
    main .page-heading { display: grid; grid-template-columns: minmax(0,1fr) auto;
      align-items: center; gap: 7px 12px; margin-bottom: 20px; }
    .page-heading h1 { margin: 0; font-size: clamp(21px,6vw,28px); }
    .page-heading > div:first-child > p, .page-heading .layout-control { display: none; }
    .page-heading .auth-nav { grid-column: 2; grid-row: 1; }
    .page-heading .auth-nav:empty { display: none; }
    .page-heading .auth-nav a { min-height: 44px; white-space: normal; padding: 7px 10px; }
    .page-heading .connection { grid-column: 1 / -1; min-width: 0; font-size: 12px; }
    @media (max-width: 340px) { .page-heading .auth-nav { grid-column: 1/-1; grid-row: auto; } }
  `;
  document.head.append(style);
  heading.append(nav, status);
  const app = document.getElementById('app-layout');
  const desktop = document.getElementById('desktop-layout');
  if (app && desktop) {
    const phoneLayout = () => { app.media = 'all'; desktop.media = 'not all'; };
    phoneLayout();
    window.addEventListener('resize', phoneLayout);
  }
})();
